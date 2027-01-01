# Real-window checks in the VMs (2027-01-01)

Only our own builds were installed, with the mock engine (`--mock-engine`) and `GROUNDER_VOICE_ALLOW_CAPTURE=1`
so the island shows up in VM screenshots. GUI input went only through tiny-grounder inside the VM
(`tools/vm_mcp`, which holds the per-VM lock). The ssh shell was used only to copy, install, launch, read
window state and clean up. Screenshots stay local (`out/`, gitignored).

## Redesign (notch island): macOS 26.6.2 VM, developer .app (win-vm default), mock engine

The VM's screen has no notch, so this checks the no-notch path: the black shape hangs from the top centre of the
menu bar. Installed in `~/gv-test/Grounder Voice.app`, launched with `--mock-engine`, removed afterwards with its
data dirs (the check confirmed nothing left and no process running). No models ran in the VM.

| Check | Result |
|---|---|
| Island window 480x240 at y = 0 (over the menu bar), centred on the 1354 pt screen, window level 25 | pass |
| First-run opens on first launch; its permissions step is reachable through Accessibility | pass |
| First-run's Open Settings (Accessibility) opens System Settings → Accessibility | pass |
| Later closes First-run | pass |
| ⌥Space with TextEdit in front: the shape drops into the card (transcript, question, pills); TextEdit stays frontmost | pass |
| Esc Esc during the task stops it | pass |
| Pressing an option on the island leaves TextEdit in front | not testable (as before): tiny-grounder's AX press activates the target window first |
| Notched screen (real MacBook notch) | not testable in a VM; covered by the notch-inset unit tests (`src-tauri/src/notch.rs`) and the headless screenshots |

## macOS 26.6.2 VM (8 GB, Apple silicon): unsigned .app from commit cf4bf8dc

Installed in `~/gv-test/Grounder Voice.app`; removed afterwards, along with its data dirs.

| Check | Result |
|---|---|
| Island window on screen at the top center, window level 25 (status), above normal windows | pass |
| First-run opens on first launch and shows the 8 GB RAM warning | pass |
| First-run is reachable through Accessibility (tiny-grounder window target) | pass |
| First-run's Accessibility button opens System Settings → Accessibility | pass |
| Later closes First-run | pass |
| ⌥Space with TextEdit in front: island expands to the mock task; TextEdit stays frontmost | pass |
| Esc Esc during the task (TextEdit in front): island shows "Stopped."; TextEdit stays frontmost | pass |
| Menu-bar (tray) item exists and shows as a template icon (hosted by Control Center on macOS 26) | pass (menu not opened) |
| Real click on an island option leaves TextEdit in front | not testable: tiny-grounder refuses `click_at` on a pixel another window covers, and its AX press activates the target app first |

## Windows 11 ARM64 VM (WebView2 159): CI x64 NSIS installer

The first run used the installer from 369e6996; the Esc Esc retest used the one from cf4bf8dc
(sha256 `c1c0ca48…635c3`). Both were uninstalled with `uninstall.exe /S`, and the app data and temp dir were
removed; a final check found nothing left.

| Check | Result |
|---|---|
| Silent per-user install (`/S`), exit 0, no UAC | pass |
| Island: WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW + topmost, no APPWINDOW (not in Alt-Tab or the taskbar) | pass |
| Capture exclusion: affinity 17 (WDA_EXCLUDEFROMCAPTURE) normally, 0 with the ALLOW_CAPTURE override | pass |
| First-run opens, with the 8 GB warning; reachable by UIA; Later closes it | pass |
| Ctrl+Alt+Space with Notepad in front: island expands to the ask; Notepad keeps focus | pass |
| Esc Esc with Notepad in front stops the task | **fail on 369e6996** (Esc was only grabbed on a mode change); **pass on cf4bf8dc** |
| A second launch keeps one process and opens Settings (single instance) | pass |
| Microphone button opens Settings → Privacy & security → Microphone | pass |
| Tray icon | not checked: it sits in the notification-area overflow, which tiny-grounder can't reach |
