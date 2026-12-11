"""A caller with an answer schema is told once that a bare completed result is not an answer."""

from grounder_tool.server.core import GrounderCore
from grounder_tool.server.mcp_app import MAX_READ_SECONDS


class Adapter:
    name = "empty"
    capabilities = {"extract": True}
    capability_notes = {}

    def list_surfaces(self):
        return []

    def extract(self, surface):
        raise AssertionError("no surface to extract")

    def close(self):
        pass


SCHEMA = {"type": "object", "properties": {"kind": {"type": "string"}, "data": {}}, "required": ["kind", "data"]}


def test_bare_completed_is_rejected_once_when_an_answer_schema_is_set():
    core = GrounderCore(Adapter())
    first = core.done({"completed": True}, schema=SCHEMA)
    assert first["error"]["code"] == "invalid_result"
    assert "kind, data" in first["error"]["detail"]
    assert core.done_result is None
    second = core.done({"completed": True}, schema=SCHEMA)
    assert second["data"]["acknowledged"] is True


def test_bare_completed_is_accepted_without_a_schema_and_typed_answers_pass():
    assert GrounderCore(Adapter()).done({"completed": True})["data"]["acknowledged"] is True
    typed = GrounderCore(Adapter()).done({"answered": {"kind": "SHOWN", "data": None}}, schema=SCHEMA)
    assert typed["data"]["acknowledged"] is True


def test_one_read_is_bounded():
    assert MAX_READ_SECONDS <= 30
