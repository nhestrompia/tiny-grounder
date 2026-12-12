# Windows application-control benchmark

This directory ports the macOS GUI-application benchmark in `demo/macapps/` to Windows 11 ARM64. It compares tiny-grounder with pinned third-party computer-use MCP servers under one controlled protocol.

## Comparison rules

Every arm receives the same natural-language goal, the same Claude model, the same call budget, and the same time budget. Every arm is reached only through the uniform logging/filtering MCP proxy. The benchmark owns `done`; tool servers do not get to declare success. A VM-side checker reads independent application or filesystem state after the agent finishes.

The proxy hides or refuses capabilities that bypass the GUI: shell/process execution, script execution, direct filesystem access, direct clipboard access, browser DOM/CDP automation, second-model agents, administration/session tools, registry access, and general application launch/close control. Native batch tools remain visible; nested batch entries are scanned recursively. GUI state inspection, accessibility-tree actions, screenshots, mouse input, keyboard input, menus, and OCR remain allowed when the arm provides them. Session lock, sign-out, sleep, restart, shutdown, Ctrl+Alt+Delete, and Start-menu power paths are refused for every arm.

Attempts are sequential because the VM has one interactive desktop session. Reset/setup and checking run through hidden scheduled jobs in that interactive session; plain SSH processes cannot observe or manipulate the desktop.

## Competitor arms

| arm | pinned version | official source | verified artifact digest | selection rationale |
|---|---:|---|---|---|
| agent-desktop | 1.4.0 | https://github.com/vercel-labs/agent-desktop/releases/tag/v1.4.0 | `acc9a548e0363799fb23db382f8347b2bc8f7942bbd000cd97942ab724658bb7` | Actively maintained cross-platform accessibility-tree computer-use tool with a native Windows ARM64 release; strong modern baseline. |
| windows-mcp | 0.9.1 | https://pypi.org/project/windows-mcp/0.9.1/ and https://github.com/CursorTouch/Windows-MCP | wheel `2decd3274276211490c52042ec59b2bd35dd3bc9b43416dff304502df92b4d29` | Most relevant and widely used Windows-specific MCP server found (about 12.8k GitHub stars when selected); actively maintained. |
| terminator | 0.24.28 | https://github.com/mediar-ai/terminator and npm `terminator-mcp-agent` | npm package sha1 `6188e715ff33b0623baa71118995532df53201a6`; native ARM64 package sha1 `478b0e0679db6e719fd2384bd9c83357d8647db4` | Windows-only accessibility automation MCP; highly relevant, but its browser/workflow/recording/second-model surfaces need especially strict filtering. |
| tiny-grounder | worktree | this repository | not applicable | Target implementation: deterministic UIA extraction, semantic refs, screenshots/OCR, and policy-gated coordinate input. |

`demo/winapps/tools.py` is the authoritative record of launch commands, hidden-name patterns, nested filtering, and rationale. The smoke-run proxy logs are evidence that hidden calls fail closed instead of silently succeeding.

## Applications installed in the disposable VM

| application | version | official artifact | SHA256 |
|---|---:|---|---|
| Notepad++ portable ARM64 | 8.9.9.1 | `npp.8.9.9.1.portable.arm64.zip` from the Notepad++ release channel | `de0c5d1f15ccbdeac05421e1c282cb3d7e2da97bac674efa576d8ace04a5f20b` |
| 7-Zip ARM64 | 26.06 | `7z2606-arm64.exe` from https://www.7-zip.org/ | `036a00d478ef81f4b4b85fb37b0f934d558341f3f51aa7d36d2a26454740e625` |
| VS Code ARM64 archive | 1.150.0 | `VSCode-win32-arm64-1.150.0.zip` from Microsoft's VS Code update channel | `d11de31a9b64ccad4461fc8cd5bc5dc8e974c9e28351e7ab626a357d7faebabb` |
| VLC ARM64 | 3.0.24 | `vlc-3.0.24-winarm64.zip` from VideoLAN | `f096226211f67f8e06e50cd0d6a948d842db128ff22a676dc1ca1cc6114baba5` |
| LibreOffice ARM64 | 26.8.3 | `LibreOffice_26.8.3_Win_aarch64.msi` from the Document Foundation | `8ee2ef81ca4103d3eeb06ca9f4ef0b5cbb83357d21d14a449f767bfb29183158` |
| Python runtime for windows-mcp | 3.14.10 AMD64 | `python-3.14.10-amd64.exe` from python.org | `92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965` |
| Node.js runtime for terminator | 26.14.0 ARM64 | `node-v26.14.0-win-arm64.zip` from nodejs.org | `0ac064b041fe012ca8f95ee97f021f1d9538bb01b891d069a26a1874d1a17c20` |

The built-in Windows applications are Notepad, File Explorer, Settings, Control Panel, Calculator, Paint, Task Manager, Clock, Registry Editor, Edge, and Windows Terminal. GrounderFixture is a local WinForms fixture built in the VM by `vm/bootstrap.ps1`; it supplies deterministic coverage of controls not available in a safe built-in application.

## Task matrix

| n | id | app | toolkit | patterns | split |
|---|---|---|---|---|---|
| 1 | `explorer-rename-file` | File Explorer | Win32/XAML | list view, context menu, file operation | dev |
| 2 | `notepad-edit-save` | Notepad | WinUI/XAML | text editing, menu, save | dev |
| 3 | `calculator-add` | Calculator | WinUI/XAML | buttons, keypad, readout | dev |
| 4 | `fixture-text-checkbox` | GrounderFixture | WinForms | text box, checkbox, focus | dev |
| 5 | `fixture-combo-radio` | GrounderFixture | WinForms | combo box, radio buttons | dev |
| 6 | `fixture-row-select` | GrounderFixture | WinForms | list view, grid, scrolling | dev |
| 7 | `fixture-slider-set` | GrounderFixture | WinForms | tabs, slider | dev |
| 8 | `vscode-settings-fontsize` | VS Code | Electron/Chromium | tabs, settings UI, combo box | dev |
| 9 | `notepadpp-edit-save` | Notepad++ | Win32/Scintilla | text editing, tabs, save | dev |
| 10 | `7zip-create-archive` | 7-Zip File Manager | Win32 | list view, toolbar, modal dialog | dev |
| 11 | `edge-add-favorite` | Microsoft Edge | Chromium native chrome | menu, dialog, favorites | dev |
| 12 | `explorer-create-folder` | File Explorer | Win32/XAML | context menu, list view, file operation | dev |
| 13 | `paint-save-canvas` | Paint | WinUI/XAML | canvas, ribbon, save dialog, OCR | dev |
| 14 | `terminal-settings-theme` | Windows Terminal | WinUI/XAML | tabs, settings UI, combo box | dev |
| 15 | `fixture-drag-token` | GrounderFixture | WinForms | drag and drop, list box | dev |
| 16 | `fixture-tree-select` | GrounderFixture | WinForms | tree view, expansion, selection | heldout |
| 17 | `fixture-modal-close` | GrounderFixture | WinForms | menu, modal dialog | heldout |
| 18 | `fixture-date-set` | GrounderFixture | WinForms | tabs, date picker | heldout |
| 19 | `fixture-context-mark` | GrounderFixture | WinForms | context menu | heldout |
| 20 | `calculator-multiply` | Calculator | WinUI/XAML | buttons, keypad, readout | heldout |
| 21 | `settings-bluetooth-page` | Settings | WinUI/UWP | navigation, toggle-like controls, read-only | heldout |
| 22 | `control-panel-programs` | Control Panel | Win32 | navigation, links, read-only | heldout |
| 23 | `taskmgr-memory-page` | Task Manager | Win32/XAML | tabs, list view, read-only | heldout |
| 24 | `regedit-productname` | Registry Editor | Win32 | tree view, list view, read-only | heldout |
| 25 | `explorer-report-count` | File Explorer | Win32/XAML | list view, read-only | heldout |
| 26 | `vlc-interface-pref` | VLC media player | Qt | menus, preferences, checkbox | heldout |
| 27 | `notepadpp-discard-unsaved` | Notepad++ | Win32/Scintilla | modal dialog, close flow | heldout |
| 28 | `7zip-extract-archive` | 7-Zip File Manager | Win32 | archive navigation, toolbar, dialog | heldout |
| 29 | `libreoffice-save-odt` | LibreOffice Writer | VCL | ribbon, text editing, save dialog | heldout |
| 30 | `clock-add-alarm` | Clock | WinUI/UWP | list, time picker, toggle | heldout |

## Split discipline

Tasks 1-15 are `dev`; tasks 16-30 are `heldout`. Generic tiny-grounder fixes may be motivated only by dev-task failures. Heldout is run once after the dev pass is frozen and is reported without tool changes motivated by it.

## Operation

Run from the repository root:

```sh
uv run python -m demo.winapps.bench   --out /path/to/run   --agent claude:claude-haiku-5-5   --tools tiny-grounder   --repeats 1   --vm-key /path/to/id_ed25519
```

Useful options: `--tasks <id-or-number>...`, `--timeout <seconds>`, `--include-unavailable`, `--no-deploy`, and `--print-install-plan`. Summarize a finished run with:

```sh
uv run python -m demo.winapps.report --out /path/to/run
```

The committed VM helper copies live in `demo/winapps/vm/`; the writable copies used by this host are in gitignored `runs/windows/utm/`. `vm/run-interactive.sh` is required for live UIA work because it enters the interactive desktop session through the Windows task scheduler.
