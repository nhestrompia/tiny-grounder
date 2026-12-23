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
    # A blocked receipt (not an error), so hosts that end the session on a done error keep it open.
    assert "error" not in first
    assert first["data"]["acknowledged"] is False
    assert first["data"]["check"]["issues"][0]["kind"] == "typed_answer_required"
    assert "kind, data" in first["data"]["message"]
    assert core.done_result is None
    second = core.done({"completed": True}, schema=SCHEMA)
    assert second["data"]["acknowledged"] is True


def test_bare_completed_is_accepted_without_a_schema_and_typed_answers_pass():
    assert GrounderCore(Adapter()).done({"completed": True})["data"]["acknowledged"] is True
    typed = GrounderCore(Adapter()).done({"answered": {"kind": "SHOWN", "data": None}}, schema=SCHEMA)
    assert typed["data"]["acknowledged"] is True


def test_one_read_is_bounded():
    assert MAX_READ_SECONDS <= 30


WEB_SCHEMA = {
    "type": "object",
    "required": ["task_type", "status", "retrieved_data", "error_details"],
    "properties": {
        "task_type": {"type": "string"}, "status": {"type": "string"},
        "retrieved_data": {"type": ["array", "null"]}, "error_details": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}


def test_bare_data_object_is_blocked_once_with_the_data_nested_in_the_list_field():
    core = GrounderCore(Adapter())
    first = core.done({"answered": {"min": 5.49, "max": 375.19}}, schema=WEB_SCHEMA)
    assert "error" not in first and first["data"]["acknowledged"] is False
    assert first["data"]["check"]["issues"][0]["kind"] == "answer_schema"
    example = first["data"]["corrected_call"]["arguments"]["result"]["answered"]
    assert example["retrieved_data"] == [{"min": 5.49, "max": 375.19}]
    assert "min" not in example and "max" not in example
    assert core.done_result is None
    fixed = core.done({"answered": {"task_type": "RETRIEVE", "status": "SUCCESS", "retrieved_data": [{"min": 5.49, "max": 375.19}], "error_details": None}}, schema=WEB_SCHEMA)
    assert fixed["data"]["acknowledged"] is True
