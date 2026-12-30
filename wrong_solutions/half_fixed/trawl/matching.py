"""Evaluating queries: which documents match, with what score, and which of them come first.

A query is evaluated segment by segment. In a segment, each node of the tree yields a mapping
from the number of a matching live document to its score, and the node above combines the
mappings of its children.
"""

from __future__ import annotations

from collections.abc import Sequence
from heapq import heappush, heappushpop
from typing import Any

from trawl import layout
from trawl.layout import Posting, Segment
from trawl.query import AllOf, AnyOf, BestOf, Boosted, Phrase, Query, Term, Unscored, Without
from trawl.results import Hit
from trawl.statistics import CorpusStatistics, contribution, corpus_statistics, document_frequency, weight
from trawl.store import Store

Scores = dict[int, int]


def search(
    store: Store, segments: list[Segment], query: Query, k: int, after: Sequence[Any] | None = None
) -> list[Hit]:
    """The first ``k`` matching documents that are ranked after ``after``."""
    if k < 1:
        raise ValueError("k must be at least 1")
    if isinstance(query, Term):
        ranked = _best_of_word(store, segments, query.word, k, after)
    else:
        ranked = sorted((-score, number) for number, score in match(store, segments, query).items())
    if after is not None:
        score, number = after[0], after[1]
        ranked = [place for place in ranked if place > (-score, number)]
    best = ranked[:k]
    keys = _keys(store, segments, {number for _, number in best})
    return [Hit(-negated, number, keys[number]) for negated, number in best]


def _best_of_word(
    store: Store, segments: list[Segment], word: str, k: int, after: Sequence[Any] | None
) -> list[tuple[int, int]]:
    """(-score, number) of the best documents with a word: block by block, skipping those that cannot help."""
    statistics = corpus_statistics(segments)
    word_weight = weight(statistics, document_frequency(store, segments, word))
    bar = None if after is None else (-after[0], after[1])
    found: list[tuple[int, int]] = []
    for segment in segments:
        entry = layout.find_word(store, segment, word)
        if entry is None:
            continue
        dead = layout.read_dead(store, segment) if segment.dead else set()
        best: list[tuple[int, int]] = []  # heap of (score, -number), the worst first
        for index, block in enumerate(layout.read_blocks(store, segment, entry)):
            bound = contribution(statistics, word_weight, block.highest, block.lowest)
            if len(best) == k and (bound, -block.first) <= best[0]:
                continue
            for posting in layout.read_block(store, segment, entry, index):
                score = contribution(statistics, word_weight, posting.times, posting.length)
                if posting.number in dead or (bar is not None and (-score, posting.number) <= bar):
                    continue
                if len(best) < k:
                    heappush(best, (score, -posting.number))
                else:
                    heappushpop(best, (score, -posting.number))
        found += [(-score, -negated) for score, negated in best]
    return sorted(found)


def count(store: Store, segments: list[Segment], query: Query) -> int:
    """The number of matching documents."""
    return len(match(store, segments, query))


def match(store: Store, segments: list[Segment], query: Query) -> Scores:
    """Every live document that matches the query, with its score."""
    if not isinstance(query, Query):
        raise TypeError(f"not a query: {query!r}")
    statistics = corpus_statistics(segments)
    weights = {
        word: weight(statistics, document_frequency(store, segments, word)) for word in sorted(query_words(query))
    }
    matches: Scores = {}
    for segment in segments:
        matches.update(_SegmentEvaluation(store, segment, statistics, weights).scores(query))
    return matches


def query_words(query: Query) -> set[str]:
    """All words of a query."""
    words: set[str] = set()
    seen: set[int] = set()
    waiting = [query]
    while waiting:
        node = waiting.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, Term):
            words.add(node.word)
        elif isinstance(node, Phrase):
            words.update(node.words)
        else:
            waiting.extend(_children(node))
    return words


def _children(query: Query) -> tuple[Query, ...]:
    """The queries directly below a node."""
    if isinstance(query, AllOf | AnyOf | BestOf):
        return query.queries
    if isinstance(query, Without):
        return (query.query, query.excluded)
    if isinstance(query, Unscored | Boosted):
        return (query.query,)
    return ()


def _keys(store: Store, segments: list[Segment], numbers: set[int]) -> dict[int, str]:
    """The keys of the documents with the given numbers."""
    return {
        number: layout.read_key(store, segment, number)
        for segment in segments
        for number in numbers
        if segment.first <= number <= segment.last
    }


class _SegmentEvaluation:
    """The evaluation of one query in one segment."""

    def __init__(self, store: Store, segment: Segment, statistics: CorpusStatistics, weights: dict[str, int]) -> None:
        self._store = store
        self._segment = segment
        self._statistics = statistics
        self._weights = weights
        # By identity: a query object that occurs several times is evaluated once. A mapping in
        # here is shared, so it is never changed after it has been made.
        self._done: dict[int, Scores] = {}

    def scores(self, query: Query) -> Scores:
        """The matching documents of this segment with their scores."""
        found = self._done.get(id(query))
        if found is None:
            found = self._done[id(query)] = self._evaluate(query)
        return found

    def _evaluate(self, query: Query) -> Scores:
        if isinstance(query, Term):
            return self._term(query.word)
        if isinstance(query, Phrase):
            return self._phrase(query.words)
        if isinstance(query, AllOf):
            return self._all_of([self.scores(child) for child in query.queries])
        if isinstance(query, AnyOf):
            return self._any_of([self.scores(child) for child in query.queries], query.at_least)
        if isinstance(query, BestOf):
            return self._best_of([self.scores(child) for child in query.queries])
        if isinstance(query, Without):
            excluded = self.scores(query.excluded)
            return {number: score for number, score in self.scores(query.query).items() if number not in excluded}
        if isinstance(query, Unscored):
            return dict.fromkeys(self.scores(query.query), 0)
        if isinstance(query, Boosted):
            return {number: query.factor * score for number, score in self.scores(query.query).items()}
        raise TypeError(f"unknown kind of query: {query!r}")

    def _score(self, word: str, times: int, length: int) -> int:
        return contribution(self._statistics, self._weights[word], times, length)

    def _term(self, word: str) -> Scores:
        entry = layout.find_word(self._store, self._segment, word)
        if entry is None:
            return {}
        dead = layout.read_dead(self._store, self._segment)
        return {
            posting.number: self._score(word, posting.times, posting.length)
            for posting in layout.read_postings(self._store, self._segment, entry)
            if posting.number not in dead
        }

    def _occurrences(self, word: str) -> dict[int, tuple[Posting, set[int]]]:
        """For each live document with the word: its posting and the positions of the word."""
        entry = layout.find_word(self._store, self._segment, word)
        if entry is None:
            return {}
        dead = layout.read_dead(self._store, self._segment)
        postings = layout.read_postings(self._store, self._segment, entry)
        positions = layout.read_positions(self._store, self._segment, entry, postings)
        return {
            posting.number: (posting, set(places))
            for posting, places in zip(postings, positions, strict=True)
            if posting.number not in dead
        }

    def _phrase(self, words: tuple[str, ...]) -> Scores:
        occurrences = {word: self._occurrences(word) for word in dict.fromkeys(words)}
        first = occurrences[words[0]]
        scores: Scores = {}
        for number, (posting, starts) in first.items():
            if not all(number in found for found in occurrences.values()):
                continue
            places = [occurrences[word][number][1] for word in words]
            times = sum(all(start + offset in held for offset, held in enumerate(places)) for start in starts)
            if times:
                scores[number] = sum(self._score(word, times, posting.length) for word in words)
        return scores

    @staticmethod
    def _all_of(children: list[Scores]) -> Scores:
        first, rest = children[0], children[1:]
        return {
            number: score + sum(child[number] for child in rest)
            for number, score in first.items()
            if all(number in child for child in rest)
        }

    @staticmethod
    def _any_of(children: list[Scores], at_least: int) -> Scores:
        totals: Scores = {}
        matched: dict[int, int] = {}
        for child in children:
            for number, score in child.items():
                totals[number] = totals.get(number, 0) + score
                matched[number] = matched.get(number, 0) + 1
        return {number: score for number, score in totals.items() if matched[number] >= at_least}

    @staticmethod
    def _best_of(children: list[Scores]) -> Scores:
        best: Scores = {}
        for child in children:
            for number, score in child.items():
                best[number] = max(score, best.get(number, 0))
        return best
