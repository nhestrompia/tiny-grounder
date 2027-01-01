---
name: Grounder Voice
description: A local voice agent whose only presence is the MacBook notch, briefly grown.
colors:
  island-ink: "#000000"
  island-text: "rgba(255, 255, 255, 0.92)"
  island-text-2: "rgba(255, 255, 255, 0.62)"
  island-text-3: "rgba(255, 255, 255, 0.42)"
  island-fill: "rgba(255, 255, 255, 0.12)"
  island-fill-2: "rgba(255, 255, 255, 0.2)"
  island-mic: "#ff9f0a"
  island-ok: "#30d158"
  island-bad: "#ff453a"
  sheet-bg: "#f2f2f4"
  sheet-surface: "#ffffff"
  sheet-surface-2: "rgba(0, 0, 0, 0.05)"
  sheet-text: "#1d1d1f"
  sheet-text-2: "rgba(0, 0, 0, 0.56)"
  sheet-text-3: "rgba(0, 0, 0, 0.38)"
  sheet-line: "rgba(0, 0, 0, 0.08)"
  sheet-accent: "#007aff"
  sheet-fill-strong: "#0064d2"
  sheet-ok: "#28a745"
  sheet-bad: "#e0382d"
  sheet-warn: "#c25e00"
  sheet-bg-dark: "#1e1e20"
  sheet-surface-dark: "#2a2a2d"
  sheet-text-dark: "#f5f5f7"
  sheet-accent-dark: "#0a84ff"
typography:
  headline:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "17px"
    fontWeight: 650
    lineHeight: "22px"
    letterSpacing: "-0.012em"
  title:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 500
    lineHeight: "18px"
    letterSpacing: "-0.003em"
  body:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "18px"
  label:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: "16px"
  caption:
    fontFamily: "-apple-system, BlinkMacSystemFont, SF Pro Text, Segoe UI Variable Text, Segoe UI, system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 400
    lineHeight: "15px"
rounded:
  hairline: "1px"
  control: "6px"
  ear: "6px"
  notch: "10px"
  group: "10px"
  listen: "12px"
  card: "20px"
  pill: "13px"
spacing:
  xs: "2px"
  sm: "6px"
  md: "10px"
  lg: "12px"
  xl: "18px"
components:
  island-pill:
    backgroundColor: "{colors.island-fill}"
    textColor: "{colors.island-text}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "0 12px"
    height: "26px"
  island-pill-hover:
    backgroundColor: "{colors.island-fill-2}"
  island-pill-primary:
    backgroundColor: "{colors.island-text}"
    textColor: "{colors.island-ink}"
  island-stop:
    backgroundColor: "{colors.island-fill}"
    size: "22px"
  island-card:
    backgroundColor: "{colors.island-ink}"
    textColor: "{colors.island-text}"
    rounded: "{rounded.card}"
    width: "380px"
    padding: "2px 18px 14px"
  sheet-button:
    backgroundColor: "{colors.sheet-surface-2}"
    textColor: "{colors.sheet-text}"
    rounded: "{rounded.control}"
    padding: "0 11px"
    height: "24px"
  sheet-button-primary:
    backgroundColor: "{colors.sheet-fill-strong}"
    textColor: "{colors.sheet-surface}"
    rounded: "{rounded.control}"
    padding: "0 11px"
    height: "24px"
  sheet-group:
    backgroundColor: "{colors.sheet-surface}"
    rounded: "{rounded.group}"
  sheet-row:
    padding: "6px 12px"
    height: "40px"
---

# Design System: Grounder Voice

## Overview

**Creative North Star: "The Notch, Briefly Grown"**

The island is hardware, not a window. On a notched MacBook it is the camera housing itself: pure black, no border, no shadow, no glass, growing sideways when listening and dropping into a compact card when working, then drawing back into the notch. Everything inside it is white system type at three opacities and, at most, one small state dot. It is glanceable and never takes focus.

Settings and First-run are the opposite register: small, quiet sheets that copy the system's own grouped-list settings, follow light and dark, and defer to the island. They use a single system blue and the platform's semantic status colours.

The concept roll was skipped: the brief pinned the world (the MacBook camera housing), so the direction contract has no FORM block and no seed key. This file records the build as shipped.

**Key Characteristics:**
- One black shape whose geometry (width, height, bottom radius) is the whole animation.
- White type at .92 / .62 / .42; no colour inside the island except the one state dot.
- Shape per screen kind: notch, menu bar (no notch), edge (Windows).
- Critically damped spring, interruptible, no bounce; reduced motion removes travel.
- Sheets look native: system font, hairline rings instead of borders, grouped rows.

## Colors

Black and white for the island with one borrowed hardware signal; a neutral system palette for the sheets.

### Primary
- **Mic Live Orange** (island-mic): the macOS microphone-indicator colour. A 7 px dot on the right wing, breathing (1.6 s) only while the mic is live.
- **Verified Green** (island-ok): the same dot on a verified result.
- **Failed Red** (island-bad): the same dot on an error.

### Neutral
- **Camera Housing Black** (island-ink): the island's only surface, in both themes.
- **Island White, three steps** (island-text / -2 / -3): primary line and question; partial transcript, step and waveform; place names, secondary links and subs. Prefers-contrast raises the lower two to .8 and .68.
- **Island Fills** (island-fill / -2): pill, Stop and progress-track backgrounds; the stronger step on hover.
- **Sheet neutrals** (sheet-bg, sheet-surface, sheet-surface-2, sheet-text, -2, -3, sheet-line, with dark counterparts): window ground, grouped-list surface, control fill, text ramp and hairlines.
- **System Blue** (sheet-accent, dark sheet-accent-dark): switches on, links, progress fill, focus rings. **Deep Blue** (sheet-fill-strong) backs filled buttons so white labels pass 4.5:1.
- **Sheet status** (sheet-ok, sheet-bad, sheet-warn; dark: the island's green, red and orange): connection dot, status chips, the low-RAM warning tint.

### Named Rules
**The One Dot Rule.** Inside the island, colour appears only as the single 7 px state dot, with the Mac's own meanings: orange = mic live, green = verified, red = failed. Waveform, progress and buttons stay white.

**The Always Black Rule.** The island is #000 in light and dark appearance; it never follows the theme.

## Typography

**Body Font:** the system face (SF Pro on macOS, Segoe UI Variable on Windows) via the `--font` stack. No custom faces anywhere.

**Character:** the platform's own voice at small, native sizes; tabular numerals in the island and on download percentages.

### Hierarchy
- **Headline** (650, 17px / 22px, -0.012em): First-run step titles only.
- **Title** (500, 13px / 18px): the transcript line and question in the island.
- **Body** (400, 13px / 18px): sheet rows and leads.
- **Label** (500, 12px / 16px): island pills, step line, links; sheet segmented labels, status chips.
- **Caption** (400, 11px / 15px): row sub-descriptions, footer, inline error messages.

### Named Rules
**The System Voice Rule.** Only the system stack; hierarchy comes from weight and white opacity, not size jumps.

## Layout

**The island** lives in a fixed transparent, click-through 480 x 240 window centred on the notch or screen top; only the shape takes pointer events. Its top band matches the notch height; a gap the width of the camera housing stays empty and content sits in a wing on each side (18 px outer padding, 8 px gaps). The card below the band pads 2 / 18 / 14 px; lines truncate with an ellipsis; the question clamps at two lines.

Shape targets per mode and screen kind:
- **Notch:** idle is exactly the notch (its width and height, 10 px bottom radius, no fillets). Listen widens 58 px on each side, keeps the band at notch height and the camera gap, radius 12 px, 6 px fillets. Card is 380 px wide (or notch + 116 if wider), band + content tall, radius 20 px.
- **Menu bar (Mac, no notch):** hidden at rest. Listen is a 156 px shape hanging from the menu bar, band = max(bar height + 6, 28) px, with 6 px concave top fillets. Card 380 px, radius 20 px.
- **Edge (Windows):** hidden at rest. Listen is a plain 156 x 30 px pill (radius 15 px), no fillets. Card 380 px, radius 20 px.

**The sheets** pad 16 / 20 / 14 px (First-run 24 / 24 / 16 px, one step per screen, footer with step dots and Continue). Groups stack 12 px apart; rows are at least 40 px tall, 6 / 12 px padding, 10 px gaps.

## Elevation & Depth

The island is flat: no shadow, no border, no gradient, no blur. Depth is its blackness against the menu bar. The sheets are flat too; structure comes from hairline rings rather than borders or drop shadows.

### Shadow Vocabulary
- **Hairline ring** (`box-shadow: 0 0 0 0.5px var(--line)`): groups, buttons, selects.
- **Row divider** (`box-shadow: inset 0 0.5px 0 var(--line)`): between rows in a group.
- **Keycap** (`0 0 0 0.5px var(--line), 0 1px 0 var(--line)`; hero keycaps `0 2px 0`): shortcut keys only.
- **Segment lift** (`0 0 0 0.5px var(--line), 0 1px 2px rgba(0,0,0,0.08)`): the selected segment.

### Named Rules
**The No Shadow On Hardware Rule.** Nothing on or around the island casts a shadow or carries a stroke; it must read as the notch, not a dark-mode window.

## Shapes

The island has square top corners flush with the screen edge and rounded bottom corners (10 px notch, 12 px listen, 20 px card). Where the shape meets the menu bar on a notched Mac or a notchless Mac, 6 px concave fillets continue it into the edge, as the notch's own corners do; at notch idle the fillets are zero so the shape is the notch exactly. Windows gets no fillets (no camera housing to echo). Inside, controls are full capsules (26 px pills, 22 px round Stop, 2 px progress hairline). Sheets use gently rounded groups (10 px), controls (6 px) and capsule switches.

## Components

### Island Pills
- **Shape:** capsule (13 px radius, 26 px tall, 0 12 px padding), wrap with 6 px gaps.
- **Default:** island-fill on black, white .92 label. **Primary:** white .92 fill, black label; hover pure white.
- **Hover / Active / Focus:** fill steps to island-fill-2 (100 ms); press scales to .97; focus ring 2 px white .62, 2 px offset.

### Stop
- 22 px circle in island-fill with an 8 px rounded square, right wing, shown whenever a task is busy; press scales .92. Replaces the dot when the mic is off.

### Island Card
- Black, 380 px, 20 px bottom radius. Holds one transcript line (title), a step line (label, white .62, place in .42), a 2 px progress track (island-fill, white .62 fill, 300 ms ease-out), a question with pills, or a one-line result with a trailing link. Results hold 3 s, errors 6 s, then the shape returns.

### Waveform and State Dot
- Five 2 x 14 px white .62 bars on the left wing, scaled by level (90 ms linear). The 7 px dot on the right wing carries the one accent.

### Sheet Buttons
- **Shape:** 6 px radius, 24 px tall, 0 11 px padding, hairline ring. **Primary:** Deep Blue, white label, no ring. **Link:** bare System Blue text. Press dims to brightness .94.
- **Focus:** 3 px System Blue ring at 45%, 1 px offset (shared with selects, switches, segments).

### Sheet Controls
- **Switch:** 32 x 18 px capsule, System Blue when on, white 16 px knob (180 ms ease-out).
- **Segmented:** 7 px track in surface-2, selected segment on surface with the segment lift.
- **Shortcut recorder:** keycaps at rest, a 2 px blue ring while recording.
- **Status:** 6 px connection dot and coloured status text; a warning card tinted 10% warn with a 35% warn ring.

## Do's and Don'ts

### Do:
- **Do** animate the island's width, height and radius on the critically damped spring (response 0.34 s), retargeting from the current value and velocity.
- **Do** under reduced motion jump the shape to its target and cross-fade content (120 ms island, 90 to 180 ms body); no travel, no breathing dot.
- **Do** keep the camera gap empty in every notch mode; content lives in the wings and below the band.
- **Do** keep the sheets native: system font, grouped rows, hairline rings, System Blue, light and dark.

### Don't:
- **Don't** add borders, shadows, gradients or glass to the island, or let it follow the theme.
- **Don't** put colour in the island beyond the one state dot, or give the dot meanings other than mic live, verified, failed.
- **Don't** show anything at rest without a notch; the notchless Mac and Windows island is hidden until invoked.
- **Don't** add top fillets on Windows, or at notch idle.
