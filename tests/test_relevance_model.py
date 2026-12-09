"""Fake-model coverage for the optional relevance fallback seams."""

from __future__ import annotations

import threading
import types

import numpy as np
import pytest

from grounder.ranking import Ranked
from grounder.records import Cell, Collection, Element, Page, Row
from grounder_tool import relevance
from grounder_tool.relevance import RelevanceCandidate, rerank_relevance
from grounder_tool.relevance_model import RelevanceEncoder
from grounder_tool.server.find import FindService
from grounder_tool.server.find_text import find_text_data
from grounder_tool.server.navigation_model import RulesEdgeRanker
from grounder_tool.server.refs import SurfaceState
from grounder_tool.server.semantic import NavigationEdge, canonical_label
from grounder_tool.server.snapshot import snapshot_data
from grounder_tool.server.view import ViewService


class FakeRelevanceModel:
    threshold = 0.5

    def __init__(self, predicate=lambda candidate: False):
        self.predicate = predicate
        self.calls = []

    def score(self, query, candidates, order, revision=None):
        self.calls.append((query, list(order), revision))
        return [(index, 0.9 if self.predicate(candidates[index]) else 0.1) for index in order]


def install_fake(monkeypatch, model):
    monkeypatch.setenv('TINY_GROUNDER_RELEVANCE_MODEL', '/fake/relevance')
    monkeypatch.setattr(relevance, '_configured_relevance_model', lambda path: model)
    return model


def element(index: int, role: str, text: str, **overrides) -> Element:
    values = {
        'id': index,
        'role': role,
        'text': text,
        'tag': 'button' if role == 'button' else 'a',
        'node_id': f'n{index}',
    }
    values.update(overrides)
    return Element(**values)


def page_with(elements: list[Element], collections: list[Collection] | None = None) -> Page:
    return Page('p', 'https://example.test/', 'example', 'Relevance', [1000, 800], [1000, 800], elements, collections=collections or [])


def state() -> SurfaceState:
    return SurfaceState('web-1', 'web', 'web')


def edge(index: int, label: str, parent: tuple[str, ...] = ()) -> NavigationEdge:
    return NavigationEdge(
        element_id=index,
        node_id=f'n{index}',
        label=label,
        canonical=canonical_label(label),
        role='link',
        tag='a',
        parent_path=parent,
        href=f'/{index}',
        kind='link',
        ref=f'r{index}',
    )


def test_no_model_load_when_flag_off_or_confident(monkeypatch):
    monkeypatch.delenv('TINY_GROUNDER_RELEVANCE_MODEL', raising=False)

    def forbidden(path):
        raise AssertionError('model loader called')

    monkeypatch.setattr(relevance, '_configured_relevance_model', forbidden)
    candidates = [RelevanceCandidate('Power efficiency', 'button', '')]
    assert rerank_relevance('battery saver', candidates, [0], confident=False) == []
    monkeypatch.setenv('TINY_GROUNDER_RELEVANCE_MODEL', '/fake/relevance')
    assert rerank_relevance('battery saver', candidates, [0], confident=True) == []


def test_threshold_abstains_and_preserves_deterministic_find_result(monkeypatch):
    install_fake(monkeypatch, FakeRelevanceModel())
    elements = [element(1, 'button', 'Power efficiency')]
    out = find_text_data(state(), page_with(elements), 'battery saver', 5)
    assert out['status'] == 'absent'
    assert out['matches'] == []
    assert 'next_call' not in out


def test_find_miss_yields_weak_near_match_without_next_call(monkeypatch):
    install_fake(monkeypatch, FakeRelevanceModel(lambda candidate: candidate.label == 'Power efficiency'))
    elements = [element(1, 'button', 'Power efficiency')]
    out = find_text_data(state(), page_with(elements), 'battery saver', 5)
    assert out['status'] == 'near_matches'
    assert out['matches'][0]['text'] == 'Power efficiency'
    assert out['matches'][0]['score'] == pytest.approx(12 + 24 * 0.9, abs=0.01)
    assert 'next_call' not in out


def test_stopword_query_model_row_stays_non_strong(monkeypatch):
    install_fake(monkeypatch, FakeRelevanceModel(lambda candidate: candidate.role == 'row'))
    collection = Collection('C1', 'table', 'Devices', rows=[Row('r1', cells=[Cell('name', 'Power efficiency')])])
    out = find_text_data(state(), page_with([], [collection]), 'the', 5)
    assert out['status'] == 'near_matches'
    assert out['matches'][0]['type'] == 'row'
    assert 'next_call' not in out


def test_open_model_suggestions_never_dispatch_and_lexical_hits_skip_model(monkeypatch):
    model = install_fake(monkeypatch, FakeRelevanceModel(lambda candidate: candidate.label == 'Privacy center'))
    ranked = RulesEdgeRanker().rank('account security', [edge(1, 'Privacy center')], ('account security',), revision=('s', 0))
    assert ranked[0].reason == 'relevance model suggestion'
    assert ranked[0].dispatchable is False

    model.calls.clear()
    lexical = RulesEdgeRanker().rank('Privacy center', [edge(1, 'Privacy center')], ('Privacy center',), revision=('s', 0))
    assert lexical[0].dispatchable is True
    assert model.calls == []


def snapshot_elements(target_label='Power efficiency', target_index=119) -> list[Element]:
    elements = [element(index, 'button', f'Ordinary action {index}') for index in range(120)]
    elements[target_index] = element(target_index, 'button', target_label)
    return elements


def test_overflowing_snapshot_uses_model_to_promote_projection(monkeypatch):
    model = install_fake(monkeypatch, FakeRelevanceModel(lambda candidate: candidate.label == 'Power efficiency'))
    data = snapshot_data(state(), page_with(snapshot_elements()), text='battery saver', budget=220)
    assert model.calls
    assert 'exceeded' not in data['budget'] or data['omitted']['other_controls'] > 0
    assert 'Power efficiency' in {item['label'] for item in data['other_controls']}


def test_snapshot_model_not_used_for_exact_or_fitting_response(monkeypatch):
    model = install_fake(monkeypatch, FakeRelevanceModel(lambda candidate: True))
    exact_elements = snapshot_elements('Exact action')
    snapshot_data(state(), page_with(exact_elements), text='exact action', budget=220)
    assert model.calls == []

    small = page_with([element(1, 'button', 'Power efficiency')])
    snapshot_data(state(), small, text='battery saver', budget=30000)
    assert model.calls == []


class EmptyRanker:
    name = 'empty'

    def rank(self, query, elements, mode='do', history=None):
        return Ranked([], [], 1.0)


def test_legacy_row_miss_is_supplemental_low_score(monkeypatch):
    install_fake(monkeypatch, FakeRelevanceModel(lambda candidate: candidate.label == 'Power efficiency'))
    collection = Collection('C1', 'table', 'Devices', rows=[Row('r1', cells=[Cell('name', 'Power efficiency')])])
    page = page_with([], [collection])
    surface = state()
    service = FindService(lambda current: page, ViewService(lambda current: page), EmptyRanker())

    monkeypatch.delenv('TINY_GROUNDER_RELEVANCE_MODEL')
    assert service.find_data(surface, object(), 'battery saver', None, 5)['status'] == 'absent'

    monkeypatch.setenv('TINY_GROUNDER_RELEVANCE_MODEL', '/fake/relevance')
    out = service.find_data(surface, object(), 'battery saver', None, 5)
    assert out['status'] == 'ok'
    assert out['results'][0]['role'] == 'row'
    assert out['results'][0]['label'] == 'Power efficiency'
    assert out['results'][0]['score'] == pytest.approx(1.9, abs=0.001)


def test_encoder_top_k_cache_isolation_and_stable_scores(monkeypatch):
    encoder = object.__new__(RelevanceEncoder)
    encoder.threshold = -1.0
    encoder._lock = threading.Lock()
    encoder._vectors = {}
    encoder._revision = None
    encode_calls = []

    def fake_encode(self, texts):
        encode_calls.append(list(texts))
        return np.asarray([[1.0] if 'wanted' in text else [0.1] for text in texts], dtype=np.float32)

    encoder._encode = types.MethodType(fake_encode, encoder)
    candidates = [RelevanceCandidate('wanted' if index == 31 else f'other {index}', 'button', '') for index in range(40)]
    first = encoder.score('wanted', candidates, list(range(40)), ('s', 1))
    assert len(first) == 32
    assert first[0][0] == 31
    assert sum(len(texts) for texts in encode_calls if len(texts) > 1) == 32

    passage_calls = len([texts for texts in encode_calls if len(texts) > 1])
    encoder.score('wanted', candidates, list(range(40)), ('s', 1))
    assert len([texts for texts in encode_calls if len(texts) > 1]) == passage_calls
    encoder.score('wanted', candidates, list(range(40)), ('s', 2))
    assert len([texts for texts in encode_calls if len(texts) > 1]) == passage_calls + 1
