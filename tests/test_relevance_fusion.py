"""Focused coverage for runtime relevance fusion behind the fusion config."""

from __future__ import annotations

import pytest

from grounder.records import Cell, Collection, Row
from grounder_tool import relevance
from grounder_tool.relevance import (
    FusionConfig,
    RelevanceCandidate,
    fuse_relevance,
    plan_fusion,
)
from grounder_tool.server.find import FindService
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation_model import RulesEdgeRanker
from grounder_tool.server.view import ViewService

from tests.test_relevance_model import EmptyRanker, edge, element, page_with, state


class FakeFusionModel:
    """score_all spy returning fixed cosines keyed by candidate label."""

    def __init__(self, cosines: dict[str, float]):
        self.cosines = cosines
        self.calls = []

    def score_all(self, query, candidates, order, revision=None):
        self.calls.append((query, list(order), revision))
        return sorted(
            ((index, self.cosines.get(candidates[index].label, 0.0)) for index in order),
            key=lambda pair: -pair[1],
        )


def install_fusion(monkeypatch, model, method='linear', top_k=32, model_weight=0.9, threshold=0.5):
    monkeypatch.setenv('TINY_GROUNDER_RELEVANCE_MODEL', '/fake/relevance')
    monkeypatch.setattr(relevance, '_configured_relevance_model', lambda path: model)
    config = FusionConfig(method, top_k, model_weight, threshold)
    monkeypatch.setattr(relevance, '_configured_fusion', lambda path: config)
    return model


def fusion_candidates() -> list[RelevanceCandidate]:
    return [
        RelevanceCandidate('Battery-saver', 'link', ''),
        RelevanceCandidate('Battery meter', 'link', ''),
        RelevanceCandidate('Power mode', 'link', ''),
        RelevanceCandidate('Connection', 'link', ''),
    ]


def test_fusion_pins_and_recalls_lexical_zero():
    candidates = fusion_candidates()
    plan = plan_fusion('Battery Saver', candidates)
    assert plan.pins == (0,)
    assert plan.lexical == (1,)
    assert plan.zero == (2, 3)

    ranked = [(2, 0.9), (1, 0.6), (3, 0.2)]
    fused = fuse_relevance(plan, ranked, FusionConfig('linear', 32, 0.9, 0.5))
    assert [index for index, _score in fused] == [0, 2, 1]
    assert 3 not in [index for index, _score in fused]
    assert dict(fused)[0] is None
    assert dict(fused)[2] == 0.9

    # With rrf weighting the doubly-ranked lexical candidate edges out the model-only top rank.
    fused_rrf = fuse_relevance(plan, ranked, FusionConfig('rrf', 32, 0.9, 0.5))
    assert [index for index, _score in fused_rrf] == [0, 1, 2]
    assert 3 not in [index for index, _score in fused_rrf]


def test_fusion_abstains():
    plan = plan_fusion('Battery Saver', fusion_candidates())
    for method in ('linear', 'rrf'):
        assert fuse_relevance(plan, [(2, 0.4), (1, 0.3), (3, 0.2)], FusionConfig(method, 32, 0.9, 0.5)) == []


def test_fusion_evaluates_zero_bucket_beyond_k(monkeypatch):
    cosines = {'Ordinary action 69': 0.95}
    model = FakeFusionModel(cosines)
    install_fusion(monkeypatch, model, top_k=64)
    candidates = [RelevanceCandidate(f'Ordinary action {index}', 'button', '') for index in range(70)]
    out = relevance.rerank_fusion('battery saver', candidates, revision=('s', 0))
    assert model.calls
    order = model.calls[0][1]
    assert len(order) == 70
    assert 69 in order
    assert out and out[0] == (69, 0.95)


def test_fusion_open_never_reorders_dispatchable(monkeypatch):
    edges = [
        edge(1, 'Account security'),
        edge(2, 'Account settings'),
        edge(3, 'Privacy center'),
    ]
    monkeypatch.delenv('TINY_GROUNDER_RELEVANCE_MODEL', raising=False)
    baseline = RulesEdgeRanker().rank('account security', edges, ('account security',), revision=('s', 0))
    baseline_dispatchable = [item.edge.label for item in baseline if item.dispatchable]
    assert baseline_dispatchable == ['Account security', 'Account settings']

    model = install_fusion(monkeypatch, FakeFusionModel({'Privacy center': 0.95}))
    fused = RulesEdgeRanker().rank('account security', edges, ('account security',), revision=('s', 0))
    assert model.calls
    dispatchable = [item for item in fused if item.dispatchable]
    assert [item.edge.label for item in dispatchable] == baseline_dispatchable
    suggestions = [item for item in fused if not item.dispatchable]
    assert [item.edge.label for item in suggestions] == ['Privacy center']
    assert suggestions[0].reason == 'relevance model suggestion'
    assert fused.index(suggestions[0]) > fused.index(dispatchable[-1])


def test_fusion_find_text_exact_pin_stays_strong_and_model_hit_is_weak(monkeypatch):
    install_fusion(monkeypatch, FakeFusionModel({'Power efficiency': 0.9}))
    elements = [
        element(1, 'button', 'Battery saver'),
        element(2, 'button', 'Power efficiency'),
    ]
    out = find_text_data(state(), page_with(elements), 'battery saver', 5)
    assert out['status'] == 'ok'
    assert out['matches'][0]['text'] == 'Battery saver'
    assert 'next_call' in out
    assert out['matches'][0]['score'] > 12 + 24 * 0.9
    weak = [match for match in out['matches'] if match['text'] == 'Power efficiency']
    assert weak and weak[0]['score'] == pytest.approx(12 + 24 * 0.9, abs=0.01)


def test_fusion_stopword_query_model_row_stays_non_strong(monkeypatch):
    install_fusion(monkeypatch, FakeFusionModel({'Power efficiency': 0.9}))
    collection = Collection('C1', 'table', 'Devices', rows=[Row('r1', cells=[Cell('name', 'Power efficiency')])])
    out = find_text_data(state(), page_with([], [collection]), 'the', 5)
    assert out['status'] == 'near_matches'
    assert out['matches'][0]['type'] == 'row'
    assert 'next_call' not in out


def test_fusion_find_text_model_only_match_stays_weak_without_next_call(monkeypatch):
    install_fusion(monkeypatch, FakeFusionModel({'Power efficiency': 0.9}))
    elements = [element(1, 'button', 'Power efficiency')]
    out = find_text_data(state(), page_with(elements), 'battery saver', 5)
    assert out['status'] == 'near_matches'
    assert out['matches'][0]['text'] == 'Power efficiency'
    assert out['matches'][0]['score'] == pytest.approx(12 + 24 * 0.9, abs=0.01)
    assert 'next_call' not in out


def test_fusion_find_rows_literal_pin_model_acceptance_and_rejection(monkeypatch):
    install_fusion(monkeypatch, FakeFusionModel({'Power efficiency': 0.9}))
    collection = Collection('C1', 'table', 'Devices', rows=[
        Row('r1', cells=[Cell('name', 'Battery saver')]),
        Row('r2', cells=[Cell('name', 'Power efficiency')]),
        Row('r3', cells=[Cell('name', 'Unrelated thing')]),
    ])
    page = page_with([], [collection])
    surface = state()
    service = FindService(lambda current: page, ViewService(lambda current: page), EmptyRanker())
    out = service.find_data(surface, object(), 'battery saver', None, 5)
    labels = [result['label'] for result in out['results']]
    assert labels == ['Battery saver', 'Power efficiency']
    assert out['results'][0]['score'] > 0
    assert out['results'][1]['score'] == pytest.approx(1.9, abs=0.001)
    assert 'Unrelated thing' not in labels
