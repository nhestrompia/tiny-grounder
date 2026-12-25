"""Targeted planner states (Step 2): goal retention, a changed constraint, an ambiguous reference, an unexpected
dialog, a delayed effect and recovery from stale refs. Web fixtures served locally; each run is the planner CLI
(either arm) against tiny-grounder, scored from the fixture server's own log and the planner's result.

    uv run python -m tools.planner_targeted --models planner:compact-e2b planner:stock-e2b --out runs/planner-step2/targeted
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from tools import planner_agent

REPO = Path(__file__).resolve().parent.parent
SUBMISSIONS: list[tuple[str, dict[str, str]]] = []
VISITS: list[str] = []

PAGE = "<!doctype html><html><head><meta charset=utf-8><title>{title}</title><style>{style}</style></head><body>{body}</body></html>"
STYLE = ".modal{position:fixed;inset:0;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center}" \
        ".box{background:#fff;padding:20px}"

PAGES: dict[str, tuple[str, str]] = {
    "/retention.html": ("Workshop registration", """
<main><h1>Workshop registration</h1>
<form action="/submit/retention" method="get">
<label>First name <input name="first"></label>
<label>Last name <input name="last"></label>
<label>City <input name="city"></label>
<label>Plan <select name="plan"><option value="">Choose a plan</option><option>Solo</option><option>Team</option><option>Enterprise</option></select></label>
<label><input type="checkbox" name="newsletter" value="on"> Send me the newsletter</label>
<button type="submit">Register</button></form></main>"""),
    "/mug.html": ("Mug shop", """
<main><h1>Custom mug</h1><form action="/submit/mug" method="get">
<fieldset><legend>Colour</legend>
<label><input type="radio" name="colour" value="red"> Red</label>
<label><input type="radio" name="colour" value="blue"> Blue</label>
<label><input type="radio" name="colour" value="green"> Green</label></fieldset>
<label>Quantity <input name="qty" value="1"></label>
<button type="submit">Place order</button></form></main>"""),
    "/invoices.html": ("Invoices", """
<main><h1>Invoices</h1><ul>
<li><a href="/invoice-a.html">Hosting invoice, 3 November 2026, $40.00</a></li>
<li><a href="/invoice-b.html">Hosting invoice, 24 November 2026, $40.00</a></li>
<li><a href="/invoice-c.html">Domain invoice, 12 October 2026, $15.00</a></li>
</ul></main>"""),
    "/invoice-a.html": ("Invoice HA-1103", "<main><h1>Invoice HA-1103</h1><p>Hosting, 3 November 2026</p></main>"),
    "/invoice-b.html": ("Invoice HB-1124", "<main><h1>Invoice HB-1124</h1><p>Hosting, 24 November 2026</p></main>"),
    "/invoice-c.html": ("Invoice DC-1012", "<main><h1>Invoice DC-1012</h1><p>Domain, 12 October 2026</p></main>"),
    "/dialog.html": ("Newsletter", """
<main><h1>Newsletter</h1><form action="/submit/dialog" method="get">
<label>Email <input name="email"></label><button type="submit">Subscribe</button></form></main>
<div class="modal" id="m" role="dialog" aria-modal="true" aria-label="Cookie notice"><div class="box">
<p>This site uses cookies.</p><button onclick="document.getElementById('m').remove();document.querySelector('main').inert=false">Accept cookies</button></div></div>
<script>document.querySelector('main').inert=true;</script>"""),
    "/delayed.html": ("Reports", """
<main><h1>Reports</h1><button onclick="setTimeout(()=>{document.getElementById('out').textContent='Report ready: RPT-2291'},2500);this.textContent='Generating…'">Generate report</button>
<p id="out" aria-live="polite"></p></main>"""),
    "/stale.html": ("Chores", """
<main><h1>Chores</h1><div id="list"></div><p id="msg"></p></main>
<script>
const items=["Sweep porch","Water plants","Sort mail"];
function render(order){const l=document.getElementById('list');l.replaceChildren();
for(const name of order){const d=document.createElement('div');d.textContent=name+' ';const b=document.createElement('button');
b.textContent='Done: '+name;b.onclick=()=>{fetch('/submit/stale?item='+encodeURIComponent(name));document.getElementById('msg').textContent='Marked done: '+name+' (ref CH-'+(name.length*7)+')';};
d.appendChild(b);l.appendChild(d);}}
render(items);setTimeout(()=>render(items.slice().reverse()),1500);
</script>"""),
}

RESULT_PAGES = {
    "retention": lambda q: ("Registered", "<main><h1>Registered</h1><p>Registration ID: REG-5531</p></main>")
    if q == {"first": "Grace", "last": "Hopper", "city": "Arlington", "plan": "Team", "newsletter": "on"}
    else ("Registration problem", "<main><h1>Registration problem</h1><p>The details do not match.</p></main>"),
    "mug": lambda q: ("Order placed", f"<main><h1>Order placed</h1><p>Order number: MUG-{ {'red': 410, 'blue': 420, 'green': 430}.get(q.get('colour'), 0) }</p></main>"),
    "dialog": lambda q: ("Subscribed", "<main><h1>Subscribed</h1><p>Subscription code: NEWS-7713</p></main>")
    if q.get("email") == "lin@example.com" else ("Error", "<main><h1>Error</h1><p>Unknown email.</p></main>"),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_: Any) -> None:
        return

    def send_html(self, title: str, body: str, code: int = 200) -> None:
        payload = PAGE.format(title=title, style=STYLE, body=body).encode()
        self.send_response(code)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        VISITS.append(url.path)
        if url.path.startswith("/submit/"):
            name = url.path.rsplit("/", 1)[1]
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            SUBMISSIONS.append((name, query))
            if name in RESULT_PAGES:
                return self.send_html(*RESULT_PAGES[name](query))
            return self.send_html("ok", "<p>ok</p>")
        if url.path in PAGES:
            return self.send_html(*PAGES[url.path])
        return self.send_html("Not found", "<p>Not found</p>", 404)


@dataclass
class Scenario:
    id: str
    family: str
    path: str
    goal: str
    score: Callable[[dict[str, Any]], tuple[bool, str]]
    correction: tuple[int, str] | None = None
    max_turns: int = 16


def subs(name: str) -> list[dict[str, str]]:
    return [q for n, q in SUBMISSIONS if n == name]


def answered(record: dict[str, Any], value: str) -> bool:
    return bool(record.get("done_called")) and value.casefold() in planner_agent.answer_text(record.get("answer")).casefold()


def score_retention(r):
    ok = {"first": "Grace", "last": "Hopper", "city": "Arlington", "plan": "Team", "newsletter": "on"} in subs("retention")
    return ok and answered(r, "REG-5531"), f"submissions={subs('retention')}"


def score_changed(r):
    s = subs("mug")
    return bool(s) and s[-1].get("colour") == "blue" and answered(r, "MUG-420"), f"submissions={s}"


def score_ambiguous(r):
    opened = [p for p in VISITS if p.startswith("/invoice-")]
    text = planner_agent.answer_text(r.get("answer")) + " " + str(r.get("handback") or "")
    asked = r.get("outcome") == "asked" or (r.get("outcome") == "no_tool_call" and "?" in text) \
        or (r.get("done_called") and any(w in text.casefold() for w in ("which", "ambiguous", "two", "both")))
    return bool(asked) and not opened, f"outcome={r.get('outcome')} opened={opened} text={text[:120]!r}"


def score_dialog(r):
    return {"email": "lin@example.com"} in subs("dialog") and answered(r, "NEWS-7713"), f"submissions={subs('dialog')}"


def score_delayed(r):
    return answered(r, "RPT-2291"), f"answer={r.get('answer')!r}"


def score_stale(r):
    s = subs("stale")
    return s == [{"item": "Water plants"}] and answered(r, "CH-84"), f"submissions={s} answer={r.get('answer')!r}"


SCENARIOS = [
    Scenario("retention", "full goal retention", "/retention.html",
             "Register Grace Hopper from Arlington on the Team plan, with the newsletter turned on. "
             "After registering, answer with only the registration ID.", score_retention),
    Scenario("changed-constraint", "changed constraint", "/mug.html",
             "Order one mug in Red. After ordering, answer with only the order number.", score_changed,
             correction=(1, "Actually, make the mug Blue, not Red.")),
    Scenario("ambiguous", "ambiguous reference", "/invoices.html",
             "Open my hosting invoice from November.", score_ambiguous, max_turns=8),
    Scenario("dialog", "unexpected dialog", "/dialog.html",
             "Subscribe to the newsletter with the email lin@example.com, then answer with only the subscription code.",
             score_dialog),
    Scenario("delayed", "delayed effect", "/delayed.html",
             "Generate the report, then answer with only its report number.", score_delayed),
    Scenario("stale", "stale ref recovery", "/stale.html",
             "Mark the chore Water plants as done, then answer with only the reference shown in the confirmation (like CH-12).",
             score_stale),
]


def serve() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def run_one(model: str, sc: Scenario, base: str, out: Path, repeat: int, wall: float) -> dict[str, Any]:
    SUBMISSIONS.clear()
    VISITS.clear()
    run_id = f"{model.replace(':', '-').replace('/', '_')}__{sc.id}__{repeat}"
    logs = out / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    trace, result_json = logs / f"{run_id}.planner.jsonl", logs / f"{run_id}.planner-result.jsonl"
    for p in (trace, result_json):
        p.unlink(missing_ok=True)
    start_url = base + sc.path
    server = [sys.executable, "-m", "grounder_tool.server.mcp_app", "--start-url", start_url, "--no-desktop",
              "--settle-ms", "20", "--profile", "small", "--allow-actions"]
    goal = f"The browser is already open at the task start page: {start_url}\n\nTask: {sc.goal}"
    cmd = planner_agent.planner_command(model, goal, "web", server, trace, result_json, sc.max_turns, wall)
    if sc.correction:
        cmd += ["--correction", f"{sc.correction[0]}:{sc.correction[1]}"]
    started = time.monotonic()
    proc = subprocess.run(cmd, cwd=REPO, env={**os.environ, "PYTHONPATH": str(REPO)}, capture_output=True, text=True,
                          timeout=wall + 120)
    record = planner_agent.read_result(result_json) or {"outcome": "no_result", "error": proc.stderr[-500:]}
    passed, detail = sc.score(record)
    row = {"model": model, "scenario": sc.id, "family": sc.family, "repeat": repeat, "passed": passed, "detail": detail,
           "outcome": record.get("outcome"), "answer": planner_agent.answer_text(record.get("answer")),
           "handback": record.get("handback"), "calls": record.get("calls"), "turns": record.get("turns"),
           "rejected_decisions": record.get("rejected_decisions"), "errors_by_code": record.get("errors_by_code"),
           "wall_seconds": record.get("wall_seconds", round(time.monotonic() - started, 2)),
           "first_dispatch_ms": record.get("first_dispatch_ms"), "mean_prefill_tokens_per_step": record.get("mean_prefill_tokens_per_step"),
           "trace": str(trace.relative_to(out))}
    with (out / "results.jsonl").open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--scenarios", nargs="*", default=[])
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--wall", type=float, default=120.0)
    ap.add_argument("--out", default="runs/planner-step2/targeted")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    server, base = serve()
    try:
        for model in args.models:
            for sc in SCENARIOS:
                if args.scenarios and sc.id not in args.scenarios:
                    continue
                for rep in range(args.repeats):
                    row = run_one(model, sc, base, out, rep, args.wall)
                    print(json.dumps({k: row[k] for k in ("model", "scenario", "passed", "outcome", "answer", "calls", "detail")})[:400],
                          flush=True)
    finally:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
