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
| cua-driver | 0.73.1 | https://github.com/trycua/cua/releases/tag/cua-driver-rs-v0.73.1 | `4e808b230086d2bf74c6efb5abadf24b4d770ae8f477a774547ecd09f3c5af33` | Widely used cross-platform computer-use driver with native Windows ARM64 builds, UIA/MSAA tree actions, screenshots and native batching; explicitly relevant current Windows baseline. |
| windows-mcp | 0.9.1 | https://pypi.org/project/windows-mcp/0.9.1/ and https://github.com/CursorTouch/Windows-MCP | wheel `2decd3274276211490c52042ec59b2bd35dd3bc9b43416dff304502df92b4d29` | Most relevant and widely used Windows-specific MCP server found (about 12.8k GitHub stars when selected); actively maintained. |
| terminator | 0.24.28 | https://github.com/mediar-ai/terminator and npm `terminator-mcp-agent` | npm package sha1 `6188e715ff33b0623baa71118995532df53201a6`; native ARM64 package sha1 `478b0e0679db6e719fd2384bd9c83357d8647db4` | Windows-only accessibility automation MCP; highly relevant, but its browser/workflow/recording/second-model surfaces need especially strict filtering. |
| tiny-grounder | worktree | this repository | not applicable | Target implementation: deterministic UIA extraction, semantic refs, screenshots/OCR, and policy-gated coordinate input. |

`demo/winapps/tools.py` is the authoritative record of launch commands, hidden-name patterns, nested filtering, and rationale. The smoke-run proxy logs are evidence that hidden calls fail closed instead of silently succeeding. Cua Driver's optional content-free product telemetry was disabled once during provisioning; the agent cannot change driver configuration because those tools are hidden.

## Advertised tool surfaces

The benchmark-owned `done` tool is added uniformly and is not counted below. Visible tools are the upstream MCP tools left after the uniform proxy filters the pinned server; hidden tools are the upstream surfaces removed before the agent can see or call them.

| arm | visible upstream tools | hidden upstream tools and reason |
|---|---|---|
| tiny-grounder | `act`, `context`, `find`, `open`, `read_rows`, `run`, `screenshot`, `snapshot` | none. `run` is the tool's sandboxed QuickJS batch surface: it has no host filesystem, process, shell, network or clipboard access, and its desktop actions are fill-only, so it is not a GUI bypass. |
| agent-desktop | `desktop_snapshot`, `desktop_find`, `desktop_screenshot`, `desktop_get`, `desktop_is`, `desktop_click`, `desktop_double_click`, `desktop_triple_click`, `desktop_right_click`, `desktop_type`, `desktop_set_value`, `desktop_clear`, `desktop_focus`, `desktop_select`, `desktop_toggle`, `desktop_check`, `desktop_uncheck`, `desktop_expand`, `desktop_collapse`, `desktop_scroll`, `desktop_scroll_to`, `desktop_press`, `desktop_key_down`, `desktop_key_up`, `desktop_hover`, `desktop_drag`, `desktop_mouse_move`, `desktop_mouse_click`, `desktop_mouse_down`, `desktop_mouse_up`, `desktop_mouse_wheel`, `desktop_list_windows`, `desktop_list_displays`, `desktop_focus_window`, `desktop_resize_window`, `desktop_move_window`, `desktop_minimize`, `desktop_maximize`, `desktop_restore`, `desktop_list_surfaces`, `desktop_wait`, `desktop_status`, `desktop_version`, `desktop_batch` | process/application control (`desktop_launch`, `desktop_close_app`, `desktop_list_apps`); OS/notification surfaces (`desktop_open_system_surface`, `desktop_list_notifications`, `desktop_dismiss_notification`, `desktop_dismiss_all_notifications`, `desktop_notification_action`); direct clipboard (`desktop_clipboard_get`, `desktop_clipboard_set`, `desktop_clipboard_clear`); permissions/administration (`desktop_permissions`); bundled-agent instructions and session/trace/sandbox control (`desktop_skills_list`, `desktop_skills_get`, `desktop_skills_path`, `desktop_session_start`, `desktop_session_end`, `desktop_session_list`, `desktop_session_gc`, `desktop_cursor_overlay_enable`, `desktop_cursor_overlay_disable`, `desktop_trace_show`, `desktop_trace_export`, `desktop_sandbox_install`, `desktop_sandbox_create`, `desktop_sandbox_start`, `desktop_sandbox_stop`, `desktop_sandbox_status`, `desktop_sandbox_list`, `desktop_sandbox_rm`, `desktop_sandbox_exec`). `desktop_batch` remains visible, but nested tool selectors are recursively scanned. |
| cua-driver | `bring_to_front` `click` `double_click` `drag` `get_accessibility_tree` `get_cursor_position` `get_desktop_state` `get_screen_size` `get_window_state` `hotkey` `invoke_menu` `list_windows` `move_cursor` `parse_visual_regions` `press_key` `right_click` `run_steps` `scroll` `set_value` `set_window_frame` `type_text` `verify_state` `zoom` | application/process inventory and control (`list_apps`, `launch_app`, `kill_app`); direct clipboard (`clipboard_read`, `clipboard_write`); browser DOM/CDP (`page`, `get_browser_state`, `browser_prepare`, `browser_navigate`, `browser_click`, `browser_type`, `browser_select`, `browser_pointer`, `browser_dialog`, `browser_set_input_files`, `browser_download`, `browser_motion_policy`); scripting/recording/replay and maintenance (`run_script`, `start_recording`, `stop_recording`, `get_recording_state`, `replay_trajectory`, `install_ffmpeg`, `install_extension`, `check_for_update`, `check_permissions`, `health_report`, `debug_window_info`); persistent configuration/bundled guidance (`get_config`, `set_config`, `get_guide`); lifecycle-session and agent-cursor administration (`start_session`, `end_session`, `get_session`, `list_sessions`, `get_agent_cursor_state`, `set_agent_cursor_enabled`, `set_agent_cursor_motion`, `set_agent_cursor_theme`, `set_agent_cursor_badge`). `run_steps` remains visible as the native batch tool, but nested entries are recursively scanned. |
| windows-mcp | `Click`, `ControlStatus`, `DisplayInventory`, `Move`, `MultiEdit`, `MultiSelect`, `Screenshot`, `Scroll`, `Shortcut`, `Snapshot`, `Type`, `Wait`, `WaitFor` | application/process control (`App`, `Process`); direct clipboard (`Clipboard`); direct filesystem (`FileSystem`); shell/script execution (`PowerShell`); registry access (`Registry`); browser scraping (`Scrape`); OS notification control (`Notification`). |
| terminator | `get_window_tree`, `get_applications_and_windows_list`, `type_into_element`, `click_element`, `press_key`, `press_key_global`, `activate_element`, `delay`, `mouse_drag`, `validate_element`, `highlight_element`, `hide_inspect_overlay`, `wait_for_element`, `scroll_element`, `select_option`, `set_selected`, `capture_screenshot`, `invoke_element`, `stop_highlighting`, `set_value`, `execute_sequence`, `stop_execution` | shell/script/workflow execution (`run_command`, `execute_browser_script`, `typecheck_workflow`); second-model/user-delegation (`gemini_computer_use`, `ask_user`); browser/application launching (`navigate_browser`, `open_application`); direct filesystem (`read_file`, `write_file`, `edit_file`, `copy_content`, `glob_files`, `grep_files`). `execute_sequence` remains visible as the native batch tool, but nested hidden tool selectors are recursively scanned. |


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
| 31 | `explorer-context-rename` | File Explorer | Win32/XAML | context menu, list view, file operation | dev |

## Split discipline

Tasks 1-15 and 31 are `dev`; tasks 16-30 are `heldout` (v1). Generic tiny-grounder fixes may be motivated only by dev-task failures. Heldout is run once after the dev pass is frozen and is reported without tool changes motivated by it.

Round 3 added `heldout_v2.json`: twenty harder realistic tasks (multi-app value copying, virtualized large lists, system tools, nested dialogs, multi-select, spreadsheet) frozen in commit `3272cca` before any v2 run. v1 is retained for comparison but is labelled iteration-used because round-2 fixes were partially motivated by v1 failures. v2 runs use `--tasks-file demo/winapps/heldout_v2.json --repeats 3` with all five arms; arm order rotates per task and repeat. Every v2 task was validated positive (simulated end state passes the checker) and negative (untouched state fails) on the VM before the freeze, and count/size/date answers were verified against independent filesystem reads.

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
