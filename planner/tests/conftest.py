from __future__ import annotations

import os
import subprocess

import pytest

from planner_fakes import FAKE_SERVER, REPO, tiny_grounder_executable


@pytest.fixture
def fake_server_cmd() -> list[str]:
    return list(FAKE_SERVER)


@pytest.fixture(scope="session")
def fixture_base_url():
    """The Step 0 fixture server from tools/local_agent_bench.py, run by the root environment."""
    python = REPO / ".venv/bin/python"
    if not python.exists() or tiny_grounder_executable() is None:
        pytest.skip("root environment with tiny-grounder is not installed (run uv sync at the repo root)")
    code = (
        "import sys,time\n"
        "from tools.local_agent_bench import serve_fixtures\n"
        "with serve_fixtures() as base:\n"
        "    print(base, flush=True)\n"
        "    sys.stdin.read()\n"
    )
    proc = subprocess.Popen([str(python), "-c", code], cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONPATH": str(REPO)})
    base = proc.stdout.readline().strip()
    if not base.startswith("http"):
        proc.kill()
        pytest.skip("fixture server did not start")
    yield base
    proc.stdin.close()
    proc.wait(timeout=10)
