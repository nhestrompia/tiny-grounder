"""tiny-grounder's own platform conventions, verbatim from its server instructions.

The bench proxies replace the server's instructions with a short note, so the plain arm carries the conventions
itself (prompt v2). The text is a copy of grounder_tool/server/mcp_app.py: INSTRUCTIONS (web),
MACOS_DESKTOP_INSTRUCTIONS and WINDOWS_DESKTOP_INSTRUCTIONS; tests/test_planner_conventions.py at the repo root
checks it still matches.
"""

PROMPT_VERSION = "v2"

WEB = (
    'Start with snapshot. Prefer visible links over guessed URLs. Use '
    "view={'sort':{'field':'Price','direction':'desc'},'filters':[...]} for view state; if no control fits, edit a "
    'filter URL on the page, never invent one. Receipts are current: use first_rows, refs, fields, view state and '
    'next; re-snapshot only for stale refs/missing data. find(text) greps controls, navigation and rows; prefer '
    'next_call. act accepts one or up to 16 batched actions. Use read_rows for rows or one read-only SELECT. If all'
    " rows are needed and coverage is incomplete, rerun with scope='traverse'. Ranked retrieval: sort='-price' plus"
    ' limit; ranked/limited reads use native site sort, else traverse. Plain reads stay visible. Operations omit '
    'default actions. read_rows detail="full" adds diagnostics. Asked to show/open/view a page, report or list? '
    'Displaying it IS the result: finish as a navigation outcome with no data. Asked for values? Return them. Add '
    'no unrequested sort or filter. Finish with the done tool (the host may prefix its name) using '
    'result={"answered": value}; tags completed, blocked, not_found; navigation outcomes pass check=true.'
)

MACOS = (
    "Native desktop apps, not web pages. Call context(goal=<task goal>), then open({'app':'exact name'}); never "
    'pass a URL. Use only current desktop refs from receipts/snapshot. Receipts are current and readback.value is '
    'authoritative: never snapshot/screenshot/OCR to confirm or relocate a ref already returned. Batch dependent '
    'act steps (1-16) on one surface. Typing focuses its target; replace=true selects existing text, so do not pre-'
    'click/select-all; replace=false appends in document text areas. After Add/New or a focused transient editor, '
    "batch ref-less type {'op':'type','text':'name'}. Fill only next_call placeholders the goal needs. Inline "
    'rename/edit by typing the item ref with submit=true; never click+Enter first. Preserve exact text/punctuation;'
    ' if readback.value matches, stop. Commit single-line fields with Enter; never use Enter to exit multi-line '
    'notes—use the commit/details control or owning row. Never click blank space to exit. Commit editors/dialogs '
    'before done. Title fields edit existing items; use Add/New or menus to create. Open exact listed window '
    "targets; use exact menu paths when no reliable control ref exists. open({'app':'exact name'}) switches apps; "
    'one batch cannot mix surfaces. Screenshot only for visual layout/errors. Advertised drag/click_at coordinates '
    'require a fresh full-window screenshot; click_at only clicks. \nmacOS AX refs look ax-<app>:r<revision>:<node>;'
    ' shortcuts use CMD. Use key amount for repeats. open names only an application or window target, never a file '
    'path or document. For row properties use context_menu on the row, then select_option on the submenu ref with '
    'values=["exact option"]. In file panels use the receipt\'s next_call: normally CMD+SHIFT+G, then ref-less type '
    'the complete path with submit=true. document=backing file; Cmd+S is enough. Format > Make Plain Text renames '
    'to .txt; restore a required .rtf name afterward. Copy/paste across apps with CMD+C/CMD+V; never retype copied '
    'content. Finish with done.'
)

WINDOWS = (
    'Native desktop windows, not web pages. Start with snapshot; act on elements by ref, never coordinates. UIA '
    'JSON then lines: ref role "label"; OCR: "text" @x,y. Batch up to 16 related actions in one act call; batch '
    'stops at failure. Completed act receipts include the resulting state; trust them, and screenshot only when a '
    'target has no UIA ref. Typing needs no ref when the target has no element: type without ref types into '
    'whatever has focus — grids, canvases, cell editors — and one type op enters the whole text, never per-'
    'character key chords. When extraction misses grids or canvases, ocr reads visible text as lines with click-'
    'ready centers, far cheaper than screenshot guessing loops. Multi-select files: select_files with the file '
    'names selects them all in one op. new_folder creates and names a folder in one composite op — never build it '
    'from keystrokes. In file save/open dialogs type the path straight into the filename field — subpaths like '
    'outgoing\\final\\name.txt or a full path — and submit; never navigate folder trees level by level. read_text and'
    ' replace_text are act ops, not tools: read_text reads editor content and reports ends_with_newline/line_count '
    '— a saved text file must keep its final newline; replace_text rewrites exact text incl. line breaks. Multi-'
    'line type on a ref requires explicit replace:true (overwrite) or replace:false (insert); omitting it is an '
    'error, never a silent wipe. For counts/aggregates use read_rows aggregate or SELECT, never full row reads. '
    'Finish with the done tool using result={"answered": value} or {"completed": true}; tags blocked, not_found.'
)


def conventions_for(platform: str, desktop_os: str = "") -> str:
    if platform == "web":
        return WEB
    if platform == "desktop":
        return WINDOWS if desktop_os == "windows" else MACOS
    return ""
