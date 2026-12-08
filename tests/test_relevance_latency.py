from scripts.check_relevance_latency import cold_ranker, p95


def test_cold_ranker_cpu_p95_stays_below_seven_ms_for_2000_documents():
    _, cpu = cold_ranker(60)
    assert p95(cpu) < 7.0
