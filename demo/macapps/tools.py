"""Pinned tool arms for the macOS app-control comparison.

The harness never installs these tools. `install` is the approval checklist for the user; `launch` is the
command shape used after that approval. Versions were selected from official release channels and are at least
seven days old on 2026-12-11, except tiny-grounder, which is the repository under test.
"""
from __future__ import annotations

from dataclasses import dataclass, field

FORBIDDEN_TOOL_PATTERNS = [
    r"(?i)(^|[_-])(shell|terminal|exec|execute)([_-]|$)",
    r"(?i)applescript|osascript",
    r"(?i)(^|[_-])(file|filesystem|fs)([_-]|$)|read_file|write_file",
    r"(?i)javascript|evaluate_script|browser_eval|cdp|devtools|(^|[_-])browser([_-]|$)|web_search|(^|[_-])scrape([_-]|$)",
    r"(?i)(^|[_-])script([_-]|$)|run_script",
    r"(?i)(^|[_-])(process|registry|permission|permissions)([_-]|$)",
    r"(?i)system_info|systeminfo|os_version|macos_version|defaults_read|(^|[_-])plist([_-]|$)|(^|[_-])sqlite([_-]|$)|(^|[_-])database([_-]|$)",
    r"(?i)clipboard|pasteboard",
]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: str
    official_source: str
    install: list[str]
    requirements: list[str]
    launch: list[str]
    forbidden_patterns: tuple[str, ...] = field(default_factory=lambda: tuple(FORBIDDEN_TOOL_PATTERNS))
    enforcement: str = ""
    argument_denies: tuple[tuple[str, tuple[str, ...]], ...] = ()


TINY_COMMAND = (
    'cd "$HOME/tg" && .venv/bin/python -m grounder_tool.server.mcp_app '
    '--desktop-only --allow-actions --allow-desktop-click-at'
)

TOOLS = {
    "tiny-grounder": ToolSpec(
        name="tiny-grounder",
        version="worktree",
        official_source="this repository",
        install=[
            "sync the worktree's grounder/grounder_tool Python sources into ~/tg on the VM (the harness does this)",
            "use the existing uv Python 3.12 virtual environment and prebuilt axdump/mouseclick helpers in ~/tg",
        ],
        requirements=[
            "Python 3.12 through uv",
            "Accessibility and Screen Recording for the SSH login session (already provisioned)",
            "no Node, Homebrew, app bundle, API key or extra account",
        ],
        launch=["sh", "-c", TINY_COMMAND],
        enforcement=(
            "The server uses the default full profile, including the QuickJS run tool: that sandbox has no host "
            "filesystem, network, process, shell or AppleScript capability, so it is not an escape hatch. Only "
            "--desktop-only and --allow-actions are added for this desktop benchmark. The proxy also hides "
            "shell/file/script/clipboard/browser tool names and records any guessed call as a policy violation."
        ),
    ),
    "cua-driver": ToolSpec(
        name="cua-driver",
        version="0.73.0",
        official_source="https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.73.0",
        install=[
            "download the checksum/Sigstore-backed cua-driver-rs-0.73.0-darwin-arm64.tar.gz from the pinned GitHub release (sha256 1c7dc85bf238490542a4cf86e7e130100a0d40f7336ffde0dfbff5c720a4d1b8) and copy CuaDriver.app to /Applications, or run the official installer with CUA_DRIVER_RS_VERSION=0.73.0 CUA_DRIVER_NO_CONNECT=1 CUA_DRIVER_NO_TEST=1",
            "run /Applications/CuaDriver.app/Contents/MacOS/cua-driver permissions grant in the VM GUI session and approve Accessibility plus Screen Recording",
            "run /Applications/CuaDriver.app/Contents/MacOS/cua-driver telemetry disable once after install; do not run cua-driver connect because the benchmark supplies its own MCP configuration",
        ],
        requirements=[
            "macOS 14+; write access to /Applications (no sudo/root or API key)",
            "CuaDriver.app bundle and its per-app Accessibility and Screen Recording grants",
            "network access only for the one-time install; no Node, Homebrew or API key",
        ],
        launch=["sh", "-c", '"/Applications/CuaDriver.app/Contents/MacOS/cua-driver" mcp --direct'],
        argument_denies=(("launch_app", ("additional_arguments", "urls", "webkit_inspector_port")),),
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (
            r"(?i)(^|[_-])page([_-]|$)", r"(?i)recording|trajectory|install_|check_for_update|set_config|kill_app|agent_display",
        ),
        enforcement=(
            "Launch stock `cua-driver mcp`; it has no benchmark-owned host shell. The proxy hides and refuses "
            "shell/terminal/exec, AppleScript, file-system, clipboard and browser/evaluate tool names. launch_app remains "
            "for GUI apps, but urls, additional argv and WebKit inspector arguments are refused; display-space creation "
            "is treated as desktop administration. Any use or guessed invocation is recorded as a policy failure."
        ),
    ),
    "peekaboo": ToolSpec(
        name="peekaboo",
        version="4.9.10",
        official_source="https://github.com/openclaw/Peekaboo/releases/tag/v4.9.10 and https://www.npmjs.com/package/@steipete/peekaboo/v/4.9.10",
        install=[
            "download peekaboo-macos-arm64.tar.gz and checksums.txt from the pinned GitHub release; verify sha256 ebd37b07edc9c6f7f526086ec762ce9f50efd508db713e1c0bf2b36f69714037",
            "extract and copy the peekaboo binary and libswiftCompatibilitySpan.dylib beside it into ~/.local/bin",
            "grant Accessibility and Screen Recording to the native Peekaboo binary identity when prompted",
        ],
        requirements=[
            "no Node.js, npm or Homebrew when using the standalone native archive",
            "Peekaboo's signed native macOS CLI and its bundled Swift compatibility library",
            "Accessibility and Screen Recording grants; no model provider key for the raw MCP tools",
        ],
        launch=["sh", "-c", '"$HOME/.local/bin/peekaboo" mcp serve --transport stdio --allow-foreground'],
        argument_denies=(("image", ("question", "model", "provider", "path")), ("see", ("path",)), ("app", ("open", "openTargets")), ("capture", ("input", "output_dir", "video_out"))),
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (
            r"(?i)(^|[_-])agent([_-]|$)", r"(?i)(^|[_-])analyze([_-]|$)",
            r"(?i)(^|[_-])(paste|permissions)([_-]|$)",
        ),
        enforcement=(
            "Expose the raw `peekaboo mcp` native UI tools, not `peekaboo agent` or `analyze` (they would use a second "
            "model/agent). The screenshot `image`/`see` tools stay visible, but question/model/provider/path arguments are "
            "refused so they cannot become second-model analysis or agent-chosen file operations; `app` cannot "
            "launch caller-chosen documents or URLs. `--allow-foreground` "
            "is required because the benchmark tasks operate the foreground GUI. capture remains visible as bounded "
            "screen/window observation, but video-file input and caller-chosen output paths are refused. The proxy "
            "hides/refuses shell/file/script/clipboard/browser escape hatches and counts attempts as failures."
        ),
    ),
    "agent-desktop": ToolSpec(
        name="agent-desktop",
        version="1.4.0",
        official_source="https://github.com/vercel-labs/agent-desktop/releases/tag/v1.4.0 and https://www.npmjs.com/package/agent-desktop/v/1.4.0",
        install=[
            "download agent-desktop-v1.4.0-aarch64-apple-darwin.tar.gz and checksums.txt from the pinned GitHub release; verify sha256 39f611c44c6e1b3619356bc081f535030b3e096df7e8a39994eb9667417a6fb2",
            "extract and copy the agent-desktop binary and agent-desktop-macos-helper beside it into ~/.local/bin",
            "grant Accessibility and Screen Recording to the native helper/binary identity when prompted",
        ],
        requirements=[
            "macOS 13+; no Node.js, npm or Homebrew when using the standalone native archive",
            "Accessibility and Screen Recording grants; no API key",
        ],
        launch=["sh", "-c", '"$HOME/.local/bin/agent-desktop" mcp --headed'],
        argument_denies=(("desktop_launch", ("args", "cdp", "cwd", "env")), ("desktop_screenshot", ("output_path",))),
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (r"(?i)sandbox|skills|trace", r"(?i)^desktop_session"),
        enforcement=(
            "Run stock `agent-desktop mcp --headed` so physical GUI input is available. Its broad command inventory is "
            "constrained by the benchmark proxy: desktop_launch stays visible for already-installed apps, but executable "
            "argv/env/cwd/CDP arguments are refused; desktop_screenshot cannot choose an output path; sandbox, trace, "
            "skills, file-writing session, shell/file/script/clipboard/browser/evaluate commands are hidden and "
            "pre-dispatch refusals count as policy failures. Status/version, notification and cursor-overlay controls "
            "remain visible because they are ordinary read-only or GUI capabilities, not escape hatches."
        ),
    ),
    "computer-use-mcp": ToolSpec(
        name="computer-use-mcp",
        version="7.8.0",
        official_source="https://www.npmjs.com/package/@zavora-ai/computer-use-mcp/v/7.8.0 and https://github.com/zavora-ai/computer-use-mcp/releases/tag/v7.8.0",
        install=[
            "install Node.js 20 or newer from the official Node.js macOS arm64 tarball/pkg",
            "install with npm using the exact pin: npm install -g @zavora-ai/computer-use-mcp@7.8.0 (keep optional dependencies enabled so the pinned native arm64 module installs)",
            "install Xcode Command Line Tools with xcode-select --install or the official Apple package before approval of this arm",
            "grant Accessibility and Screen Recording to the native helper/node process identity when prompted",
        ],
        requirements=[
            "Node.js 20+ and npm",
            "the package's platform-specific native Rust NAPI module",
            "Accessibility and Screen Recording grants; no Homebrew or API key",
            "Xcode Command Line Tools for the package's first-use native capture/OCR helper compile",
        ],
        launch=["sh", "-c", 'PATH="$HOME/.local/bin:$PATH" COMPUTER_USE_PROFILE=ax COMPUTER_USE_ACTIVE_PROFILE=ax COMPUTER_USE_STATUS_CARD=false "$HOME/.local/bin/computer-use-mcp"'],
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (r"(?i)(^|[_-])doctor([_-]|$)",),
        enforcement=(
            "The upstream server is launched in its built-in ax profile, which already excludes scripting, filesystem, "
            "browser and admin tools. The benchmark proxy is still mandatory: AppleScript/script, shell, file-system, "
            "clipboard and browser/evaluate tools are removed "
            "from tools/list; guessed calls are refused before dispatch and the attempt is marked failed."
        ),
    ),
}

DEFAULT_ARMS = tuple(TOOLS)


def tool_spec(name: str) -> ToolSpec:
    try:
        return TOOLS[name]
    except KeyError:
        raise ValueError(f"unknown tool {name!r}; choose from {', '.join(TOOLS)}") from None


def install_table() -> str:
    lines = ["| tool | pin | official source | needs in VM |", "|---|---|---|---|"]
    for spec in TOOLS.values():
        lines.append(f"| {spec.name} | {spec.version} | {spec.official_source} | {'; '.join(spec.requirements)} |")
    return "\n".join(lines)
