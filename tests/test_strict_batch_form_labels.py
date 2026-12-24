"""Strict batch re-resolution on forms: same-context text fields are told apart by their exact label."""
from __future__ import annotations

import pytest

from grounder.records import Element, Page
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import SurfaceState, commit_page, make_ref, validate_ref


class WebAdapter:
    name = "web"
    capabilities = {"type": True}

    def resolve(self, surface_id, node):
        return {"node_id": node, "enabled": True}


def form_page(first_label: str, second_label: str, first_value: str | None = None) -> Page:
    elements = [
        Element(id=1, node_id="n1", role="textbox", text=first_label, context="Create fixture account", tag="input",
                value=first_value),
        Element(id=2, node_id="n2", role="textbox", text=second_label, context="Create fixture account", tag="input"),
        Element(id=3, node_id="n3", role="button", text="Create account", context="Create fixture account", tag="button"),
    ]
    return Page(page_id=1, url="http://fixture.test/form", site="", title="Form", viewport=[1000, 700],
                doc_size=[1000, 700], elements=elements, collections=[], lang="en")


def test_second_field_of_a_batch_resolves_after_the_first_edit_bumps_the_revision():
    state = SurfaceState(id="web-1", kind="web.tab", adapter="web")
    commit_page(state, form_page("Email address", "Full name"))
    ref = make_ref(state.id, state.revision, "n2")
    commit_page(state, form_page("Email address", "Full name", "ada@example.com"))  # first step typed
    assert state.revision == 2

    element, _resolution, node = validate_ref(state, WebAdapter(), ref, lambda stale: {}, strict=True)
    assert (node, element.text) == ("n2", "Full name")


def test_identically_labelled_fields_still_fail_closed():
    state = SurfaceState(id="web-1", kind="web.tab", adapter="web")
    commit_page(state, form_page("Name", "Name"))
    ref = make_ref(state.id, state.revision, "n2")
    commit_page(state, form_page("Name", "Name", "Ada"))
    assert state.revision == 2

    with pytest.raises(ServerError) as excinfo:
        validate_ref(state, WebAdapter(), ref, lambda stale: {}, strict=True)
    assert excinfo.value.code == "stale_ref"
