import math

import pytest

from grounder_tool.server import linked_reads
from tests.test_detail_summary_and_linked_rows import linked_fixture_page


def samples(times):
    return [{"ok": True, "elapsed_seconds": value, "matches": []} for value in times]


@pytest.mark.parametrize("times, expected", [
    ([0.30989, 0.47422, 0.63561, 0.9615, 0.82846], True),
    ([0.30, 0.47, 0.60, 0.81, 0.94], True),
    ([0.02, 0.06, 0.10, 0.14, 0.18], True),
    ([0.41, 0.44, 0.47, 0.50, 1.5], False),
    ([0.30, 0.31, 0.47, 0.63, 1.5], False),
    ([0.30, 0.31, 0.32, 0.33, 0.34], False),
    ([0.30, 0.31, 0.32, 0.33, 1.10], False),
])
def test_spacing_detection(times, expected):
    assert linked_reads._serialized_session_timing(samples(times)) is expected


@pytest.mark.parametrize("bad", [
    {"ok": False, "elapsed_seconds": 0.6, "error": "not found"},
    {"ok": False, "elapsed_seconds": 0.6, "timeout": True},
    {"ok": True},
    {"ok": True, "elapsed_seconds": math.nan},
    {"ok": True, "elapsed_seconds": math.inf},
])
def test_invalid_or_failed_sample_does_not_establish_serialization(bad):
    assert not linked_reads._serialized_session_timing(samples([0.3, 0.45, 0.75, 0.9]) + [bad])


def run_scan(monkeypatch, second_batch, *, budget=2.0):
    clock = [0.0]
    monkeypatch.setattr(linked_reads.time, "monotonic", lambda: clock[0])
    page = linked_fixture_page(20)
    collection = page.collections[0]
    keys = [row.key for row in collection.rows]

    class Adapter:
        linked_fetch_reports_timing = True

        def __init__(self):
            self.batches = []

        def fetch_linked_text(self, surface, urls, terms, *, concurrency, timeout_seconds):
            self.batches.append(len(urls))
            if len(self.batches) == 1:
                clock[0] += 0.47816
                return samples([0.32115, 0.47816])
            if len(self.batches) == 2:
                clock[0] += 0.9615
                return second_batch
            clock[0] += 0.4
            return samples([0.32 + i * 0.16 for i in range(len(urls))])

    adapter = Adapter()
    result = linked_reads.attach_linked_results(
        adapter, "s", page, collection, [["item"]] * len(keys), keys,
        {key: f"http://fixture.test/item-{i}" for i, key in enumerate(keys)},
        "needle", time_budget_seconds=budget, return_state=True,
    )
    return adapter.batches, result


def test_jittered_serialized_batch_adapts_to_remaining_deadline(monkeypatch):
    batches, (_, _, coverage, _) = run_scan(monkeypatch, samples([0.30989, 0.47422, 0.63561, 0.9615, 0.82846]))
    assert batches[:3] == [2, 5, 2]
    assert coverage["verified"] == 9
    assert coverage["unchecked"] == 11


@pytest.mark.parametrize("second_batch", [
    samples([0.30, 0.31, 0.32, 0.33, 1.1]),
    samples([0.30, 0.47, 0.63, 0.8]),
    samples([0.30, 0.47, 0.63, 0.8]) + [{"ok": False, "error": "not found", "elapsed_seconds": 0.96}],
    samples([0.30, 0.47, 0.63, 0.8]) + [{"ok": False, "timeout": True, "elapsed_seconds": 0.96}],
])
def test_unreliable_measurements_do_not_reduce_next_batch(monkeypatch, second_batch):
    batches, _ = run_scan(monkeypatch, second_batch)
    assert batches[:3] == [2, 5, 5]


def test_failed_samples_keep_permanent_and_retryable_outcomes(monkeypatch):
    batch = samples([0.30, 0.47, 0.63]) + [
        {"ok": False, "error": "not found", "elapsed_seconds": 0.8},
        {"ok": False, "timeout": True, "error": "timed out", "elapsed_seconds": 0.96},
    ]
    _, (rows, _, coverage, _) = run_scan(monkeypatch, batch)
    assert "error" in rows[5]
    assert "unchecked" in rows[6]
    assert coverage["errors"] == 1
