import json, sys, importlib.util
# usage: forced_act_ops.py RESULT.json...  -- per-op accuracy inside forced acts (click ref, key chord, set_checked ref+value)
spec = importlib.util.spec_from_file_location("ev", __file__.replace("forced_act_ops.py", "offline_eval_native.py")); ev = importlib.util.module_from_spec(spec); spec.loader.exec_module(ev)
rows = [json.loads(l) for l in open("runs/planner-sft/native-v1/valid.jsonl")]
rows = [r for r in rows if r["messages"][-1]["tool_calls"][0]["function"]["name"] == "act"]
for f in sys.argv[1:]:
    per = json.load(open(f))["per"]
    out = {"click_n": 0, "click_ref": 0, "key_n": 0, "key_chord": 0, "check_n": 0, "check_ref_value": 0}
    for r, p in zip(rows, per, strict=True):
        gold = ev.act_steps(json.loads(r["messages"][-1]["tool_calls"][0]["function"]["arguments"]))
        pred = ev.parse_text_call(p["pred"]); got = ev.act_steps(pred[1]) if pred and pred[0] == "act" else []
        for i, g in enumerate(gold):
            q = got[i] if i < len(got) else {}
            if g.get("op") == "click":
                out["click_n"] += 1; out["click_ref"] += q.get("op") == "click" and q.get("ref") == g.get("ref")
            if g.get("op") == "key":
                out["key_n"] += 1; out["key_chord"] += q.get("op") == "key" and str(q.get("chord", "")).upper() == str(g.get("chord", "")).upper()
            if g.get("op") == "set_checked":
                out["check_n"] += 1; out["check_ref_value"] += q.get("op") == "set_checked" and q.get("ref") == g.get("ref") and q.get("checked", q.get("value")) == g.get("checked", g.get("value"))
    print(f.split("/")[-1], out)
