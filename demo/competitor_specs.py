"""Pinned competitor identities and prompt descriptions. No binary is downloaded at run time."""
from pathlib import Path

PW_VERSION = "0.0.86"
AB_VERSION = "0.45.0"
WDIO_VERSION = "4.3.0"
CDT_VERSION = "1.16.0"
# Exact ChromeDriver bridge matching the Playwright browser revision used by demo.browser (not a browser download).
CHROMEDRIVER_VERSION = "159.0.8154.6"
# npm publish dates checked 2026-12-10. The brief explicitly requested the four pins above; the last three are
# newer than the normal two-week supply-chain gate and are documented as exceptions in the compare README.
PUBLISHED_AT = {
    "@playwright/mcp": {PW_VERSION: "2026-11-18T18:54:16Z"},
    "agent-browser": {AB_VERSION: "2026-11-25T20:46:43Z"},
    "@wdio/mcp": {WDIO_VERSION: "2026-12-02T07:28:57Z"},
    "chrome-devtools-mcp": {CDT_VERSION: "2026-12-09T14:55:26Z"},
}
BIN_DIR = Path(__file__).resolve().parents[1] / ".cache/competitors/node_modules/.bin"
COMPETITOR_CONFIGS = ("pw-mcp", "pw-mcp-compact", "agent-browser", "pw-mcp+observe", "wdio-mcp", "cdt-mcp")
COMPETITOR_HINTS = {
    "pw-mcp": "Call browser_snapshot() to view the page and use its refs as browser_click(target). Actions return a page summary that may include a snapshot or a link to it. Call browser_snapshot() for the current view.",
    "pw-mcp-compact": "Call browser_snapshot(depth=3) or request a target subtree for a compact view. Use browser_find(text) to locate elements and their refs, then pass a ref as the target of Playwright actions. Actions return no automatic view.",
    "agent-browser": "Call agent_browser_snapshot() for interactive elements and pass its @refs as the selector of click/fill/select actions. Use agent_browser_open(url) to navigate and agent_browser_get_text(selector) or the snapshot text to read.",
    "wdio-mcp": "The browser session is already attached. Call snapshot() for the accessibility tree and pass its eN refs as the selector of click_element, set_value, select_option, or batched perform_actions. Use navigate(url) to navigate.",
    "cdt-mcp": "Call list_pages() and use the listed pageId where a tool requires it. Call take_snapshot(pageId) for the accessibility tree and pass its uid values to click, fill, or fill_form. Use navigate_page to navigate.",
    "pw-mcp+observe": "Call observe() for a goal digest, find(query) for controls, read(query) for facts, and inspect(id) for details. Pass ids from observe/find as the target of Playwright actions. Actions return a fresh goal digest.",
}

# Prompt names only: the actual Playwright tools/list is fetched unchanged from the binary. For the compare arms these
# tuples mirror the pinned inventories after the benchmark removes free-form code/host-file tools; keep them in sync
# with demo.competitors.HIDDEN_TOOLS.
PW_VISIBLE_TOOLS = (
    "browser_click", "browser_close", "browser_console_messages", "browser_drag", "browser_drop",
    "browser_emulate_media", "browser_file_upload", "browser_fill_form", "browser_find", "browser_handle_dialog",
    "browser_hover", "browser_navigate", "browser_navigate_back", "browser_network_request",
    "browser_network_requests", "browser_press_key", "browser_resize", "browser_select_option", "browser_snapshot",
    "browser_tabs", "browser_take_screenshot", "browser_type", "browser_wait_for",
)
AGENT_BROWSER_VISIBLE_TOOLS = (
    "agent_browser_back", "agent_browser_check", "agent_browser_click", "agent_browser_close", "agent_browser_fill",
    "agent_browser_flow_list", "agent_browser_flow_run", "agent_browser_flow_save", "agent_browser_flow_steps",
    "agent_browser_forward", "agent_browser_get_text", "agent_browser_get_title", "agent_browser_get_url",
    "agent_browser_open", "agent_browser_press", "agent_browser_read", "agent_browser_reload",
    "agent_browser_screenshot", "agent_browser_scroll", "agent_browser_select", "agent_browser_snapshot",
    "agent_browser_tab_close", "agent_browser_tab_list", "agent_browser_tab_new", "agent_browser_tab_switch",
    "agent_browser_tools_profiles", "agent_browser_type", "agent_browser_uncheck", "agent_browser_wait_for_load",
    "agent_browser_wait_for_selector", "agent_browser_wait_for_text", "agent_browser_wait_ms",
)
WDIO_VISIBLE_TOOLS = (
    "click_element", "close_session", "get_screenshot", "get_tabs", "navigate", "perform_actions", "press_key",
    "query_docs", "scroll", "select_option", "set_value", "snapshot", "switch_frame", "switch_tab",
)
CDT_VISIBLE_TOOLS = (
    "click", "close_page", "drag", "emulate", "fill", "fill_form", "get_console_message", "get_css_styles",
    "get_network_request", "handle_dialog", "hover", "lighthouse_audit", "list_console_messages",
    "list_network_requests", "list_pages", "navigate_page", "new_page", "performance_analyze_insight",
    "performance_start_trace", "performance_stop_trace", "press_key", "resize_page", "screencast_start",
    "screencast_stop", "select_page", "take_heapsnapshot", "take_screenshot", "take_snapshot", "type_text",
    "upload_file", "wait_for",
)

def competitor_tools(config):
    if config == "agent-browser":
        return AGENT_BROWSER_VISIBLE_TOOLS + ("done",)
    if config == "wdio-mcp":
        return WDIO_VISIBLE_TOOLS + ("done",)
    if config == "cdt-mcp":
        return CDT_VISIBLE_TOOLS + ("done",)
    if config == "pw-mcp+observe":
        names = ("browser_snapshot", "browser_find", "browser_click", "browser_type", "browser_navigate", "browser_navigate_back")
        return names[2:] + ("observe", "find", "inspect", "read", "done")
    return PW_VISIBLE_TOOLS + ("done",)


def pw_args(config, endpoint):
    return ["--cdp-endpoint", endpoint, "--timeout-settle", "0"] + ([] if config == "pw-mcp" else ["--snapshot-mode", "none"])

# Complete inventory from the pinned Playwright binary, including optional capabilities.
# False means no owner load/settle wait. Arbitrary code and unknown tools are conservative.
PW_PAGE_CHANGING = {
    'browser_annotate': True,
    'browser_check': True,
    'browser_click': True,
    'browser_close': True,
    'browser_console_clear': False,
    'browser_console_messages': False,
    'browser_cookie_clear': True,
    'browser_cookie_delete': True,
    'browser_cookie_get': False,
    'browser_cookie_list': False,
    'browser_cookie_set': True,
    'browser_drag': True,
    'browser_drop': True,
    'browser_emulate_media': True,
    'browser_evaluate': True,
    'browser_file_upload': True,
    'browser_fill_form': True,
    'browser_find': False,
    'browser_generate_locator': False,
    'browser_get_config': False,
    'browser_handle_dialog': True,
    'browser_hide_highlight': True,
    'browser_highlight': True,
    'browser_hover': True,
    'browser_keydown': True,
    'browser_keyup': True,
    'browser_localstorage_clear': True,
    'browser_localstorage_delete': True,
    'browser_localstorage_get': False,
    'browser_localstorage_list': False,
    'browser_localstorage_set': True,
    'browser_mouse_click_xy': True,
    'browser_mouse_down': True,
    'browser_mouse_drag_xy': True,
    'browser_mouse_move_xy': True,
    'browser_mouse_up': True,
    'browser_mouse_wheel': True,
    'browser_navigate': True,
    'browser_navigate_back': True,
    'browser_navigate_forward': True,
    'browser_network_clear': False,
    'browser_network_request': False,
    'browser_network_requests': False,
    'browser_network_state_set': True,
    'browser_pdf_save': False,
    'browser_press_key': True,
    'browser_press_sequentially': True,
    'browser_reload': True,
    'browser_resize': True,
    'browser_resume': True,
    'browser_route': False,
    'browser_route_list': False,
    'browser_run_code_unsafe': True,
    'browser_select_option': True,
    'browser_sessionstorage_clear': True,
    'browser_sessionstorage_delete': True,
    'browser_sessionstorage_get': False,
    'browser_sessionstorage_list': False,
    'browser_sessionstorage_set': True,
    'browser_set_storage_state': True,
    'browser_snapshot': False,
    'browser_start_recording': False,
    'browser_start_tracing': False,
    'browser_start_video': False,
    'browser_stop_recording': False,
    'browser_stop_tracing': False,
    'browser_stop_video': False,
    'browser_storage_state': False,
    'browser_tabs': True,
    'browser_take_screenshot': False,
    'browser_type': True,
    'browser_uncheck': True,
    'browser_unroute': False,
    'browser_verify_element_visible': False,
    'browser_verify_list_visible': False,
    'browser_verify_text_visible': False,
    'browser_verify_value': False,
    'browser_video_chapter': False,
    'browser_video_hide_actions': False,
    'browser_video_show_actions': False,
    'browser_wait_for': False,
    'browser_webmcp_call': True,
    'browser_webmcp_list': False,
}

AB_PAGE_CHANGING = {
    # Pre-0.45 CLI wrapper names retained for compatibility with older synthetic tests/logs.
    "snapshot": False, "get_text": False, "click": True, "fill": True, "select": True,
    "press": True, "open": True, "back": True,
    # 0.45 MCP core inventory.
    "agent_browser_back": True,
    "agent_browser_check": True,
    "agent_browser_click": True,
    "agent_browser_close": True,
    "agent_browser_eval": True,
    "agent_browser_fill": True,
    "agent_browser_flow_list": False,
    "agent_browser_flow_run": True,
    "agent_browser_flow_save": False,
    "agent_browser_flow_steps": False,
    "agent_browser_forward": True,
    "agent_browser_get_text": False,
    "agent_browser_get_title": False,
    "agent_browser_get_url": False,
    "agent_browser_open": True,
    "agent_browser_press": True,
    "agent_browser_read": False,
    "agent_browser_reload": True,
    "agent_browser_screenshot": False,
    "agent_browser_scroll": True,
    "agent_browser_select": True,
    "agent_browser_snapshot": False,
    "agent_browser_tab_close": True,
    "agent_browser_tab_list": False,
    "agent_browser_tab_new": True,
    "agent_browser_tab_switch": True,
    "agent_browser_tools_profiles": False,
    "agent_browser_type": True,
    "agent_browser_uncheck": True,
    "agent_browser_wait_for_load": False,
    "agent_browser_wait_for_selector": False,
    "agent_browser_wait_for_text": False,
    "agent_browser_wait_ms": False,
}

WDIO_PAGE_CHANGING = {
    "click_element": True,
    "close_session": True,
    "enable_tools": False,
    "execute_script": True,
    "get_screenshot": False,
    "get_tabs": False,
    "navigate": True,
    "perform_actions": True,
    "press_key": True,
    "query_docs": False,
    "save_code": False,
    "scroll": True,
    "select_option": True,
    "set_value": True,
    "snapshot": False,
    "start_session": True,
    "switch_frame": False,
    "switch_tab": True,
}

CDT_PAGE_CHANGING = {
    "click": True,
    "close_page": True,
    "drag": True,
    "emulate": True,
    "evaluate_script": True,
    "fill": True,
    "fill_form": True,
    "get_console_message": False,
    "get_css_styles": False,
    "get_network_request": False,
    "handle_dialog": True,
    "hover": True,
    "lighthouse_audit": True,
    "list_console_messages": False,
    "list_network_requests": False,
    "list_pages": False,
    "navigate_page": True,
    "new_page": True,
    "performance_analyze_insight": False,
    "performance_start_trace": False,
    "performance_stop_trace": False,
    "press_key": True,
    "resize_page": True,
    "screencast_start": False,
    "screencast_stop": False,
    "select_page": True,
    "set_logpoints": True,
    "take_heapsnapshot": False,
    "take_screenshot": False,
    "take_snapshot": False,
    "type_text": True,
    "upload_file": True,
    "wait_for": False,
}

PAGE_CHANGING = {**PW_PAGE_CHANGING, **AB_PAGE_CHANGING, **WDIO_PAGE_CHANGING, **CDT_PAGE_CHANGING}

def page_changing(name, args):
    if name == "browser_tabs":
        return args.get("action") != "list"
    return PAGE_CHANGING.get(name, True)
