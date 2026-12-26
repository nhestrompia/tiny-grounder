"""Exact compatibility checks against the original lexical ranking algorithm."""

from collections import Counter
from math import log1p
import random
import re
import unicodedata

import pytest

from grounder.features import STOP_WORDS, stem
from grounder_tool.relevance import Relevance, RelevanceQuery, _term, normalized_label


_SYNONYMS = {
    'preference': 'setting', 'manual': 'documentation', 'cost': 'pric',
    'accept': 'confirm', 'nation': 'country', 'loudness': 'volume', 'execute': 'run',
}


def original_label(text):
    if text.isascii():
        return tuple(re.findall(r'[a-z0-9]+', text.lower()))
    return tuple(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', text).casefold()))


def original_term(word):
    if word in STOP_WORDS:
        return ''
    root = stem(word)
    return _SYNONYMS.get(root, root)


def original_terms(words):
    return frozenset(filter(None, map(original_term, words)))


def original_tier(query_words, words):
    if not query_words or not words:
        return 0
    if words == query_words:
        return 3
    if query_words[0] in words and (' ' + ' '.join(query_words) + ' ') in (' ' + ' '.join(words) + ' '):
        return 2
    return 0


def original_scores(query, documents):
    """Original binary BM25 arithmetic, evaluated directly for each document."""
    words = original_label(query)
    if not words:
        return [Relevance()] * len(documents)
    wanted = original_terms(words)
    rows = []
    length_sum = 0
    df = Counter()
    for label, context in documents:
        label_words = original_label(label)
        label_terms = original_terms(label_words)
        terms = label_terms | original_terms(original_label(context)) if context else label_terms
        length_sum += len(terms)
        tier = original_tier(words, label_words)
        hits = wanted & terms
        label_hits = len(wanted & label_terms)
        if not tier and label_hits and label_hits in (len(label_terms), len(wanted)):
            tier = 1
        rows.append((tier, hits, len(terms), label_hits))
        df.update(hits)
    n = len(documents)
    mean = length_sum / max(1, n) or 1.0
    idf = {term: log1p((n - count + 0.5) / (count + 0.5)) for term, count in df.items()}
    return [
        Relevance(tier, sum(idf[term] for term in sorted(hits)) / (0.55 + 0.45 * length / mean),
                  label_hits, len(hits)) if tier or hits else Relevance()
        for tier, hits, length, label_hits in rows
    ]


_WORDS = (
    '', '!!!', '_', 'the', 'a', 'button', 'preferences', 'settings', 'manual',
    'cost', 'accept', 'nation', 'loudness', 'execute', 'running', 'tested',
    'boxes', 'wishes', 'classes', 'glass', 'sing', 'bed', 'yes', 's', 'ed', 'ing',
    '0123456789', '123', '1e10', '１２３', 'ﬁles', 'Straße', 'CAFÉ', 'cafe\u0301',
    'İstanbul', 'Σίσυφος', 'ΡΥΘΜΙΣΕΙΣ', '设置', '🔧', 'naïve', 'foo_bar',
    'foo-bar', 'alpha', 'beta', 'gamma', 'alpha alpha', 'alpha beta',
)


@pytest.mark.parametrize('word', _WORDS)
def test_cold_and_warm_terms_match_original_stemming(word):
    for token in original_label(word):
        _term.cache_clear()
        assert _term(token) == original_term(token)
        assert _term(token) == original_term(token)


@pytest.mark.parametrize('query', _WORDS)
def test_exact_scores_and_rank_order_match_original(query):
    rng = random.Random(9137)
    documents = [(word, '') for word in _WORDS]
    documents += [('', word) for word in _WORDS]
    documents += [('prefix ' + query + ' suffix', ''), (query, query), ('', ''), ('the', 'button')]
    documents += [
        (' '.join(rng.choices(_WORDS, k=rng.randrange(6))),
         ' / '.join(rng.choices(_WORDS, k=rng.randrange(5))))
        for _ in range(160)
    ]
    ranker = RelevanceQuery(query)
    expected = original_scores(query, documents)
    for _ in range(2):
        actual = ranker.score(documents)
        assert actual == expected
        key = lambda index: (-actual[index].tier, -actual[index].bm25)
        original_key = lambda index: (-expected[index].tier, -expected[index].bm25)
        assert sorted(range(len(documents)), key=key) == sorted(range(len(documents)), key=original_key)
    assert ranker.score([]) == []
    for label, _ in documents:
        words = original_label(label)
        assert normalized_label(label) == ' '.join(words)
        assert ranker.exact_tier(label) == original_tier(original_label(query), words)
        assert ranker.overlap(label) == len(original_terms(original_label(query)) & original_terms(words))
