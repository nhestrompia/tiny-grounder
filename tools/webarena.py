"""WebArena-Verified (shopping + shopping_admin) on the local slim containers, through demo.cli_bench.

    uv run --extra demo python -m tools.webarena login            # storage states for both sites
    uv run --extra demo python -m tools.webarena tasks --types retrieve navigate [--hard] [--limit N]
    uv run --extra demo python -m demo.cli_bench --out runs/webarena/pilot --tasks-file demo/tasks_wa.yaml \
        --agents claude:claude-haiku-5-5 --arms find+observe@exact --timeout 900 --max-calls 80
    uv run --extra demo python -m tools.webarena score runs/webarena/pilot

Containers (see runs/webarena/setup-log.md): wa-shopping on 127.0.0.1:7770, wa-shopping-admin on 127.0.0.1:7780.
The sites emit `localhost` URLs, so tasks use http://localhost:PORT. Mutating tasks change site state; nothing here
resets it (env-ctrl in these images has no reset; recreate the container instead), so `tasks` defaults to the
read-only types.

Each task's goal is the official prompt (examples/prompts/<site>.md) with the final JSON passed through done(answer).
Scoring runs the official evaluator (`webarena_verified`, installed in runs/webarena/.venv) on that JSON and the
run's recorded network trace (`<run>.har`, written by the MCP server).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any
from pathlib import Path

import yaml

from demo.scoreboard import atomic_write_text, validate_expected_attempts, validate_official_score

REPO = Path(__file__).resolve().parent.parent
WA = REPO / "runs/webarena"
WAV = WA / "webarena-verified"
DATASET = WAV / "assets/dataset/webarena-verified.json"
HARD = WAV / "assets/dataset/subsets/webarena-verified-hard.json"
SITES = {
    "shopping": {"key": "__SHOPPING__", "url": "http://localhost:7770", "user": "emma.lopez@gmail.com",
                 "password": "Password.123", "state": "data/webarena/state-shopping.json",
                 "container": "wa-shopping", "image": "am1n3e/webarena-verified-shopping:latest",
                 "base_url": "http://localhost:7770", "env_ctrl_port": 7771,
                 "ports": [(7770, 80), (7771, 8877)], "verify_url": "http://localhost:7770/",
                 "verify_title": "One Stop Market"},
    "shopping_admin": {"key": "__SHOPPING_ADMIN__", "url": "http://localhost:7780/admin", "user": "admin",
                       "password": "admin1234", "state": "data/webarena/state-shopping_admin.json",
                       "container": "wa-shopping-admin", "image": "am1n3e/webarena-verified-shopping_admin:latest",
                       "base_url": "http://localhost:7780", "env_ctrl_port": 7781,
                       "ports": [(7780, 80), (7781, 8877)], "verify_url": "http://localhost:7780/admin",
                       "verify_title": "Magento Admin"},
}
FINISH = ("\n\n## How to finish\nWhen done, call the `done` tool exactly once with `answer` set to the final JSON "
          "response above (the raw JSON object only, no prose or code fences).")


def task_type(task: dict) -> str:
    return next(e["expected"]["task_type"] for e in task["eval"] if e["evaluator"] == "AgentResponseEvaluator")


def render_prompt(site: str, intent: str, start_urls: list[str]) -> str:
    text = (WAV / f"examples/prompts/{site}.md").read_text(encoding="utf-8")
    urls = "".join(f"  - {u}\n" for u in start_urls)
    text = re.sub(r"\{% for start_url in START_URLS %\}.*?\{% endfor %\}\n?", urls, text, flags=re.S)
    return text.replace("{{INTENT}}", intent).strip() + FINISH


def resolve(url: str) -> str:
    for cfg in sorted(SITES.values(), key=lambda c: -len(c["key"])):  # __SHOPPING_ADMIN__ before __SHOPPING__
        url = url.replace(cfg["key"], cfg["url"])
    return url


def cmd_tasks(args: argparse.Namespace) -> None:
    data = json.loads(DATASET.read_text())
    hard = set(json.loads(HARD.read_text())["task_ids"]) if args.hard else None
    out = []
    for t in data:
        if len(t["sites"]) != 1 or t["sites"][0] not in args.sites or task_type(t) not in args.types:
            continue
        if hard is not None and t["task_id"] not in hard:
            continue
        site = t["sites"][0]
        starts = [resolve(u) for u in t["start_urls"]]
        out.append({
            "id": f"wa-{t['task_id']}", "start_url": starts[0], "goal": render_prompt(site, t["intent"], starts),
            "check": {"url_regex": "."},  # success comes from the official evaluator, not the page check
            "max_steps": 40, "allow_actions": True, "site": site, "storage_state": SITES[site]["state"],
            "record_har": True, "tags": [site, task_type(t)],
        })
    if args.limit:
        import random
        random.Random(20261201).shuffle(out)
        out = sorted(out[: args.limit], key=lambda x: int(x["id"][3:]))
    Path(args.out).write_text(yaml.safe_dump(out, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    print(f"{len(out)} tasks -> {args.out}")


def login_page(page, site: str) -> bool:
    """Log one fresh browser page into a local WebArena site and report the observed authentication state."""
    cfg = SITES[site]
    if site == "shopping":  # official handlers: examples/agents/utils.py
        page.goto(f"{cfg['url']}/customer/account/login/")
        page.get_by_label("Email", exact=True).fill(cfg["user"])
        page.get_by_label("Password", exact=True).fill(cfg["password"])
        page.get_by_role("button", name="Sign In").click()
        page.wait_for_url(lambda u: "/login" not in u and "loginPost" not in u, timeout=180_000)
    else:
        page.goto(cfg["url"])
        username = page.get_by_label("Username")
        if username.count():
            username.fill(cfg["user"])
            page.get_by_label("Password").fill(cfg["password"])
            page.get_by_role("button", name="Sign in").click(no_wait_after=True)
        page.locator("#nav").wait_for(timeout=30_000)
    page.wait_for_load_state("load")
    return ("Sign Out" in page.content() or "/customer/account" in page.url) if site == "shopping" else (
        "/admin/dashboard" in page.url or "Dashboard" in page.title()
    )


def login_sites(sites: list[str]) -> None:
    from playwright.sync_api import sync_playwright

    (REPO / "data/webarena").mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for site in sites:
            cfg = SITES[site]
            ctx = browser.new_context()
            page = ctx.new_page()
            page.set_default_timeout(120_000)
            ok = login_page(page, site)
            ctx.storage_state(path=str(REPO / cfg["state"]))
            print(f"{site}: logged_in={ok} url={page.url}")
            ctx.close()
        browser.close()


def cmd_login(_: argparse.Namespace) -> None:
    login_sites(list(SITES))


def run_process(cmd: list[str], *, input_text: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    out = subprocess.run(cmd, input=input_text, capture_output=True, text=True, timeout=timeout)
    if out.returncode:
        detail = (out.stderr or out.stdout).strip()[-1000:]
        raise RuntimeError(f"{' '.join(cmd)} failed with exit {out.returncode}: {detail}")
    return out


def inspect_container(container: str) -> dict | None:
    out = subprocess.run(["docker", "inspect", container], capture_output=True, text=True)
    if out.returncode:
        return None
    return json.loads(out.stdout)[0]


def selected_sites(which: str) -> list[str]:
    return list(SITES) if which == "all" else [which]


def container_volume_names(info: dict) -> list[str]:
    return sorted({m.get("Name") for m in info.get("Mounts", []) if m.get("Type") == "volume" and m.get("Name")})


def wait_for_env_status(cfg: dict, ready, timeout: int = 600) -> dict:
    deadline = time.monotonic() + timeout
    last = "no response"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{cfg['env_ctrl_port']}/status", timeout=5) as r:
                body = json.loads(r.read().decode())
            services = body.get("details", {}).get("value", {}).get("services", {})
            last = json.dumps({"success": body.get("success"), "services": services}, sort_keys=True)
            if ready(body, services):
                return body
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        time.sleep(3)
    raise TimeoutError(f"{cfg['container']} env-ctrl not ready after {timeout}s; last status: {last}")


def wait_for_supervisor(cfg: dict, timeout: int = 180) -> None:
    deadline = time.monotonic() + timeout
    cmd = ["docker", "exec", cfg["container"], "supervisorctl", "status"]
    while time.monotonic() < deadline:
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode == 0:
            return
        time.sleep(2)
    raise TimeoutError(f"{cfg['container']} supervisor not ready after {timeout}s")


def apply_opcache_fix(cfg: dict) -> None:
    wait_for_supervisor(cfg)
    run_process([
        "docker", "exec", cfg["container"], "sh", "-lc",
        'echo "opcache.enable=0" > /usr/local/etc/php/conf.d/zz-qemu-no-opcache.ini; '
        'supervisorctl restart php-fpm || supervisorctl start php-fpm',
    ], timeout=60)


def verify_http(site: str, timeout: int = 240) -> tuple[int, str]:
    cfg = SITES[site]
    deadline = time.monotonic() + timeout
    last = "no response"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(cfg["verify_url"], timeout=90) as r:
                body = r.read().decode("utf-8", "replace")
                code = r.status
            title = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
            title_text = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
            if code == 200 and cfg["verify_title"] in title_text:
                return code, title_text
            last = f"HTTP {code}, title {title_text!r}"
        except (OSError, TimeoutError) as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(3)
    raise RuntimeError(f"{site} verification failed after {timeout}s: {last}")


def validate_container_config(cfg: dict, info: dict) -> None:
    host = info.get("HostConfig", {})
    expected = {f"{inside}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(outside)}] for outside, inside in cfg["ports"]}
    problems = []
    if host.get("RestartPolicy", {}).get("Name") != "no":
        problems.append("restart policy is not 'no'")
    if host.get("NetworkMode") != "bridge":
        problems.append(f"network mode is {host.get('NetworkMode')!r}")
    if host.get("Privileged"):
        problems.append("privileged mode is enabled")
    if host.get("Binds"):
        problems.append(f"bind mounts present: {host.get('Binds')}")
    if host.get("PortBindings") != expected:
        problems.append(f"port bindings differ: {host.get('PortBindings')}")
    if problems:
        raise RuntimeError(f"{cfg['container']} unsafe or incorrect configuration: {'; '.join(problems)}")


def reset_site(site: str) -> dict:
    cfg = SITES[site]
    container = cfg["container"]
    marks = {}
    started = time.monotonic()

    old = inspect_container(container)
    volumes = container_volume_names(old) if old else []
    if old:
        run_process(["docker", "rm", "-f", container], timeout=120)
        for volume in volumes:
            run_process(["docker", "volume", "rm", volume], timeout=60)
    marks["remove"] = time.monotonic() - started

    t = time.monotonic()
    cmd = ["docker", "run", "-d", "--name", container, "--restart", "no", "--pull", "never"]
    for outside, inside in cfg["ports"]:
        cmd += ["-p", f"127.0.0.1:{outside}:{inside}"]
    cmd.append(cfg["image"])
    run_process(cmd, timeout=120)
    marks["create"] = time.monotonic() - t

    t = time.monotonic()
    info = inspect_container(container)
    if info is None:
        raise RuntimeError(f"{container} missing after docker run")
    validate_container_config(cfg, info)
    if container_volume_names(info):
        raise RuntimeError(f"{container} unexpectedly has volumes after re-creation: {container_volume_names(info)}")
    marks["validate"] = time.monotonic() - t

    t = time.monotonic()
    apply_opcache_fix(cfg)
    marks["opcache_fix"] = time.monotonic() - t

    t = time.monotonic()
    wait_for_env_status(cfg, lambda _body, services: services.get("mysqld") in {"HEALTHY", "RUNNING"}, timeout=600)
    marks["mysql_ready"] = time.monotonic() - t

    t = time.monotonic()
    run_process(["docker", "exec", container, "env-ctrl", "init", "--base-url", cfg["base_url"]], timeout=300)
    marks["env_ctrl_init"] = time.monotonic() - t

    t = time.monotonic()
    wait_for_env_status(cfg, lambda body, _services: body.get("success") is True, timeout=600)
    marks["healthy"] = time.monotonic() - t

    t = time.monotonic()
    code, title = verify_http(site)
    marks["http_verify"] = time.monotonic() - t
    marks["total"] = time.monotonic() - started
    return {"site": site, "timings": marks, "volumes_removed": volumes, "http": {"code": code, "title": title}}


def cmd_reset(args: argparse.Namespace) -> None:
    results = []
    for site in selected_sites(args.site):
        result = reset_site(site)
        results.append(result)
        timings = " ".join(f"{k}={v:.1f}s" for k, v in result["timings"].items())
        volumes = ",".join(result["volumes_removed"]) or "none"
        print(f"{site}: reset complete ({timings}) volumes_removed={volumes} "
              f"http={result['http']['code']} title={result['http']['title']!r}", flush=True)
    t = time.monotonic()
    login_sites(selected_sites(args.site))
    print(f"login={time.monotonic() - t:.1f}s")


MYSQL = ["mysql", "-h127.0.0.1", "-umagentouser", "-pMyPassword", "magentodb", "-N", "-B"]
CUSTOMER_EMAIL = "emma.lopez@gmail.com"


def mysql_query(container: str, sql: str) -> str:
    return run_process(["docker", "exec", container, *MYSQL, "-e", sql], timeout=60).stdout


def null_to_none(value: str):
    return None if value in {"", "NULL"} else value


def rows_checksum(tsv: str) -> dict:
    rows = tsv.splitlines()
    payload = "\n".join(rows).encode("utf-8")
    return {"count": len(rows), "sha256": hashlib.sha256(payload).hexdigest()}


def checksum_query(container: str, sql: str, query=mysql_query) -> dict:
    return rows_checksum(query(container, sql))


def metric_map(container: str, queries: dict[str, str], query=mysql_query) -> dict[str, list[str]]:
    sql = ";\n".join(queries.values()) + ";"
    out = {}
    for line in query(container, sql).splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        out[parts[0]] = [null_to_none(v) for v in parts[1:]]
    missing = sorted(set(queries) - set(out))
    if missing:
        raise RuntimeError(f"{container} fingerprint query returned no rows for: {', '.join(missing)}")
    return out


SHOPPING_METRICS = {
    "sales_order": "SELECT 'sales_order', COUNT(*), COALESCE(MAX(entity_id), 0) FROM sales_order",
    "quote": "SELECT 'quote', COUNT(*), COALESCE(MAX(updated_at), '') FROM `quote` "
             f"WHERE customer_email='{CUSTOMER_EMAIL}'",
    "quote_item": "SELECT 'quote_item', COUNT(*), COALESCE(MAX(qi.updated_at), '') FROM quote_item qi "
                  f"JOIN `quote` q ON qi.quote_id=q.entity_id WHERE q.customer_email='{CUSTOMER_EMAIL}'",
    "wishlist_item": "SELECT 'wishlist_item', COUNT(*), COALESCE(MAX(wi.added_at), '') FROM wishlist_item wi "
                     "JOIN wishlist w ON wi.wishlist_id=w.wishlist_id JOIN customer_entity ce ON w.customer_id=ce.entity_id "
                     f"WHERE ce.email='{CUSTOMER_EMAIL}'",
    "catalog_compare_item": "SELECT 'catalog_compare_item', COUNT(*) FROM catalog_compare_item cci "
                            "JOIN customer_entity ce ON cci.customer_id=ce.entity_id "
                            f"WHERE ce.email='{CUSTOMER_EMAIL}'",
    "review": "SELECT 'review', COUNT(*) FROM review",
    "customer_entity": "SELECT 'customer_entity', COALESCE((SELECT updated_at FROM customer_entity "
                       f"WHERE email='{CUSTOMER_EMAIL}'), '')",
}

ADMIN_USER_COLUMNS = [
    "user_id", "firstname", "lastname", "email", "username", "password", "created", "reload_acl_flag",
    "is_active", "extra", "rp_token", "rp_token_created_at", "interface_locale", "failures_num",
    "first_failure", "lock_expires",
]


def collect_shopping_state(cfg: dict, query=mysql_query) -> dict:
    metrics = metric_map(cfg["container"], SHOPPING_METRICS, query)
    address_sql = (
        "SELECT cae.* FROM customer_address_entity cae JOIN customer_entity ce ON cae.parent_id=ce.entity_id "
        f"WHERE ce.email='{CUSTOMER_EMAIL}' ORDER BY cae.entity_id"
    )
    return {
        "sales_order": {"count": int(metrics["sales_order"][0]), "max_entity_id": int(metrics["sales_order"][1])},
        "quote": {"count": int(metrics["quote"][0]), "max_updated_at": metrics["quote"][1]},
        "quote_item": {"count": int(metrics["quote_item"][0]), "max_updated_at": metrics["quote_item"][1]},
        "wishlist_item": {"count": int(metrics["wishlist_item"][0]), "max_added_at": metrics["wishlist_item"][1]},
        "catalog_compare_item": {"count": int(metrics["catalog_compare_item"][0])},
        "review": {"count": int(metrics["review"][0])},
        "newsletter_subscriber": checksum_query(cfg["container"], "SELECT * FROM newsletter_subscriber ORDER BY subscriber_id", query),
        "customer_entity": {"updated_at": metrics["customer_entity"][0]},
        "customer_address_entity": checksum_query(cfg["container"], address_sql, query),
    }


def collect_admin_state(cfg: dict, query=mysql_query) -> dict:
    container = cfg["container"]
    user_cols = ",".join(f"`{c}`" for c in ADMIN_USER_COLUMNS)
    return {
        "ui_bookmark": checksum_query(container, "SELECT * FROM ui_bookmark ORDER BY bookmark_id", query),
        "admin_user": checksum_query(container, f"SELECT {user_cols} FROM admin_user ORDER BY user_id", query),
        "core_config_data": checksum_query(container, "SELECT config_id,scope,scope_id,path,`value` FROM core_config_data ORDER BY config_id", query),
        "cms_page": checksum_query(container, "SELECT * FROM cms_page ORDER BY page_id", query),
        "sales_order": checksum_query(container, "SELECT * FROM sales_order ORDER BY entity_id", query),
    }


def collect_fingerprint(which: str = "all", query=mysql_query) -> dict:
    sites = {}
    for site in selected_sites(which):
        collector = collect_shopping_state if site == "shopping" else collect_admin_state
        sites[site] = collector(SITES[site], query)
    return {"schema": 1, "captured_at": datetime.now(timezone.utc).isoformat(), "sites": sites}


def flatten_fingerprint(obj, prefix: str = ""):
    if isinstance(obj, dict):
        for key in sorted(obj):
            yield from flatten_fingerprint(obj[key], f"{prefix}.{key}" if prefix else key)
    else:
        yield prefix, obj


def fingerprint_diffs(baseline: dict, current: dict) -> list[dict]:
    before = dict(flatten_fingerprint(baseline.get("sites", {})))
    after = dict(flatten_fingerprint(current.get("sites", {})))
    diffs = []
    for path in sorted(set(before) | set(after)):
        old = before.get(path, "<missing>")
        new = after.get(path, "<missing>")
        if old != new:
            diffs.append({"field": path, "baseline": old, "current": new})
    return diffs


def filter_fingerprint(fp: dict, which: str) -> dict:
    return {**fp, "sites": {site: fp.get("sites", {}).get(site, {}) for site in selected_sites(which)}}


def cmd_snapshot_state(args: argparse.Namespace) -> None:
    fp = collect_fingerprint(args.site)
    text = json.dumps(fp, indent=2, sort_keys=True) + "\n"
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"state fingerprint -> {out}")
    else:
        print(text, end="")


def cmd_check_state(args: argparse.Namespace) -> None:
    baseline = filter_fingerprint(json.loads(Path(args.baseline).read_text()), args.site)
    current = filter_fingerprint(collect_fingerprint(args.site), args.site)
    diffs = fingerprint_diffs(baseline, current)
    if not diffs:
        print("state clean")
        return
    print("state differs:")
    for diff in diffs:
        old = json.dumps(diff["baseline"], sort_keys=True)
        new = json.dumps(diff["current"], sort_keys=True)
        print(f"  {diff['field']}: baseline={old} current={new}")
    raise SystemExit(1)


def cmd_restore_light(args: argparse.Namespace) -> None:
    if args.site != "shopping_admin":
        raise RuntimeError("restore-light currently supports only --site shopping_admin")
    cfg = SITES[args.site]
    dump = (WA / "ui_bookmark.pristine.sql").read_text(encoding="utf-8")
    run_process(["docker", "exec", "-i", cfg["container"], *MYSQL[:-2]], input_text=dump, timeout=120)
    checksum = checksum_query(cfg["container"], "SELECT * FROM ui_bookmark ORDER BY bookmark_id")
    print(f"ui_bookmark restored: count={checksum['count']} sha256={checksum['sha256']}")


SCORER = r"""
import json, sys
from pathlib import Path
from webarena_verified.api import WebArenaVerified
from webarena_verified.types.config import WebArenaVerifiedConfig
cfg, jobs = json.loads(sys.argv[1]), json.loads(sys.stdin.read())
wa = WebArenaVerified(config=WebArenaVerifiedConfig(environments=cfg))
for job in jobs:
    try:
        r = wa.evaluate_task(task_id=job["task_id"], agent_response=job["response"],
                             network_trace=Path(job["har"]))
        print(json.dumps({"run": job["run"], "score": r.score, "status": str(r.status)}))
    except Exception as e:
        print(json.dumps({"run": job["run"], "score": 0.0, "status": f"eval_error: {type(e).__name__}: {e}"[:300]}))
"""


def parse_answer(answer: str):
    """The final JSON from done(answer). Also accepts a Python-dict repr (some MCP proxies stringify an object
    argument with str()) and an object embedded in surrounding prose."""
    import ast

    text = (answer or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    m = re.search(r"\{.*\}", text, re.S)
    for candidate in (text, m.group(0) if m else None):
        if candidate is None:
            continue
        for load in (json.loads, ast.literal_eval):
            try:
                obj = load(candidate)
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                continue
            if isinstance(obj, dict):
                return obj
    return None


def attempt_score_metadata(rec: dict) -> dict:
    """Attempt metrics copied into scores.jsonl so the preregistered analysis never reads harness outcomes."""
    tags = rec.get("tags") or []
    task_type = next((str(tag) for tag in tags if tag in {"retrieve", "navigate", "mutate"}), "")
    def integer(key: str) -> int:
        return int(rec.get(key) or 0)

    return {
        "family": str(rec.get("family") or ""),
        "site": str(rec.get("site") or ""),
        "task_type": task_type,
        "input_tokens": integer("input_tokens"),
        "uncached_input_tokens": integer("uncached_input_tokens"),
        "cache_read_tokens": integer("cache_read_tokens"),
        "cache_creation_tokens": integer("cache_creation_tokens"),
        "output_tokens": integer("output_tokens"),
        "tool_calls": integer("tool_calls"),
        "tool_errors": integer("tool_errors"),
        "tool_chars": integer("tool_chars"),
        "wall_seconds": float(rec.get("wall_seconds") or 0.0),
    }


def evaluator_config() -> dict[str, Any]:
    """Official evaluator environment. __SHOPPING_ADMIN__ is the admin base URL *including* /admin: stripping it
    made every admin navigation task fail on URL match (fixed 2026-12-06; no previously passing run changed)."""
    cfg = {c["key"]: {"urls": [c["url"]], "active_url_idx": 0,
                      "credentials": {"username": c["user"], "password": c["password"]}} for c in SITES.values()}
    cfg["__SHOPPING_ADMIN__"]["use_header_login"] = True
    return cfg


def cmd_score(args: argparse.Namespace) -> None:
    logs = Path(args.out) / "logs"
    cfg = evaluator_config()
    jobs, rows, records = [], {}, []
    for f in sorted(logs.glob("*.json")):
        rec = json.loads(f.read_text())
        tid = str(rec.get("task", rec.get("task_id", "")))
        if not tid.startswith("wa-"):
            continue
        records.append(rec)
        launch_id = rec.get("launch_id")
        if launch_id and (not isinstance(launch_id, str) or Path(launch_id).name != launch_id):
            raise SystemExit(f"invalid launch id for {f.stem}")
        har = f.with_suffix(".har")
        net = logs / f"{launch_id or f.stem}.net.jsonl"
        # Only legacy records lack launch-specific traces. A previous HAR at the
        # reusable run stem cannot prove what happened during this launch.
        has_har = not launch_id and har.is_file()
        if net.is_file():
            entries = [json.loads(x) for x in net.read_text(encoding="utf-8").split("\n") if x.strip()]
            has_har = bool(entries)
            if has_har:
                atomic_write_text(har, json.dumps({"log": {
                    "version": "1.2", "creator": {"name": "tiny-grounder", "version": "1"},
                    "pages": [], "entries": entries,
                }}))
        resp = parse_answer(rec.get("answer", ""))
        rows[f.stem] = {"run": f.stem, "launch_id": launch_id, "task": tid, "arm": rec.get("arm"), "agent": rec.get("agent"),
                        **attempt_score_metadata(rec), "parsed": resp is not None, "har": has_har}
        if resp is not None and has_har:
            jobs.append({"run": f.stem, "task_id": int(tid[3:]), "response": resp, "har": str(har)})
    selection = [getattr(args, key, None) for key in ("tasks", "agents", "arms")]
    if any(value is not None for value in selection):
        if not all(selection):
            raise SystemExit("expected coverage requires --tasks, --agents and --arms together")
        validate_expected_attempts(records, *selection)
    if not rows:
        raise SystemExit("no WebArena attempt logs to score")
    out = subprocess.run([str(WA / ".venv/bin/python"), "-I", "-c", SCORER, json.dumps(cfg)],
                         input=json.dumps(jobs), capture_output=True, text=True)
    if out.returncode:
        print(out.stderr[-2000:], file=sys.stderr)
        raise SystemExit(f"official WebArena evaluator failed with exit {out.returncode}")
    expected = {job["run"] for job in jobs}
    seen = set()
    for line in out.stdout.split("\n"):
        if line.lstrip().startswith("{"):
            r = json.loads(line)
            run = r.get("run")
            if run not in expected:
                raise SystemExit(f"unexpected official WebArena evaluator result: {run}")
            if run in seen:
                raise SystemExit(f"duplicate official WebArena evaluator result: {run}")
            validate_official_score(r)
            seen.add(run)
            rows[r["run"]].update(score=r["score"], status=r["status"])
    if missing := sorted(expected - seen):
        raise SystemExit(f"missing official WebArena evaluator result(s): {', '.join(missing)}")
    for r in rows.values():
        r.setdefault("score", 0.0)
        r.setdefault("status", "no_parseable_answer" if not r["parsed"] else "no_har")
    atomic_write_text(Path(args.out) / "scores.jsonl", "".join(json.dumps(r) + "\n" for r in rows.values()))
    n = len(rows)
    print(f"{n} runs, mean score {sum(r['score'] for r in rows.values()) / max(n, 1):.3f}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tasks")
    t.add_argument("--out", default="demo/tasks_wa.yaml")
    t.add_argument("--sites", nargs="+", default=list(SITES))
    t.add_argument("--types", nargs="+", default=["retrieve", "navigate"], choices=["retrieve", "navigate", "mutate"])
    t.add_argument("--hard", action="store_true", help="only the WebArena-Verified Hard subset")
    t.add_argument("--limit", type=int, default=0, help="seeded random sample of this many tasks")
    sub.add_parser("login")
    r = sub.add_parser("reset")
    r.add_argument("--site", required=True, choices=[*SITES, "all"])
    snap = sub.add_parser("snapshot-state")
    snap.add_argument("--site", default="all", choices=[*SITES, "all"])
    snap.add_argument("--out")
    chk = sub.add_parser("check-state")
    chk.add_argument("--site", default="all", choices=[*SITES, "all"])
    chk.add_argument("--baseline", default=str(WA / "baseline-state.json"))
    rl = sub.add_parser("restore-light")
    rl.add_argument("--site", required=True, choices=["shopping_admin"])
    s = sub.add_parser("score")
    s.add_argument("out")
    s.add_argument("--tasks", nargs="+", help="expected selected task ids; requires --agents and --arms")
    s.add_argument("--agents", nargs="+", help="expected agent names")
    s.add_argument("--arms", nargs="+", help="expected recorded arm labels")
    args = p.parse_args(argv)
    {"tasks": cmd_tasks, "login": cmd_login, "reset": cmd_reset, "snapshot-state": cmd_snapshot_state,
     "check-state": cmd_check_state, "restore-light": cmd_restore_light, "score": cmd_score}[args.cmd](args)


if __name__ == "__main__":
    main()
