"""The compact arm on the browser-to-document session: a portal page by URL on a desktop session, then the note."""
from __future__ import annotations

import asyncio

from fake_portal import FakePortal
from grounder_planner.compact import CompactSession
from grounder_planner.decisions import Decision, translate
from grounder_planner.providers.evidence import EvidenceProvider
from grounder_planner.session import Limits, Trace
from grounder_planner.state import CompactState

PORTAL = ("Open the Cinderhill Hosting billing portal at http://127.0.0.1:8765/billing/ and find my November hosting "
          "invoice. Tell me its invoice number and its total including tax.")
NOTE = "Write that invoice number and total into the note portal-note.txt that is open in TextEdit, and save it."


def session(fake, provider, goal):
    return CompactSession(fake, provider, goal, "desktop", Limits(max_turns=12, max_wall_seconds=60), Trace(None))


def test_inspect_of_a_url_opens_it_on_the_web_even_in_a_desktop_session():
    state = CompactState(PORTAL, "desktop")
    call = translate(Decision(op="inspect", text="http://127.0.0.1:8765/billing/"), state)
    assert call.tool == "open" and call.arguments == {"destination": "http://127.0.0.1:8765/billing/", "platform": "web"}
    app = translate(Decision(op="inspect", text="TextEdit"), state)
    assert app.arguments == {"destination": {"app": "TextEdit"}}


def test_the_evidence_policy_answers_from_the_detail_page_then_writes_and_saves_the_note():
    fake, provider = FakePortal(), EvidenceProvider("correct")
    first = asyncio.run(session(fake, provider, PORTAL).run())
    assert first.outcome == "done"
    assert first.done_args == {"result": {"answered": "Invoice CH-329290, total including tax $108.63"}}
    assert "/billing/invoices/CH-329290" in fake.served  # the total including tax is only on the detail page
    second = asyncio.run(session(fake, provider, NOTE).run())
    assert second.outcome == "done"
    assert fake.saved == "CH-329290 $108.63"


def test_a_fresh_policy_takes_the_values_from_the_earlier_turn_in_the_goal():
    fake = FakePortal()
    goal = (NOTE + "\nFrom earlier in this conversation: the previous answer was: Invoice CH-329290 (issued 2026-11-05); "
            "total including tax $108.63.\nThe site from earlier is http://127.0.0.1:8765/billing/.")
    result = asyncio.run(session(fake, EvidenceProvider("correct"), goal).run())
    assert result.outcome == "done" and fake.saved == "CH-329290 $108.63"


def test_the_wrong_policy_does_not_answer_the_portal():
    fake = FakePortal()
    result = asyncio.run(session(fake, EvidenceProvider("wrong"), PORTAL).run())
    assert "$108.63" not in str(result.done_args)
