"""Offline accounting and deployment regressions for the shared desktop proxy."""
import asyncio
import json
import re
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from mcp import types
from mcp.shared.exceptions import McpError

from demo.macapps import vm
from demo.macapps.proxy import BenchLog, DesktopProxy, RESULT_LOG_CHARS, structured_failure, text_result


def receipt(data=None, *, error=None, kind="act"):
    out = {"surface": "ax-1", "revision": 1}
    if error is not None:
        out["error"] = {"code": error, "detail": "private detail"}
    else:
        out.update(kind=kind, data=data or {})
    return out


@pytest.mark.parametrize("payload, expected", [
    (receipt(error="not_actionable"), (True, False)),
    (receipt(error="timeout"), (True, True)),
    (receipt({"status": "stopped", "steps": [{"error": {"code": "wrong_surface"}}]}), (True, False)),
    (receipt({"steps": [{"error": {"code": "timeout"}}]}), (True, True)),
    (receipt({"then": {"error": {"code": "timeout"}}}), (True, True)),
    (receipt({"steps": [{"action": "wait", "wait_timeout": True}]}), (True, True)),
    (receipt({"matched": False, "timeout": True}, kind="wait_for"), (True, True)),
    (receipt({"status": "partial", "partial": True}), (False, False)),
    (receipt({"steps": [{"status": "settled", "readback": {"value": {"error": {"code": "timeout"}}}}]}), (False, False)),
    (receipt({"rows": [{"error": {"code": "timeout"}}]}, kind="read_rows"), (False, False)),
    (receipt({"timeout": True, "error": {"code": "timeout"}}, kind="snapshot"), (False, False)),
    ({"error": {"code": "timeout"}}, (False, False)),
    ({"surface": "ax-1", "revision": True, "error": {"code": "timeout"}}, (False, False)),
])
def test_structured_failures_only_inspect_protocol_slots(payload, expected):
    result = text_result(json.dumps(payload))
    assert structured_failure(result, "tiny-grounder") == expected
    assert structured_failure(result, "cua-driver") == (False, False)
    assert structured_failure(types.CallToolResult(content=[], structuredContent=payload), "tiny-grounder") == expected


def test_plain_text_and_later_document_blocks_are_not_errors():
    for text in ("timeout: error", "not json", '"error"', "null", "[]"):
        assert structured_failure(text_result(text), "tiny-grounder") == (False, False)
    result = types.CallToolResult(content=[
        types.TextContent(type="text", text=json.dumps(receipt())),
        types.TextContent(type="text", text=json.dumps(receipt(error="timeout"))),
    ])
    assert structured_failure(result, "tiny-grounder") == (False, False)


def test_proxy_counts_full_receipt_once_preserving_wire_and_transport_flag(tmp_path):
    payload = receipt({"padding": "x" * (RESULT_LOG_CHARS + 10), "steps": [{"error": {"code": "timeout"}}]})
    result = types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(payload))],
                                  structuredContent=payload, isError=False)

    class Child:
        async def call_tool(self, name, args):
            return result

    log = BenchLog(tmp_path / "calls.jsonl", "task", "goal", "tiny-grounder", 10)
    proxy = DesktopProxy(Child(), log, [re.compile("shell")])
    proxy.allowed = {"act"}
    returned = asyncio.run(proxy.call("act", {}))
    assert returned is result
    assert returned.isError is False
    assert log.errors == log.structured_errors == log.timeouts == 1
    assert log.transport_errors == log.policy_blocks == 0
    asyncio.run(proxy.call("shell", {}))
    assert log.errors == 2
    assert log.policy_blocks == log.transport_errors == 1
    assert log.structured_errors == 1
    # A transport flag and structured failure in the same response count as one failed call.
    proxy.record("act", {}, result.model_copy(update={"isError": True}), 1)
    assert log.errors == 3
    assert log.transport_errors == log.structured_errors == 2
    log.finish("test")
    events = [json.loads(line) for line in log.path.read_text().splitlines()]
    call = events[0]
    assert call["is_error"] is False and call["structured_error"] is True and call["timeout"] is True
    assert len(call["result"]) == RESULT_LOG_CHARS
    assert "private detail" not in json.dumps(call)
    assert events[1]["policy_blocked"] is True and events[1]["structured_error"] is False
    assert events[-1]["structured_errors"] == 2


@pytest.mark.parametrize("error,expected", [
    (TimeoutError(), 1),
    (McpError(types.ErrorData(code=408, message="Request timed out")), 1),
    (McpError(types.ErrorData(code=500, message="other failure")), 0),
])
def test_proxy_counts_transport_timeout(tmp_path, error, expected):
    class Child:
        async def call_tool(self, name, args):
            raise error

    log = BenchLog(tmp_path / "calls.jsonl", "task", "goal", "other", 10)
    proxy = DesktopProxy(Child(), log, [])
    proxy.allowed = {"act"}
    result = asyncio.run(proxy.call("act", {}))
    assert result.isError is True
    assert log.errors == log.transport_errors == 1
    assert log.timeouts == expected
    assert log.structured_errors == 0
    log.finish("test")


@pytest.mark.parametrize("rename_fails", [False, True])
def test_deploy_uploads_helpers_beside_target_then_renames(tmp_path, monkeypatch, rename_fails):
    release = tmp_path / "grounder/extract/macos/.build/release"
    release.mkdir(parents=True)
    for name in ("axdump", "mouseclick", "ocrlines"):
        (release / name).write_bytes(b"mock executable")
    monkeypatch.setattr(vm, "REPO", tmp_path)
    monkeypatch.setattr(vm, "source_tar_bytes", lambda: b"mock archive")
    operations = []

    def run(config, args, **kwargs):
        operations.append(("run", args))
        return CompletedProcess(args, int(rename_fails and args[0] == "mv"), b"", b"rename failed" if rename_fails else b"")

    def put(config, local, remote, **kwargs):
        operations.append(("put", remote))

    monkeypatch.setattr(vm, "run_vm", run)
    monkeypatch.setattr(vm, "put", put)
    config = vm.VMConfig("offline", Path("key"), Path("known_hosts"))
    if rename_fails:
        with pytest.raises(RuntimeError, match="rename failed"):
            vm.deploy(config)
        assert operations[-1][1][0] == "mv"
    else:
        vm.deploy(config)
        for name in ("axdump", "mouseclick", "ocrlines"):
            target = f"tg/grounder/extract/macos/.build/release/{name}"
            index = operations.index(("put", target + ".upload"))
            assert operations[index + 1] == ("run", ["mv", "-f", target + ".upload", target])
            assert ("put", target) not in operations
