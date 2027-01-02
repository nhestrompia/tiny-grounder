"""Offline tests for the bench --sessions glue: session loading, the runner's view, commands and overlap guards."""
from __future__ import annotations

import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from demo.macapps import bench, remote
from demo.macapps.proxy import filesystem_escape_args

TASKS = Path(__file__).resolve().parents[1] / "demo" / "macapps" / "invoice_demo.json"


def test_load_sessions_includes_stop_task_and_portal():
    sessions = {s["id"]: s for s in bench.load_sessions(TASKS)}
    assert {"inv-session-unique", "inv-portal-session", "inv-rename-stop", "inv-session-stop-generation"} <= set(sessions)
    stop = sessions["inv-rename-stop"]
    assert stop["single_task"] and stop["turns"][0]["hooks"][0]["action"] == "stop"
    assert sessions["inv-portal-session"].get("web") is True


def test_runner_spec_hides_expectations():
    session = next(s for s in bench.load_sessions(TASKS) if s["id"] == "inv-session-unique")
    spec = bench.session_spec_for_runner(session)
    text = repr(spec)
    assert "expect" not in text and "target" not in text and "november_hosting" not in text
    assert [t["say"] for t in spec["turns"]] == [t["say"] for t in session["turns"]]


def test_session_proxy_command_web_and_desktop(tmp_path):
    sessions = {s["id"]: s for s in bench.load_sessions(TASKS)}
    vm = SimpleNamespace(host="h", key=Path("k"), known_hosts=Path("kh"), user="u")
    desktop = bench.session_proxy_command(sessions["inv-session-unique"], tmp_path / "log", vm)
    web = bench.session_proxy_command(sessions["inv-portal-session"], tmp_path / "log", vm)
    assert "--multi-turn" in desktop and "--allow-url" not in desktop
    assert any("--desktop-only" in part for part in desktop)
    assert "--allow-url" in web and not any("--desktop-only" in part for part in web)
    assert int(desktop[desktop.index("--max-calls") + 1]) == bench.SESSION_TURN_CALLS * 3


def test_converse_command_scripted_and_rejects_cli_agents(tmp_path):
    cmd = bench.converse_command(bench.Agent("scripted", "correct"), tmp_path / "s.json", ["python", "-m", "x"],
                                 tmp_path / "t.jsonl", tmp_path / "r.json", 300)
    assert cmd[cmd.index("--agent") + 1] == "scripted:correct" and "converse" in cmd
    assert shlex.split(cmd[cmd.index("--server-command") + 1]) == ["python", "-m", "x"]
    with pytest.raises(ValueError):
        bench.converse_command(bench.Agent("claude", "claude-haiku-5-5"), tmp_path / "s.json", [], tmp_path / "t",
                               tmp_path / "r", 300)


def test_foreign_bench_processes(monkeypatch):
    listing = ("  11 1 /x/python -m demo.macapps.bench --agent claude:h --out runs/x\n"
               "  12 1 bash /tmp/gate_mac.sh 2\n  13 1 grep demo.macapps.bench\n  14 1 /usr/bin/vim notes\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=listing))
    found = bench.foreign_bench_processes(own={1})
    assert len(found) == 2 and found[0].startswith("11") and "gate_mac" in found[1]


def test_remote_task_as_session_and_session_task():
    session = remote.session_spec("inv-rename-stop")
    assert session["single_task"] and len(session["turns"]) == 1
    task = remote.session_task(remote.session_spec("inv-session-unique"), 1)
    assert task["checker"] == "invoice_demo" and task["expect"] and task["target"]
    assert remote.session_task(remote.session_spec("inv-portal-session"))["checker"] == "invoice_portal"


def test_proxy_allows_only_the_fixture_url():
    allowed = ("http://127.0.0.1:8765/",)
    assert filesystem_escape_args({"url": "http://127.0.0.1:8765/billing/"}, allowed_urls=allowed) == []
    assert filesystem_escape_args({"url": "https://example.com/"}, allowed_urls=allowed)


def test_proxy_url_allowlist_checks_host_port_and_path_boundary():
    allowed = ("http://127.0.0.1:8765/billing/",)
    for ok in ("http://127.0.0.1:8765/billing/", "http://127.0.0.1:8765/billing/orders/7?page=2",
               "HTTP://127.0.0.1:8765/billing/"):
        assert filesystem_escape_args({"url": ok}, allowed_urls=allowed) == [], ok
    for blocked in (
        "http://127.0.0.1:8765.evil.example/billing/",  # host suffix, not a port
        "http://127.0.0.1:8765@evil.example/billing/",  # userinfo
        "http://127.0.0.1:87659/billing/",              # port prefix
        "http://localhost:8765/billing/",               # another hostname
        "https://127.0.0.1:8765/billing/",              # scheme downgrade/upgrade
        "http://127.0.0.1:8765/billing-other/",         # path prefix without a slash boundary
        "http://127.0.0.1:8765/billing/../admin",       # path traversal
        "http://127.0.0.1:8765/billing/%2e%2e/admin",   # encoded traversal
        "http://127.0.0.1:8765.evil.example/",          # root of the attacker host
    ):
        assert filesystem_escape_args({"url": blocked}, allowed_urls=allowed), blocked
