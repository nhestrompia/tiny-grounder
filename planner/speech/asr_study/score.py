"""Score ASR result files from the study: raw transcript and end to end (what the agent acts on).

    python speech/asr_study/score.py --manifest ../runs/asr-study/test/manifest.jsonl RESULT.jsonl [...]

A result file has one JSON object per clip: ``{"clip", "text", "decode_s", "audio_s"}`` plus optional
``final_s`` (end of audio to final text when audio is streamed in) and a first header line
``{"_meta": {...}}`` with load time, peak RSS and settings.

Metrics, per file:

* raw: WER, critical-word accuracy and all-critical utterance rate on the transcript, normalised with
  ``speech.scoring.normalize`` plus a few closed compounds that are one word to the agent ("wi fi" =
  "wifi", "air drop" = "airdrop"); the same collapse applies to reference and hypothesis.
* e2e: the transcript goes through the agent's path first: ``resolve.repair_extensions`` ->
  ``resolve.resolve_entities`` against the clip's on-screen names (``context`` in the manifest) ->
  ``assistant.cleanup.clean``. Critical words count when they survive the same cleanup of the
  reference (cleanup drops "actually", "no" and the like for a correct transcript too). Wrong
  resolutions (a substituted name that was not said) are counted.
* decode p50/p95 over clips with 2-4 s of audio, and over all clips.

``--libri`` manifests (general English) report WER only.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from grounder_planner.assistant.cleanup import clean  # noqa: E402
from grounder_planner.speech.resolve import repair_extensions, resolve_entities  # noqa: E402
from grounder_planner.speech.scoring import edit_distance, normalize, percentile  # noqa: E402

COMPOUNDS = [("wi", "fi"), ("air", "drop"), ("face", "time"), ("quick", "time"), ("stand", "up"), ("never", "mind"),
             ("x", "code"), ("text", "edit"), ("key", "note"), ("git", "hub"), ("hacker", "news"), ("you", "tube"),
             ("linked", "in"), ("e", "mail"), ("photo", "booth"), ("font", "book"), ("count", "down"), ("note", "book"),
             ("spot", "light"), ("book", "mark"), ("over", "flow"), ("per", "cent")]
_JOIN = {a + b for a, b in COMPOUNDS}


def canon(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens) and (tokens[i], tokens[i + 1]) in COMPOUNDS:
            out.append(tokens[i] + tokens[i + 1]); i += 2
            continue
        out.append(tokens[i]); i += 1
    return out


def ntok(text: str) -> list[str]:
    return canon(normalize(text or ""))


def contains(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n == 0 or any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def join_repair(text: str, context: list[str]) -> str:
    """Proposed resolver rule (not in resolve.py yet): a word that is exactly an on-screen name with its spaces
    removed ("grocerylist.txt", "CarInsurance") is that name. Exact letters only, so it cannot pick a wrong name."""
    import re as _re

    for name in context:
        stem = _re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name)
        words = stem.split()
        if len(words) < 2:
            continue
        joined = "".join(words)
        text = _re.sub(rf"(?<![A-Za-z0-9]){_re.escape(joined)}(?![A-Za-z0-9])", stem, text, flags=_re.I)
    return text


JOIN = False


def e2e_text(hyp: str, context: list[str]) -> tuple[str, list]:
    if JOIN:
        hyp = join_repair(hyp or "", context)
    ext = repair_extensions(hyp or "")
    res = resolve_entities(ext, context, protect_new_names=True)
    return clean(res.text), res.matches


class Acc:
    def __init__(self):
        self.n = self.ref_w = self.edits = self.ct = self.ch = self.all_ok = 0
        self.e_ct = self.e_ch = self.e_all = 0
        self.wrong_res = self.resolved = 0

    def rate(self, a, b):
        return round(100.0 * a / b, 2) if b else None

    def row(self) -> dict:
        return {"n": self.n, "wer": self.rate(self.edits, self.ref_w), "critical": self.rate(self.ch, self.ct),
                "all_critical": self.rate(self.all_ok, self.n), "e2e_critical": self.rate(self.e_ch, self.e_ct),
                "e2e_all_critical": self.rate(self.e_all, self.n), "resolutions": self.resolved,
                "wrong_resolutions": self.wrong_res}


def load_manifest(path: Path) -> dict[str, dict]:
    return {r["clip"]: r for r in (json.loads(l) for l in path.read_text().splitlines() if l.strip())}


def load_results(path: Path) -> tuple[dict, list[dict]]:
    meta, rows = {}, []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if "_meta" in r:
            meta.update(r["_meta"])
        else:
            rows.append(r)
    return meta, rows


def score_file(path: Path, clips: dict[str, dict], *, details: bool = False) -> dict:
    meta, rows = load_results(path)
    groups: dict[str, Acc] = defaultdict(Acc)
    dec, dec24, fin24, misses = [], [], [], []
    libri = Acc()
    for r in rows:
        c = clips.get(r["clip"])
        if c is None:
            continue
        hyp = r.get("text", "")
        ref_t, hyp_t = ntok(c["text"]), ntok(hyp)
        e = edit_distance(ref_t, hyp_t)
        if c.get("set") == "libri":
            libri.n += 1; libri.ref_w += len(ref_t); libri.edits += e
            continue
        crit = [ntok(x) for x in c.get("critical", [])]
        hits = [contains(hyp_t, x) for x in crit]
        final, matches = e2e_text(hyp, c.get("context", []))
        final_t = ntok(final)
        ref_clean = ntok(clean(c["text"]))
        kept = [x for x in crit if contains(ref_clean, x)]
        e_hits = [contains(final_t, x) for x in kept]
        wrong = 0
        res_n = 0
        for m in matches:
            if m.status == "resolved":
                res_n += 1
                wrong += int(not contains(ntok(c["text"]), ntok(m.form or m.candidate or "")))
        keys = ["all", f"set:{c.get('set')}", f"engine:{c.get('engine')}", f"cond:{c.get('condition')}",
                f"cat:{c.get('category')}"]
        for k in keys:
            g = groups[k]
            g.n += 1; g.ref_w += len(ref_t); g.edits += e
            g.ct += len(hits); g.ch += sum(hits); g.all_ok += int(all(hits))
            g.e_ct += len(e_hits); g.e_ch += sum(e_hits); g.e_all += int(all(e_hits))
            g.resolved += res_n; g.wrong_res += wrong
        d = r.get("decode_s")
        if d is not None:
            dec.append(d)
            if 2.0 <= c.get("audio_s", r.get("audio_s", 0)) <= 4.0:
                dec24.append(d)
                if r.get("final_s") is not None:
                    fin24.append(r["final_s"])
        if not all(e_hits) or not all(hits):
            misses.append({"clip": r["clip"], "ref": c["text"], "hyp": hyp, "e2e": final,
                           "raw_ok": all(hits), "e2e_ok": all(e_hits)})
    out = {"file": path.name, "meta": meta, "groups": {k: g.row() for k, g in sorted(groups.items())},
           "decode_p50_ms": _ms(percentile(dec, 50)), "decode_p95_ms": _ms(percentile(dec, 95)),
           "decode24_p50_ms": _ms(percentile(dec24, 50)), "decode24_p95_ms": _ms(percentile(dec24, 95)),
           "final24_p50_ms": _ms(percentile(fin24, 50)), "final24_p95_ms": _ms(percentile(fin24, 95)),
           "n_decode24": len(dec24)}
    if libri.n:
        out["libri"] = {"n": libri.n, "wer": libri.rate(libri.edits, libri.ref_w)}
    if details:
        out["misses"] = misses
    return out


def _ms(v):
    return None if v is None else round(1000 * v, 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, action="append", required=True)
    ap.add_argument("--details", action="store_true", help="print misses")
    ap.add_argument("--groups", default="all,set:core50,set:everyday115")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--join", action="store_true", help="e2e also applies the proposed join_repair rule")
    ap.add_argument("results", type=Path, nargs="+")
    args = ap.parse_args(argv)
    global JOIN
    JOIN = args.join
    clips: dict[str, dict] = {}
    for m in args.manifest:
        for k, v in load_manifest(m).items():
            clips[k] = v
    outs = []
    want = args.groups.split(",")
    for p in args.results:
        o = score_file(p, clips, details=args.details)
        outs.append(o)
        g = o["groups"].get("all")
        line = f"{p.stem:38s}"
        if g:
            line += (f" crit {g['critical']:5.1f} allc {g['all_critical']:5.1f} WER {g['wer']:5.2f} | e2e crit "
                     f"{g['e2e_critical']:5.1f} allc {g['e2e_all_critical']:5.1f} wrongres {g['wrong_resolutions']}")
        if "libri" in o:
            line += f" | libri WER {o['libri']['wer']:5.2f} (n={o['libri']['n']})"
        line += f" | dec24 p50 {o['decode24_p50_ms']} p95 {o['decode24_p95_ms']} ms"
        if o["final24_p50_ms"] is not None:
            line += f" final24 p50 {o['final24_p50_ms']} p95 {o['final24_p95_ms']}"
        print(line)
        for k in want[1:]:
            if k in o["groups"]:
                gg = o["groups"][k]
                print(f"    {k:22s} n={gg['n']:4d} crit {gg['critical']} allc {gg['all_critical']} WER {gg['wer']} "
                      f"e2e {gg['e2e_critical']}/{gg['e2e_all_critical']}")
        if args.details:
            for m in o["misses"]:
                print("     ", ("raw-ok " if m["raw_ok"] else "RAW-X  ") + ("e2e-ok" if m["e2e_ok"] else "E2E-X "),
                      m["clip"], "|", m["ref"], "=>", m["hyp"], "=>", m["e2e"])
    if args.json:
        args.json.write_text(json.dumps(outs, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
