"""Playwright-backed web adapter for the revisioned MCP server.

The adapter owns browser tabs, physical input, screenshots and live DOM node resolution. Contract
checks, budgets, ranking and query semantics live in the core orchestration modules. Playwright's sync API is thread-bound;
constructing this object is cheap, but all methods that touch the browser must be called on one thread
(the MCP binding uses a one-worker executor).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlparse

from grounder.extract.web import EXTRACTOR_INIT_JS, extract_page_sync
from grounder.records import Page
from grounder_tool.server.adapter import AdapterError
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.netlog import NetLog
from grounder_tool.server.web_js import META_JS, NODE_PROBE_JS, NODE_STATE_JS, STATIC_LINKED_TEXT_JS, STATIC_PARSE_COLLECTIONS_JS

VIEWPORT = {"width": 1280, "height": 800}
NAV_TIMEOUT_MS = 30_000

sync_playwright = None
PlaywrightError = Exception


def _playwright_api() -> None:
    global sync_playwright, PlaywrightError
    if sync_playwright is None:
        from playwright.sync_api import Error as error_type
        from playwright.sync_api import sync_playwright as playwright_factory

        sync_playwright = playwright_factory
        PlaywrightError = error_type


MUTATION_TRACKER_INIT_JS = r"""
(() => {
  if (window.__grounderMutationState) return;
  const state = { count: 0, last: 0, pending: 0, requests: new Map(), nextRequest: 1, networkCount: 0, inputStartedAt: null, inputNetworkCount: 0 };
  window.__grounderMutationState = state;
  const now = () => performance.timeOrigin + performance.now();
  const mark = () => { state.count += 1; state.last = now(); };
  const begin = () => {
    state.networkCount = (state.networkCount || 0) + 1;
    const started = now();
    if (state.inputStartedAt != null && started >= state.inputStartedAt - 5) {
      state.inputNetworkCount = (state.inputNetworkCount || 0) + 1;
    }
    const id = state.nextRequest++;
    state.requests.set(id, { started, type: "", url: "" });
    state.pending = state.requests.size;
    return id;
  };
  const finish = (id) => {
    if (state.requests.delete(id)) state.pending = state.requests.size;
  };
  try {
    state.observer = new MutationObserver(mark);
    state.observer.observe(document, {
      subtree: true, childList: true, attributes: true, characterData: true,
    });
  } catch (e) {}
  if (window.fetch && !window.fetch.__grounderNetworkWrapped) {
    const originalFetch = window.fetch;
    const wrappedFetch = function (...args) {
      const id = begin();
      const info = state.requests.get(id);
      info.type = "fetch";
      info.url = String(args[0] && args[0].url || args[0] || "");
      let result;
      try {
        result = originalFetch.apply(this, args);
      } catch (error) {
        finish(id);
        throw error;
      }
      Promise.resolve(result).then(() => finish(id), () => finish(id));
      return result;
    };
    Object.defineProperty(wrappedFetch, "__grounderNetworkWrapped", { value: true });
    window.fetch = wrappedFetch;
  }
  if (window.XMLHttpRequest && !XMLHttpRequest.prototype.send.__grounderNetworkWrapped) {
    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url, ...args) {
      this.__grounderRequestInfo = { type: "xhr", url: String(url || "") };
      return originalOpen.call(this, method, url, ...args);
    };
    XMLHttpRequest.prototype.send = function (...args) {
      const id = begin();
      Object.assign(state.requests.get(id), this.__grounderRequestInfo || {});
      this.addEventListener("loadend", () => finish(id), { once: true });
      try {
        return originalSend.apply(this, args);
      } catch (error) {
        finish(id);
        throw error;
      }
    };
    Object.defineProperty(XMLHttpRequest.prototype.send, "__grounderNetworkWrapped", { value: true });
  }
})();
"""

DOM_QUIESCENCE_JS = r"""
({ capMs, quietMs, networkCapMs, inputStartedAt }) => new Promise((resolve) => {
  const state = window.__grounderMutationState || { count: 0, last: 0, requests: new Map() };
  const startCount = state.count;
  const clock = () => performance.timeOrigin + performance.now();
  const started = clock();
  let localLast = 0;
  let timer = 0;
  let observer = null;
  let done = false;
  const relevantPending = (now) => {
    if (inputStartedAt == null) return 0;
    let pending = 0;
    for (const [id, request] of state.requests) {
      const requestStarted = request.started || request;
      if (now - requestStarted > networkCapMs) {
        state.requests.delete(id);
        state.pending = state.requests.size;
        continue;
      }
      if (requestStarted >= inputStartedAt - 5) pending += 1;
    }
    return pending;
  };
  const finish = (result) => {
    if (done) return;
    done = true;
    clearTimeout(timer);
    if (observer) observer.disconnect();
    resolve(result);
  };
  const check = () => {
    if (done) return;
    const now = clock();
    const quietSince = Math.max(started, state.last || 0, localLast);
    const elapsed = now - started;
    const pending = relevantPending(now);
    const domReady = now - quietSince >= quietMs || elapsed >= capMs;
    if (pending === 0 && domReady) {
      finish({ elapsedMs: elapsed, mutations: state.count - startCount, pending, capped: elapsed >= capMs && now - quietSince < quietMs });
      return;
    }
    if (elapsed >= networkCapMs + quietMs) {
      finish({ elapsedMs: elapsed, mutations: state.count - startCount, pending, capped: true });
      return;
    }
    clearTimeout(timer);
    if (pending) {
      timer = setTimeout(check, 8);
      return;
    }
    const delay = Math.max(1, Math.min(
      quietMs - (now - quietSince),
      capMs - elapsed,
      networkCapMs + quietMs - elapsed,
    ));
    timer = setTimeout(check, delay);
  };
  try {
    observer = new MutationObserver(() => {
      localLast = clock();
      check();
    });
    observer.observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
  } catch (e) {}
  check();
})
"""

WEB_CAPABILITIES: dict[str, bool] = {
    "surfaces": True,
    "open_url": True,
    "open_surface": True,
    "open_new": True,
    "extract": True,
    "screenshot": True,
    "click": True,
    "hover": True,
    "type": True,
    "select_option": True,
    "set_checked": True,
    "key": True,
    "back": True,
    "scroll": True,
    "click_at": False,
    "select": True,
    "fill": True,
    "focus": True,
    "wait": True,
    "modal_ownership": True,
    "frames": True,
}

CAPABILITY_NOTES: dict[str, str] = {
    "frames": "same-origin frames are extracted; actions inside frames use refs rather than coordinates",
}


class WebAdapter:
    """Browser-tab adapter used by the platform-neutral core."""

    name = "web"
    capabilities: ClassVar[dict[str, bool]] = dict(WEB_CAPABILITIES)
    capability_notes: ClassVar[dict[str, str]] = dict(CAPABILITY_NOTES)
    settled_after_open = True
    settled_after_dispatch = True

    def __init__(
        self,
        *,
        headless: bool = True,
        storage_state: str | Path | None = None,
        allowed_schemes: tuple[str, ...] = ("http", "https"),
        allowed_origins: tuple[str, ...] = (),
        settle_ms: int = 150,
        safety_policy: SafetyPolicy | None = None,
        net_log: str | Path | None = None,
    ) -> None:
        self.headless = headless
        self.storage_state = str(storage_state) if storage_state else ""
        self.allowed_schemes = set(allowed_schemes)
        self.allowed_origins = {origin.rstrip("/") for origin in allowed_origins if origin}
        self.settle_ms = settle_ms
        self.safety_policy = safety_policy or SafetyPolicy.default()
        self.net_log = NetLog(net_log) if net_log else None
        self.safety_ms_total = 0.0
        self.settle_ms_total = 0.0
        self._playwright = None
        self._browser = None
        self._context = None
        self._pages: dict[str, Any] = {}
        self._ids_by_page: dict[int, str] = {}
        self._document_responses: dict[str, dict[str, Any]] = {}
        self._status_tracked_pages: set[str] = set()
        self._navigation_generations: dict[str, int] = {}
        self._network_generations: dict[str, int] = {}
        self._input_generations: dict[str, int] = {}
        self._extraction_cache: dict[str, tuple[dict[str, Any], Page]] = {}
        self._next_surface = 1
        self.active_surface = ""
        self._static_user_agent = ""
        self._hidden_page_ids: set[int] = set()
        self._parallel_open_batch: dict[str, Any] | None = None

    # ---- lifecycle and surfaces -----------------------------------------------------

    def _ensure_browser(self) -> None:
        if self._context is not None:
            return
        _playwright_api()
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=self.headless)
            kwargs: dict[str, Any] = {"viewport": VIEWPORT}
            if self.storage_state:
                kwargs["storage_state"] = self.storage_state
            self._context = self._browser.new_context(**kwargs)
            self._context.add_init_script(MUTATION_TRACKER_INIT_JS + "\n" + EXTRACTOR_INIT_JS)
            self._context.set_default_timeout(NAV_TIMEOUT_MS)
            if self.net_log is not None:
                self.net_log.attach(self._context)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
        if self.net_log is not None:
            self.net_log.close()
        self._playwright = self._browser = self._context = None
        self._pages.clear()
        self._ids_by_page.clear()
        self._document_responses.clear()
        self._status_tracked_pages.clear()
        self._navigation_generations.clear()
        self._network_generations.clear()
        self._input_generations.clear()
        self._extraction_cache.clear()
        self._hidden_page_ids.clear()
        self._parallel_open_batch = None
        self.active_surface = ""

    def _guard(self, action):
        try:
            return action()
        except PlaywrightError as exc:
            raise AdapterError("browser_error", str(exc).splitlines()[0]) from exc

    def _track_document_responses(self, page, surface: str) -> None:
        """Track the main-frame document response for both goto and click-driven navigation."""
        if surface in self._status_tracked_pages:
            return
        self._status_tracked_pages.add(surface)

        def navigation_request(request) -> bool:
            try:
                return bool(request.is_navigation_request() and request.frame == page.main_frame)
            except Exception:
                return False

        def current_surface() -> str:
            return self._ids_by_page.get(id(page), surface)

        def started(request) -> None:
            if navigation_request(request):
                self._document_responses[current_surface()] = {"url": request.url, "status": None}

        def finished(response) -> None:
            try:
                main_frame_document = bool(
                    response.request.is_navigation_request() and response.frame == page.main_frame
                )
                if main_frame_document:
                    self._document_responses[current_surface()] = {"url": response.url, "status": int(response.status)}
            except Exception:
                pass

        page.on("request", started)
        page.on("response", finished)

    def _page_id(self, page) -> str:
        key = id(page)
        if key not in self._ids_by_page:
            sid = f"web-{self._next_surface}"
            self._next_surface += 1
            self._ids_by_page[key] = sid
            self._pages[sid] = page
            self._navigation_generations[sid] = 0

            def document_loaded(*, surface=sid, tracked_page=page) -> None:
                current = self._ids_by_page.get(id(tracked_page), surface)
                self._navigation_generations[current] = self._navigation_generations.get(current, 0) + 1

            page.on("domcontentloaded", lambda _page: document_loaded())
        sid = self._ids_by_page[key]
        self._track_document_responses(page, sid)
        return sid

    def navigation_generation(self, surface: str) -> int | None:
        return self._navigation_generations.get(surface)

    def network_generation(self, surface: str) -> int | None:
        return self._network_generations.get(surface)

    def input_generation(self, surface: str) -> int:
        return self._input_generations.get(surface, 0)

    def _live_pages(self) -> list[Any]:
        if self._context is None:
            return []
        return [page for page in self._context.pages if not page.is_closed()]

    def _surface_id(self, page) -> str:
        return self._page_id(page)

    def list_surfaces(self) -> list[dict[str, Any]]:
        if self._context is None:
            return []
        out = []
        live_ids = set()
        live_page_ids = {id(page) for page in self._live_pages()}
        self._hidden_page_ids.intersection_update(live_page_ids)
        for page in self._live_pages():
            if id(page) in self._hidden_page_ids:
                continue
            sid = self._surface_id(page)
            live_ids.add(sid)
            try:
                title = page.title()
            except PlaywrightError:
                title = ""
            out.append({
                "id": sid,
                "kind": "web.tab",
                "parent": None,
                "title": title,
                "url": page.url,
                "active": sid == self.active_surface,
                "adapter": self.name,
                "supported_operations": self.supported_operations(),
            })
        for sid in list(self._pages):
            if sid not in live_ids and sid != self.active_surface:
                self._pages.pop(sid, None)
        return out

    def supported_operations(self) -> list[str]:
        return sorted(k for k, enabled in self.capabilities.items() if enabled)

    def _page(self, surface: str):
        page = self._pages.get(surface)
        if page is None or page.is_closed():
            raise AdapterError("unknown_surface", f"unknown or closed web surface {surface!r}")
        return page

    # ---- queued parallel open preloads ----------------------------------------------

    def set_parallel_open_batch(self, batch: dict[str, Any] | None) -> None:
        self._parallel_open_batch = batch
        if batch is not None:
            batch.setdefault("started", False)

    def _start_parallel_preloads(self, batch: dict[str, Any]) -> None:
        if batch.get("started"):
            return
        batch["started"] = True
        self._ensure_browser()
        urls = list(batch.get("urls") or [])
        preloads = batch.setdefault("preloads", {})
        for index, url in enumerate(urls[1:4], 1):
            item: dict[str, Any] = {"url": url, "navigated": False, "loaded": False, "failed": "", "adopted": False}
            try:
                page = self._guard(self._context.new_page)
                self._hidden_page_ids.add(id(page))
                item["page"] = page
                item["surface"] = self._surface_id(page)
                preloads[index] = item

                def frame_navigated(frame, *, item=item, tracked=page) -> None:
                    try:
                        if frame == tracked.main_frame and str(frame.url) not in {"", "about:blank"}:
                            item["navigated"] = True
                    except Exception:
                        pass

                def dom_loaded(_page, *, item=item) -> None:
                    if item.get("navigated"):
                        item["loaded"] = True

                def crashed(_page, *, item=item) -> None:
                    item["failed"] = "page crashed"

                def popup_opened(popup, *, item=item) -> None:
                    self._hidden_page_ids.add(id(popup))
                    item.setdefault("popups", []).append(popup)

                page.on("framenavigated", frame_navigated)
                page.on("domcontentloaded", dom_loaded)
                page.on("crash", crashed)
                page.on("popup", popup_opened)
                # Assigning location returns before the navigation commits. Starting the navigations this
                # way keeps every Playwright call on the owner thread while letting the browser network
                # stack fetch the pages concurrently.
                page.evaluate("url => { window.location.href = url; }", url)
            except Exception as exc:
                item["failed"] = str(exc).splitlines()[0]
                preloads[index] = item

    def note_parallel_open_reuse(self, target: str) -> None:
        """Account for an open satisfied without adapter.open so batch positions cannot drift."""
        batch = self._parallel_open_batch
        if batch is None:
            return
        urls = list(batch.get("urls") or [])
        if urls and target == urls[0]:
            self._start_parallel_preloads(batch)
            return
        index = int(batch.get("next_index") or 1)
        if index < len(urls):
            batch["next_index"] = index + 1
            item = (batch.get("preloads") or {}).get(index)
            if item is not None and target == urls[index]:
                item["adopted"] = True
                self._discard_preload(item)

    def _discard_preload(self, item: dict[str, Any]) -> None:
        page = item.get("page")
        if page is None:
            return
        surface = str(item.get("surface") or self._ids_by_page.get(id(page), ""))
        for popup in item.get("popups") or []:
            try:
                if not popup.is_closed():
                    popup.close()
            except Exception:
                pass
            self._hidden_page_ids.discard(id(popup))
            popup_surface = self._ids_by_page.pop(id(popup), None)
            if popup_surface:
                if self._pages.get(popup_surface) is popup:
                    self._pages.pop(popup_surface, None)
                self._document_responses.pop(popup_surface, None)
                self._status_tracked_pages.discard(popup_surface)
                self._navigation_generations.pop(popup_surface, None)
                self._network_generations.pop(popup_surface, None)
                self._input_generations.pop(popup_surface, None)
                self._extraction_cache.pop(popup_surface, None)
        try:
            if not page.is_closed():
                page.close()
        except Exception:
            pass
        self._hidden_page_ids.discard(id(page))
        self._ids_by_page.pop(id(page), None)
        if surface:
            if self._pages.get(surface) is page:
                self._pages.pop(surface, None)
            self._document_responses.pop(surface, None)
            self._status_tracked_pages.discard(surface)
            self._navigation_generations.pop(surface, None)
            self._network_generations.pop(surface, None)
            self._input_generations.pop(surface, None)
            self._extraction_cache.pop(surface, None)

    def finish_parallel_open_batch(self, batch: dict[str, Any]) -> None:
        if self._parallel_open_batch is batch:
            self._parallel_open_batch = None
        for item in list((batch.get("preloads") or {}).values()):
            if not item.get("adopted"):
                self._discard_preload(item)
        batch.get("preloads", {}).clear()

    def _consume_parallel_preload(self, target: str) -> dict[str, Any] | None:
        batch = self._parallel_open_batch
        if batch is None:
            return None
        urls = list(batch.get("urls") or [])
        if urls and target == urls[0]:
            self._start_parallel_preloads(batch)
            return None
        index = int(batch.get("next_index") or 1)
        if index >= len(urls):
            return None
        batch["next_index"] = index + 1
        item = (batch.get("preloads") or {}).get(index)
        if item is None or target != urls[index]:
            return None
        item["consumed"] = True
        return item

    def _wait_parallel_preload(self, item: dict[str, Any]) -> bool:
        page = item.get("page")
        if page is None:
            return False
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            if item.get("failed") or page.is_closed():
                return False
            if item.get("loaded"):
                break
            try:
                page.wait_for_timeout(10)
            except PlaywrightError:
                return False
        if not item.get("loaded"):
            return False
        record = self._document_responses.get(str(item.get("surface") or "")) or {}
        if not isinstance(record.get("status"), int):
            return False
        try:
            self._settle(page)
        except Exception:
            return False
        return not item.get("failed") and not page.is_closed()

    def _adopt_parallel_page(self, surface: str, item: dict[str, Any]) -> bool:
        page = item.get("page")
        old = self._pages.get(surface)
        temp = self._ids_by_page.get(id(page)) if page is not None else None
        if page is None or old is None or temp is None:
            return False
        self._pages[surface] = page
        if temp != surface:
            self._pages.pop(temp, None)
        self._ids_by_page[id(page)] = surface
        self._ids_by_page.pop(id(old), None)
        response = self._document_responses.pop(temp, None)
        if response is not None:
            self._document_responses[surface] = response
        self._status_tracked_pages.discard(temp)
        self._status_tracked_pages.add(surface)
        self._navigation_generations[surface] = self._navigation_generations.get(surface, 0) + 1
        self._navigation_generations.pop(temp, None)
        self._network_generations[surface] = self._network_generations.pop(temp, 0)
        self._input_generations[surface] = self._input_generations.pop(temp, 0)
        self._extraction_cache.pop(surface, None)
        self._extraction_cache.pop(temp, None)
        self._hidden_page_ids.discard(id(page))
        for popup in item.get("popups") or []:
            self._hidden_page_ids.discard(id(popup))
        item["adopted"] = True
        try:
            page.bring_to_front()
        except PlaywrightError:
            pass
        try:
            old.close()
        except Exception:
            pass
        self.active_surface = surface
        return True

    # ---- opening and extraction -----------------------------------------------------

    def open(self, target: str, disposition: str = "current") -> str:
        self._ensure_browser()
        if target in self._pages:
            page = self._page(target)
            self._guard(page.bring_to_front)
            self.active_surface = target
            return target
        parsed = urlparse(target)
        if parsed.scheme not in self.allowed_schemes:
            raise AdapterError(
                "navigation_refused",
                f"scheme {parsed.scheme or '<none>'!r} is not allowed; allowed: {sorted(self.allowed_schemes)}",
            )
        origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        if self.allowed_origins and origin not in self.allowed_origins:
            raise AdapterError(
                "navigation_refused",
                f"origin {origin!r} is outside the configured web surface scope",
            )
        if disposition not in {"current", "new"}:
            raise AdapterError("invalid_argument", "disposition must be current or new")
        if disposition == "new" or not self.active_surface or self.active_surface not in self._pages:
            page = self._guard(self._context.new_page)
            surface = ""
        else:
            surface = self.active_surface
            page = self._page(surface)
        self._surface_id(page)
        adopted = False
        batch = self._parallel_open_batch
        if batch is not None and list(batch.get("urls") or [])[:1] == [target]:
            self._start_parallel_preloads(batch)
        if disposition == "current" and surface:
            preloaded = self._consume_parallel_preload(target)
            if preloaded is not None:
                if self._wait_parallel_preload(preloaded) and self._adopt_parallel_page(surface, preloaded):
                    page = self._page(surface)
                    adopted = True
                else:
                    self._discard_preload(preloaded)
                    page = self._page(surface)
        if not adopted:
            self._guard(lambda: page.goto(target, wait_until="domcontentloaded", timeout=45_000))
            self._settle(page)
        sid = self._surface_id(page)
        self.active_surface = sid
        return sid

    def response_status(self, surface: str) -> int | None:
        try:
            page = self._page(surface)
        except AdapterError:
            return None
        record = self._document_responses.get(surface) or {}
        status = record.get("status")
        response_url = str(record.get("url") or "").split("#", 1)[0]
        page_url = str(page.url or "").split("#", 1)[0]
        if status is None or response_url != page_url:
            return None
        return int(status)

    def arrival_heading(self, surface: str) -> str:
        """Read the visible arrival heading without changing extraction or navigation."""
        page = self._page(surface)
        return self._guard(lambda: page.locator('h1:visible, h2:visible, [role=heading]:visible').evaluate_all(
            """(items) => ((items.find(item => item.matches('h1, [aria-level="1"]')) || items[0])?.innerText || '')"""
        ))

    def has_visible_loading(self, surface: str) -> bool:
        """Whether a visible progress/spinner indicator is present, regardless of collection extraction state."""
        page = self._page(surface)
        script = """() => [...document.querySelectorAll('.loading-mask,[data-role="spinner"],[role="progressbar"],.spinner,.loader')]
            .some((node) => {
              const style = getComputedStyle(node);
              const rect = node.getBoundingClientRect();
              return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
            })"""
        try:
            return bool(self._guard(lambda: page.evaluate(script)))
        except AdapterError:
            return False

    def _settle(
        self,
        page,
        *,
        after_input: bool = False,
        input_started: float | None = None,
        navigation: dict[str, bool] | None = None,
        navigation_probe_ms: int = 15,
    ) -> None:
        """Wait for navigation/rendering causes rather than a fixed post-action sleep.

        `settle_ms` is the bounded mutation-quiescence budget. Potentially navigating actions receive a
        short propagation probe because Playwright's load-state wait only knows about a navigation after
        the renderer has committed it. Once a navigation request or commit is observed, settling waits
        for the commit and then DOMContentLoaded; otherwise it falls through to DOM/network quiescence.
        """
        started = time.perf_counter()
        if after_input and self.settle_ms:
            probe_ms = max(2, navigation_probe_ms)
            deadline = time.monotonic() + probe_ms / 1000
            while time.monotonic() < deadline:
                if navigation is not None and (navigation.get("requested") or navigation.get("committed")):
                    break
                remaining_ms = max(1, round((deadline - time.monotonic()) * 1000))
                page.wait_for_timeout(min(4, remaining_ms))
        if navigation is not None and navigation.get("requested") and not navigation.get("committed"):
            deadline = time.monotonic() + 3.0
            while not navigation.get("committed") and time.monotonic() < deadline:
                page.wait_for_timeout(10)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3_000)
        except PlaywrightError:
            pass
        if self.settle_ms:
            cap_ms = max(1, int(self.settle_ms))
            quiet_ms = max(50, round(cap_ms / 3))
            document_navigation = bool(
                navigation is not None and navigation.get("requested") and navigation.get("committed")
            )
            quiescence_input_started = None if document_navigation else input_started
            try:
                page.evaluate(DOM_QUIESCENCE_JS, {"capMs": cap_ms, "quietMs": quiet_ms, "networkCapMs": 2_000, "inputStartedAt": quiescence_input_started})
            except PlaywrightError:
                pass
        self.settle_ms_total += (time.perf_counter() - started) * 1000

    def _freshness_probe(self, page, surface: str) -> dict[str, Any] | None:
        """Cheap in-page identity for the currently extracted DOM, or None while navigation is unstable."""
        script = """() => {
          const tracker = !!window.__grounderMutationState;
          const state = window.__grounderMutationState || {};
          let hash = 0;
          let count = 0;
          for (const el of document.querySelectorAll('input,select,textarea')) {
            if (count >= 1000) break;
            const text = [
              el.tagName, el.getAttribute('type') || '', el.value || '',
              'checked' in el ? String(!!el.checked) : '',
              'selectedIndex' in el ? String(el.selectedIndex) : '',
            ].join('\u0001');
            for (let index = 0; index < text.length; index++) hash = (hash * 31 + text.charCodeAt(index)) | 0;
            count += 1;
          }
          return {
            url: location.href,
            mutationCount: state.count || 0,
            networkCount: state.inputNetworkCount || 0,
            viewPosition: [scrollX, scrollY, innerWidth, innerHeight],
            tracker,
            formState: `${count}:${hash >>> 0}`,
          };
        }"""
        try:
            probe = self._guard(lambda: page.evaluate(script))
        except Exception:
            return None
        if not isinstance(probe, dict) or probe.get("tracker") is not True:
            return None
        probe.pop("tracker", None)
        probe["navigationGeneration"] = self._navigation_generations.get(surface, 0)
        probe["inputGeneration"] = self._input_generations.get(surface, 0)
        return probe

    @staticmethod
    def _extracted_probe(surface: str, url: str, metadata: dict[str, Any], input_generation: int, navigation_generation: int) -> dict[str, Any] | None:
        view_position = metadata.get("view_position")
        if not isinstance(view_position, list) or len(view_position) != 4:
            return None
        if metadata.get("tracker_present") is not True or int(metadata.get("unobserved_roots") or 0) > 0:
            return None
        return {
            "url": url,
            "mutationCount": int(metadata.get("mutation_count") or 0),
            "networkCount": int(metadata.get("network_generation") or 0),
            "viewPosition": view_position,
            "formState": str(metadata.get("form_state") or ""),
            "navigationGeneration": navigation_generation,
            "inputGeneration": input_generation,
        }

    def extract(self, surface: str) -> Page:
        page = self._page(surface)
        self.active_surface = surface
        probe = self._freshness_probe(page, surface)
        cached = self._extraction_cache.get(surface)
        if probe is not None and cached is not None and probe == cached[0]:
            extracted = cached[1]
            setattr(extracted, "_grounder_cache_reused", True)
            return extracted
        last_error: AdapterError | None = None
        for _attempt in range(4):
            try:
                metadata: dict[str, Any] = {}
                before = probe
                extracted = self._guard(lambda: extract_page_sync(page, page_id=surface, site="web", metadata=metadata))
                self._network_generations[surface] = int(metadata.get("network_generation") or 0)
                if hasattr(extracted, "_grounder_cache_reused"):
                    delattr(extracted, "_grounder_cache_reused")
                after = self._extracted_probe(
                    surface,
                    page.url,
                    metadata,
                    self._input_generations.get(surface, 0),
                    self._navigation_generations.get(surface, 0),
                )
                if before is not None and after is not None and before == after:
                    self._extraction_cache[surface] = (after, extracted)
                else:
                    self._extraction_cache.pop(surface, None)
                return extracted
            except AdapterError as exc:
                last_error = exc
                self._extraction_cache.pop(surface, None)
                if exc.code != "browser_error" or "Execution context was destroyed" not in exc.detail:
                    raise
                self._settle(page)
        raise last_error or AdapterError("browser_error", "the page execution context did not become stable")

    def evaluate_readonly(self, surface: str, script: str, arg: Any = None) -> Any:
        """Evaluate a caller-supplied expression or function source (Playwright semantics) after the read-only check."""
        page = self._page(surface)
        return self._guard(lambda: page.evaluate(script, arg))

    def fetch_static_collections(
        self,
        surface: str,
        urls: list[str],
        *,
        concurrency: int = 12,
        max_bytes: int = 1_000_000,
        max_rows: int = 500,
    ) -> list[dict[str, Any]]:
        """Fetch same-origin HTML outside the browser, then parse it with the unchanged inert extractor."""
        page = self._page(surface)
        cookies = self._context.cookies() if self._context is not None else []
        if not self._static_user_agent:
            self._static_user_agent = self._guard(lambda: page.evaluate("() => navigator.userAgent"))
        from grounder_tool.server.static_http import fetch_html_documents

        fetched = fetch_html_documents(
            urls,
            origin=page.url,
            cookies=cookies,
            concurrency=concurrency,
            max_bytes=max_bytes,
            user_agent=self._static_user_agent,
        )
        results: list[dict[str, Any] | None] = [None] * len(fetched)
        parse_items: list[dict[str, Any]] = []
        positions: list[int] = []
        for index, item in enumerate(fetched):
            if item.get("ok"):
                positions.append(index)
                parse_items.append(item)
            else:
                item.pop("html", None)
                results[index] = item
        if parse_items:
            arg = {"items": parse_items, "maxRows": max_rows}
            parsed = self._guard(lambda: page.evaluate(STATIC_PARSE_COLLECTIONS_JS, arg))
            if len(parsed) != len(positions):
                raise AdapterError("browser_error", "static extraction returned an incomplete result set")
            for index, item in zip(positions, parsed):
                results[index] = item
        return [item or {"url": urls[index], "ok": False, "error": "static fetch did not complete"} for index, item in enumerate(results)]

    def fetch_linked_text(
        self,
        surface: str,
        urls: list[str],
        terms: list[str],
        *,
        concurrency: int = 8,
        max_bytes: int = 1_000_000,
        timeout_seconds: float = 3.5,
    ) -> list[dict[str, Any]]:
        """Fetch same-origin linked documents outside the browser and return literal-match snippets."""
        page = self._page(surface)
        cookies = self._context.cookies() if self._context is not None else []
        if not self._static_user_agent:
            self._static_user_agent = self._guard(lambda: page.evaluate("() => navigator.userAgent"))
        from grounder_tool.server.static_http import fetch_html_documents

        fetched = fetch_html_documents(
            urls,
            origin=page.url,
            cookies=cookies,
            concurrency=concurrency,
            max_bytes=max_bytes,
            user_agent=self._static_user_agent,
            timeout_seconds=timeout_seconds,
        )
        results: list[dict[str, Any] | None] = [None] * len(fetched)
        parse_items: list[dict[str, Any]] = []
        positions: list[int] = []
        for index, item in enumerate(fetched):
            if item.get("ok"):
                positions.append(index)
                parse_items.append(item)
            else:
                item.pop("html", None)
                results[index] = item
        if parse_items:
            parsed = self._guard(lambda: page.evaluate(STATIC_LINKED_TEXT_JS, {"items": parse_items, "terms": terms}))
            if len(parsed) != len(positions):
                raise AdapterError("browser_error", "linked-page extraction returned an incomplete result set")
            for index, item in zip(positions, parsed):
                results[index] = item
        return [item or {"url": urls[index], "ok": False, "error": "linked fetch did not complete"} for index, item in enumerate(results)]

    def body_text(self, surface: str) -> str:
        page = self._page(surface)
        try:
            return page.inner_text("body")
        except PlaywrightError:
            return ""

    def meta(self, surface: str) -> dict[str, Any]:
        page = self._page(surface)
        try:
            return page.evaluate(META_JS)
        except PlaywrightError as exc:
            raise AdapterError("browser_error", str(exc).splitlines()[0]) from exc

    def screenshot(self, surface: str) -> tuple[bytes, dict[str, Any]]:
        page = self._page(surface)
        meta = self.meta(surface)
        png = self._guard(lambda: page.screenshot(type="png", full_page=False))
        frame = {
            "units": "css_pixels",
            "viewport": meta["viewport"],
            "scroll": meta["scroll"],
            "device_pixel_ratio": meta["device_pixel_ratio"],
            "origin": "viewport_top_left",
        }
        return png, frame

    # ---- live node resolution -------------------------------------------------------

    def resolve(self, surface: str, node_id: str) -> dict[str, Any] | None:
        page = self._page(surface)
        try:
            return page.evaluate(NODE_STATE_JS, node_id)
        except PlaywrightError:
            return None

    def _element_handle(self, page, node_id: str):
        try:
            handle = page.evaluate_handle("(uid) => window.__grounderFindNode && window.__grounderFindNode(uid)", node_id)
            element = handle.as_element()
            return element
        except PlaywrightError as exc:
            raise AdapterError("browser_error", str(exc).splitlines()[0]) from exc

    # ---- input ----------------------------------------------------------------------


    def _enforce_safety(self, state: dict[str, Any], op: str) -> None:
        """Apply the shared configurable policy to the live target label before actuation."""
        started = time.perf_counter()
        try:
            self._enforce_safety_timed(state, op)
        finally:
            self.safety_ms_total += (time.perf_counter() - started) * 1000

    def _enforce_safety_timed(self, state: dict[str, Any], op: str) -> None:
        label = str(state.get("text") or "")
        if state.get("submits_form"):
            label = f"{label} submit".strip()
        rule = self.safety_policy.match(label, surface_kind="web")
        if rule is not None:
            raise AdapterError("risky_action", self.safety_policy.refusal_detail(str(op), rule))

    def _probe_click(self, page, node_id: str) -> dict[str, Any]:
        try:
            probe = page.evaluate(NODE_PROBE_JS, node_id)
        except PlaywrightError as exc:
            raise AdapterError("browser_error", str(exc).splitlines()[0]) from exc
        if not probe.get("ok"):
            raise AdapterError("not_actionable", probe.get("reason") or "the target is not clickable")
        return probe

    @staticmethod
    def _normalise_chord(chord: str) -> str:
        key_names = {
            "enter": "Enter", "return": "Enter", "space": "Space", " ": "Space",
            "tab": "Tab", "escape": "Escape", "esc": "Escape", "backspace": "Backspace",
            "delete": "Delete", "del": "Delete", "home": "Home", "end": "End",
            "pageup": "PageUp", "pagedown": "PageDown", "arrowup": "ArrowUp", "up": "ArrowUp",
            "arrowdown": "ArrowDown", "down": "ArrowDown", "arrowleft": "ArrowLeft", "left": "ArrowLeft",
            "arrowright": "ArrowRight", "right": "ArrowRight", "shift": "Shift",
        }
        if chord == " ":
            return "Space"
        parts = [part.strip() for part in chord.split("+") if part.strip()]
        if not parts:
            raise AdapterError("invalid_argument", "key chord is empty")
        normal = []
        for part in parts:
            folded = part.casefold()
            if folded in {"ctrl", "control", "controlormeta", "controlorcommand"}:
                normal.append("ControlOrMeta")
            elif folded in {"cmd", "command", "meta"}:
                normal.append("Meta")
            elif folded in {"option", "alt"}:
                normal.append("Alt")
            elif folded in key_names:
                normal.append(key_names[folded])
            elif folded.startswith("f") and folded[1:].isdigit():
                normal.append(folded.upper())
            elif len(part) == 1:
                normal.append(part.upper())
            else:
                raise AdapterError("invalid_argument", f"unknown key {part!r}; use names such as ENTER, TAB, SPACE or arrows")
        return "+".join(normal)

    def _type_into(self, page, node_id: str, text: str, *, replace: bool = True, submit: bool = False) -> None:
        probe = self._probe_click(page, node_id)
        page.mouse.click(probe["x"], probe["y"])
        if replace:
            page.keyboard.press("ControlOrMeta+A")
        page.keyboard.type(text)
        if submit:
            page.keyboard.press("Enter")

    def _select_option_values(self, handle, state: dict[str, Any], values: list[str]) -> list[str]:
        options = state.get("options") or []
        mapped = []
        missing = []
        for value in values:
            wanted = str(value)
            option = next(
                (item for item in options if str(item.get("value")) == wanted or str(item.get("label")) == wanted),
                None,
            )
            if option is None:
                missing.append(wanted)
            else:
                mapped.append(str(option.get("value")))
        if missing:
            available = [str(item.get("label") or item.get("value")) for item in options[:12]]
            raise AdapterError(
                "invalid_argument",
                f"option {missing[0]!r} is not available; available options: {available}",
            )
        handle.select_option(mapped or values)
        return mapped or values

    def _set_checked(self, page, node_id: str, state: dict[str, Any], desired: bool) -> None:
        if state.get("type") == "radio" and not desired and state.get("checked"):
            raise AdapterError("unsupported", "a checked radio button cannot be unchecked directly")
        if bool(state.get("checked")) != desired:
            probe = self._probe_click(page, node_id)
            page.mouse.click(probe["x"], probe["y"])

    def _fill_fields(self, surface: str, page, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
        receipts = []
        for index, item in enumerate(fields):
            node = str(item.get("node_id") or "")
            state = self.resolve(surface, node)
            handle = self._element_handle(page, node)
            if state is None or handle is None:
                raise AdapterError("stale_ref", f"fill field {index} backing node is gone after dispatch began")
            self._enforce_safety(state, str(item.get("op")))
            op = item.get("op")
            if op == "type":
                if not state.get("is_text"):
                    raise AdapterError("wrong_role", f"fill field {index} ({state.get('text')!r}) is not editable text")
                self._type_into(page, node, str(item.get("text", "")), replace=bool(item.get("replace", True)), submit=bool(item.get("submit")))
            elif op == "select_option":
                if not state.get("is_select"):
                    raise AdapterError("wrong_role", f"fill field {index} ({state.get('text')!r}) is not a select control")
                self._select_option_values(handle, state, list(item.get("values") or []))
            elif op == "set_checked":
                self._set_checked(page, node, state, bool(item.get("checked")))
            else:
                raise AdapterError("unsupported", f"unsupported fill field operation {op!r}")
            now = self.resolve(surface, node) or {}
            receipts.append({
                "index": index,
                "name": item.get("name") or state.get("text") or node,
                "op": op,
                "value": None if now.get("password") else now.get("value"),
                "checked": now.get("checked"),
                "selected": now.get("selected"),
            })
        return receipts

    def _scroll(self, page, state: dict[str, Any] | None, direction: str, pages: float) -> None:
        direction = direction.casefold()
        if direction not in {"up", "down", "left", "right"}:
            raise AdapterError("invalid_argument", "scroll direction must be up, down, left or right")
        vw, vh = page.evaluate("() => [innerWidth, innerHeight]")
        amount = max(1.0, float(pages))
        dx = {"left": -vw * amount, "right": vw * amount}.get(direction, 0)
        dy = {"up": -vh * amount, "down": vh * amount}.get(direction, 0)
        if state:
            probe = self._probe_click(page, state.get("node_id", ""))
            page.mouse.move(probe["x"], probe["y"])
        else:
            page.mouse.move(vw / 2, vh / 2)
        page.mouse.wheel(dx, dy)

    def _select_control(self, surface: str, page, node_id: str, state: dict[str, Any], handle) -> None:
        """Select an option/tab-like control idempotently; plain buttons and links remain click-only."""
        if state.get("is_select") or state.get("tag") == "select":
            raise AdapterError("wrong_role", "the target is a native select; use select_option with values")
        already = state.get("selected") is True or state.get("checked") is True
        selectable = (
            state.get("tag") == "option"
            or state.get("role") in {"option", "tab", "treeitem", "menuitem", "menuitemcheckbox", "menuitemradio"}
            or state.get("selected") is not None
            or state.get("checked") is not None
        )
        if not selectable:
            raise AdapterError(
                "wrong_role",
                "the target exposes no option/tab selection state; use click, or select_option for a native select",
            )
        if already:
            return
        if state.get("tag") == "option":
            handle.evaluate(
                """option => {
                  option.selected = true;
                  option.dispatchEvent(new Event('input', {bubbles: true}));
                  option.dispatchEvent(new Event('change', {bubbles: true}));
                }"""
            )
            return
        probe = self._probe_click(page, node_id)
        page.mouse.click(probe["x"], probe["y"])

    def _selection_verification(self, surface: str, node_id: str) -> dict[str, Any]:
        state = self.resolve(surface, node_id) or {}
        observed = {"selected": state.get("selected"), "checked": state.get("checked"), "text": state.get("text")}
        if state.get("selected") is None and state.get("checked") is None:
            return {"satisfied": False, "error": "the target exposes no observable selection state", "observed": observed}
        satisfied = state.get("selected") is True or state.get("checked") is True
        return {
            "satisfied": bool(satisfied),
            **({} if satisfied else {"error": "selection click did not leave the target selected"}),
            "observed": observed,
        }

    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        """Perform one already-validated action and return before/after browser metadata."""
        page = self._page(surface)
        self._input_generations[surface] = self._input_generations.get(surface, 0) + 1
        op = action.get("op")
        before = self.meta(surface)
        field_receipts: list[dict[str, Any]] = []

        def perform() -> None:
            nonlocal field_receipts
            if op == "click_at":
                raise AdapterError("unsupported", "click_at is desktop-only; use a ref from snapshot/find")
            if op == "key":
                if node_id:
                    state = self.resolve(surface, node_id)
                    handle = self._element_handle(page, node_id)
                    if state is None or handle is None:
                        raise AdapterError("stale_ref", "the backing DOM node is gone")
                    self._enforce_safety(state, "key")
                    handle.focus()
                page.keyboard.press(self._normalise_chord(str(action["chord"])))
                return
            if op == "back":
                if page.go_back(wait_until="domcontentloaded") is None:
                    raise AdapterError("unavailable", "there is no previous page")
                return
            if op == "scroll" and not action.get("ref"):
                self._scroll(page, None, str(action.get("direction", "down")), float(action.get("pages", 1)))
                return
            if op == "fill":
                field_receipts = self._fill_fields(surface, page, list(action.get("fields") or []))
                return
            if not node_id:
                raise AdapterError("invalid_argument", f"action {op!r} requires a node reference")
            state = self.resolve(surface, node_id)
            if state is None:
                raise AdapterError("stale_ref", "the backing DOM node is gone")
            handle = self._element_handle(page, node_id)
            if handle is None:
                raise AdapterError("stale_ref", "the backing DOM node is gone")
            self._enforce_safety(state, str(op))
            if op == "click":
                probe = self._probe_click(page, node_id)
                page.mouse.click(probe["x"], probe["y"])
            elif op == "type":
                if not state.get("is_text"):
                    raise AdapterError("wrong_role", "the target is not editable text")
                self._type_into(
                    page,
                    node_id,
                    str(action.get("text", "")),
                    replace=bool(action.get("replace", True)),
                    submit=bool(action.get("submit")),
                )
            elif op == "focus":
                handle.focus()
            elif op == "hover":
                probe = self._probe_click(page, node_id)
                page.mouse.move(probe["x"], probe["y"])
            elif op == "select":
                self._select_control(surface, page, node_id, state, handle)
            elif op == "select_option":
                if not state.get("is_select"):
                    raise AdapterError("wrong_role", "the target is not a select control")
                self._select_option_values(handle, state, list(action.get("values") or []))
            elif op == "set_checked":
                if state.get("type") not in {"checkbox", "radio"}:
                    raise AdapterError("wrong_role", "the target is not a checkbox or radio button")
                self._set_checked(page, node_id, state, bool(action.get("checked")))
            elif op == "scroll":
                self._scroll(page, {"node_id": node_id}, str(action.get("direction", "down")), float(action.get("pages", 1)))
            else:
                raise AdapterError("unsupported", f"unsupported web action {op!r}")

        input_started = time.time() * 1000
        try:
            page.evaluate(
                "(value) => { if (window.__grounderMutationState) window.__grounderMutationState.inputStartedAt = value; }",
                input_started,
            )
        except PlaywrightError:
            pass
        navigation = {"requested": False, "committed": False}

        def navigation_request(request) -> None:
            try:
                if request.is_navigation_request() and request.frame == page.main_frame:
                    navigation["requested"] = True
            except PlaywrightError:
                pass

        def frame_navigated(frame) -> None:
            if frame == page.main_frame:
                navigation["committed"] = True

        page.on("request", navigation_request)
        page.on("framenavigated", frame_navigated)
        try:
            try:
                perform()
            except AdapterError:
                raise
            except PlaywrightError as exc:
                raise AdapterError("browser_error", str(exc).splitlines()[0]) from exc
            submit_input = bool(action.get("submit")) or any(
                bool(item.get("submit")) for item in action.get("fields") or [] if isinstance(item, dict)
            )
            navigation_probe = 50 if op in {"click", "select", "select_option", "set_checked"} or submit_input else 15
            self._settle(
                page,
                after_input=True,
                input_started=input_started,
                navigation=navigation,
                navigation_probe_ms=navigation_probe,
            )
        finally:
            page.remove_listener("request", navigation_request)
            page.remove_listener("framenavigated", frame_navigated)
        try:
            after = self.meta(surface)
        except AdapterError:
            after = dict(before)
        outcome: dict[str, Any] = {"before": before, "after": after, "dispatched_at": time.time()}
        if field_receipts:
            outcome["field_receipts"] = field_receipts
        if op == "select" and node_id:
            outcome["verification"] = self._selection_verification(surface, node_id)
        return outcome
