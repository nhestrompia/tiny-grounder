"""The benchmark must not hand a server under test anything derived from the task's scored answer."""

from demo.browser import TASK_TYPES, blind_answer_schema, parse_tasks
from tools.webarena_explore128 import official_response_schema


def test_every_task_gets_the_same_schema_whatever_its_type() -> None:
    shapes = [({"type": "null"}, "navigate"), ({"type": "array", "items": {"type": "string", "format": "date"}}, "retrieve")]
    blinded = [blind_answer_schema(official_response_schema(shape, kind)) for shape, kind in shapes]
    assert blinded[0] == blinded[1]
    assert blinded[0]["properties"]["task_type"]["enum"] == TASK_TYPES
    assert blinded[0]["properties"]["retrieved_data"] == {}


def test_parsed_tasks_are_blinded_and_the_source_is_untouched() -> None:
    schema = official_response_schema({"type": "null"}, "navigate")
    raw = {"id": "t", "start_url": "http://x.test/", "goal": "g", "check": {"url_regex": "."}, "max_steps": 1, "answer_schema": schema}
    assert parse_tasks([raw])[0].answer_schema == blind_answer_schema(schema)
    assert schema["properties"]["task_type"]["enum"] == ["NAVIGATE"]


def test_other_schemas_pass_through() -> None:
    plain = {"type": "object", "properties": {"price": {"type": "number"}}}
    assert blind_answer_schema(plain) is plain and blind_answer_schema(None) is None
