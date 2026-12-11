"""Pure matching helpers for partially discovered hierarchical destination trees."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations
from typing import Iterable
from urllib.parse import unquote, urlparse

from grounder_tool.server.semantic import NavigationEdge, canonical_label


_AUTO_LEAF_SCORE = 0.76


@dataclass(frozen=True)
class DiscoveredPath:
    path: tuple[str, ...]
    edge: NavigationEdge


@dataclass(frozen=True)
class PathMatch:
    path: tuple[str, ...]
    edge: NavigationEdge
    score: float
    leaf_score: float
    matched_by: str


@lru_cache(maxsize=4096)
def _href_segments(href: str) -> tuple[str, ...]:
    path = unquote(urlparse(href or "").path).strip("/")
    if not path:
        return ()
    return tuple(
        re.sub(r"\.html?$", "", segment, flags=re.I).casefold()
        for segment in path.split("/")
        if segment
    )


def _useful_parent_path(edge: NavigationEdge) -> tuple[str, ...]:
    parts = []
    for part in edge.parent_path:
        canonical = canonical_label(part)
        if not canonical or canonical == edge.canonical:
            continue
        # Magento hover contexts can concatenate a whole submenu into one noisy parent string.
        if edge.href and len(canonical.split()) > 6:
            continue
        if canonical not in {canonical_label(existing) for existing in parts}:
            parts.append(part)
    return tuple(parts)


def _url_lineage_index(edges: list[NavigationEdge]) -> dict[int, tuple[str, ...]]:
    """Map edge object ids to URL-derived lineages in linear time.

    Parents are proper URL-path prefixes. Because a parent is always shorter than its child,
    the parent relation cannot cycle, so plain memoization is sufficient.
    """
    segments_by_id = {id(edge): _href_segments(edge.href) for edge in edges}
    first_by_segments: dict[tuple[str, ...], NavigationEdge] = {}
    for edge in edges:
        segments = segments_by_id[id(edge)]
        if segments:
            first_by_segments.setdefault(segments, edge)

    parent_by_id: dict[int, NavigationEdge] = {}
    for edge in edges:
        segments = segments_by_id[id(edge)]
        for length in range(len(segments) - 1, 0, -1):
            parent = first_by_segments.get(segments[:length])
            if parent is not None:
                parent_by_id[id(edge)] = parent
                break

    lineage_by_id: dict[int, tuple[str, ...]] = {}

    def lineage(edge: NavigationEdge) -> tuple[str, ...]:
        key = id(edge)
        if key not in lineage_by_id:
            parent = parent_by_id.get(key)
            if parent is not None:
                lineage_by_id[key] = (*lineage(parent), edge.label)
            else:
                lineage_by_id[key] = (*_useful_parent_path(edge), edge.label)
        return lineage_by_id[key]

    return {id(edge): lineage(edge) for edge in edges}


def discover_paths(edges: Iterable[NavigationEdge]) -> list[DiscoveredPath]:
    """Derive full openable paths from URL lineage first, then native/context parent paths."""
    unique_edges: list[NavigationEdge] = []
    seen_edges = set()
    for edge in edges:
        key = (edge.canonical, edge.href, tuple(canonical_label(part) for part in edge.parent_path), edge.kind)
        if key not in seen_edges:
            unique_edges.append(edge)
            seen_edges.add(key)
    out: list[DiscoveredPath] = []
    seen_paths = set()
    lineages = _url_lineage_index(unique_edges)
    for edge in unique_edges:
        path = lineages[id(edge)]
        key = (tuple(canonical_label(part) for part in path), edge.href)
        if path and key not in seen_paths:
            out.append(DiscoveredPath(path, edge))
            seen_paths.add(key)
    return out


def _tokens(text: str) -> set[str]:
    tokens = set()
    for token in canonical_label(text).split():
        tokens.add(token)
        if len(token) > 3 and token.endswith("s"):
            tokens.add(token[:-1])
    return tokens


def segment_score(requested: str, candidate: str) -> float:
    wanted = canonical_label(requested)
    actual = canonical_label(candidate)
    if not wanted or not actual:
        return 0.0
    if wanted == actual:
        return 1.0
    wanted_tokens, actual_tokens = _tokens(wanted), _tokens(actual)
    if wanted_tokens <= actual_tokens:
        return 0.82
    if actual_tokens <= wanted_tokens:
        # A broader candidate does not satisfy extra specificity in the request; keep it as a
        # nearest recovery candidate rather than silently navigating somewhere less specific.
        return 0.45
    if len(wanted) >= 3 and len(actual) >= 3 and actual.startswith(wanted):
        return 0.76
    ratio = SequenceMatcher(None, wanted, actual).ratio()
    if ratio < 0.78:
        return 0.0
    # Dropped-letter typos ("Accnt") may resolve; substitutions ("Shorts" vs "Shirts") can name a
    # different real category, so they stay below the auto-resolve leaf bar and become candidates.
    return 0.35 + (0.55 if _is_subsequence(wanted, actual) else 0.4) * ratio


def _is_subsequence(short: str, long: str) -> bool:
    remaining = iter(long)
    return all(char in remaining for char in short)


def _aligned_score(requested: tuple[str, ...], candidate: tuple[str, ...]) -> tuple[float, float] | None:
    if not requested or len(requested) > len(candidate):
        return None
    terminal = len(candidate) - 1
    if len(requested) == 1:
        position_sets = [(terminal,)]
    else:
        position_sets = [
            (*prefix, terminal)
            for prefix in combinations(range(terminal), len(requested) - 1)
        ]
    best: tuple[float, float] | None = None
    best_rank: tuple[float, float, int, int] | None = None
    for positions in position_sets:
        scores = [
            segment_score(requested[index], candidate[positions[index]])
            for index in range(len(requested))
        ]
        if any(score == 0 for score in scores):
            continue
        average = sum(scores) / len(scores)
        leading = positions[0]
        intermediate_gaps = sum(
            positions[index + 1] - positions[index] - 1
            for index in range(len(positions) - 1)
        )
        exact_bonus = 2.0 if all(score == 1.0 for score in scores) else 0.0
        score = min(100.0, 70.0 + 28.0 * average - 3.0 * leading - 1.5 * intermediate_gaps + exact_bonus)
        rank = (score, average, -leading, -intermediate_gaps)
        if best_rank is None or rank > best_rank:
            best_rank = rank
            best = score, scores[-1]
    return best


def rank_path_matches(requested: tuple[str, ...], entries: list[DiscoveredPath]) -> list[PathMatch]:
    wanted = tuple(canonical_label(part) for part in requested if canonical_label(part))
    matches: list[PathMatch] = []
    for entry in entries:
        candidate = tuple(canonical_label(part) for part in entry.path)
        scored = _aligned_score(wanted, candidate)
        if scored is None:
            continue
        score, leaf_score = scored
        exact = candidate == wanted
        suffix = candidate[-len(wanted) :] == wanted if wanted else False
        matches.append(PathMatch(entry.path, entry.edge, round(score, 3), round(leaf_score, 3), "exact" if exact else "suffix" if suffix else "fuzzy"))
    matches.sort(key=lambda item: (-item.score, -item.leaf_score, len(item.path), item.path))
    return matches


def choose_path_match(requested: tuple[str, ...], entries: list[DiscoveredPath]) -> tuple[PathMatch | None, list[PathMatch]]:
    matches = rank_path_matches(requested, entries)
    if not matches:
        return None, []
    wanted_leaf = canonical_label(requested[-1]) if requested else ""
    exact_leaf = [item for item in matches if canonical_label(item.path[-1]) == wanted_leaf]
    if exact_leaf:
        best = exact_leaf[0].score
        tied = [item for item in exact_leaf if item.score == best]
        if len({(item.path, item.edge.href, item.edge.node_id) for item in tied}) == 1:
            return tied[0], matches
        return None, matches
    top = matches[0]
    second_score = matches[1].score if len(matches) > 1 else 0.0
    if top.score >= 86.0 and top.score - second_score >= 4.0 and top.leaf_score >= _AUTO_LEAF_SCORE:
        return top, matches
    return None, matches


def nearest_path_matches(requested: tuple[str, ...], entries: list[DiscoveredPath], k: int = 3) -> list[PathMatch]:
    """Rank nearest discovered paths for recovery text, including weak but nonzero similarity."""
    wanted_leaf = requested[-1] if requested else ""
    ranked = []
    for entry in entries:
        leaf = segment_score(wanted_leaf, entry.path[-1])
        if not leaf:
            overlap = _tokens(wanted_leaf) & _tokens(entry.path[-1])
            leaf = 0.35 * len(overlap) / max(1, len(_tokens(wanted_leaf))) if overlap else 0.0
        aligned = rank_path_matches(requested, [entry])
        score = aligned[0].score if aligned else leaf * 78.0 - len(entry.path)
        if leaf or aligned:
            ranked.append(PathMatch(entry.path, entry.edge, round(score, 3), round(leaf, 3), aligned[0].matched_by if aligned else "nearest"))
    ranked.sort(key=lambda item: (-item.score, len(item.path), item.path))
    if ranked:
        return ranked[:k]
    fallback = sorted(entries, key=lambda item: (len(item.path), item.path))[:k]
    return [PathMatch(item.path, item.edge, 0.0, 0.0, "nearest") for item in fallback]
