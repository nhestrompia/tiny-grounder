"""Read-only real-application AX-gap prevalence audit.

This tool is intentionally separate from the fixture benchmark. It audits a pre-registered corpus of real
macOS applications and reports two different mechanisms after the same text fallback order used by axdump:
interactive controls that remain unnamed, and pre-registered expected controls absent from the AX projection.
It performs no input and makes no network or model calls.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from grounder.extract.ax import AXDUMP

INTERACTIVE_TAGS = {"AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXSegmentedControl", "AXRow", "AXCell"}
GENERIC_TEXT = {"", "button", "axbutton", "image", "icon"}

# Pre-registration is part of the measurement: expected probes are declared before looking at any prevalence
# result. `probes` are semantic controls a sighted tester can see in the first window. A probe is absent only
# when no interactive extracted node matches its label or stable identifier/bounds evidence.
DEFAULT_CORPUS: dict[str, Any] = {
    "version": 1,
    "apps": [
        {
            "app": "Calculator",
            "start_state": "standard calculator window, English macOS UI",
            "probes": [
                {"label": "0"}, {"label": "1"}, {"label": "2"}, {"label": "Add"},
                {"label": "Multiply"}, {"label": "Equals"}, {"label": "Clear"},
            ],
        },
        {
            "app": "System Settings",
            "start_state": "root settings window, English macOS UI",
            "probes": [{"label": "General"}, {"label": "Accessibility"}, {"label": "Wi-Fi"}],
        },
    ],
}


@dataclass(frozen=True)
class AuditRow:
    app: str
    interactive_controls: int
    unnamed_controls: int
    expected_probes: int
    absent_probes: int
    error: str = ""


def collapse(text: Any) -> str:
    return " ".join(str(text or "").split())[:80]


def pick_text(element: dict[str, Any]) -> str:
    """Mirror axdump pickText: title, description, non-secret value, help, placeholder.

    Normal axdump JSON has already applied this fallback and exposes only `text`; raw enriched audit rows may
    expose the component fields. In either case AXHelp is deliberately counted as a real accessible name here,
    so it must not inflate `p_unnamed_real`.
    """
    if "text" in element and not any(key in element for key in ("title", "description", "help", "placeholder")):
        return collapse(element.get("text"))
    for key in ("title", "description", "value", "help", "placeholder", "text"):
        value = collapse(element.get(key))
        if value:
            return value
    return ""


def interactive_elements(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [element for element in payload.get("elements", []) if element.get("tag") in INTERACTIVE_TAGS]


def probe_matches(probe: dict[str, Any], element: dict[str, Any]) -> bool:
    label = str(probe.get("label") or "").casefold()
    if label and collapse(label).casefold() == pick_text(element).casefold():
        return True
    identifier = str(probe.get("identifier") or "")
    element_identifier = str(element.get("identifier") or element.get("automation_id") or "")
    if identifier and identifier == element_identifier:
        return True
    bounds = probe.get("bounds")
    actual = element.get("abs_box")
    if isinstance(bounds, list) and isinstance(actual, list) and len(bounds) == len(actual) == 4:
        return all(abs(float(a) - float(b)) <= 2.0 for a, b in zip(bounds, actual))
    return False


def audit_payload(app: str, payload: dict[str, Any], probes: Iterable[dict[str, Any]] = ()) -> AuditRow:
    controls = interactive_elements(payload)
    unnamed = sum(pick_text(element).casefold() in GENERIC_TEXT for element in controls)
    probe_list = list(probes)
    absent = 0
    for probe in probe_list:
        if not any(probe_matches(probe, element) for element in controls):
            absent += 1
    return AuditRow(app, len(controls), int(unnamed), len(probe_list), absent)


def load_corpus(path: Path | None) -> dict[str, Any]:
    if path is None:
        return DEFAULT_CORPUS
    return json.loads(path.read_text(encoding="utf-8"))


def audit_dump(app: str, dump: dict[str, Any], probes: Iterable[dict[str, Any]]) -> AuditRow:
    return audit_payload(app, dump, probes)


def combine(rows: list[AuditRow]) -> dict[str, Any]:
    measured = [row for row in rows if not row.error]
    controls = sum(row.interactive_controls for row in measured)
    unnamed = sum(row.unnamed_controls for row in measured)
    probes = sum(row.expected_probes for row in measured)
    absent = sum(row.absent_probes for row in measured)
    return {
        "type": "ax-gap-audit-summary",
        "apps": [row.__dict__ for row in rows],
        "interactive_controls": controls,
        "unnamed_controls": unnamed,
        "p_unnamed_real": (unnamed / controls) if controls else None,
        "expected_probes": probes,
        "absent_probes": absent,
        "p_absent_real": (absent / probes) if probes else None,
        "note": "unnamed prevalence is measured after axdump pickText fallbacks; absent prevalence requires pre-registered visible-control probes",
    }


def run_live(corpus: dict[str, Any], axdump: Path, timeout: float = 8.0) -> dict[str, Any]:
    rows: list[AuditRow] = []
    for entry in corpus.get("apps", []):
        app = str(entry.get("app") or "")
        try:
            proc = subprocess.run(
                [str(axdump), "--app", app, "--timeout", str(timeout)],
                check=False, capture_output=True, text=True, timeout=timeout + 4,
            )
            if proc.returncode != 0:
                rows.append(AuditRow(app, 0, 0, len(entry.get("probes", [])), 0, proc.stderr.strip() or f"exit {proc.returncode}"))
                continue
            rows.append(audit_dump(app, json.loads(proc.stdout), entry.get("probes", [])))
        except Exception as exc:
            rows.append(AuditRow(app, 0, 0, len(entry.get("probes", [])), 0, type(exc).__name__))
    return combine(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, help="pre-registered corpus JSON; defaults to the built-in read-only corpus")
    parser.add_argument("--axdump", type=Path, default=AXDUMP)
    parser.add_argument("--dump", type=Path, action="append", help="evaluate one saved axdump JSON file instead of live auditing")
    parser.add_argument("--app", default="fixture", help="app name used with --dump")
    args = parser.parse_args(argv)
    corpus = load_corpus(args.corpus)
    if args.dump:
        probes = []
        for entry in corpus.get("apps", []):
            if str(entry.get("app") or "").casefold() == args.app.casefold():
                probes = entry.get("probes", [])
                break
        rows = [audit_dump(args.app, json.loads(path.read_text(encoding="utf-8")), probes) for path in args.dump]
        print(json.dumps(combine(rows), indent=2))
        return 0
    if sys.platform != "darwin":
        print(json.dumps({"type": "ax-gap-audit-summary", "error": "macOS required"}, indent=2))
        return 2
    print(json.dumps(run_live(corpus, args.axdump), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
