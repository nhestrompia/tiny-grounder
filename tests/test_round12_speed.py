"""Round 12: page-size reads, decorative spinners and preset-range hints."""

from __future__ import annotations

import time

import pytest

from grounder.records import Element, Page
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.done_check import EvidenceIndex, done_check_payload
from grounder_tool.server.find_text import observed_range_filter
from grounder_tool.server.web import WebAdapter

GRID = """<!doctype html><title>Grid</title><h1>Reviews</h1>
<div class="data-grid-wrap"><label>per page <select id="size"><option>5</option><option>20</option><option>100</option></select></label>
<div class="pager"><span>60 records found</span> <button id="next" aria-label="Next page">Next</button></div>
<table aria-label="Reviews"><thead><tr><th>ID</th><th>Title</th></tr></thead><tbody id="b"></tbody></table></div>
<script>
window.sizes = []; let page = 0; const size = document.getElementById('size'), next = document.getElementById('next');
function draw() {
  const n = +size.value; let html = '';
  for (let i = page * n; i < Math.min(60, (page + 1) * n); i++) html += `<tr><td>${i + 1}</td><td>Review ${i + 1}</td></tr>`;
  document.getElementById('b').innerHTML = html; next.disabled = (page + 1) * n >= 60;
}
size.onchange = () => { window.sizes.push(size.value); page = 0; draw(); };
next.onclick = () => { page++; draw(); };
draw();
</script>"""

DASHBOARD = """<!doctype html><title>Dashboard</title><h1>Dashboard</h1>
<div class="data-grid"><div class="spinner" style="width:20px;height:20px">.</div>
<table aria-label="Totals"><thead><tr><th>Name</th><th>Value</th></tr></thead>
<tbody><tr><td>A</td><td>1</td></tr><tr><td>B</td><td>2</td></tr></tbody></table></div>"""


@pytest.fixture()
def opened(tmp_path):
    cores = []

    def run(html: str):
        path = tmp_path / "page.html"
        path.write_text(html)
        core = GrounderCore(WebAdapter(headless=True, settle_ms=20, allowed_schemes=("http", "https", "file")), allowed_schemes=("http", "https", "file"))
        cores.append(core)
        started = time.monotonic()
        out = core.open(path.as_uri())
        assert "error" not in out, out
        return core, time.monotonic() - started

    yield run
    for core in cores:
        core.close()


def test_long_paged_read_uses_larger_page_size_and_restores_it(opened):
    core, _elapsed = opened(GRID)
    out = core.read_rows("Reviews", columns=["ID", "Title"], scope="traverse")
    assert "error" not in out, out
    coverage = out["data"]["coverage"]
    assert coverage["seen"] == 60 and coverage["complete"] is True and coverage["pages"] == 1
    state = next(iter(core.states.values()))
    page = core._extract(state)
    assert len(next(item for item in page.collections if item.rows).rows) == 5


def test_short_paged_read_leaves_page_size_alone(opened):
    core, _elapsed = opened(GRID.replace("<option>5</option>", ""))
    out = core.read_rows("Reviews", columns=["ID"], scope="traverse")
    assert out["data"]["coverage"]["pages"] == 3


def test_spinner_beside_stable_rows_does_not_hold_open(opened):
    core, elapsed = opened(DASHBOARD)
    page = core._extract(next(iter(core.states.values())))
    assert any(item.rows and item.coverage.get("state") == "loading" for item in page.collections)
    assert elapsed < 6.0  # the old wait alone was eight seconds


def _page(elements: list[Element]) -> Page:
    return Page(
        page_id="p", site="shop", url="http://shop.test/chairs", title="Chairs", viewport=[1280, 800], doc_size=[1280, 800],
        elements=elements, collections=[],
    )


def _facets(*hrefs: str) -> Page:
    elements = [Element(id=index, role="link", text="range", href=href) for index, href in enumerate(hrefs)]
    return _page(elements)


def test_range_filter_hint_needs_observed_ranges_and_a_related_search():
    page = _facets("/chairs?sort=x&price=0-1000", "/chairs?sort=x&price=1000-2000")
    for query in ("price", "under $199"):
        assert observed_range_filter(page, query)["url"] == "/chairs?sort=x&price=MIN-MAX"
    assert observed_range_filter(page, "oak") is None
    assert observed_range_filter(_facets("/chairs?price=0-1000"), "price") is None
    assert observed_range_filter(_facets("/chairs?p=1", "/chairs?p=2"), "price") is None


def test_done_check_does_not_read_a_url_as_a_page_name():
    page = _page([])
    out = done_check_payload({"type": "blocked", "reason": "Opened at http://shop.test/chairs, reached http://shop.test/chairs."}, page, None, EvidenceIndex())
    assert out["ok"] is True


def test_extraction_cache_reuses_clean_dom_and_invalidates_for_late_content(opened, monkeypatch):
    late = """<!doctype html><title>Late</title><main><p>Early</p><script>
    setTimeout(() => document.body.insertAdjacentHTML('beforeend', '<button>Late rendering content</button>'), 400)
    </script></main>"""
    core, _elapsed = opened(late)
    adapter = core.adapters["web"]
    state = next(iter(core.states.values()))

    import grounder_tool.server.web as web_module
    original = web_module.extract_page_sync
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(web_module, "extract_page_sync", counted)
    first = core.snapshot()
    assert "error" not in first, first
    first_calls = calls
    second = core.snapshot()
    assert "error" not in second, second
    assert calls == first_calls  # a clean repeated perception call uses the cached extraction

    time.sleep(0.45)
    late_snapshot = core.snapshot(text="Late rendering content")
    assert calls > first_calls  # the mutation probe invalidates the cache instead of freezing the page
    assert "error" not in late_snapshot, late_snapshot
    assert late_snapshot["data"]["find"]["matches"]
    after_late_calls = calls
    assert "error" not in core.snapshot(), "snapshot after late extraction"
    assert calls == after_late_calls


def test_open_does_not_wait_for_slow_images_or_async_scripts(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    delay_seconds = 0.9

    class SlowAssetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/slow-image") or self.path.startswith("/slow-script.js"):
                time.sleep(delay_seconds)
                payload = b"x"
                content_type = "image/png" if "image" in self.path else "text/javascript"
            else:
                payload = b'''<!doctype html><title>Assets</title><main><h1>Assets</h1><button>Ready content</button>
                <img src="/slow-image"><script src="/slow-script.js" async></script></main>'''
                content_type = "text/html"
            try:
                self.send_response(200)
                self.send_header("content-type", content_type)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except BrokenPipeError:
                pass

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowAssetHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    core = GrounderCore(WebAdapter(headless=True, settle_ms=150))
    try:
        assert "error" not in core.open(f"{base}/?warm")
        started = time.monotonic()
        out = core.open(f"{base}/?measured")
        elapsed = time.monotonic() - started
        assert "error" not in out, out
        assert elapsed < delay_seconds * 0.8
    finally:
        core.close()
        server.shutdown()
        server.server_close()


def _counted_extractions(monkeypatch):
    import grounder_tool.server.web as web_module

    original = web_module.extract_page_sync
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(web_module, "extract_page_sync", counted)
    return lambda: calls


def test_extraction_cache_is_disabled_when_mutation_tracker_is_missing(opened, monkeypatch):
    core, _elapsed = opened("<!doctype html><title>Plain</title><main><button>Plain</button></main>")
    adapter = core.adapters["web"]
    state = next(iter(core.states.values()))
    calls = _counted_extractions(monkeypatch)
    adapter._extraction_cache.clear()
    assert "error" not in core.snapshot()
    assert "error" not in core.snapshot()
    assert calls() == 1

    adapter._page(state.id).evaluate("() => { delete window.__grounderMutationState; }")
    assert "error" not in core.snapshot()
    assert "error" not in core.snapshot()
    assert calls() == 3


def test_extraction_cache_tracks_live_form_property_state(opened, monkeypatch):
    core, _elapsed = opened("<!doctype html><title>Form</title><main><input aria-label='Name' value='before'><button>Save</button></main>")
    adapter = core.adapters["web"]
    state = next(iter(core.states.values()))
    calls = _counted_extractions(monkeypatch)
    adapter._extraction_cache.clear()
    assert "error" not in core.snapshot()
    assert "error" not in core.snapshot()
    assert calls() == 1

    adapter._page(state.id).evaluate("() => { document.querySelector('input').value = 'changed'; }")
    assert "error" not in core.snapshot()
    assert calls() == 2
    assert "error" not in core.snapshot()
    assert calls() == 2


def test_extraction_cache_is_disabled_for_extracted_iframe_content(opened, monkeypatch):
    html = """<!doctype html><title>Frame</title><main><iframe srcdoc='<button>Inside frame</button>'></iframe></main>"""
    core, _elapsed = opened(html)
    calls = _counted_extractions(monkeypatch)
    assert "error" not in core.snapshot()
    assert "error" not in core.snapshot()
    assert calls() == 2


def test_extraction_cache_is_disabled_for_extracted_open_shadow_roots(opened, monkeypatch):
    html = """<!doctype html><title>Shadow</title><main><div id='host'></div><script>
    document.getElementById('host').attachShadow({mode:'open'}).innerHTML = '<button>Inside shadow</button>';
    </script></main>"""
    core, _elapsed = opened(html)
    calls = _counted_extractions(monkeypatch)
    assert "error" not in core.snapshot()
    assert "error" not in core.snapshot()
    assert calls() == 2
