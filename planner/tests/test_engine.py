"""The engine daemon (grounder-voice serve): protocol v1 over the loopback WebSocket, with fake models and a fake
target. Nothing here opens a microphone, starts a model server or drives a computer."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import stat
import time
import sys
import wave
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

np = pytest.importorskip("numpy")
websockets = pytest.importorskip("websockets")

from grounder_planner.assistant.interrupts import INTERRUPT_HOOK  # noqa: E402
from grounder_planner.assistant.session import StepReport  # noqa: E402
from grounder_planner.assistant.steps import Step  # noqa: E402
from grounder_planner.engine import PROTOCOL, core, paths, progress, server  # noqa: E402
from grounder_planner.engine import setup as su  # noqa: E402
from grounder_planner.speech.listener import Listener, ListenConfig  # noqa: E402
from grounder_planner.speech.turn_models import TurnVerdict  # noqa: E402

SR = 16000


from grounder_planner.engine import services as _services  # noqa: E402

REAL_RUNNING = _services.running_llama_servers


@pytest.fixture(autouse=True)
def private_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("GROUNDER_VOICE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GROUNDER_VOICE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GROUNDER_VOICE_HOME", str(tmp_path / "state" / "session"))
    monkeypatch.delenv("GROUNDER_VOICE_SHELL", raising=False)
    from grounder_planner.engine import services

    # this machine's real llama-servers (the agents' E4B) are never found by a test
    monkeypatch.setattr(services, "running_llama_servers", lambda name, exclude=None: [])
    yield
    os.environ.pop("GROUNDER_VOICE_SHELL", None)


# ----------------------------------------------------------------------------- fakes

class FakeVAD:
    def reset(self) -> None: ...

    def prob(self, frame) -> float:
        return 0.9 if float(np.abs(frame).mean()) > 0.05 else 0.02


class FakeTurn:
    def predict(self, audio) -> TurnVerdict:
        return TurnVerdict(True, 0.9)


class FakeStream:
    def __init__(self, asr, on_partial) -> None:
        self.asr, self.on_partial, self.n, self.finish_ms = asr, on_partial, 0, None

    def feed(self, samples) -> None:
        self.n += 1
        if self.on_partial and self.n % 10 == 0:
            self.on_partial("open")

    def finish(self) -> str:
        self.finish_ms = 3.0
        return self.asr.text

    def abort(self) -> None: ...


class FakeASR:
    name = "fake"

    def __init__(self, text: str = "open notes") -> None:
        self.text = text

    def load(self) -> None: ...

    def set_context(self, names) -> None: ...

    def transcribe(self, audio) -> str:
        return self.text

    def open_stream(self, on_partial=None) -> FakeStream:
        return FakeStream(self, on_partial)


class FakeRunner:
    """Runs a two-step plan through the pause-point hook, as VoiceSession does."""

    def __init__(self, steps: list[Step] | None = None, result: dict | None = None, delay: float = 0.05) -> None:
        self.steps = steps or [Step("open", {"app": "Notes"}), Step("type", {"text": "buy milk"})]
        self.result = result or {"completed": True}
        self.delay = delay
        self.requests: list[str] = []
        self.connected = 0
        self.closed = 0
        self.args = SimpleNamespace(no_learn=False, config_overrides={})

    async def connect(self) -> float:
        self.connected += 1
        return 1.0

    async def close(self) -> None:
        self.closed += 1

    async def request(self, text: str) -> dict[str, Any]:
        self.requests.append(text)
        hook = INTERRUPT_HOOK.get()
        async def choose(*a, **k):
            return None

        async def candidates(want):
            return []

        session = SimpleNamespace(reports=[], request=text, goal=f"Goal: {text}", choose=choose, candidates=candidates,
                                  trace=SimpleNamespace(write=lambda *a, **k: None), memory=None)
        plan = list(self.steps)
        while True:
            got = await hook(session, plan, [], None) if hook else plan
            plan = got
            if not plan:
                break
            st = plan.pop(0)
            await asyncio.sleep(self.delay)
            session.reports.append(StepReport(st.record(), ok=True, verified=True, path="rule", evidence=f"did {st.type}"))
        return {"done_args": {"result": dict(self.result)}, "voice": {"steps": [asdict(r) for r in session.reports]}}


class FakeEngine(core.Engine):
    def __init__(self, runner: FakeRunner | None = None, asr_text: str = "open notes", **opts: Any) -> None:
        opts.setdefault("check_permissions", False)
        opts.setdefault("health_every_s", 3600)
        super().__init__(core.EngineOptions(**opts))
        self.fake_runner = runner or FakeRunner()
        self.asr_text = asr_text

    def setup(self) -> None:
        self.choice = SimpleNamespace(key="e4b")
        self.config_path = ""

    async def start_llm(self) -> str:
        return ""

    def make_asr(self) -> Any:
        return FakeASR(self.asr_text)

    def make_listener(self, asr: Any) -> Any:
        return Listener(asr, vad=FakeVAD(), turn=FakeTurn(), classify=self._classify, config=ListenConfig(partials=True),
                        text_complete=lambda t, acting: True)

    def make_runner(self) -> Any:
        return self.fake_runner


def clip(path: Path, seconds: float = 1.2) -> str:
    n = int(seconds * SR)
    x = (0.3 * np.sign(np.sin(np.arange(n)))).astype(np.float32)
    x = np.concatenate([np.zeros(SR // 4, dtype=np.float32), x, np.zeros(SR // 2, dtype=np.float32)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype("<i2").tobytes())
    return str(path)


class Client:
    def __init__(self, ws) -> None:
        self.ws = ws
        self.seen: list[dict[str, Any]] = []

    async def send(self, **cmd: Any) -> None:
        await self.ws.send(json.dumps(cmd))

    async def until(self, pred, timeout: float = 15.0) -> dict[str, Any]:
        async def go():
            while True:
                msg = json.loads(await self.ws.recv())
                self.seen.append(msg)
                if pred(msg):
                    return msg
        return await asyncio.wait_for(go(), timeout)

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.seen if m["type"] == kind]


async def running(engine: core.Engine):
    srv = server.EngineServer(engine)
    port = await srv.start()
    await engine.start()
    return srv, port


async def connect(srv: server.EngineServer, port: int, token: str | None = None, **kw):
    from websockets.asyncio.client import connect as ws_connect

    return await ws_connect(f"ws://127.0.0.1:{port}/", additional_headers={"Authorization": f"Bearer {token or srv.token}"}, **kw)


# ----------------------------------------------------------------------------- paths and the engine file

def test_engine_file_is_private_and_names_port_and_token(tmp_path):
    async def go():
        eng = FakeEngine()
        srv = server.EngineServer(eng)
        port = await srv.start()
        info = json.loads(paths.engine_file().read_text())
        assert info["port"] == port and info["token"] == srv.token and info["protocol"] == PROTOCOL
        assert info["pid"] == os.getpid() and len(srv.token) >= 32
        if sys.platform != "win32":
            assert stat.S_IMODE(paths.engine_file().stat().st_mode) == 0o600
        await srv.close()
        assert not paths.engine_file().exists()

    asyncio.run(go())


def test_state_dirs_per_os(monkeypatch, tmp_path):
    monkeypatch.delenv("GROUNDER_VOICE_STATE_DIR")
    monkeypatch.delenv("GROUNDER_VOICE_DATA_DIR")
    monkeypatch.setattr(paths, "_home", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert paths.engine_file() == tmp_path / "Library" / "Application Support" / "GrounderVoice" / "engine.json"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert paths.engine_file() == tmp_path / "Roaming" / "GrounderVoice" / "engine.json"
    assert paths.models_dir() == tmp_path / "Local" / "GrounderVoice" / "models"


# ----------------------------------------------------------------------------- auth

def test_connections_need_the_token_and_a_loopback_peer():
    from websockets.exceptions import InvalidStatus

    async def go():
        eng = FakeEngine()
        srv, port = await running(eng)
        try:
            with pytest.raises(InvalidStatus) as e:
                await connect(srv, port, token="wrong")
            assert e.value.response.status_code == 401
            from websockets.asyncio.client import connect as ws_connect

            with pytest.raises(InvalidStatus):
                await ws_connect(f"ws://127.0.0.1:{port}/")
            with pytest.raises(InvalidStatus) as e:
                await ws_connect(f"ws://127.0.0.1:{port}/?token={srv.token}", origin="http://evil.example")
            assert e.value.response.status_code == 403
            ws = await ws_connect(f"ws://127.0.0.1:{port}/?token={srv.token}")  # the query form works
            hello = json.loads(await ws.recv())
            assert hello["type"] == "hello" and hello["protocol"] == 1 and hello["engine_version"]
            await ws.close()
        finally:
            await eng.shutdown()
            await srv.close()

    asyncio.run(go())


def test_loopback_check():
    assert server.is_loopback("127.0.0.1") and server.is_loopback("::1") and server.is_loopback("::ffff:127.0.0.1")
    assert not server.is_loopback("192.168.1.5") and not server.is_loopback("") and not server.is_loopback(None)
    assert not server.is_loopback("10.0.0.1")


# ----------------------------------------------------------------------------- a whole spoken session

def test_full_spoken_session_listen_partial_turn_plan_steps_done(tmp_path):
    async def go():
        eng = FakeEngine(audio=[clip(tmp_path / "a.wav")])
        srv, port = await running(eng)
        c = Client(await connect(srv, port))
        try:
            hello = await c.until(lambda m: m["type"] == "hello")
            assert hello["protocol"] == 1
            await c.until(lambda m: m["type"] == "state" and m["phase"] == "idle")
            await c.send(type="listen", on=True)
            await c.until(lambda m: m["type"] == "state" and m["phase"] == "listening")
            done = await c.until(lambda m: m["type"] == "done", 20)
            assert done["verified"] is True and done["outcome"] == "done-verified", (done, c.seen)
            assert [m["phase"] for m in c.of("state")][-1:] != ["error"]
            phases = [m["phase"] for m in c.of("state")]
            for want in ("listening", "hearing", "thinking", "acting"):
                assert want in phases, (want, phases)
            assert c.of("partial") and c.of("turn")[0]["text"] == "open notes"
            plan = c.of("plan")[0]
            assert [s["label"] for s in plan["steps"]] == ["Open Notes", "Type 'buy milk'"]
            steps = [(m["id"], m["status"]) for m in c.of("step")]
            assert steps == [("s1", "running"), ("s1", "done"), ("s2", "running"), ("s2", "done")]
            assert c.of("step")[1]["evidence"] == "did open"
            assert c.of("level") and all(0 <= m["rms"] <= 1 for m in c.of("level"))
            assert eng.fake_runner.requests == ["open notes"]
            await c.send(type="listen", on=False)
            await c.until(lambda m: m["type"] == "state" and m["phase"] == "idle")
        finally:
            await c.ws.close()
            await eng.shutdown()
            await srv.close()

    asyncio.run(go())


def test_level_events_are_at_most_15_a_second():
    t = [0.0]
    got: list[float] = []
    from grounder_planner.engine.audio import LevelMeter

    m = LevelMeter(got.append, clock=lambda: t[0])
    for i in range(300):  # 300 frames of 32 ms = 9.6 s
        t[0] = i * 0.032
        m(np.full(512, 0.1, dtype=np.float32))
    assert 9.6 * 9 <= len(got) <= 9.6 * 15 + 1  # 32 ms frames: every third frame, ~10 Hz
    assert got[0] == pytest.approx(0.1, abs=1e-3)


# ----------------------------------------------------------------------------- typed requests and the rest

def run_engine(fn, **kw):
    async def go():
        eng = FakeEngine(**kw)
        srv, port = await running(eng)
        c = Client(await connect(srv, port))
        try:
            await c.until(lambda m: m["type"] == "state" and m["phase"] == "idle")
            await fn(eng, c)
        finally:
            await c.ws.close()
            await eng.shutdown()
            await srv.close()

    asyncio.run(go())


def test_text_request_reports_plan_steps_and_an_answer():
    async def fn(eng, c):
        await c.send(type="text", request="what's the weather in Lisbon")
        done = await c.until(lambda m: m["type"] == "done")
        assert done["answer"] == "18°C, sunny" and done["verified"] is True
        assert c.of("plan") and eng.fake_runner.requests == ["what's the weather in Lisbon"]
        assert done["rid"] == c.of("plan")[0]["rid"]

    run_engine(fn, runner=FakeRunner(result={"answered": "18°C, sunny"}))


def test_ask_then_answer_by_option():
    async def fn(eng, c):
        await c.send(type="text", request="open alerts settings")
        ask = await c.until(lambda m: m["type"] == "ask")
        assert ask["options"] == ["Yes", "No"] and ask["id"]
        await c.until(lambda m: m["type"] == "state" and m["phase"] == "asking")
        await c.send(type="answer", id="nope", option="Yes")
        err = await c.until(lambda m: m["type"] == "error")
        assert err["code"] == "unknown_ask"
        eng.fake_runner.result = {"completed": True}
        await c.send(type="answer", id=ask["id"], option="Yes")
        await c.until(lambda m: m["type"] == "done")
        assert eng.fake_runner.requests[-1] == "yes"

    run_engine(fn, runner=FakeRunner(result={"blocked": "I can't find 'alerts' here. Did you mean 'Notifications'?"}))


def test_ask_options_and_answer_text():
    assert core.ask_options("Which one do you mean: 'Sound' or 'Sound Effects'?") == ["Sound", "Sound Effects"]
    assert core.ask_options("Did you mean 'Notifications'?") == ["Yes", "No"]
    assert core.ask_options("What should the note say?") == []
    assert core.answer_text("", "Sound", None) == "I meant Sound"
    assert core.answer_text("", "No", None) == "no"
    assert core.answer_text("", None, " the second one ") == "the second one"


def test_stop_cancels_the_running_request_and_busy_is_an_error():
    async def fn(eng, c):
        await c.send(type="text", request="open notes")
        await c.until(lambda m: m["type"] == "step" and m["status"] == "running")
        await c.send(type="text", request="open safari")
        err = await c.until(lambda m: m["type"] == "error")
        assert err["code"] == "busy"
        await c.send(type="stop")
        done = await c.until(lambda m: m["type"] == "done")
        assert done["outcome"] == "stopped" and done["verified"] is False
        assert eng.fake_runner.closed >= 1  # the MCP session is reopened after a hard stop
        assert any(m["status"] == "skipped" for m in c.of("step"))

    run_engine(fn, runner=FakeRunner(delay=5.0))


def test_undo_reverses_toggles_else_unsupported():
    async def fn(eng, c):
        await c.send(type="undo")
        err = await c.until(lambda m: m["type"] == "error")
        assert err["code"] == "unsupported"
        await c.send(type="text", request="turn on dark mode")
        await c.until(lambda m: m["type"] == "done")
        await c.send(type="undo")
        await c.until(lambda m: m["type"] == "done" and m["rid"] == 2)
        assert eng.fake_runner.requests[-1] == "turn off dark mode"

    run_engine(fn, runner=FakeRunner(steps=[Step("toggle", {"setting": "dark mode", "on": True})]))


def test_settings_get_set_persist_and_validate():
    async def fn(eng, c):
        await c.send(type="settings", get=True)
        s = await c.until(lambda m: m["type"] == "settings")
        assert s["values"]["target"] == "mac-vm" and "win-vm" in s["options"]["target"]
        await c.send(type="settings", set={"target": "win-vm", "voice_replies": False})
        s = await c.until(lambda m: m["type"] == "settings" and m["values"]["target"] == "win-vm")
        assert json.loads((paths.state_dir() / "preferences.json").read_text())["target"] == "win-vm"
        await c.send(type="settings", set={"target": "local"})
        err = await c.until(lambda m: m["type"] == "error")
        assert err["code"] == "target_refused"
        await c.send(type="settings", set={"colour": "blue"})
        err = await c.until(lambda m: m["type"] == "error" and m["code"] == "bad_setting")
        await c.send(type="bogus")
        err = await c.until(lambda m: m["type"] == "error" and m["code"] == "bad_command")

    run_engine(fn, target="mac-vm", allow_local=False)


def test_shutdown_stops_the_engine():
    async def go():
        eng = FakeEngine()
        srv, port = await running(eng)
        c = Client(await connect(srv, port))
        await c.until(lambda m: m["type"] == "state" and m["phase"] == "idle")
        await c.send(type="shutdown")
        await asyncio.wait_for(eng.closed.wait(), 5)
        await asyncio.wait_for(srv.stopped.wait(), 5)
        await srv.close()

    asyncio.run(go())


def test_push_to_talk_turn_is_directed_even_when_the_rules_say_not_for_me(tmp_path):
    async def go():
        # "hmm nice weather" alone is not a request; held push-to-talk makes it one
        eng = FakeEngine(audio=[clip(tmp_path / "a.wav")], asr_text="nice weather today")
        srv, port = await running(eng)
        c = Client(await connect(srv, port))
        try:
            await c.until(lambda m: m["type"] == "state" and m["phase"] == "idle")
            await c.send(type="ptt", down=True)
            await asyncio.sleep(2.2)  # the clip plays
            await c.send(type="ptt", down=False)
            await c.until(lambda m: m["type"] == "done", 20)
            assert eng.fake_runner.requests and "weather" in eng.fake_runner.requests[0].lower()
        finally:
            await c.ws.close()
            await eng.shutdown()
            await srv.close()

    asyncio.run(go())


def test_local_target_uses_the_normal_mcp_launch(monkeypatch):
    from grounder_planner.engine import services

    monkeypatch.setenv("TINY_GROUNDER", "/opt/tg/bin/tiny-grounder")
    assert services.local_server_command("darwin") == ["/opt/tg/bin/tiny-grounder", *services.LOCAL_ARGS]
    monkeypatch.delenv("TINY_GROUNDER")
    monkeypatch.setattr(services.paths, "find_binary", lambda name, *a, **k: "/u/uvx" if name == "uvx" else "")
    assert services.local_server_command("darwin")[:2] == ["/u/uvx", f"tiny-grounder@{services.TINY_GROUNDER_VERSION}"]
    win = services.local_server_command("win32")
    assert win[:3] == ["/u/uvx", "--from", f"tiny-grounder[windows]=={services.TINY_GROUNDER_VERSION}"]
    eng = core.Engine(core.EngineOptions(target="local"))
    ns = eng.runner_args()  # builds the command; nothing is launched
    assert ns.server_argv[-3:] == services.LOCAL_ARGS and os.environ["GROUNDER_VOICE_SHELL"] == "local"
    eng2 = core.Engine(core.EngineOptions(target="local", allow_local=False))
    with pytest.raises(core.EngineError):
        eng2.runner_args()


# ----------------------------------------------------------------------------- progress

def test_progress_hook_replans_and_skips():
    got: list[tuple[str, dict]] = []
    hook = progress.ProgressHook(lambda kind, **f: got.append((kind, f)))
    session = SimpleNamespace(reports=[])
    a, b = Step("open", {"app": "Notes"}), Step("type", {"text": "x"})

    async def go():
        plan = await hook(session, [a, b], [], None)
        session.reports.append(StepReport(a.record(), ok=False, path="rule", error="no window"))
        c = Step("open", {"app": "TextEdit"})
        await hook(session, [c], [], None)  # a re-plan after the failure
        session.reports.append(StepReport(c.record(), ok=True, verified=True, path="rule", evidence="opened"))
        await hook(session, [], [], None)
        hook.finish()
        return plan

    asyncio.run(go())
    kinds = [(k, f.get("id"), f.get("status")) for k, f in got]
    assert kinds == [("plan", None, None), ("step", "s1", "running"), ("step", "s1", "failed"), ("step", "s2", "skipped"),
                     ("plan", None, None), ("step", "s3", "running"), ("step", "s3", "done")]
    assert got[2][1]["evidence"] == "no window"
    assert [s["id"] for s in got[4][1]["steps"]] == ["s1", "s3"]


def test_step_labels():
    assert progress.step_label(Step("toggle", {"setting": "dark mode", "on": False})) == "Turn off dark mode"
    assert progress.step_label(Step("go_to", {"url": "https://example.com"})) == "Go to https://example.com"
    assert progress.step_label({"type": "rename", "args": {"item": "a.txt", "name": "b.txt"}}) == "Rename a.txt → b.txt"


# ----------------------------------------------------------------------------- setup

def events():
    got: list[tuple] = []
    return got, (lambda item, status, progress=None, **d: got.append((item, status, progress, d)))


def test_ram_choice(monkeypatch, tmp_path):
    (tmp_path / "voice-v6-tinyasr.toml").write_text("")
    got, emit = events()
    monkeypatch.setenv("GROUNDER_VOICE_RAM_GB", "32")
    assert su.choose_model(emit, tmp_path).key == "e4b"
    monkeypatch.setenv("GROUNDER_VOICE_RAM_GB", "8")
    ch = su.choose_model(emit, tmp_path)
    assert ch.key == "e4b" and got[-1][1] == "warning"  # no E2B config: a warning, E4B anyway
    (tmp_path / "voice-v6-e2b.toml").write_text("")
    ch = su.choose_model(emit, tmp_path)
    assert ch.key == "e2b" and ch.model == su.E2B and got[-1][:2] == ("ram", "warning")


def test_shipped_e2b_config_pins_the_manifest_model():
    from grounder_planner.config import load_config

    cfg = load_config(paths.PLANNER_DIR / "configs" / "voice-v6-e2b.toml")
    assert cfg.model.file == su.E2B.rel and cfg.model.revision in su.E2B.url and cfg.model.sha256 == su.E2B.sha256
    e4b = load_config(paths.PLANNER_DIR / "configs" / "voice-v6-tinyasr.toml")
    assert e4b.model.file == su.E4B.rel and e4b.model.revision in su.E4B.url
    assert cfg.planner.voice_learn is False and cfg.speech.asr == "tinyasr"


def test_permissions_are_reported_never_prompted():
    got, emit = events()
    out = su.check_permissions(emit, "darwin", {"permission.microphone": lambda: "granted",
                                                "permission.accessibility": lambda: "denied",
                                                "permission.screen_recording": lambda: 1 / 0})
    assert out == {"permission.microphone": "granted", "permission.accessibility": "denied",
                   "permission.screen_recording": "unknown"}
    assert got[1][3]["guide"].startswith("System Settings")


def test_windows_microphone_registry():
    class Reg:
        HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "HKLM", "HKCU"

        def __init__(self, values):
            self.values = values

        def OpenKey(self, root, sub):
            if (root, sub.rsplit("\\", 1)[-1]) not in self.values:
                raise OSError
            reg = self

            class K:
                def __enter__(s):
                    return (root, sub.rsplit("\\", 1)[-1])

                def __exit__(s, *a):
                    return False
            return K()

        def QueryValueEx(self, k, name):
            return (self.values[k], 1)

    assert su.windows_microphone(Reg({("HKLM", "microphone"): "Allow", ("HKCU", "microphone"): "Allow",
                                      ("HKCU", "NonPackaged"): "Allow"})) == "granted"
    assert su.windows_microphone(Reg({("HKLM", "microphone"): "Allow", ("HKCU", "NonPackaged"): "Deny"})) == "denied"
    assert su.windows_microphone(Reg({})) == "unknown"


def serve_bytes(data: bytes, fail_after: int | None = None):
    import httpx

    class Broken(httpx.SyncByteStream):
        def __init__(self, body: bytes) -> None:
            self.body = body

        def __iter__(self):
            yield self.body
            raise httpx.ReadError("connection dropped")

    calls: dict[str, Any] = {"n": 0, "ranges": []}

    def handler(request):
        calls["n"] += 1
        rng = request.headers.get("range")
        calls["ranges"].append(rng)
        start = int(rng.split("=")[1].split("-")[0]) if rng else 0
        body = data[start:]
        headers = {"content-length": str(len(body))}
        if fail_after is not None and calls["n"] == 1:
            return httpx.Response(206 if rng else 200, headers=headers, stream=Broken(body[:fail_after]))
        return httpx.Response(206 if rng else 200, headers=headers, content=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


def test_download_resumes_and_checks_sha256(tmp_path, monkeypatch):
    monkeypatch.setattr(su.time, "sleep", lambda s: None)
    data = os.urandom(300_000)
    m = su.ModelFile("x", "https://example.invalid/x.bin", "x.bin", hashlib.sha256(data).hexdigest(), len(data))
    client, calls = serve_bytes(data, fail_after=100_000)
    got, emit = events()
    path = su.ensure_file(m, emit, tmp_path, client=client)
    assert path.read_bytes() == data
    assert calls["ranges"][0] is None and calls["ranges"][1] == "bytes=100000-"  # resumed from the part
    assert ("model.x", "ok") in [(g[0], g[1]) for g in got]
    # present and verified: no download
    client2, calls2 = serve_bytes(data)
    su.ensure_file(m, emit, tmp_path, client=client2)
    assert calls2["n"] == 0
    bad = su.ModelFile("y", "https://example.invalid/y.bin", "y.bin", "0" * 64)
    client3, _ = serve_bytes(data)
    with pytest.raises(su.SetupError):
        su.ensure_file(bad, emit, tmp_path, client=client3)
    assert not (tmp_path / "y.bin").exists() and not (tmp_path / "y.bin.part").exists()


def test_download_gz_checked_before_and_after_gunzip(tmp_path):
    raw = os.urandom(50_000)
    gz = gzip.compress(raw)
    m = su.ModelFile("g", "https://example.invalid/g.gz", "sub/g.tzf", hashlib.sha256(raw).hexdigest(),
                     gz_sha256=hashlib.sha256(gz).hexdigest())
    client, _ = serve_bytes(gz)
    got, emit = events()
    assert su.ensure_file(m, emit, tmp_path, client=client).read_bytes() == raw


def test_no_download_reports_missing(tmp_path):
    got, emit = events()
    m = su.ModelFile("z", "https://example.invalid/z", "z.bin", "0" * 64)
    with pytest.raises(su.SetupError):
        su.ensure_file(m, emit, tmp_path, download=False)
    assert got[-1][:2] == ("model.z", "missing")


def test_llama_reuse_needs_the_same_model(monkeypatch, tmp_path):
    from grounder_planner.engine import services

    async def fake_get(url, timeout=3.0):
        if url.endswith("/health"):
            return 200, {"status": "ok"}
        return 200, {"data": [{"id": "/x/gemma-4-E4B-it-Q4_K_M.gguf"}]}

    monkeypatch.setattr(services, "http_get_json", fake_get)
    cfg = SimpleNamespace(runtime=SimpleNamespace(ctx=1, gpu_layers=1, extra_args=[], slots=1))
    got, emit = events()
    svc = services.LlamaService(cfg, tmp_path / "gemma-4-E4B-it-Q4_K_M.gguf", emit, binary="/bin/false",
                                reuse_url="http://127.0.0.1:8091")
    assert asyncio.run(svc.start()) == "http://127.0.0.1:8091" and not svc.owned
    asyncio.run(svc.stop())  # never stops a server it didn't start
    other = services.LlamaService(cfg, tmp_path / "gemma-4-E2B-it-Q4_0.gguf", emit, binary="",
                                  reuse_url="http://127.0.0.1:8091")
    assert not asyncio.run(other.serves_model("http://127.0.0.1:8091"))


# ----------------------------------------------------------------------------- engine config (engine.toml)

def test_engine_config_catalog_is_the_shipped_default(monkeypatch, tmp_path):
    from grounder_planner.engine.engine_config import load_engine_config

    monkeypatch.setenv("GROUNDER_VOICE_STATE_DIR", str(tmp_path))  # no engine.toml there
    ec = load_engine_config()
    assert ec.default == "e4b" and ec.low_ram_model == "e2b" and ec.low_ram_gb == 16 and not ec.llm_url
    assert su.model_file("e4b", ec.models["e4b"]).sha256 == su.E4B.sha256 and su.E4B.size == 4977171584
    # the app's llama-server: 1 slot, 8192 ctx until the model-size numbers land
    over = ec.llama.overrides(["--spec-type", "ngram-map-k"])
    assert over["runtime.ctx"] == 8192 and over["runtime.slots"] == 1 and len(ec.sources) == 1
    assert over["runtime.extra_args"] == ["--spec-type", "ngram-map-k", "--cache-ram", "0", "-fa", "on",
                                          "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "--lazy-mode", "on"]


def test_engine_config_user_file_adds_a_model_and_llama_args(monkeypatch, tmp_path):
    from grounder_planner.config import load_config
    from grounder_planner.engine.engine_config import load_engine_config

    gguf = tmp_path / "models" / "gemma-small-q3.gguf"
    gguf.parent.mkdir()
    gguf.write_bytes(b"GGUF")
    (tmp_path / "engine.toml").write_text(f'''
model = "small"
llm_url = "http://10.0.0.5:8091/"
[llama]
ctx = 8192
slots = 2
add_args = ["--cache-type-k", "q8_0"]
[models.small]
path = "models/{gguf.name}"
config = "voice-v6-e2b.toml"
overrides = {{ "speech.threads" = 2 }}
[models.e2b]
size = 1
''')
    monkeypatch.setenv("GROUNDER_VOICE_STATE_DIR", str(tmp_path))
    ec = load_engine_config()
    assert ec.model == "small" and ec.llm_url == "http://10.0.0.5:8091" and ec.models["small"]["path"] == str(gguf)
    assert ec.models["e2b"]["size"] == 1 and ec.models["e2b"]["sha256"] == su.E2B.sha256  # merged field by field
    got, emit = events()
    ch = su.choose_model(emit, paths.PLANNER_DIR / "configs", engine_cfg=ec)
    assert ch.key == "small" and ch.config.name == "voice-v6-e2b.toml" and ch.overrides["speech.threads"] == 2
    assert su.ensure_file(ch.model, emit, tmp_path / "data") == gguf and got[-1][3]["pinned"] is False
    base = load_config(ch.config, ch.overrides)
    over = ec.llama.overrides(base.runtime.extra_args)
    assert over["runtime.ctx"] == 8192 and over["runtime.slots"] == 2
    assert over["runtime.extra_args"][:2] == ["--spec-type", "ngram-map-k"]  # kept, then appended
    assert over["runtime.extra_args"][-2:] == ["--cache-type-k", "q8_0"]  # the user's add_args replace the catalog's
    cfg = load_config(ch.config, {**ch.overrides, **over})
    assert cfg.runtime.ctx == 8192 and cfg.model.file == gguf.name and cfg.speech.threads == 2


def test_engine_config_rejects_bad_files(tmp_path):
    from grounder_planner.engine.engine_config import EngineConfigError, load_engine_config

    bad = {"typo.toml": 'modle = "e4b"\n', "unpinned.toml": '[models.x]\nurl = "https://h/x.gguf"\nfile = "x.gguf"\n',
           "unknown.toml": 'model = "nope"\n', "llama.toml": '[llama]\nctxx = 1\n'}
    for name, text in bad.items():
        (tmp_path / name).write_text(text)
        with pytest.raises(EngineConfigError):
            load_engine_config(tmp_path / name)
    with pytest.raises(EngineConfigError):
        load_engine_config(tmp_path / "missing.toml")  # named explicitly: must exist


def test_remote_llm_is_watched_never_started(monkeypatch):
    from grounder_planner.engine import services

    up = [True]

    async def fake_get(url, timeout=3.0):
        assert url.startswith("http://10.0.0.5:8091/")
        if url.endswith("/health"):
            return (200, {"status": "ok"}) if up[0] else (0, None)
        return 200, {"data": [{"id": "/m/gemma-4-E4B-it-Q4_K_M.gguf"}]}

    monkeypatch.setattr(services, "http_get_json", fake_get)
    cfg = SimpleNamespace(runtime=SimpleNamespace(ctx=1, gpu_layers=1, extra_args=[], slots=1))
    got, emit = events()
    svc = services.LlamaService(cfg, None, emit, binary="", remote_url="http://10.0.0.5:8091/")
    assert asyncio.run(svc.start()) == "http://10.0.0.5:8091" and not svc.owned and svc.proc is None
    assert got[-1][:2] == ("llm", "ok") and got[-1][3]["remote"] and got[-1][3]["served"] == ["gemma-4-E4B-it-Q4_K_M.gguf"]
    up[0] = False
    assert asyncio.run(svc.check()) is False and svc.proc is None and svc.restarts == []  # no restart, no spawn
    assert got[-1][:2] == ("llm", "failed")


def test_engine_setup_with_remote_llm_downloads_no_gguf(monkeypatch, tmp_path):
    seen: dict[str, Any] = {}

    def fake_ensure(choice, emit, root=None, download=True, client=None, llm=True):
        seen["llm"] = llm
        return su.Models(None, tmp_path, tmp_path / "s.onnx", tmp_path / "t.onnx")

    monkeypatch.setattr(su, "ensure_models", fake_ensure)
    monkeypatch.setenv("GROUNDER_VOICE_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GROUNDER_VOICE_RAM_GB", "8")
    (tmp_path / "engine.toml").write_text('llm_url = "http://10.0.0.5:8091"\n[llama]\nctx = 4096\n')
    eng = core.Engine(core.EngineOptions(check_permissions=False))
    events_out: list[dict] = []
    eng.add_sink(events_out.append)
    eng.setup()
    # 8 GB here, but the model runs elsewhere: the default (E4B) config, not the low-RAM one
    assert seen["llm"] is False and eng.llm_url == "http://10.0.0.5:8091" and eng.choice.key == "e4b"
    assert eng.overrides["runtime.ctx"] == 4096 and eng.overrides["model.file"] == su.E4B.rel
    eng.base_url = eng.llm_url
    assert eng.config_overrides()["runtime.base_url"] == "http://10.0.0.5:8091"
    assert eng.load_cfg().runtime.ctx == 4096
    eng2 = core.Engine(core.EngineOptions(check_permissions=False, model="e4b", llm_url="http://h:1"))
    eng2.setup()
    assert eng2.choice.key == "e4b" and eng2.llm_url == "http://h:1"  # flags win over the file


def test_find_binary_takes_the_bundles_triple_whatever_the_arch(monkeypatch, tmp_path):
    # an x64 build emulated on ARM64 Windows (or any arch mismatch): the one suffixed binary in the bundle is used
    (tmp_path / "tinyasr-helper-x86_64-pc-windows-msvc.exe").write_bytes(b"MZ")
    monkeypatch.setenv("GROUNDER_VOICE_BIN_DIR", str(tmp_path))
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setattr(paths, "target_triple", lambda: "aarch64-pc-windows-msvc")
    monkeypatch.setattr(paths.shutil, "which", lambda name: None)
    assert paths.find_binary("tinyasr-helper").endswith("tinyasr-helper-x86_64-pc-windows-msvc.exe")
    assert paths.find_binary("llama-server") == ""


def test_a_speech_backend_exit_is_a_startup_error_not_a_dead_daemon():
    class NoHelper(FakeEngine):
        def make_asr(self):
            raise SystemExit("speech unavailable: tinyasr-helper not built")

    async def go():
        eng = NoHelper()
        srv, port = await running(eng)
        c = Client(await connect(srv, port))
        try:
            st = await c.until(lambda m: m["type"] == "state" and m["phase"] == "error")  # replayed on connect
            assert "tinyasr-helper" in st["detail"] and eng.phase == "error"
            await c.send(type="text", request="open notes")  # still answering
            err = await c.until(lambda m: m["type"] == "error")
            assert err["code"] in ("not_ready", "unavailable")
        finally:
            await c.ws.close()
            await eng.shutdown()
            await srv.close()

    asyncio.run(go())


# ----------------------------------------------------------------------------- done.summary: user-facing sentences

def rec(*steps, result=None, ok=True, error="", evidence="front window 'Untitled - Notepad' (uia-1050430)"):
    reports = [{"step": {"type": t, "args": a}, "ok": ok, "verified": ok, "path": "rule", "evidence": evidence,
                "error": error} for t, a in steps]
    return {"done_args": {"result": result if result is not None else {"completed": True}},
            "voice": {"steps": reports}}


REF_LIKE = ("uia-", "ax-", "web-", ":r", "ref=")


@pytest.mark.parametrize("steps,want", [
    ([("open", {"app": "Notepad"})], "Opened Notepad."),
    ([("open", {"url": "https://www.bbc.co.uk/news"})], "Opened bbc.co.uk."),
    ([("quit", {"app": "Calculator"})], "Quit Calculator."),
    ([("toggle", {"setting": "clipboard history", "on": True})], "Turned on clipboard history."),
    ([("toggle", {"setting": "dark mode", "on": False})], "Turned off dark mode."),
    ([("set_value", {"control": "volume", "value": 30, "unit": "%"})], "Set volume to 30%."),
    ([("set_value", {"control": "volume", "mute": True})], "Muted the sound."),
    ([("open", {"app": "Notepad"}), ("type", {"text": "buy milk"})], "Opened Notepad and typed 'buy milk'."),
    ([("go_to", {"place": "youtube"}), ("search", {"query": "lofi"}), ("click", {"target": "first result"})],
     "Went to youtube, searched for 'lofi' and clicked first result."),
    ([("rename", {"item": "a.txt", "new_name": "b.txt"})], "Renamed a.txt to b.txt."),
    ([("new_folder", {"name": "Taxes"})], "Made the folder Taxes."),
    ([("open_folder", {"folder": "Documents"})], "Opened Documents."),
    ([("screenshot", {})], "Took a screenshot."),
    ([("save_as", {"path": "notes.txt"})], "Saved it as notes.txt."),
    ([("add_reminder", {"text": "call mom"})], "Added the reminder 'call mom'."),
])
def test_summary_says_what_the_steps_did(steps, want):
    from grounder_planner.engine.summary import user_summary

    got = user_summary("done-verified", "front window 'Untitled - Notepad' (uia-1050430)", rec(*steps), "x")
    assert got == want and not any(r in got for r in REF_LIKE)


def test_summary_answers_blocks_and_the_rest():
    from grounder_planner.engine.summary import clean, user_summary

    weather = rec(("read", {"question": "weather"}), result={"answered": "14°C"})
    assert user_summary("done-verified", "14°C", weather, "what's the weather in Lisbon") == "It's 14°C in Lisbon."
    assert user_summary("done-verified", "x", rec(result={"answered": "Paris is the capital (web-1:r2:n5)"}),
                        "what is the capital of France") == "Paris is the capital."
    blocked = rec(("go_to", {"place": "example.com"}), ("click", {"target": "the search box"}), ok=False,
                  error="not found: no control matches", result={"blocked": "click: no match for 'search box' (web-1:r3:n9)"})
    blocked["voice"]["steps"][0]["ok"] = True
    assert user_summary("blocked", "click ... (web-1:r3:n9)", blocked, "search example.com") == "Couldn't find the search box."
    assert user_summary("blocked", "", rec(result={"not_found": "the search box on that page"})) \
        == "Couldn't find the search box on that page."
    assert user_summary("blocked", "", rec(("open", {"app": "Paint"}), ok=False, error="timeout",
                                           result={"blocked": "x"})) == "Couldn't open Paint."
    assert user_summary("blocked", "", rec(result={"blocked": "Notes has no New Note button (ax-notes:r4:n2)"})) \
        == "Notes has no New Note button."
    assert user_summary("done-unverified", "", rec(("open", {"app": "Notepad"}))) \
        == "Opened Notepad, but I couldn't confirm it worked."
    assert user_summary("stopped", "Stopped.", {}) == "Stopped."
    assert user_summary("error", "RuntimeError: MCP closed (uia-1)", {}) == "Something went wrong. Please try again."
    assert user_summary("blocked", "stopped (wall): no result", {}) == "I couldn't do that."
    assert user_summary("asked", "Which one do you mean: 'Save' or 'Save as' (uia-55)?", {}) \
        == "Which one do you mean: 'Save' or 'Save as'?"
    assert clean("front window 'Untitled - Notepad' (uia-1050430)") == "front window 'Untitled - Notepad'"
    assert clean("done ax-calculator:r3:n12 and ref=web-1:r2:n5") == "done and"


def test_done_event_has_a_user_summary_and_raw_evidence():
    class NotepadRunner(FakeRunner):
        async def request(self, text):
            rec_ = await super().request(text)
            for r in rec_["voice"]["steps"]:
                r["evidence"] = "front window 'Untitled - Notepad' (uia-1050430)"
            return rec_

    async def fn(eng, c):
        await c.send(type="text", request="open notepad")
        done = await c.until(lambda m: m["type"] == "done")
        assert done["summary"] == "Opened Notepad." and done["outcome"] == "done-verified"
        assert done["evidence"] == "front window 'Untitled - Notepad' (uia-1050430)"
        assert all(not any(r in s["label"] for r in REF_LIKE) for s in c.of("plan")[0]["steps"])

    run_engine(fn, runner=NotepadRunner(steps=[Step("open", {"app": "Notepad"})]))


# ----------------------------------------------------------------------------- the user's Jan 1 session: fixes

def test_debug_log_records_listener_verdicts_drops_and_requests(tmp_path):
    from grounder_planner.engine import debuglog
    from grounder_planner.speech.listener import ListenEvent

    async def fn(eng, c):
        eng.listen_on = True
        for ev in (ListenEvent("speech_started", 0.0, "", 1.0, {"engaged": False}),
                   ListenEvent("partial", 0.0, "open", 1.5),
                   ListenEvent("turn_committed", 0.0, "open notes", 2.0, {"why": "complete", "probability": 0.93}),
                   ListenEvent("ignored", 0.0, "", 2.1, {"reason": "too short", "speech_s": 0.1}),
                   ListenEvent("ignored", 0.0, "", 2.2, {"reason": "no words"}),
                   ListenEvent("ignored", 0.0, "", 2.3, {"reason": "background talk",
                                                         "verdict": SimpleNamespace(kind="other", source="model",
                                                                                    reason="background talk", ms=12)})):
            await eng.on_listen_event(ev)
        eng.listen_on = False
        await eng.on_listen_event(ListenEvent("request", 0.0, "open notes", 3.0, {"heard": "open notes"}))
        await c.send(type="text", request="open notes")
        await c.until(lambda m: m["type"] == "done")

    run_engine(fn)
    files = list(debuglog.sessions_dir().glob("session-*.jsonl"))
    recs = [json.loads(line) for f in files for line in f.read_text().splitlines()]
    listen = [r for r in recs if r["kind"] == "listen"]
    assert [r["ev"] for r in listen][:6] == ["speech_started", "partial", "turn_committed", "ignored", "ignored", "ignored"]
    assert listen[2]["text"] == "open notes" and listen[2]["probability"] == 0.93 and listen[2]["why"] == "complete"
    assert [r["reason"] for r in listen if r["ev"] == "ignored"] == ["too short", "no words", "background"]
    assert any(r["ev"] == "dropped" and r["reason"] == "not listening" for r in listen)
    kinds = {r["kind"] for r in recs}
    assert {"engine_start", "command", "request", "outcome", "event"} <= kinds
    out = next(r for r in recs if r["kind"] == "outcome")
    assert out["status"] == "done-verified" and [s["type"] for s in out["steps"]] == ["open", "type"]
    assert not any(r.get("type") == "level" for r in recs)


def test_debug_log_rotates_prunes_and_the_report_zip_has_no_token(tmp_path):
    import zipfile

    from grounder_planner.engine import debuglog

    root = debuglog.sessions_dir()
    root.mkdir(parents=True, exist_ok=True)
    old = root / "session-20261201-000000-1.jsonl"
    old.write_text("{}\n")
    os.utime(old, (time.time() - 8 * 86400,) * 2)
    log = debuglog.DebugLog(max_bytes=400, max_parts=2)
    assert not old.exists()  # older than 7 days
    for i in range(40):
        log.write("listen", ev="partial", text=f"words {i}" * 3)
    parts = sorted(p.name for p in root.glob(f"{log.name}*.jsonl"))
    assert parts == [f"{log.name}.1.jsonl", f"{log.name}.2.jsonl", f"{log.name}.jsonl"]
    paths.write_private_json(paths.engine_file(), {"token": "secret-token"})
    (paths.state_dir() / "preferences.json").write_text("{}")
    z = zipfile.ZipFile(debuglog.make_report())
    names = z.namelist()
    assert any(n.startswith("sessions/") for n in names) and "preferences.json" in names
    assert not any("engine.json" in n for n in names)
    assert all(b"secret-token" not in z.read(n) for n in names)


def test_report_command_makes_a_local_zip():
    async def fn(eng, c):
        await c.send(type="report")
        msg = await c.until(lambda m: m["type"] == "report")
        assert msg["path"].endswith(".zip") and Path(msg["path"]).is_file() and msg["bytes"] > 0

    run_engine(fn)


def test_a_released_ptt_turn_is_directed_however_slow_the_classifier():
    async def fn(eng, c):
        slow = SimpleNamespace(classify=lambda *a: SimpleNamespace(kind="other", text="", source="model",
                                                                   reason="not directed", ms=9000))
        eng.classifier = slow
        eng.ptt_turn = time.monotonic() + 30.0  # as the ptt release sets it
        eng.ptt_until = 0.0  # the old 6 s window is long gone by the time the classifier answers
        v = eng._classify("open safari", False, False, "")
        assert v.kind == "request" and v.source == "ptt"
        assert eng._classify("open safari", False, False, "").kind == "other"  # only that one turn

    run_engine(fn)


@pytest.mark.parametrize("text,platform,want", [
    ("open safari", "windows", ("open", {"app": "Microsoft Edge", "instead_of": "Safari", "os": "Windows"})),
    ("open finder", "windows", ("open", {"app": "File Explorer"})),  # an alias both ways already
    ("open notes", "windows", ("open", {"app": "Notepad", "instead_of": "Notes", "os": "Windows"})),
    ("open textedit", "windows", ("open", {"app": "Notepad", "instead_of": "TextEdit", "os": "Windows"})),
    ("open notepad", "macos", ("open", {"app": "TextEdit", "instead_of": "Notepad", "os": "macOS"})),
    ("open file explorer", "macos", ("open", {"app": "Finder"})),
    ("open edge", "macos", ("open", {"app": "Safari", "instead_of": "Microsoft Edge", "os": "macOS"})),
    ("open facetime", "windows", ("unavailable", {"app": "FaceTime", "os": "Windows"})),
    ("open safari", "macos", ("open", {"app": "Safari"})),
    ("open notepad", "windows", ("open", {"app": "Notepad"})),
    ("quit safari", "windows", ("quit", {"app": "Microsoft Edge", "instead_of": "Safari", "os": "Windows"})),
])
def test_apps_map_to_the_targets_equivalent(text, platform, want):
    from grounder_planner.assistant.steps import compile_request

    steps, _ = compile_request(text, platform)
    assert [(s.type, s.args) for s in steps] == [want]


def test_equivalent_and_unavailable_apps_in_user_words():
    from grounder_planner.engine.summary import user_summary

    swapped = rec(("open", {"app": "Microsoft Edge", "instead_of": "Safari", "os": "Windows"}))
    assert user_summary("done-verified", "x", swapped) == "Safari isn't on Windows, so I opened Microsoft Edge."
    gone = rec(("unavailable", {"app": "FaceTime", "os": "Windows"}), ok=False, result={"blocked": "x"})
    assert user_summary("blocked", "x", gone) == "FaceTime isn't on Windows."
    assert progress.step_label(Step("open", {"app": "Microsoft Edge", "instead_of": "Safari"})) == "Open Microsoft Edge"


def test_an_unavailable_app_ends_the_session_at_once():
    from grounder_planner.assistant.session import VoiceSession

    rep = StepReport({"type": "unavailable"})
    asyncio.run(VoiceSession.do_unavailable(None, Step("unavailable", {"app": "FaceTime", "os": "Windows"}), rep))
    assert rep.ok is False and rep.error == "FaceTime isn't on Windows"


def test_no_progress_says_still_loading_then_stops_with_the_reason():
    slow = FakeRunner(steps=[Step("open", {"url": "youtube.com/results?search_query=lofi", "site": "youtube"})], delay=30)

    async def fn(eng, c):
        await c.send(type="text", request="open youtube and search for lofi")
        still = await c.until(lambda m: m["type"] == "state" and str(m.get("detail", "")).startswith("Still"))
        assert still["detail"] == "Still loading YouTube…"
        done = await c.until(lambda m: m["type"] == "done", timeout=10)
        assert done["outcome"] == "blocked" and done["summary"] == "YouTube didn't load within 2 seconds, so I stopped."
        assert done["evidence"].startswith("no progress for 2 s at Open")
        assert eng.fake_runner.closed >= 1  # the MCP stream is reopened next time

    run_engine(fn, runner=slow, slow_after_s=0.5, give_up_after_s=2.0)


def test_verified_steps_keep_the_request_going_past_the_limit():
    steady = FakeRunner(steps=[Step("type", {"text": str(i)}) for i in range(6)], delay=0.5)

    async def fn(eng, c):
        await c.send(type="text", request="type six things")
        done = await c.until(lambda m: m["type"] == "done", timeout=15)
        assert done["outcome"] == "done-verified"  # 3 s in all, but never 1.5 s without progress

    run_engine(fn, runner=steady, slow_after_s=1.0, give_up_after_s=1.5)


class RelayRunner(FakeRunner):
    """A VM relay: connected means it holds the VM lock (tools/vm_mcp.py holds it for its process's life)."""

    def __init__(self, lock: Path, **kw: Any) -> None:
        super().__init__(**kw)
        self.lock, self.client = lock, None
        self.held_during: list[bool] = []
        self.strict, self.opened_in = False, None

    async def connect(self) -> float:
        self.lock.mkdir()
        (self.lock / "owner").write_text(f"t3/voice-v0 voice 2027-01-01 18:29:26 pid={os.getpid()}\n")
        self.client = object()
        self.opened_in = asyncio.current_task()
        return await super().connect()

    async def close(self) -> None:
        if self.strict and self.client is not None and asyncio.current_task() is not self.opened_in:
            # the MCP client's anyio scopes: closed from another task, the close cancels the caller
            raise asyncio.CancelledError("closed from another task")
        if self.client is not None:
            (self.lock / "owner").unlink()
            self.lock.rmdir()
        self.client = None
        await super().close()

    async def request(self, text: str) -> dict[str, Any]:
        self.held_during.append(self.lock.exists())
        return await super().request(text)


def vm_lock(monkeypatch, tmp_path) -> Path:
    from grounder_planner.engine import vmlock

    lock = tmp_path / "tg-winvm.lock"
    monkeypatch.setattr(vmlock, "VM_LOCKS", {"win-vm": lock, "mac-vm": tmp_path / "tg-macvm.lock"})
    return lock


def test_vm_targets_hold_the_vm_lock_for_one_request(monkeypatch, tmp_path):
    lock = vm_lock(monkeypatch, tmp_path)
    relay = RelayRunner(lock)

    async def fn(eng, c):
        eng.settings.target = "win-vm"
        await relay.close()  # the start-up connection was made as the local target
        relay.connected, relay.strict = 0, True
        for text in ("open notes", "open calculator"):
            await c.send(type="text", request=text)
            await c.until(lambda m: m["type"] == "done")
            await asyncio.sleep(0.05)
            assert not lock.exists()  # released at done: other sessions' VM runs get their turn
        assert relay.held_during == [True, True] and relay.connected == 2
        relay.delay = 5.0
        await c.send(type="text", request="open notes")
        await c.until(lambda m: m["type"] == "state" and m["phase"] == "acting")
        assert lock.exists()
        await c.send(type="stop")
        await c.until(lambda m: m["type"] == "done")
        await asyncio.sleep(0.05)
        assert not lock.exists()  # a stop frees it too

    run_engine(fn, runner=relay)


def test_vm_lock_holder_treats_dead_and_invalid_pids_as_free(monkeypatch, tmp_path):
    import subprocess

    from grounder_planner.engine import vmlock

    lock = vm_lock(monkeypatch, tmp_path)
    lock.mkdir()
    owner = lock / "owner"
    owner.write_text(f"this session 2027-01-01 18:29:26 pid={os.getpid()}\n")
    assert vmlock.vm_lock_holder("win-vm") == "this session"
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    for pid in (dead.pid, 0, 2**40, 2**64):
        owner.write_text(f"another session 2027-01-01 18:29:26 pid={pid}\n")
        assert vmlock.vm_lock_holder("win-vm") is None
    owner.write_text("older writer 2027-01-01 18:29:26\n")
    assert vmlock.vm_lock_holder("win-vm") == "older writer"


def test_a_busy_test_vm_is_said_not_waited_on_silently(monkeypatch, tmp_path):
    from grounder_planner.engine import vmlock

    lock = vm_lock(monkeypatch, tmp_path)
    relay = RelayRunner(lock)

    async def fn(eng, c):
        eng.settings.target = "win-vm"
        await relay.close()  # the start-up connection was made as the local target
        relay.connected, relay.strict = 0, True
        lock.mkdir()
        (lock / "owner").write_text(f"t3/voice-model-size 2027-01-01 18:29:26 pid={os.getpid()}\n")
        assert vmlock.vm_lock_holder("win-vm") == "t3/voice-model-size"
        await c.send(type="text", request="open notes")
        busy = await c.until(lambda m: m["type"] == "state" and m.get("detail") == "The test VM is busy")
        assert busy["phase"] == "thinking"
        done = await c.until(lambda m: m["type"] == "done", timeout=5)
        assert done["outcome"] == "blocked" and done["summary"].startswith("The test VM is busy")
        assert "t3/voice-model-size" in done["evidence"] and relay.connected == 0 and relay.requests == []
        (lock / "owner").write_text("t3/voice-model-size 2027-01-01 18:29:26 pid=999999\n")  # its holder died
        assert vmlock.vm_lock_holder("win-vm") is None
        (lock / "owner").unlink()
        lock.rmdir()
        await c.send(type="text", request="open notes")
        done = await c.until(lambda m: m["type"] == "done")
        assert done["outcome"].startswith("done") and relay.connected == 1 and not lock.exists()

    run_engine(fn, runner=relay, vm_lock_wait_s=0.6)


def test_the_local_target_never_reads_a_vm_lock(monkeypatch, tmp_path):
    from grounder_planner.engine import vmlock

    vm_lock(monkeypatch, tmp_path)
    monkeypatch.setattr(core, "vm_lock_holder", lambda t: pytest.fail("the product never reads a VM lock"))

    async def fn(eng, c):
        assert eng.settings.target == "local"
        await c.send(type="text", request="open notes")
        done = await c.until(lambda m: m["type"] == "done")
        assert done["outcome"].startswith("done")

    run_engine(fn)


def ec_never_reuse() -> list[int]:
    from grounder_planner.engine.engine_config import load_engine_config

    return load_engine_config(None).llama.never_reuse_ports


def test_one_model_server_reuses_a_running_one_or_refuses_a_second(monkeypatch, tmp_path):
    import psutil

    from grounder_planner.engine import services

    gguf = tmp_path / "gemma-4-E4B-it-Q4_K_M.gguf"
    gguf.write_bytes(b"x" * 10)
    procs = [SimpleNamespace(info={"pid": 41, "name": "llama-server",
                                   "cmdline": ["/opt/homebrew/bin/llama-server", "-m", str(gguf), "--port", "8091"]}),
             SimpleNamespace(info={"pid": 42, "name": "llama-server",
                                   "cmdline": ["llama-server", "-m", "/x/other.gguf", "--port", "9000"]}),
             SimpleNamespace(info={"pid": 43, "name": "python", "cmdline": ["python", "x.py"]})]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter(procs))
    monkeypatch.setattr(services, "running_llama_servers", REAL_RUNNING)
    fresh = services
    assert fresh.running_llama_servers(gguf.name) == [(41, "http://127.0.0.1:8091")]

    healthy = [True]

    async def fake_get(url, timeout=3.0):
        if not healthy[0]:
            return 0, None
        if url.endswith("/health"):
            return 200, {"status": "ok"}
        return 200, {"data": [{"id": str(gguf)}]}

    monkeypatch.setattr(fresh, "http_get_json", fake_get)
    cfg = SimpleNamespace(runtime=SimpleNamespace(ctx=8192, gpu_layers=99, extra_args=[], slots=1))
    got, emit = events()
    svc = fresh.LlamaService(cfg, gguf, emit, binary="/bin/false")
    assert asyncio.run(svc.start()) == "http://127.0.0.1:8091" and not svc.owned
    assert "pid 41" in got[-1][3]["detail"]
    monkeypatch.setenv("GROUNDER_VOICE_STATE_DIR", str(tmp_path))  # the catalog alone, no user engine.toml
    assert ec_never_reuse() == [8092]  # the catalog's opt-out: the model-size work's benchmark server
    shy = fresh.LlamaService(cfg, gguf, emit, binary="/bin/false", never_reuse_ports=[8091])
    spawned: list = []

    async def fake_spawn():
        spawned.append(1)
        shy.base_url = "http://127.0.0.1:1"

    monkeypatch.setattr(shy, "_spawn", fake_spawn)
    asyncio.run(shy.start())
    assert spawned and shy.base_url != "http://127.0.0.1:8091"  # never reused though it runs the model
    healthy[0] = False  # there, but not answering: with too little memory, no second E4B
    monkeypatch.setenv("GROUNDER_VOICE_AVAILABLE_GB", "0.5")
    svc2 = fresh.LlamaService(cfg, gguf, emit, binary="/bin/false")
    with pytest.raises(RuntimeError, match="second model server"):
        asyncio.run(svc2.start())
    assert svc2.proc is None and got[-1][:2] == ("llm", "failed")
