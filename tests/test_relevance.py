"""Synthetic behavior coverage for the shared exact/BM25 relevance ranker."""

from __future__ import annotations

from grounder.records import Element, Page
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation_model import RulesEdgeRanker
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import NavigationEdge, canonical_label
from grounder_tool.server.snapshot import snapshot_data


def element(index: int, role: str, text: str, **overrides) -> Element:
    values = {
        "id": index,
        "role": role,
        "text": text,
        "tag": "button" if role == "button" else "a",
        "node_id": f"n{index}",
    }
    values.update(overrides)
    return Element(**values)


def page_with(elements: list[Element]) -> Page:
    return Page("p", "https://example.test/", "example", "Relevance", [1000, 800], [1000, 800], elements)


def state() -> SurfaceState:
    return SurfaceState("web-1", "web", "web")


def edge(index: int, label: str, parent: tuple[str, ...] = ()) -> NavigationEdge:
    return NavigationEdge(
        element_id=index,
        node_id=f"n{index}",
        label=label,
        canonical=canonical_label(label),
        role="link",
        tag="a",
        parent_path=parent,
        href=f"/{index}",
        kind="link",
        ref=f"r{index}",
    )


def test_snapshot_synonym_hit_survives_budget_and_is_repeatable():
    elements = [element(i, "button", f"Filler action {i}") for i in range(30)]
    elements.append(element(30, "button", "Preferences"))
    page = page_with(elements)
    surface = state()
    first = snapshot_data(surface, page, text="settings", budget=260)
    second = snapshot_data(surface, page, text="settings", budget=260)
    assert first == second
    assert first["omitted"]["other_controls"] > 0
    labels = [match.get("label") for match in first["find"]["matches"]]
    assert "Preferences" in labels


def test_find_synonym_label_is_strong_and_exact_label_wins():
    elements = [element(i, "button", f"Filler action {i}") for i in range(8)]
    elements.extend([
        element(8, "button", "Continue", context="execute script"),
        element(9, "button", "Run Script"),
    ])
    out = find_text_data(state(), page_with(elements), "execute script", 5)
    assert out["status"] == "ok"
    assert out["matches"][0]["text"] == "Run Script"
    assert "Continue" not in [match["text"] for match in out["matches"]]
    assert out["next_call"]["tool"] == "act"

    exact_elements = [*elements, element(10, "button", "Execute Script")]
    exact = find_text_data(state(), page_with(exact_elements), "execute script", 5)
    assert exact["matches"][0]["text"] == "Execute Script"
    assert exact["matches"][0]["score"] > exact["matches"][1]["score"]


def test_find_prefers_a_rare_term_to_a_common_term():
    elements = [element(0, "button", "Audit Checklist"), element(1, "button", "Export Options")]
    elements.extend(element(i, "button", f"Audit Policy {i}") for i in range(2, 20))
    out = find_text_data(state(), page_with(elements), "export audit report", 5)
    assert out["matches"][0]["text"] == "Export Options"


def test_open_context_only_match_ranks_below_label_hit_and_never_dispatches():
    edges = [
        edge(1, "Privacy", ("User Manual",)),
        edge(2, "Documentation"),
    ]
    ranked = RulesEdgeRanker().rank("user manual", edges, ("user manual",))
    repeated = RulesEdgeRanker().rank("user manual", edges, ("user manual",))
    assert [(item.edge.label, item.score, item.dispatchable) for item in ranked] == [
        (item.edge.label, item.score, item.dispatchable) for item in repeated
    ]
    assert ranked[0].edge.label == "Documentation"
    privacy = next(item for item in ranked if item.edge.label == "Privacy")
    assert privacy.reason == "bm25 context"
    assert not privacy.dispatchable


def test_open_literal_duplicates_stay_tied_without_parent_scope():
    edges = [edge(1, "Settings", ("Account",)), edge(2, "Settings", ("Workspace",))]
    unscoped = RulesEdgeRanker().rank("Settings", edges, ("Settings",))
    assert unscoped[0].score == unscoped[1].score

    scoped = RulesEdgeRanker().rank("Settings", edges, ("Account", "Settings"))
    assert scoped[0].edge.parent_path == ("Account",)
    assert scoped[0].score > scoped[1].score
