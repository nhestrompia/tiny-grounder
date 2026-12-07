from __future__ import annotations

from pathlib import Path

import pytest

from tools.teacher_tasks import eval_task_ids, teacher_rows


def row(task_id: int, family: str) -> dict:
    return {"task_id": task_id, "family": family, "site": "shopping", "task_type": "retrieve", "raw": {}}


def test_teacher_rows_drop_every_task_in_an_eval_family():
    rows = [row(1, "a"), row(2, "a"), row(3, "b"), row(4, "c")]
    kept = teacher_rows(rows, {1})
    assert [r["task_id"] for r in kept] == [3, 4]


def test_teacher_rows_fail_closed_when_an_eval_task_is_unknown():
    with pytest.raises(ValueError):
        teacher_rows([row(3, "b")], {1})


def test_eval_ids_come_from_the_driver_default_list(tmp_path: Path):
    driver = tmp_path / "run.sh"
    driver.write_text('TASKS="${TASKS:-wa-7 wa-42}"\n')
    assert eval_task_ids(driver) == {7, 42}
