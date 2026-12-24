import pytest

from grounder_planner.speech.resolve import phonetic, resolve_entities, similarity

FOLDER = [
    "quarterly report final.docx", "quarterly report draft.docx", "budget 2026 draft.xlsx", "invoice 4471.pdf",
    "invoice 4417.pdf", "meeting notes November.txt", "hosting invoice copy.pdf", "hosting invoice November.pdf",
    "hosting invoice October.pdf", "travel itinerary.pdf",
]
APPS = ["TextEdit", "Finder", "Notes", "Numbers", "Pages", "Keynote", "Safari", "Preview", "System Settings", "Reminders"]
ALL = FOLDER + APPS


@pytest.mark.parametrize("heard,expected", [
    ("Open quarterly report final dot docs", "Open quarterly report final.docx"),  # Apple and Parakeet
    ("Open quarterly report final doc docs", "Open quarterly report final.docx"),
    ("Open quarterly report final dodo", "Open quarterly report final.docx"),
    ("Open quarterly report final.docs.", "Open quarterly report final.docx."),
    ("Attach invoice 4471 dot P D F", "Attach invoice 4471.pdf"),
    ("Open travel itinery.pdf", "Open travel itinerary.pdf"),
    ("Open text edit", "Open TextEdit"),  # exact after normalisation: canonical spelling
    ("open system settings", "open system settings"),  # case only: left as heard
])
def test_near_misses_resolve_to_the_real_name(heard, expected):
    r = resolve_entities(heard, ALL)
    assert r.text == expected and not r.needs_question


@pytest.mark.parametrize("heard", [
    "Rename it to budget 2027 draft.XLS X",  # a new name: never pulled to the 2026 file
    "Attach invoice 4470.pdf",  # numbers never fuzz, not even toward the nearest invoice
    "Save it as meeting notes December.txt",  # a new name: months never fuzz either
    "Find the cheapest flight on that page",  # "page" is not Pages
    "Start a new note in Notes",  # "note" is not rewritten; "Notes" is already right
    "Open text",  # too little left of TextEdit to be sure
    "Surely didn't find that",
    "Find my latest posting invoice",  # no single file is "hosting invoice"
])
def test_no_wrong_resolution(heard):
    r = resolve_entities(heard, ALL)
    assert not r.resolved, r.matches
    assert r.text.lower() == heard.lower()


def test_ambiguous_when_two_names_are_equally_close():
    # "nodes" is one letter from both "notes" and "modes": the planner must ask, not pick.
    r = resolve_entities("Open meeting nodes.txt", ["meeting notes.txt", "meeting modes.txt", "Safari"])
    assert r.needs_question and r.text == "Open meeting nodes.txt" and not r.resolved
    (m,) = r.ambiguous
    assert m.candidate is None and {a for a, _ in m.alternatives} == {"meeting notes.txt", "meeting modes.txt"}
    # one letter off one name, two off the other: a clear winner
    r = resolve_entities("Open meeting nodes.txt", ["meeting notes.txt", "meeting note.txt"])
    assert r.text == "Open meeting notes.txt" and not r.needs_question


def test_ambiguous_apps():
    r = resolve_entities("Switch to Key notes", ["Keynote", "Key Notes"])
    assert not r.resolved
    r = resolve_entities("open the projects plan", ["project plan.key", "projects plans.key"])
    assert r.needs_question and not r.resolved


def test_clear_winner_over_a_near_sibling():
    r = resolve_entities("open quarterly report finale.docx", ["quarterly report final.docx", "quarterly report draft.docx"])
    assert r.text == "open quarterly report final.docx" and r.resolved[0].candidate == "quarterly report final.docx"


def test_stem_match_keeps_the_users_words():
    r = resolve_entities("Find the file called hosting invoice copy", FOLDER)
    (m,) = r.matches
    assert m.status == "exact" and m.candidate == "hosting invoice copy.pdf" and r.text.endswith("hosting invoice copy")
    r = resolve_entities("Find the file called hosting invoce copy", FOLDER)
    assert r.text.endswith("hosting invoice copy") and r.resolved[0].candidate == "hosting invoice copy.pdf"


def test_empty_inputs_and_offsets():
    assert resolve_entities("", ALL).text == ""
    assert resolve_entities("open finder", []).matches == []
    r = resolve_entities("please open quarterly report final dot docs now", ALL)
    (m,) = r.matches
    assert r.transcript[m.start:m.end] == m.span == "quarterly report final dot docs"
    assert r.text == "please open quarterly report final.docx now"


def test_similarity_and_phonetic():
    assert phonetic("price") == phonetic("prize") and phonetic("docs") == phonetic("docx")
    assert similarity("budget 2027 draft", "budget 2026 draft") == 0.0
    assert similarity("December notes", "November notes") == 0.0
    assert similarity("text edit", "TextEdit") == 1.0
    assert 0.85 < similarity("final dot docs", "final.docx") < 1.0


@pytest.mark.parametrize("heard,expected", [
    ("Rename it to budget 2027 draft.XLS X", "Rename it to budget 2027 draft.xlsx"),
    ("Save it as meeting notes December dot T X T", "Save it as meeting notes December.txt"),
    ("Attach invoice 4471 dot P D F to the email", "Attach invoice 4471.pdf to the email"),
    ("Open quarterly report final dot docs", "Open quarterly report final dot docs"),  # not a split: left alone
    ("Open the PDF in Preview", "Open the PDF in Preview"),
    ("go to the dot com bubble", "go to the dot com bubble"),
    ("Savage is meeting notes to send.tXT", "Savage is meeting notes to send.tXT"),  # one piece: no join needed
])
def test_repair_extensions(heard, expected):
    from grounder_planner.speech.resolve import repair_extensions

    assert repair_extensions(heard) == expected
