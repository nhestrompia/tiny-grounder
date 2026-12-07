from __future__ import annotations

from grounder.records import Element
from grounder_tool.rankers import OracleRanker, PlaceboRanker, exact_bm25, make_ranker


def _els():
    return [
        Element(0, "button", "Add to cart", abs_box=[0, 0, 10, 10]),
        Element(1, "link", "Cart", abs_box=[0, 20, 10, 10]),
        Element(2, "button", "Checkout", abs_box=[0, 40, 10, 10]),
        Element(3, "link", "About", abs_box=[0, 60, 10, 10]),
        Element(4, "button", "Remove", abs_box=[0, 80, 10, 10]),
    ]


def test_placebo_keeps_roles_per_rank_and_is_deterministic():
    els = _els()
    base = exact_bm25("checkout cart", els)
    a = PlaceboRanker().rank("checkout cart", els)
    b = PlaceboRanker().rank("checkout cart", els)
    role = {e.id: e.role for e in els}
    assert a.ids == b.ids and sorted(a.ids) == sorted(base.ids)
    assert [role[i] for i in a.ids] == [role[i] for i in base.ids]
    assert a.scores == base.scores


def test_oracle_promotes_resolved_targets_in_path_order():
    r = OracleRanker(top=2)
    r.resolver = lambda elements: [3, 4, 0]
    out = r.rank("checkout", _els())
    assert out.ids[:2] == [3, 4] and sorted(out.ids) == [0, 1, 2, 3, 4]


def test_controls_leave_boxless_passages_exact():
    passages = [Element(i, "text", t) for i, t in enumerate(["cart total", "about us"])]
    r = OracleRanker()
    r.resolver = lambda elements: [1]
    assert r.rank("cart", passages).ids == exact_bm25("cart", passages).ids
    assert PlaceboRanker().rank("cart", passages).ids == exact_bm25("cart", passages).ids


def test_make_ranker_builds_controls():
    assert make_ranker("placebo").name == "placebo"
    assert make_ranker("oracle:5").top == 5
