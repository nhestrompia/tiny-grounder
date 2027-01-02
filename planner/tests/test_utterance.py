

def test_a_question_about_amounts_across_documents_keeps_its_own_words():
    from grounder_planner.utterance import extract_slots, goal_text
    for text in ("How much did I spend at Marrow & Sage Deli in total? Check every receipt in Expenses.",
                 "Which Emberline Electrics quote has the highest total?"):
        c = extract_slots(text)
        assert not c.category and goal_text(c, raw=text).startswith(text)
    c = extract_slots("Find my Copperleaf Coffee receipt.")
    assert c.category == ("copperleaf", "coffee") and goal_text(c).startswith("Find my copperleaf coffee receipt")
