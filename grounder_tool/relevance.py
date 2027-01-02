"""Shared lexical relevance scoring for snapshot, find and navigation ranking."""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from functools import lru_cache
from math import log1p
from pathlib import Path
from typing import NamedTuple, Sequence

from grounder.features import STOP_WORDS, stem

_WORDS = re.compile(r'[^\W_]+')
_ASCII_WORDS = re.compile(r'[a-z0-9]+')
_SYNONYMS = {
    'preference': 'setting',
    'manual': 'documentation',
    'cost': 'pric',
    'accept': 'confirm',
    'nation': 'country',
    'loudness': 'volume',
    'execute': 'run',
}


def _label(text: str) -> tuple[str, ...]:
    if text.isascii():
        return tuple(_ASCII_WORDS.findall(text.lower()))
    return tuple(_WORDS.findall(unicodedata.normalize('NFKC', text).casefold()))


@lru_cache(maxsize=8192)
def _term(word: str) -> str:
    if word in STOP_WORDS:
        return ''
    # Numeric labels and identifiers have no stem or synonym.
    if word.isdecimal():
        return word
    root = stem(word) if word.endswith(('ing', 'ed', 's')) else word
    return _SYNONYMS.get(root, root)


def _terms(words: tuple[str, ...]) -> frozenset[str]:
    return frozenset(filter(None, map(_term, words)))


@lru_cache(maxsize=512)
def _context_terms(context: str) -> frozenset[str]:
    return _terms(_label(context))


def normalized_label(text: str) -> str:
    return ' '.join(_label(text))


class Relevance(NamedTuple):
    tier: int = 0
    bm25: float = 0.0
    label_hits: int = 0
    hits: int = 0


class RelevanceQuery:
    def __init__(self, text: str):
        self.words = _label(text)
        self.terms = _terms(self.words)
        self._phrase = ' ' + ' '.join(self.words) + ' '

    def exact_tier(self, label: str) -> int:
        return self._exact_tier(_label(label))

    def _exact_tier(self, words: tuple[str, ...]) -> int:
        if not self.words or not words:
            return 0
        if words == self.words:
            return 3
        if self.words[0] in words and self._phrase in (' ' + ' '.join(words) + ' '):
            return 2
        return 0

    def overlap(self, text: str) -> int:
        return len(self.terms & _terms(_label(text)))

    def score(self, documents: Sequence[tuple[str, str]]) -> list[Relevance]:
        n = len(documents)
        results = [Relevance()] * n
        if not self.words:
            return results
        wanted = self.terms
        groups: dict[frozenset[str], list[tuple[int, int, int, int]]] = {}
        length_sum = 0
        for index, (label, context) in enumerate(documents):
            words = _label(label)
            label_terms = _terms(words)
            terms = label_terms | _context_terms(context) if context else label_terms
            length = len(terms)
            length_sum += length
            tier = self._exact_tier(words)
            hits = wanted & terms
            if not (tier or hits):
                continue
            label_hits = len(wanted & label_terms)
            if not tier and label_hits and label_hits in (len(label_terms), len(wanted)):
                tier = 1
            group = groups.get(hits)
            if group is None:
                group = groups[hits] = []
            group.append((index, tier, length, label_hits))
        mean = length_sum / max(1, n) or 1.0
        df: dict[str, int] = dict.fromkeys(wanted, 0)
        for hits, group in groups.items():
            for term in hits:
                df[term] += len(group)
        idf = {term: log1p((n - count + 0.5) / (count + 0.5)) for term, count in df.items() if count}
        # With binary term frequency, k1=1.5, and b=0.75, the BM25 denominator simplifies here.
        for hits, group in groups.items():
            weight = sum(idf[term] for term in sorted(hits))
            for index, tier, length, label_hits in group:
                results[index] = Relevance(tier, weight / (0.55 + 0.45 * length / mean), label_hits, len(hits))
        return results


logger = logging.getLogger(__name__)

RELEVANCE_TOP_K = 32
RELEVANCE_MAX_LENGTH = 32


class RelevanceCandidate(NamedTuple):
    label: str
    role: str
    context: str


def relevance_passage(candidate: RelevanceCandidate) -> str:
    return f'{candidate.role} | {candidate.label[:300]} | {candidate.context[:240]}'


def relevance_enabled() -> bool:
    return bool(os.environ.get('TINY_GROUNDER_RELEVANCE_MODEL'))


class FusionConfig(NamedTuple):
    method: str
    top_k: int
    model_weight: float
    threshold: float

    @classmethod
    def from_dict(cls, raw: dict) -> 'FusionConfig':
        config = cls(raw['method'], raw['top_k'], float(raw['model_weight']), float(raw['threshold']))
        if (config.method not in {'rrf', 'linear'} or type(config.top_k) is not int or config.top_k not in {32, 64}
                or not 0 < config.model_weight <= 1 or not -1 <= config.threshold <= 1.001):
            raise ValueError('Invalid relevance fusion configuration.')
        return config


class FusionPlan(NamedTuple):
    pins: tuple[int, ...]
    lexical: tuple[int, ...]
    zero: tuple[int, ...]
    scores: tuple[Relevance, ...]

    def model_order(self, top_k: int) -> tuple[int, ...]:
        return self.lexical[:top_k] + self.zero


def plan_fusion(query: str, candidates: Sequence[RelevanceCandidate], *,
                pins: Sequence[int] = ()) -> FusionPlan:
    scores = tuple(RelevanceQuery(query).score([(c.label, c.context) for c in candidates]))
    pinned = tuple(dict.fromkeys((*pins, *(i for i, score in enumerate(scores) if score.tier == 3))))
    excluded = set(pinned)
    lexical = tuple(sorted((i for i, s in enumerate(scores) if s.bm25 > 0 and i not in excluded),
                           key=lambda i: -scores[i].bm25))
    zero = tuple(i for i, s in enumerate(scores) if s.bm25 == 0 and i not in excluded)
    return FusionPlan(pinned, lexical, zero, scores)


def fuse_relevance(plan: FusionPlan, ranked: Sequence[tuple[int, float]], config: FusionConfig
                   ) -> list[tuple[int, float | None]]:
    shortlist = plan.lexical[:config.top_k]
    signal = [(i, score) for i, score in ranked if score >= config.threshold]
    if not signal:
        return []
    lexical = {i: (1 / (60 + rank) if config.method == 'rrf' else plan.scores[i].bm25 / (1 + plan.scores[i].bm25))
               for rank, i in enumerate(shortlist, 1)}
    model = {i: (1 / (60 + rank) if config.method == 'rrf' else (score - config.threshold) / max(1e-6, 1 - config.threshold))
             for rank, (i, score) in enumerate(signal, 1)}
    scores = dict(signal)
    order = sorted(dict.fromkeys((*shortlist, *model)),
                   key=lambda i: -((1 - config.model_weight) * lexical.get(i, 0.0)
                                   + config.model_weight * model.get(i, 0.0)))
    return [(i, None) for i in plan.pins] + [(i, scores.get(i)) for i in order]


@lru_cache(maxsize=1)
def _configured_fusion(path: str) -> FusionConfig | None:
    try:
        data = json.loads((Path(path) / 'relevance.json').read_text())
        raw = data.get('fusion') if isinstance(data, dict) else None
        return FusionConfig.from_dict(raw) if raw is not None else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def relevance_fusion_enabled() -> bool:
    path = os.environ.get('TINY_GROUNDER_RELEVANCE_MODEL')
    return bool(path and _configured_fusion(path) is not None)


def rerank_fusion(query: str, candidates: Sequence[RelevanceCandidate], *,
                  pins: Sequence[int] = (), revision: tuple[str, int] | None = None
                  ) -> list[tuple[int, float | None]]:
    path = os.environ.get('TINY_GROUNDER_RELEVANCE_MODEL')
    if not path or not (config := _configured_fusion(path)) or not normalized_label(query):
        return []
    try:
        model = _configured_relevance_model(path)
        if model is None:
            return []
        plan = plan_fusion(query, candidates, pins=pins)
        return fuse_relevance(plan, model.score_all(query, candidates, plan.model_order(config.top_k), revision), config)
    except Exception:
        logger.exception('Relevance fusion failed; using deterministic ranking.')
        return []


@lru_cache(maxsize=1)
def _configured_relevance_model(path: str):
    try:
        from grounder_tool.relevance_model import RelevanceEncoder

        return RelevanceEncoder.from_bundle(Path(path))
    except Exception:
        logger.exception('Failed to load relevance model bundle at %s; relevance fallback disabled.', path)
        return None


def rerank_relevance(
    query: str,
    candidates: Sequence[RelevanceCandidate],
    order: Sequence[int],
    *,
    confident: bool,
    revision: tuple[str, int] | None = None,
) -> list[tuple[int, float]]:
    if confident or not query.strip() or not order or not (path := os.environ.get('TINY_GROUNDER_RELEVANCE_MODEL')):
        return []
    try:
        model = _configured_relevance_model(path)
        if model is None:
            return []
        return [(index, score) for index, score in model.score(query, candidates, order, revision)
                if score >= model.threshold]
    except Exception:
        # Optional model errors cannot block the deterministic tool path.
        logger.exception('Relevance reranking failed; using deterministic ranking.')
        return []
