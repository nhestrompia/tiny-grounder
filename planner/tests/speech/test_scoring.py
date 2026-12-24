import pytest

from grounder_planner.speech.scoring import CorpusScore, critical_hits, edit_distance, normalize, percentile, wer


def test_edit_distance():
    assert edit_distance([], []) == 0
    assert edit_distance(["a", "b", "c"], ["a", "c"]) == 1
    assert edit_distance(["a", "b"], ["c", "d", "e"]) == 3
    assert edit_distance(["kitten"], ["sitting"]) == 1


@pytest.mark.parametrize("a,b", [
    ("Rename it November hosting expenses.pdf", "rename it November hosting expenses dot PDF"),
    ("Rename it November hosting expenses.pdf", "Rename it November HostingExpenses.pdf."),
    ("Move the 3 largest files", "move the three largest files"),
    ("Find receipts from March 3rd", "Find receipts from March third"),
    ("dated November 14th 2026", "dated November fourteenth twenty twenty six"),
    ("Friday at 3:30", "Friday at three thirty"),
    ("over 250 dollars", "over two hundred fifty dollars"),
    ("over 250 dollars", "over two hundred and fifty dollars"),
    ("Add 18% tax", "add eighteen percent tax"),
    ("invoice 4471.pdf", "invoice forty four seventy one dot pdf"),
    ("meeting notes December.txt", "meeting notes December dot T X T"),
    ("Open the 2nd result", "open the second result"),
    ("open TextEdit", "open text edit"),
    ("1,200 files", "1200 files"),
    ("over 250 dollars", "over $250."),
    ("March 3rd", "March 3."),
    ("Friday at 3:30", "Friday at 3.30"),
    ("Attach invoice 4471.pdf", "Attach invoice4471.pdf"),
    ("budget 2027 draft.xlsx", "budget2027draft.xlsx"),
    ("November 14th 2026", "November 14, 2026"),
    ("Find the cancelled invoice", "Find the canceled invoice"),
])
def test_normalize_equivalences(a, b):
    assert normalize(a) == normalize(b)


def test_second_as_time_unit_is_kept():
    assert normalize("wait a second") == ["wait", "a", "second"]


def test_wer():
    assert wer("find my latest hosting invoice", "find my latest hosting invoice") == 0.0
    assert wer("find my latest hosting invoice", "find my last hosting invoice") == pytest.approx(1 / 5)
    assert wer("stop", "") == 1.0
    assert wer("", "") == 0.0


def test_critical_hits_are_contiguous_and_normalised():
    crit = ["november hosting expenses.pdf", "rename"]
    assert critical_hits(crit, "Rename it November hosting expenses dot PDF") == [True, True]
    assert critical_hits(crit, "Rename it November hosting expense dot PDF") == [False, True]
    assert critical_hits(["hosting invoice"], "the invoice for hosting") == [False]


def test_corpus_score():
    sc = CorpusScore()
    sc.add("find my latest hosting invoice", "find my last hosting invoice", ["latest", "hosting invoice"])
    sc.add("stop", "stop", ["stop"])
    assert sc.n == 2 and sc.ref_words == 6 and sc.edits == 1
    assert sc.wer == pytest.approx(1 / 6)
    assert sc.critical_accuracy == pytest.approx(2 / 3)
    assert sc.utterance_critical_rate == pytest.approx(0.5)
    assert sc.exact == 1


def test_percentile():
    assert percentile([], 50) is None
    assert percentile([3.0], 95) == 3.0
    assert percentile([1, 2, 3, 4], 50) == pytest.approx(2.5)
    assert percentile([0, 10], 95) == pytest.approx(9.5)


def test_number_pairs_merge_only_when_both_are_two_digit():
    assert normalize("November 14, 2026") == ["november", "14", "2026"]
    assert normalize("three thirty") == ["3", "30"]
    assert normalize("forty four seventy one") == ["4471"]
    assert normalize("November fourteenth twenty twenty six") == ["november", "14", "2026"]
