"""The skills gate runner: INVALID scoring, the llama-server watchdog and the automatic rerun (no VM, no model)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parents[1] / "skills_gate"
sys.path.insert(0, str(GATE))
import score  # noqa: E402

ZSH = pytest.mark.skipif(not Path("/bin/zsh").exists(), reason="the gate scripts are zsh")


def run_dir(root: Path, task: str, success: bool, outcome: str = "done", done=None, **extra) -> None:
    d = root / task
    (d / "logs").mkdir(parents=True)
    (d / "results.jsonl").write_text(json.dumps({"task_id": task, "success": success, "tool_calls": 5,
                                                 "wall_seconds": 3.0, **extra}) + "\n")
    events = [{"type": "session_start"}]
    if done is not None:
        events.append({"type": "done", "result": done})
    events.append({"type": "session_end", "outcome": outcome})
    (d / "logs" / f"x__{task}__0.planner.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")


def test_score_sets_infra_runs_apart_and_counts_false_successes(tmp_path):
    run_dir(tmp_path, "t-pass", True, done={"completed": True})
    run_dir(tmp_path, "t-false", False, done={"answered": "x"})
    run_dir(tmp_path, "t-down", False, outcome="model_error")
    run_dir(tmp_path, "t-setup", False, checker_detail="reset/setup failed: timeout")
    run_dir(tmp_path, "t-fail", False, outcome="stalled")
    ids = tmp_path / "ids.txt"
    ids.write_text("t-pass\nt-false\nt-down\nt-setup\nt-fail\nt-missing@tasks.json\n")
    rows = {r.task: r for r in score.select(score.rows_of(str(tmp_path)), str(ids))}
    assert rows["t-down"].invalid.startswith("model server")
    assert rows["t-setup"].invalid and rows["t-missing"].invalid == "no result"
    assert rows["t-false"].false and not rows["t-false"].invalid and not rows["t-fail"].false
    assert score.line("x", list(rows.values())).startswith("| x | 3/6 | 1/3 (33%) | 1 |")


def test_score_skips_runs_the_watchdog_set_aside(tmp_path):
    run_dir(tmp_path / "invalid", "t-a", False, outcome="model_error")
    run_dir(tmp_path, "t-a", True, done={"completed": True})
    rows = score.rows_of(str(tmp_path))
    assert [(r.task, r.ok, r.invalid) for r in rows] == [("t-a", True, "")]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


STUB = textwrap.dedent('''
    import http.server, sys
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404); self.end_headers(); self.wfile.write(b"ok")
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
''')


def env_for(tmp_path: Path, port: int, **more: str) -> dict[str, str]:
    stub = tmp_path / "stub.py"
    stub.write_text(STUB)
    return {**os.environ, "SKILLS_GATE_PORT": str(port), "SKILLS_GATE_SERVE": f"{sys.executable} {stub} {port}",
            "SKILLS_GATE_RESTART_LOCK": str(tmp_path / "restart.lock"), **more}


def healthy(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


@ZSH
def test_the_watchdog_restarts_a_dead_server_and_logs_it(tmp_path):
    port, out = free_port(), tmp_path / "out"
    env = env_for(tmp_path, port)
    ctl = [str(GATE / "serve_ctl.sh")]
    assert subprocess.run(ctl + ["start", str(out)], env=env, timeout=60).returncode == 0 and healthy(port)
    os.kill(int((out / "serve.pid").read_text()), 9)
    time.sleep(0.5)
    assert not healthy(port)
    assert subprocess.run(ctl + ["ensure", str(out)], env=env, timeout=60).returncode == 0 and healthy(port)
    log = (out / "watchdog.log").read_text()
    assert "down" in log and "back" in log
    subprocess.run(ctl + ["stop", str(out)], env=env, timeout=30)
    time.sleep(0.5)
    assert not healthy(port)


@ZSH
def test_a_task_whose_model_failed_mid_run_is_set_aside_and_rerun_once(tmp_path):
    port, out = free_port(), tmp_path / "out"
    fake = tmp_path / "fake_bench.sh"
    count = tmp_path / "count"
    # the first run ends in model_error, the second is a clean pass
    fake.write_text(textwrap.dedent(f'''\
        #!/bin/zsh
        DIR=$4; n=$(cat {count} 2>/dev/null || echo 0); echo $((n+1)) > {count}
        mkdir -p $DIR/logs
        if [[ $n == 0 ]]; then OUTCOME=model_error; OK=false; else OUTCOME=done; OK=true; fi
        echo "{{\\"task_id\\": \\"$3\\", \\"success\\": $OK, \\"tool_calls\\": 2}}" > $DIR/results.jsonl
        echo "{{\\"type\\": \\"session_end\\", \\"outcome\\": \\"$OUTCOME\\"}}" > $DIR/logs/x__$3__0.planner.jsonl
        echo PASS
    '''))
    fake.chmod(0o755)
    env = env_for(tmp_path, port, SKILLS_GATE_RUN=str(fake))
    subprocess.run([str(GATE / "serve_ctl.sh"), "start", str(out)], env=env, timeout=60, check=True)
    try:
        subprocess.run([str(GATE / "task.sh"), "web", "cfg", "t-1", str(out)], env=env, timeout=120, check=True)
    finally:
        subprocess.run([str(GATE / "serve_ctl.sh"), "stop", str(out)], env=env, timeout=30)
    assert count.read_text().strip() == "2"
    assert "model_error mid-task" in (out / "watchdog.log").read_text()
    assert any((out / "invalid").iterdir())
    rows = score.rows_of(str(out))
    assert [(r.task, r.ok, r.invalid) for r in rows] == [("t-1", True, "")]


def test_score_marks_a_failed_run_with_an_ssh_reset_invalid(tmp_path):
    for task, ok in (("t-reset", False), ("t-pass", True)):
        d = tmp_path / "cfg" / task
        d.mkdir(parents=True)
        (d / "results.jsonl").write_text(json.dumps({"task_id": task, "success": ok, "tool_calls": 3}) + "\n")
        (tmp_path / "cfg" / f"{task}.log").write_text("Connection reset by 10.0.0.9 port 22\n")
    rows = {r.task: r for r in score.rows_of(str(tmp_path))}
    assert rows["t-reset"].invalid == "ssh connection reset"
    assert rows["t-pass"].invalid == "" and rows["t-pass"].ok  # a pass that survived a reset still counts


@ZSH
def test_a_task_whose_ssh_link_reset_is_set_aside_and_rerun_once(tmp_path):
    port, out = free_port(), tmp_path / "out"
    fake = tmp_path / "fake_bench.sh"
    count = tmp_path / "count"
    fake.write_text(textwrap.dedent(f'''\
        #!/bin/zsh
        DIR=$4; n=$(cat {count} 2>/dev/null || echo 0); echo $((n+1)) > {count}
        mkdir -p $DIR
        if [[ $n == 0 ]]; then OK=false; echo "Connection reset by 10.0.0.9 port 22"; else OK=true; fi
        echo "{{\\"task_id\\": \\"$3\\", \\"success\\": $OK, \\"tool_calls\\": 2}}" > $DIR/results.jsonl
    '''))
    fake.chmod(0o755)
    env = env_for(tmp_path, port, SKILLS_GATE_RUN=str(fake))
    subprocess.run([str(GATE / "serve_ctl.sh"), "start", str(out)], env=env, timeout=60, check=True)
    try:
        subprocess.run([str(GATE / "task.sh"), "web", "cfg", "t-1", str(out)], env=env, timeout=120, check=True)
    finally:
        subprocess.run([str(GATE / "serve_ctl.sh"), "stop", str(out)], env=env, timeout=30)
    assert count.read_text().strip() == "2"
    assert "ssh_reset mid-task" in (out / "watchdog.log").read_text()
    rows = score.rows_of(str(out))
    assert [(r.task, r.ok, r.invalid) for r in rows] == [("t-1", True, "")]
