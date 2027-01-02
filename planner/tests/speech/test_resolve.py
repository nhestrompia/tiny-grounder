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
    "Open quarterly report final dodo",  # "dodo" is not close to "docx" on its own: every word must line up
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


# -- whole-word swaps and new names (review of PR #36) -------------------------------------------

REPRO = "rename the november hosting invoice dot pdf to november hosting expenses and open it in text edit"


def test_new_name_is_not_rewritten_into_an_existing_file():
    cands = ["november meeting expenses.docx", "november hosting invoice.pdf", "TextEdit", "Finder"]
    r = resolve_entities(REPRO, cands)
    assert not any(m.candidate == "november meeting expenses.docx" for m in r.matches)
    assert "november hosting expenses" in r.text
    assert r.text.endswith("open it in TextEdit")
    # the existing file the user refers to is still matched
    assert any(m.candidate == "november hosting invoice.pdf" for m in r.matches)


def test_whole_word_swap_never_aligns_even_without_new_name_protection():
    r = resolve_entities(REPRO, ["november meeting expenses.docx"], protect_new_names=False)
    assert not r.matches


@pytest.mark.parametrize("heard,decoy", [
    ("open the budget review", "budget report.pdf"),
    ("send the team photo", "team notes.txt"),
    ("switch to Pages", "Notes"),
    ("open november hosting expenses", "november meeting expenses.docx"),
])
def test_one_whole_word_different_is_not_a_match(heard, decoy):
    r = resolve_entities(heard, [decoy])
    assert not r.matches, r.matches
    assert similarity(heard.split(" ", 2)[-1], decoy) == 0.0 or not r.resolved


@pytest.mark.parametrize("text,new_name", [
    ("Rename it to budget 2027 draft.xlsx", "budget 2027 draft.xlsx"),
    ("rename the invoice to hosting expenses and open it", "hosting expenses"),
    ("Save it as meeting notes December.txt", "meeting notes December.txt"),
    ("Keep the extension and call it travel expenses", "travel expenses"),
    ("Rename it November hosting expenses.pdf", "November hosting expenses.pdf"),
    ("name it quarterly report final, then close it", "quarterly report final"),
])
def test_new_name_spans(text, new_name):
    from grounder_planner.speech.resolve import new_name_spans

    assert [text[a:b] for a, b in new_name_spans(text)] == [new_name]


def test_new_name_span_left_untouched_and_explicit_exclusions():
    r = resolve_entities("Save it as quarterly report finale.docx", ["quarterly report final.docx"])
    assert r.text == "Save it as quarterly report finale.docx" and not r.matches and r.excluded
    # the same words outside a new-name clause do resolve
    r = resolve_entities("open quarterly report finale.docx", ["quarterly report final.docx"])
    assert r.text == "open quarterly report final.docx"
    # and the planner can exclude any span itself
    t = "open quarterly report finale.docx"
    r = resolve_entities(t, ["quarterly report final.docx"], exclude_spans=[(5, len(t))])
    assert not r.matches
    # "the file called X" refers to an existing file and is still resolved
    r = resolve_entities("Find the file called hosting invoce copy", FOLDER)
    assert r.resolved and r.resolved[0].candidate == "hosting invoice copy.pdf"


def test_alignment_rules():
    from grounder_planner.speech.resolve import aligns

    assert aligns(("final", "dot", "docs"), ("final", "dot", "docx"))
    assert aligns(("final", "docs"), ("final", "dot", "docx"))  # unspoken "dot"
    assert aligns(("key", "note"), ("keynote",)) and aligns(("keynote",), ("key", "note"))
    assert not aligns(("hosting", "expenses"), ("meeting", "expenses"))
    assert not aligns(("budget", "2027"), ("budget", "2026"))
    assert not aligns(("final",), ("final", "dot", "docx"))  # every word of the name must be heard


def _decoy_folder(n: int) -> list[str]:
    import random

    rnd = random.Random(7)
    words = ("invoice report budget draft final notes meeting photo team review summary plan project hosting domain "
             "receipt contract lease tax travel itinerary screenshot scan backup archive export data sheet slides "
             "deck agenda minutes").split()
    exts = ["pdf", "docx", "xlsx", "txt", "png", "jpg", "key", "zip"]
    out = []
    for _ in range(n):
        name = " ".join(rnd.sample(words, rnd.randint(1, 4)))
        if rnd.random() < 0.4:
            name += f" {rnd.randint(1, 9999)}"
        out.append(f"{name}.{rnd.choice(exts)}")
    return out


def test_resolve_is_fast_with_500_candidates():
    """Generous CI bound; the measured p50/p95 are in docs/planner-speech-report.md."""
    import statistics
    import time

    cands = _decoy_folder(490) + APPS
    t = ("rename the november hosting invoice dot pdf to hosting expenses then open "
         "quarterly report finale dot docs in text edit")
    assert len(t.split()) == 20
    resolve_entities(t, cands)  # first call fills the per-candidate caches
    times = []
    for _ in range(20):
        t0 = time.perf_counter()
        resolve_entities(t, cands)
        times.append(time.perf_counter() - t0)
    assert statistics.median(times) < 0.1


@pytest.mark.parametrize("heard,expected", [
    ("Open grocerylist.txt", "Open Grocery List.txt"),
    ("attach carinsurance.pdf to the message", "attach Car Insurance.pdf to the message"),
    ("Print boardingpass dot pdf", "Print Boarding Pass dot pdf"),  # the stem only; repair_extensions adds the dot
    ("open activitymonitor", "open Activity Monitor"),
])
def test_joined_name_resolves(heard, expected):
    r = resolve_entities(heard, ["Grocery List.txt", "Car Insurance.pdf", "Boarding Pass.pdf", "Activity Monitor",
                                 "Notes", "Budget 2026.xlsx"])
    assert r.text == expected
    assert all(m.status == "resolved" for m in r.matches)


def test_joined_name_needs_the_exact_join():
    names = ["Grocery List.txt", "Car Insurance.pdf"]
    for heard in ["open grocerylists.txt", "open carinsurances", "open the list"]:
        assert resolve_entities(heard, names).text == heard


def test_joined_name_with_two_extensions_follows_the_spoken_one_or_asks():
    names = ["Car Insurance.pdf", "Car Insurance.docx"]
    assert resolve_entities("open carinsurance.docx", names).text == "open Car Insurance.docx"
    r = resolve_entities("open carinsurance", names)
    assert r.needs_question and r.text == "open carinsurance"
