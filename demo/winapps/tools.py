"""Pinned tool arms for the Windows application-control comparison.

`launch` is the exact guest command started inside the interactive desktop session. Versions are pinned from
official release channels. tiny-grounder is the repository under test and therefore is not version-pinned.
"""
from __future__ import annotations

from dataclasses import dataclass, field

PYTHON = r"C:\Program Files\Python312-arm64\python.exe"
PYTHON314_X64 = r"C:\Users\claudee\AppData\Local\Programs\Python\Python314\python.exe"
REMOTE_TG = r"C:\tg"

FORBIDDEN_TOOL_PATTERNS = [
    r"(?i)(^|[_-])(shell|terminal|exec|powershell|cmd)([_-]|$)",
    r"(?i)applescript|osascript|javascript|evaluate_script|browser_eval|cdp|devtools|web_search|(^|[_-])scrape([_-]|$)",
    r"(?i)(^|[_-])(file|files|filesystem|fs)([_-]|$)|read_file|write_file|list_directory|create_directory|move_file|copy_file|delete_file|glob_files|grep_files|copy_content",
    r"(?i)(^|[_-])script([_-]|$)|run_script|run_command|command_line",
    r"(?i)(^|[_-])(process|registry|permission|permissions)([_-]|$)",
    r"(?i)system_info|systeminfo|os_version|windows_version|(^|[_-])sqlite([_-]|$)|(^|[_-])database([_-]|$)",
    r"(?i)clipboard|pasteboard",
    # Applications are pre-opened by the harness. A general launcher is otherwise a process escape hatch.
    r"(?i)(^|[_-])(launch|open_app|open_application|start_app|close_app|kill_app)([_-]|$)|desktop_launch|list_apps",
    # Agent-desktop administration/session/sandbox surfaces are not GUI control.
    r"(?i)sandbox_|skills_|session_|trace([_-]|$)|cursor_overlay|open_system_surface|notification",
    # Agentic second-model tools would replace the benchmarked agent rather than serve it.
    r"(?i)gemini_computer_use|computer_use_agent|autonomous|ask_user",
]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    version: str
    official_source: str
    checksum_sha256: str
    rationale: str
    install: list[str]
    requirements: list[str]
    launch: list[str]
    env: dict[str, str] = field(default_factory=dict)
    forbidden_patterns: tuple[str, ...] = field(default_factory=lambda: tuple(FORBIDDEN_TOOL_PATTERNS))
    enforcement: str = ""
    argument_denies: tuple[tuple[str, tuple[str, ...]], ...] = ()


TOOLS = {
    "tiny-grounder": ToolSpec(
        name="tiny-grounder",
        version="worktree",
        official_source="this repository",
        checksum_sha256="not applicable; worktree source under test",
        rationale="target implementation; UIA accessibility-tree adapter with screenshot fallback",
        install=[
            "sync the worktree's grounder/grounder_tool Python sources into C:\\tg (the harness does this)",
            "use the pinned Python 3.12 ARM64 installation already provisioned in the disposable VM",
        ],
        requirements=["Python 3.12 ARM64", "interactive Windows desktop session", "no API key, account, Node.js or elevation"],
        launch=[PYTHON, "-m", "grounder_tool.server.mcp_app", "--desktop-only", "--allow-actions", "--allow-desktop-click-at", "--timing", "--phase-meta"],
        env={"PYTHONPATH": REMOTE_TG},
        enforcement=(
            "The default full MCP profile is visible, including the QuickJS run tool. That sandbox exposes no host "
            "filesystem, process, shell, network or clipboard capability, so it is not a GUI bypass. The uniform proxy "
            "additionally hides/refuses tool names matching shell/file/script/clipboard/browser/admin patterns."
        ),
    ),
    "agent-desktop": ToolSpec(
        name="agent-desktop",
        version="1.4.0",
        official_source="https://github.com/vercel-labs/agent-desktop/releases/tag/v1.4.0",
        checksum_sha256="acc9a548e0363799fb23db382f8347b2bc8f7942bbd000cd97942ab724658bb7",
        rationale="actively maintained cross-platform accessibility-tree computer-use tool; native Windows ARM64 release; strong modern baseline",
        install=[
            "download agent-desktop-v1.4.0-aarch64-pc-windows-msvc.tar.gz from the pinned GitHub release",
            "verify sha256 acc9a548e0363799fb23db382f8347b2bc8f7942bbd000cd97942ab724658bb7",
            "extract agent-desktop.exe to C:\\bench-tools\\agent-desktop\\agent-desktop.exe",
        ],
        requirements=["Windows 10 1809+ ARM64", "interactive desktop session", "no Node.js or API key for the native MCP server"],
        launch=[r"C:\bench-tools\agent-desktop\agent-desktop.exe", "mcp"],
        enforcement=(
            "The stock MCP server is used. The proxy removes process launch, clipboard, notification, session, sandbox, "
            "trace, skill and administration surfaces. desktop_batch remains visible because native batching is allowed, "
            "but nested batch entries are recursively scanned for hidden escape-hatch tools."
        ),
    ),
    "cua-driver": ToolSpec(
        name="cua-driver",
        version="0.73.1",
        official_source="https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.73.1",
        checksum_sha256="cua-driver-rs-0.73.1-windows-arm64-binary.zip sha256 4e808b230086d2bf74c6efb5abadf24b4d770ae8f477a774547ecd09f3c5af33",
        rationale="widely used cross-platform computer-use driver with native Windows ARM64 builds, accessibility-tree actions, screenshots and native batching",
        install=[
            "download cua-driver-rs-0.73.1-windows-arm64-binary.zip from the pinned GitHub release",
            "verify sha256 4e808b230086d2bf74c6efb5abadf24b4d770ae8f477a774547ecd09f3c5af33",
            "extract the release binaries to C:\\bench-tools\\cua-driver",
            "run cua-driver telemetry disable once after extraction",
        ],
        requirements=["Windows 10/11 ARM64", "interactive desktop session", "no account or API key for the MCP server"],
        launch=[r"C:\bench-tools\cua-driver\cua-driver.exe", "mcp"],
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (
            r"(?i)browser|(^|[_-])page([_-]|$)|dom",
            r"(?i)recording|replay|install|update|config|permission|health|debug|guide|agent_cursor|(^|[_-])sessions?([_-]|$)",
        ),
        enforcement=(
            "The stock MCP server is used. Application/process control, clipboard, browser/CDP page tools, scripting, "
            "recording/replay, driver configuration/maintenance, bundled guidance and lifecycle-session surfaces are hidden. "
            "run_steps remains visible because native batching is allowed; nested entries are recursively scanned."
        ),
        argument_denies=(("get_desktop_state", ("screenshot_out_file",)), ("get_window_state", ("screenshot_out_file",))),
    ),
    "windows-mcp": ToolSpec(
        name="windows-mcp",
        version="0.9.1",
        official_source="https://pypi.org/project/windows-mcp/0.9.1/ and https://github.com/CursorTouch/Windows-MCP",
        checksum_sha256="windows_mcp-0.9.1-py3-none-any.whl sha256 2decd3274276211490c52042ec59b2bd35dd3bc9b43416dff304502df92b4d29",
        rationale="most relevant and most widely used Windows-specific MCP server (about 12.8k GitHub stars, actively maintained)",
        install=[
            "install the official per-user Python 3.14.10 AMD64 runtime (required because dxcam publishes only win_amd64 wheels; Windows ARM64 runs it through x64 emulation)",
            "verify python-3.14.10-amd64.exe sha256 92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965",
            "install the pinned windows-mcp==0.9.1 wheel and pip-resolved binary dependencies into C:\\bench-tools\\windows-mcp",
        ],
        requirements=["Python 3.14.10 AMD64 under Windows x64 emulation", "interactive desktop session", "no account or elevation"],
        launch=[
            PYTHON314_X64, "-c",
            "import site; site.addsitedir(r'C:\\bench-tools\\windows-mcp'); from windows_mcp.__main__ import main; main()",
            "serve", "--transport", "stdio", "--no-control",
        ],
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (
            r"(?i)(^|[_-])app([_-]|$)|launch_app|switch_app|resize_app",
            r"(?i)powershell|registry|scrape|browser|dom",
        ),
        enforcement=(
            "The stock server is heavily filtered because upstream intentionally includes filesystem, PowerShell, process, "
            "registry, clipboard, browser/scrape and application-launch tools. GUI state, mouse, keyboard and UIA tools remain. "
            "Guessed hidden calls are policy failures."
        ),
    ),
    "terminator": ToolSpec(
        name="terminator",
        version="0.24.28",
        official_source="https://github.com/mediar-ai/terminator and npm package terminator-mcp-agent",
        checksum_sha256="npm terminator-mcp-agent-0.24.28.tgz sha1 6188e715ff33b0623baa71118995532df53201a6; native terminator-mcp-win32-arm64-msvc-0.24.28.tgz sha1 478b0e0679db6e719fd2384bd9c83357d8647db4",
        rationale="Windows-only accessibility automation MCP with high relevance, but includes browser/workflow/second-model capabilities requiring strict filtering",
        install=["install the pinned terminator-mcp-agent npm package and its Windows binary dependency under C:\\bench-tools\\terminator"],
        requirements=["Node.js runtime", "interactive desktop session"],
        launch=[r"C:\bench-tools\terminator\node_modules\terminator-mcp-win32-arm64-msvc\terminator-mcp-agent.exe"],
        forbidden_patterns=tuple(FORBIDDEN_TOOL_PATTERNS) + (
            r"(?i)browser|dom|workflow|recording|record|gemini|omniparser|vision|run_workflow",
        ),
        enforcement="Stock server with browser DOM/workflow/recording/second-model/application-management tools hidden; guessed calls fail the attempt.",
    ),
}

DEFAULT_ARMS = tuple(TOOLS)


def tool_spec(name: str) -> ToolSpec:
    try:
        return TOOLS[name]
    except KeyError:
        raise ValueError(f"unknown tool {name!r}; choose from {', '.join(TOOLS)}") from None


def install_table() -> str:
    lines = ["| tool | pin | official source | sha256 | needs in VM |", "|---|---|---|---|---|"]
    for spec in TOOLS.values():
        lines.append(f"| {spec.name} | {spec.version} | {spec.official_source} | {spec.checksum_sha256} | {'; '.join(spec.requirements)} |")
    return "\n".join(lines)
