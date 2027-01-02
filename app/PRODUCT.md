# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

(A Tauri v2 desktop app whose UI is HTML/CSS in the system webview, on macOS and Windows. Native window behavior
lives in Rust: a non-activating panel, click-through, global hotkey, tray.)

## Users

People who want their computer to act on what they say, on their own machine. They talk naturally, with no command
words and no headphones, while they keep working in another app. They glance at the island; they do not operate it.

## Product Purpose

Grounder Voice is a fully local voice agent. You press a shortcut and speak; it plans and drives the desktop through
tiny-grounder (click, type, read the screen), asks when it must, and says what it did. Nothing leaves the computer.
Success: the request is done, the user never lost focus, and the app stayed out of the way.

## Positioning

Local speech, local planner model and local grounding, with no cloud. The island is ambient: on a MacBook it is the
notch itself growing, not a window.

## Operating Context

- Used while another app is in front. The island must never take focus, and clicks pass through it except over it.
- Esc Esc stops a running request. The hotkey toggles hands-free listening; hold is push-to-talk.
- The engine reports phases (starting, idle, listening, hearing, thinking, acting, asking, speaking, error), a plan,
  steps, a question with options, and a result (verified or not).
- Developer builds drive a VM; driving this computer needs an explicit, warned confirmation.

## Capabilities and Constraints

- macOS and Windows ship together in the MVP.
- Spoken replies stay off by default until echo cancellation lands; answers show as text.
- Settings hold only: shortcut (with hold-to-talk vs press-to-toggle), microphone, spoken replies, start at login, and
  the target under Advanced.
- First-run covers permissions, model download progress and the shortcut.

## Brand Commitments

- On a notched MacBook the island is a pure-black shape that grows out of the notch: minimal, quiet, not distracting.
  Without a notch it hangs from the top center; on Windows it is a slim black pill at the top edge.
- System type (SF Pro / Segoe UI), white at a few opacities inside the black shape; no borders or shadows on the notch
  part; one small state accent only.
- It must feel fast and quiet.

## Product Principles

1. Never steal focus or attention; the island is glanceable and gets out of the way.
2. Fast and quiet over expressive.
3. Local and private by construction.
4. The user stays in control: stop at any time, confirm before it drives this computer.

## Accessibility & Inclusion

Respect reduced motion (no springs; short fades) and system light/dark for the Settings and First-run windows.
The island stays black in both themes.
