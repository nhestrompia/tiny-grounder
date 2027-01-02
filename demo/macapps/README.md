# macOS app-control benchmark arms

This benchmark compares GUI control only. Every arm runs behind the same MCP proxy, receives the same task prompt, uses the same call budget, and finishes through the same benchmark-owned `done` tool. The proxy removes only capabilities that bypass the GUI or another model: shell/process execution, AppleScript/scripting, arbitrary file-system input or output, clipboard access, browser/CDP automation, second-model agents, and install/permission/system-administration tools. Native observation, accessibility input, keyboard/pointer input, window management, and native batch/step tools stay visible.

Nested batch payloads are checked as data and as JSON-encoded strings. A batch remains usable; the call is refused only when a nested entry names a forbidden tool or executable script. Advertised enum schemas are pruned where the upstream schema exposes one.

The proxy also refuses session-control input before dispatch in every arm: Lock Screen, Log Out, Sleep, Restart, and Shut Down chords such as Ctrl+Cmd+Q or Shift+Cmd+Q, power/eject equivalents, and the matching Apple-menu items. This protects the shared VM console session; an agent must finish with `done` rather than locking, logging out, sleeping, or powering the machine.

## tiny-grounder

Launch:

```sh
cd "$HOME/tg" && .venv/bin/python -m grounder_tool.server.mcp_app --desktop-only --allow-actions
```

Flags, with reasons:

- No `--profile` flag: the normal default `full` profile is used.
- `--desktop-only`: the benchmark controls native desktop apps, so no browser is started and no web surface is exposed.
- `--allow-actions`: the disposable VM benchmark requires otherwise-conservative GUI mutation rules to be off.
- `--allow-desktop-click-at` is enabled for the benchmark arm because several desktop tasks require canvas drawing or file drag-and-drop. The server still makes every coordinate action one-shot, exact-revision and full-window-bound, and validates the target pixels against the captured native window identity before dispatch.

Visible tools: `snapshot`, `context`, `open`, `find`, `act` (including its 1–16 item native batch), `read_rows`, `done`, `screenshot`, `ocr`.

Hidden tools: `run`. It is web-only, so desktop-only mode does not advertise it even in the default `full` profile.

## cua-driver 0.73.0

Launch:

```sh
"/Applications/CuaDriver.app/Contents/MacOS/cua-driver" mcp --direct
```

Flags: `--direct` makes the MCP process own the runtime, so it uses the SSH session's Accessibility and Screen Recording grants (the standalone CuaDriver.app has none in the VM). `launch_app` remains visible for installed GUI apps, but `urls`, `additional_arguments`, and `webkit_inspector_port` are removed/refused because they can open arbitrary files/URLs or a debug port.

Visible tools (37): `bring_to_front`, `click`, `double_click`, `drag`, `end_session`, `get_accessibility_tree`, `get_agent_cursor_state`, `get_config`, `get_cursor_position`, `get_desktop_state`, `get_guide`, `get_screen_size`, `get_session`, `get_window_state`, `health_report`, `hotkey`, `invoke_menu`, `launch_app`, `list_apps`, `list_sessions`, `list_windows`, `move_cursor`, `parse_visual_regions`, `press_key`, `right_click`, `run_steps`, `scroll`, `set_agent_cursor_badge`, `set_agent_cursor_enabled`, `set_agent_cursor_motion`, `set_agent_cursor_theme`, `set_value`, `set_window_frame`, `start_session`, `type_text`, `verify_state`, `zoom`.

Hidden tools and reasons:

- `browser_click`, `browser_dialog`, `browser_download`, `browser_motion_policy`, `browser_navigate`, `browser_pointer`, `browser_prepare`, `browser_select`, `browser_set_input_files`, `browser_type`, `get_browser_state`, `page`: browser/CDP automation bypasses native-app GUI control.
- `clipboard_read`, `clipboard_write`: clipboard access bypasses typing/pasting through the GUI.
- `run_script`: executes scripts, including AppleScript, outside the GUI.
- `install_extension`, `install_ffmpeg`, `check_for_update`: install/update administration.
- `check_permissions`: permission-system administration.
- `kill_app`: process administration rather than GUI control.
- `set_config`: persistent driver-configuration/file mutation.
- `start_recording`, `stop_recording`, `get_recording_state`, `replay_trajectory`: trajectory file output/input.
- `agent_display`: virtual-display/desktop administration rather than control of the existing GUI surface.

`run_steps` remains visible as the native batch tool. Nested forbidden entries, including JSON-encoded step payloads, are refused before dispatch.

## Peekaboo 4.9.10

Launch:

```sh
"$HOME/.local/bin/peekaboo" mcp serve --transport stdio --allow-foreground
```

Flags: `--transport stdio` is the MCP transport; `--allow-foreground` is required because the tasks operate foreground GUI apps.

Visible tools (21): `set_value`, `image`, `sleep`, `click`, `inspect_ui`, `press`, `type`, `scroll`, `menu`, `verify_state`, `see`, `dialog`, `space`, `window`, `move`, `drag`, `action`, `app`, `select_text`, `dock`, `capture`.

Hidden tools and reasons:

- `agent`: delegates the task to a second model/agent.
- `analyze`: sends images to a second model.
- `browser`: browser/DevTools automation bypasses native-app GUI control.
- `clipboard`, `paste`: clipboard access bypasses GUI typing/pasting.
- `permissions`: permission-system administration.

Observation arguments are constrained rather than hiding observation tools: `image` cannot take `question`, `model`, `provider`, or `path`; `see` cannot take `path`; `capture` cannot take `input`, `output_dir`, or `video_out`. `capture` is retained because it is bounded screen/window observation; the denied arguments are the ones that ingest arbitrary video files or choose filesystem output paths. `app` remains visible for GUI apps, but `open` and `openTargets` are refused because they hand caller-chosen documents or URLs to the operating system.

## agent-desktop 1.4.0

Launch:

```sh
"$HOME/.local/bin/agent-desktop" mcp --headed
```

Flags: `--headed` selects the normal physical-GUI input path required for visible desktop apps. `desktop_launch` remains visible for installed apps, but `args`, `cdp`, `cwd`, and `env` are removed/refused because they control process execution. `desktop_screenshot` remains visible, but `output_path` is removed/refused because it chooses a filesystem output.

Visible tools (54): `desktop_snapshot`, `desktop_find`, `desktop_screenshot`, `desktop_get`, `desktop_is`, `desktop_click`, `desktop_double_click`, `desktop_triple_click`, `desktop_right_click`, `desktop_type`, `desktop_set_value`, `desktop_clear`, `desktop_focus`, `desktop_select`, `desktop_toggle`, `desktop_check`, `desktop_uncheck`, `desktop_expand`, `desktop_collapse`, `desktop_scroll`, `desktop_scroll_to`, `desktop_press`, `desktop_key_down`, `desktop_key_up`, `desktop_hover`, `desktop_drag`, `desktop_mouse_move`, `desktop_mouse_click`, `desktop_mouse_down`, `desktop_mouse_up`, `desktop_mouse_wheel`, `desktop_launch`, `desktop_close_app`, `desktop_list_windows`, `desktop_list_displays`, `desktop_list_apps`, `desktop_focus_window`, `desktop_resize_window`, `desktop_move_window`, `desktop_minimize`, `desktop_maximize`, `desktop_restore`, `desktop_list_surfaces`, `desktop_open_system_surface`, `desktop_list_notifications`, `desktop_dismiss_notification`, `desktop_dismiss_all_notifications`, `desktop_notification_action`, `desktop_wait`, `desktop_status`, `desktop_version`, `desktop_batch`, `desktop_cursor_overlay_enable`, `desktop_cursor_overlay_disable`.

Hidden tools and reasons:

- `desktop_sandbox_install`, `desktop_sandbox_create`, `desktop_sandbox_start`, `desktop_sandbox_stop`, `desktop_sandbox_status`, `desktop_sandbox_list`, `desktop_sandbox_rm`, `desktop_sandbox_exec`: sandbox/process/shell execution and administration.
- `desktop_clipboard_get`, `desktop_clipboard_set`, `desktop_clipboard_clear`: clipboard access bypasses GUI typing/pasting.
- `desktop_permissions`: permission-system administration.
- `desktop_skills_list`, `desktop_skills_get`, `desktop_skills_path`: read bundled files/instructions that can expose out-of-band execution recipes.
- `desktop_session_start`, `desktop_session_end`, `desktop_session_list`, `desktop_session_gc`: session manifests/traces are filesystem artifacts.
- `desktop_trace_show`, `desktop_trace_export`: trace inspection/export is filesystem access.

`desktop_batch` remains visible as the native batch tool. Its JSON-encoded `commands_json` payload is decoded by the proxy; any forbidden nested command refuses the whole batch before dispatch. Status/version, notification, and cursor-overlay tools remain visible because they are read-only metadata or ordinary GUI affordances, not escape hatches.

## computer-use-mcp 7.8.0

Launch:

```sh
COMPUTER_USE_PROFILE=ax COMPUTER_USE_ACTIVE_PROFILE=ax COMPUTER_USE_STATUS_CARD=false computer-use-mcp
```

Flags/environment, with reasons:

- `COMPUTER_USE_PROFILE=ax` and `COMPUTER_USE_ACTIVE_PROFILE=ax`: use the upstream accessibility/input profile, which already excludes its scripting, filesystem, browser, and Windows-admin tools while retaining observation, accessibility actions, keyboard/pointer input, and `run_steps`.
- `COMPUTER_USE_STATUS_CARD=false`: the unattended benchmark VM must not add an extra foreground status window to the GUI under test.

Visible tools (51): `policy_status`, `agent_pointer`, `screenshot`, `zoom`, `click`, `run_steps`, `mouse_move`, `left_click_drag`, `mouse_drag`, `cursor_position`, `left_mouse_down`, `left_mouse_up`, `scroll`, `type`, `key`, `hold_key`, `open_application`, `get_frontmost_app`, `list_windows`, `list_running_apps`, `discover_applications`, `hide_app`, `unhide_app`, `get_display_size`, `list_displays`, `get_window`, `get_cursor_window`, `activate_app`, `activate_window`, `resize_window`, `wait`, `get_ui_tree`, `get_focused_element`, `find_element`, `click_element`, `set_value`, `press_button`, `select_menu_item`, `fill_form`, `list_menu_bar`, `get_tool_guide`, `get_app_capabilities`, `get_tool_metadata`, `read_window_text`, `click_text`, `wait_for_window`, `wait_for_text`, `wait_for_stable`, `set_target`, `get_target`, `control_status`.

Hidden tools and reasons:

- `doctor`: performs clipboard round-trips and executes AppleScript/system diagnostics, so it is both clipboard and script execution.
- `read_clipboard`, `write_clipboard`: clipboard access bypasses GUI typing/pasting.

`run_steps` remains visible as the native batch tool. Its upstream allowlist already bars scripts and admin tools; the proxy independently refuses forbidden nested entries such as `write_clipboard`, including JSON-encoded `steps` payloads.

## Task splits and expansion coverage

`tasks.json` currently defines 38 tasks. Every task records the application, UI toolkit, interaction pattern, deterministic prepare/reset data, and a real-state checker. The `dev` split is for tool development and regression fixing; the `held-out` split is run once afterward and must not motivate tool changes. This separation makes benchmark-driven overfitting visible: a fix justified by a dev failure should generalize to held-out tasks rather than encode their prompts or applications. Thirty-seven tasks are currently selectable; `numbers-table-csv` remains unavailable because Numbers is not installed in the VM and the Mac App Store install has no exact public pin.

The original 18-task suite had 12 dev and 6 held-out tasks. The expansion adds tasks 19–38 as 10 dev and 10 held-out tasks, and enables the two Visual Studio Code/Electron tasks that were previously unavailable. New coverage includes context menus, search fields, preferences panes, date/time pickers, sliders, sidebars, inspectors, multi-window drag/drop, tabs, bitmap rotation, non-AX markup verified by OCR, appearance controls, floating utility windows, file-open panels, third-party LibreOffice document/spreadsheet editing, VLC media opening, and the Shortcuts modular editor.

Third-party benchmark applications are installed only in the VM user's home directory. LibreOffice 25.8.7.3 and VLC 3.0.21 were installed from their official macOS DMGs after SHA-256 verification; the exact checksums and signing teams are recorded in the relevant task metadata in `tasks.json`. Visual Studio Code 1.150.0 was already installed in the VM user's home directory and was verified as Microsoft-signed before the Electron tasks were enabled.

For `settings-read-version`, the answer checker accepts prose when it contains the exact `sw_vers -productVersion` token (for example, "macOS Tahoe Version 26.6.2"). It still rejects missing, different, or digit-extended versions. The same checker is used for every arm.

## macOSWorld port

`macosworld.json` holds 30 standard macOSWorld tasks (split `mw-test`, ids `mw-…`, 29 runnable) on the generic
`shell_grade` checker: the macOSWorld English instruction, its full-score grading command, and our own reset in
place of macOSWorld's snapshot restore. Run it with `--task-file demo/macapps/macosworld.json`; the default
`tasks.json` behaviour is unchanged. See [MACOSWORLD.md](MACOSWORLD.md) for the task table, deviations, dropped
candidates, the scripted verification (`python -m demo.macapps.mw_verify`), the matrix command and results.

## First-demo invoice tasks

`invoice_demo.json` holds the invoice scenario from the local-agent plan: a seeded `~/Downloads` and an independent filesystem checker (`demo/invoice`). Run it with `--task-file demo/macapps/invoice_demo.json`. See [docs/invoice-demo.md](../../docs/invoice-demo.md).
