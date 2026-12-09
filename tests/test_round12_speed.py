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
