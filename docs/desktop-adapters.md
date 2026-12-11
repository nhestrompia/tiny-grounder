# Desktop adapters: macOS AX and Windows UI Automation

## Snapshot-first tool surface

Web, AX, and UIA use the same MCP actions and reads. The server exposes native visual reads only when the desktop adapter supports them:

- `snapshot(surface?, text?, root?, budget?)` — read the active window/tab as ordered surface identity, navigation landmarks (menus, tabs with selected state, sidebars, category trees), active filters/sort, semantically named collections (visible/total, ready state, fields, one sample row with refs, one executable `read_rows` example) and other controls. No surface argument is required; `text` folds in the old `find`; `root` scopes a subtree. The budget covers the whole reply.
- `open(destination, view?)` — open a URL/app/window/document, or navigate to a named destination through a bounded (≤6 hop) deterministic search over visible safe navigation edges with menu/hover expansion, loop protection, deterministic arrival verification and at most 3 ambiguity candidates. `view` applies sort/filter settings only through visible safe controls. The receipt reports status, identity+revision, requested predicates vs observed values, path and side effects, active view state, collection readiness/coverage, the first relevant row with a fresh ref and a valid next call.
- `act(action)` — one discriminated-union action on a ref from the latest snapshot, or an ordered list of 1 to 16 actions on one surface. A batch stops at the first failure or target change, returns per-step receipts plus one final `record_diff`, and never rolls back completed steps; surface and revision are inferred from the ref and stale refs fail closed with strict identity.
- `screenshot(surface?, ref?, inline?)` — desktop only: capture exactly one registered window, or the element behind a ref, as PNG. Returns a private file path by default; `inline=true` inlines base64 only for images up to 64 KiB.
- `ocr(surface?, ref?)` — desktop only on macOS: read text lines from the captured window with the bundled Vision helper. Not available on UIA.
- `read_rows(collection, ...)` — typed row reads (visible preview by default) and aggregates (full-population traversal by default) with forgiving normalization: operator aliases (`=`, `==`, `!=`, `>=`, `<=`, `>`, `<`), measure `count`, and collection resolution by semantic name, label or unique kind. The normalized plan is echoed in the reply.
- `done(result?, check?)` — validate and acknowledge the terminal result; optional `check=true` performs at most one evidence/navigation/coverage self-check before acknowledgement.

The legacy `surfaces/open/observe/find/act/wait_for/query/done` surface is registered only with the explicit `--compat-v1` server flag.

Desktop navigation edges include native hierarchical collections: AX outline/sidebar rows and UIA tree items become tree edges even when the backing native row has an empty accessibility label. Leaf detection uses disclosure-triangle presence, because AX reports `expanded=false` on rows that cannot expand at all. Explicit menu paths (for example `Fixture > Mark Ready`) are invisible in the window snapshot, so when no path segment matches a visible edge the adapter's native menu capability dispatches the path directly and the window fingerprint verifies the effect.

The MCP core is OS-neutral. It talks to `grounder_tool.server.adapter.SurfaceAdapter` for every live surface. Native desktop transports additionally implement `DesktopAdapter`:

- `surfaces()` — top-level application/window registry.
- `snapshot(surface) -> records.Page` — one window in the shared element/collection model.
- `act(surface, action, node_id=None)` — one validated native action.
- `open_target(kind, target, disposition)` — application, document, window or menu path where supported.
- `crop_bounds(surface, node_id)` — screen-space bounds for visual fallback.

Unsupported operations are capability flags, not platform branches in the core. `extract()` is the generic alias for `snapshot()` and `dispatch()` is the generic alias for `act()`.

## macOS AX

`grounder_tool/server/ax.py` implements live observation and input with the project's Swift `axdump` binary. Application opening uses `/usr/bin/open -a`; no third-party Python macOS package is required. The released `macosx_12_0_universal2` wheel contains prebuilt `axdump`, `ocrlines` and `mouseclick` helpers for Apple silicon and Intel Macs, so `uvx tiny-grounder` or `pip install tiny-grounder` needs no Swift build step. Linux and Windows installs use the pure Python wheel and do not install these macOS helpers.

At runtime each helper is resolved first from the wheel's packaged `grounder/extract/macos/bin` directory and then from the development build in `grounder/extract/macos/.build/release`. In a source checkout, build the development helpers once with:

```sh
cd grounder/extract/macos && swift build -c release
```

A wheel built locally on macOS includes universal helpers by default. Set `TINY_GROUNDER_PURE_WHEEL=1` only when intentionally building the helper-free pure Python wheel.

### macOS privacy permissions and upgrades

Grant **Accessibility** permission to the application that launches the MCP server: the terminal when you run `uvx tiny-grounder` yourself, or the agent/host application when it launches the server. macOS normally attributes the helper processes to that responsible host application. Accessibility is required for reading application UI trees and sending input.

Grant **Screen Recording** permission to the same host application for `screenshot` and `ocr`. Without it, AX observation and ref-based actions can still work, but window capture and OCR fail closed.

The three helpers are ad-hoc signed (`codesign -s -`) with stable identifiers under `com.github.nhestrompia.tiny-grounder`. They have no Developer ID identity. Because permission is normally granted to the responsible host application, upgrading `tiny-grounder` normally does not reset Accessibility or Screen Recording permission. The stable helper identifiers also keep direct helper identity unchanged as far as ad-hoc signing allows. macOS can still re-prompt after the host application itself changes its signing identity or after an OS policy change; in that case re-enable the host application in System Settings.

AX concepts map directly onto the shared model: `AXTable`/outline rows become collections, `AXCheckBox`/`AXRadioButton` expose checked state, text fields expose non-secret values, editable filename cells populate table cells, static text exposes native readouts such as Calculator's display, and disclosure/tree rows expose expansion state. Secure text values are never read. Volatile OS status-bar chrome identified by AX (`statusBarText`, such as Finder's continuously changing free-space readout) is excluded so it cannot make an otherwise stable surface permanently stale.

### AX action mapping

| MCP action | macOS implementation |
|---|---|
| `click(ref)` | `AXPress`, falling back to `AXConfirm` when advertised |
| `type(ref,text,replace)` | set `AXValue` for text controls; focused Unicode keyboard events only when `AXValue` is not settable |
| `select(ref)` | `AXSelected`, `AXPick`, or ancestor `AXSelectedRows` |
| `set_checked(ref,checked)` | checkbox/radio `AXPress` toggle; radio uncheck is refused |
| `expand(ref,expanded)` | `AXExpanded`, `AXDisclosing`, or the row's disclosure triangle |
| `menu(path)` | activate/raise the exact window, exact menu-bar traversal, reject disabled items, then `AXPick`/`AXPress` |
| `focus()` / `focus(ref)` | activate the target process, raise the selected window, optionally focus the element |
| `scroll(ref|page,direction,pages)` | CGEvent scroll after the owning window is raised and verified frontmost |
| `key(chord)` | CGEvent key chord after the owning window is raised and verified frontmost |

### AX visual reads and coordinate input

`screenshot` captures only the registered window through `screencapture -l<window id>`. The Swift helper checks the process ID, window ID, and bounds before and after capture. The frame reports `units: screen_points`. To convert a screenshot pixel to a click coordinate, use `x = pixel_x * viewport[0] / image_size[0]` and the equivalent formula for `y`. `ocr` runs the bundled Vision `ocrlines` helper and returns text lines with boxes in image pixels. By default, captures go to private temporary files. The server keeps up to 16 files and removes them on close. `inline=true` returns base64 instead for PNGs up to 64 KiB.

`click_at` is disabled unless `--allow-desktop-click-at` (or `allow_desktop_click_at: true` in a policy file) is passed. It requires a fresh full-window screenshot at the exact current revision — crops never authorize coordinates — and is verified against pid, window id, bounds, frontmost application, focused window and occlusion before one CGEvent click is posted without changing focus:

```json
{"action": {"op": "click_at", "surface": "ax-fixture", "revision": 2, "x": 100, "y": 85}}
```

Window targets use `App::exact window title` (for example `Finder::scratch`) when a task must constrain action to one window. Opening waits until that exact window is observable rather than treating process launch as proof that the window exists. Internally a caller can also register an already isolated pid with `register_process`; all extraction and action invocations then carry both pid and window title. This avoids falling back to another window of the same application.

Extraction and actions run through one persistent `axdump --stdio` helper process per adapter. If the helper crashes or times out, read-only calls fall back once to a one-shot invocation, but an action whose request bytes were already written is never replayed: the outcome is unknown and the error says so. Malformed protocol frames are treated as transport failures, not healthy responses.

Every element-targeted action revalidates the revisioned ref, then sends the expected AX role/tag, label and screen-space bounds to `axdump`. The helper re-resolves the node in a fresh traversal and fails closed with `stale_ref` or `invalid_bounds` if identity or position changed. After dispatch the shared core performs the same deterministic record diff used for web actions; adapters do not duplicate diff logic. If a successful native action closes its own window, the action result is terminal success with `surface_closed=true` and all prior records reported as removed rather than a spurious extraction error. `crop_bounds` returns `[x, y, width, height]` in screen points with a top-left origin for visual fallback.

## Windows UI Automation

`grounder/extract/uia.py` contains the platform-neutral converter from a serialized UIA tree to `records.Page`. `grounder_tool/server/uia.py` is the live Windows adapter shell. It requires Windows and the optional extra:

```powershell
pip install tiny-grounder[windows]
```

The extra uses the official `pywinauto` distribution with a `sys_platform == 'win32'` marker; nothing Windows-specific is installed on macOS or Linux.

### UIA mapping

| UIA control type or pattern | Shared record |
|---|---|
| `Button`, `SplitButton` | role `button`; `Invoke` means clickable |
| `Hyperlink` | role `link` |
| `Edit`, `Document` | role `textbox`; `ValuePattern.value` becomes `Element.value` |
| `Search`/`SearchBox` | role `searchbox` |
| `CheckBox` + `TogglePattern` | role `checkbox`; On/Off/Indeterminate → `true`/`false`/`"mixed"` |
| `RadioButton` + `SelectionItemPattern` | role `radio`; selection and ancestor group are retained |
| `ComboBox`, `Spinner` | roles `combobox`, `textbox` |
| `Slider` + `RangeValuePattern` | role `slider`; value is exposed, maximum retained in collection cell state when row-associated |
| `ExpandCollapsePattern` | `expanded=true/false` |
| `Table` or `Grid` with `DataItem` rows | `Collection(kind="table" or "grid")`; header items become columns |
| `List` with `ListItem` rows | `Collection(kind="list")` |
| `Tree` with nested `TreeItem` rows | `Collection(kind="list")` with `depth`, `parent_key`, `expanded` and collapsed `unvisited` |
| `SelectionItemPattern` | row/element `selected` |
| `MenuItem` | role `menuitem` |

### UIA action mapping

| MCP action | Windows UIA implementation |
|---|---|
| `click(ref)` | `InvokePattern.Invoke` |
| `type(ref,text,replace)` | `ValuePattern.SetValue`; sliders use `RangeValuePattern.SetValue` with a numeric value |
| `select(ref)` | `SelectionItemPattern.Select` |
| `set_checked(ref,checked)` | `TogglePattern.Toggle` until the requested state; radio buttons use `SelectionItemPattern.Select` and cannot be unchecked directly |
| `expand(ref,expanded)` | `ExpandCollapsePattern.Expand` or `.Collapse` |
| `menu(path)` | pywinauto exact `menu_select` with `->` path segments |
| `focus()` / `focus(ref)` | window/control `set_focus` |
| `scroll(ref|page,direction,pages)` | UIA scroll support exposed by the control or window |
| `key(chord)` | validated pywinauto `type_keys` sequence after foreground-focus verification; global chords (Alt+Tab, Ctrl+Esc, Windows/Meta) are refused |
| `click_at` | policy-gated coordinate click bound to a fresh full-window capture, with foreground and covered-pixel checks |

Live node resolution walks the same filtered preorder and deterministic id allocation as extraction. Before dispatch it checks control type, label and bounds against the referenced element; mismatch is `stale_ref` or `invalid_bounds`. The Windows-only pywinauto import is confined to the live adapter, while `perform_uia_action` is duck-typed and unit-tested with fakes on every platform.

UIA `screenshot` captures one window in a subprocess (`grounder_tool.server.uia_capture`) through GDI `PrintWindow(PW_RENDERFULLCONTENT)` into a ctypes DIB section, validating pid, visibility and bounds before and after — never a desktop grab, so covered pixels of other applications cannot leak into the capture. Some applications render blank or partial content through PrintWindow; that is a known platform limitation and the blank capture is not an error. Frames use `units: screen_pixels`. The Windows capture, coordinate click and key paths are so far exercised only through cross-platform fakes, not on a live Windows VM; the guest checker described below covers the older operations only.

The serialized-tree schema is JSON and intentionally small:

```json
{
  "title": "Settings",
  "window": {
    "control_type": "Window",
    "name": "Settings",
    "rect": [0, 0, 800, 600],
    "children": [
      {
        "control_type": "CheckBox",
        "name": "Location access",
        "automation_id": "location-toggle",
        "rect": [30, 50, 240, 28],
        "patterns": {"Toggle": {"state": "On"}, "Invoke": {}}
      }
    ]
  }
}
```

Fixtures in `tests/fixtures/uia/` cover an Explorer-style details table, settings toggles/radio buttons/range value, and a hierarchical tree. They exercise the same `views.render` and typed `query` implementation as web and AX pages.

## Safety rules

Desktop and web actions share one configurable `SafetyPolicy`. The default is deliberately conservative:
the web destructive/purchase list (`submit`, `pay`, `buy`, `order`, `purchase`, `checkout`, `delete`,
`remove`, `send`, `confirm`, `transfer`, `place order`) plus native account/credential/disk terms such as
account, sign-in, password, erase, format, empty-trash and permanent-delete patterns. Secure text fields are
never read or written.

Every refusal includes the matched rule id in `risky_action` detail, for example
`rule_id=desktop.blocked.format`. Hosts can therefore relax one exact rule instead of weakening the whole
policy. Pass a JSON file to the MCP server with `--safety-policy`:

```json
{
  "disabled_rule_ids": [],
  "surface_disabled": {"desktop": ["desktop.blocked.format"]},
  "app_disabled": {"fixtureapp": ["desktop.blocked.format"]},
  "additional_rules": [
    {"id": "desktop.custom.launch", "pattern": "launch agent", "surfaces": ["desktop"]}
  ]
}
```

Keys are optional. `disabled_rule_ids` applies globally, `surface_disabled` applies to `web` or `desktop`,
and `app_disabled` applies to a case-normalised native application name. `additional_rules` adds whole-word
or whole-phrase rules; supplying top-level `rules` replaces the default base set for advanced hosts.

Other native guardrails remain independent of the configurable label policy:

- An action may target only an app opened or declared for the host task. `target_app` outside that set is
  refused unless the caller explicitly passes `allow_cross_app=true`.
- Raw CGEvent keyboard/scroll input first raises the exact owning window and verifies that its pid is
  frontmost; failure is an action error rather than input to whichever app happens to be active.
- Coordinate clicking remains disabled on native surfaces.

### Adapter-created document discard

Discard of an unsaved document is modelled explicitly instead of special-casing one application. An adapter
that creates a document registers its exact app and window title in `CreatedDocumentRegistry` with
`register_created_document`. A destructive-looking discard label such as **Delete**, **Discard** or
**Don't Save** is allowed only when all of these are true:

1. the action carries `discard_created_document=true`;
2. the target label is itself a document-discard label;
3. the registry owns that exact app/window pair;
4. the matched rule is only the generic delete/remove rule.

User-owned documents and all other destructive labels remain refused. The registry entry is discarded when
the document lifecycle ends.

## macOS fixture application

`grounder/extract/macos/Fixtures/GrounderFixture` is a repository-owned AppKit fixture process. It contains a
text field, checkbox, radio group, popup, expandable outline, 50-row scrolling table, application menu and
modal-sheet button. It has no documents, persistence, network access or access to user data. Build it with:

```sh
cd grounder/extract/macos/Fixtures/GrounderFixture && swift build -c release
```

`tests/test_desktop_live.py` uses only this fixture process and a Finder window on `runs/desktop-act/scratch`.
The live tests exercise focus, type, key, set-checked on checkbox and radio controls, row selection, outline
expansion, scrolling and a menu action, plus an opt-in fixture-window screenshot/crop/OCR read, and write raw
end-to-end action timings to the ignored `grounder/extract/macos/.build/live-action-latencies.json`. They skip
cleanly when the console is locked, when not on macOS, when Screen Recording permission is missing, or when the
release `axdump` helper is absent.

## Windows fixture application

`grounder/extract/windows/Fixtures/GrounderFixture` is a repository-owned WinForms fixture process. It mirrors the macOS fixture with a text field, checkbox, radio group, combo box, expandable tree, 50-row details list, application menu and modal dialog. It has no documents, persistence, network access or access to user data.

The UTM sync copies the source into the guest. Build it in Windows with the pinned Microsoft .NET SDK by running:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\tg-bootstrap\bootstrap.ps1 -BuildFixture
```

The output executable is `C:\tg\grounder\extract\windows\Fixtures\GrounderFixture\bin\Release\net8.0-windows\GrounderFixture.exe`.

## Live Windows verification

This Mac cannot execute UIA directly. Use the UTM path in `runs/windows/utm/README.md`; after the guest bootstrap and `vm.env` are complete, the host-side sequence is:

```bash
bash runs/windows/utm/connect.sh --test
bash runs/windows/utm/sync.sh --build-fixture
bash runs/windows/utm/run.sh --check
```

The guest-side checker is `python C:\tg\tools\uia_live_check.py`. It uses only disposable or repository-owned targets: a new Notepad document with invented text closed without saving, an Explorer window on invented files under `C:\tg-scratch`, Settings read-only pages, and `GrounderFixture`. It exercises the older supported UIA actions (`click`, `type`, `select`, `set_checked`, `expand`, `menu`, `focus` and `scroll`), waits, explicit and snapshot-navigated `open()` targets, collection extraction and readback. It does not yet cover the newer `key`, `screenshot` or `click_at` operations. It prints exactly one JSON report with per-check latency plus p50/p95 latency; host-side stdout, stderr and metadata are written under `runs/windows/results/`.

WindowsAgentArena is a useful second environment because it already drives Windows UI Automation, but it is heavier than a local VM and should not replace the small fixture suite.
