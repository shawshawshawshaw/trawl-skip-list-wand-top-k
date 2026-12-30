"""A brute-force model of docs/CONTRACT.md that checks every result and cost of the public interface.

Each limit is computed exactly as Part II states it, so any implementation that keeps the contract passes.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Iterable
from itertools import pairwise
from typing import NamedTuple

from trawl import AllOf, AnyOf, BestOf, Boosted, Hit, Index, Phrase, Query, Store, Term, Unscored, Without, tokenize

Leaf = Callable[[Term | Phrase], int | None]
Span = tuple[int, int]


class Doc:
    def __init__(self, number: int, key: str, text: str) -> None:
        self.number, self.key = number, key
        self.words = tokenize(text)
        self.counts = Counter(self.words)
        self.length = len(self.words)
        self.bulk = 4 + self.length
        self.live = True


class Segment:
    def __init__(self, docs: list[Doc]) -> None:
        self.docs = docs
        self.postings: dict[str, list[Doc]] = {}
        for doc in docs:
            for word in doc.counts:
                self.postings.setdefault(word, []).append(doc)

    @property
    def dead(self) -> int:
        return sum(not doc.live for doc in self.docs)


class Group(NamedTuple):
    first: int
    last: int
    ceiling: int | None
    postings: int
    parts: int


def lb(number: int) -> int:
    return number.bit_length()


def top_level(postings: int) -> int:
    level = 0
    while 16 * 8**level < postings:
        level += 1
    return level


def combine(query: Query, leaf: Leaf, exact: bool) -> int | None:
    """The score of a document (``exact``) or the bound of a number; None if it does not match."""
    if isinstance(query, Term | Phrase):
        return leaf(query)
    if isinstance(query, Without):
        if exact and combine(query.excluded, leaf, exact) is not None:
            return None
        return combine(query.query, leaf, exact)
    if isinstance(query, Unscored | Boosted):
        inner = combine(query.query, leaf, exact)
        if inner is None:
            return None
        return query.factor * inner if isinstance(query, Boosted) else 0
    assert isinstance(query, AllOf | AnyOf | BestOf)
    found = [value for part in query.queries if (value := combine(part, leaf, exact)) is not None]
    if isinstance(query, AllOf):
        return sum(found) if len(found) == len(query.queries) else None
    if isinstance(query, AnyOf):
        return sum(found) if len(found) >= query.at_least else None
    return max(found, default=None)


def parts_of(query: Query) -> Iterable[Query]:
    yield query
    if isinstance(query, AllOf | AnyOf | BestOf):
        for part in query.queries:
            yield from parts_of(part)
    elif isinstance(query, Without):
        yield from parts_of(query.query)
        yield from parts_of(query.excluded)
    elif isinstance(query, Unscored | Boosted):
        yield from parts_of(query.query)


def words_of(query: Query) -> set[str]:
    found: set[str] = set()
    for part in parts_of(query):
        if isinstance(part, Term):
            found.add(part.word)
        elif isinstance(part, Phrase):
            found.update(part.words)
    return found


def leads(query: Query, sizes: dict[str, int]) -> tuple[int, set[str]]:
    """The size and the lead words of a query (contract 4.5)."""
    if isinstance(query, Term):
        return sizes[query.word], {query.word}
    if isinstance(query, Phrase):
        word = min(query.words, key=sizes.__getitem__)
        return sizes[word], {word}
    if isinstance(query, AllOf):
        return min((leads(part, sizes) for part in query.queries), key=lambda found: found[0])
    if isinstance(query, AnyOf | BestOf):
        ordered = sorted((leads(part, sizes) for part in query.queries), key=lambda found: found[0])
        left_out = query.at_least - 1 if isinstance(query, AnyOf) else 0
        kept = ordered[: len(ordered) - left_out]
        return sum(size for size, _ in kept), set().union(*(words for _, words in kept))
    assert isinstance(query, Without | Unscored | Boosted)
    return leads(query.query, sizes)


def overlaps(spans: list[Span], first: int, last: int) -> bool:
    """Whether one of the disjoint, sorted spans has a number from ``first`` to ``last``."""
    at = bisect_right(spans, (last, math.inf)) - 1
    return at >= 0 and spans[at][1] >= first


class Checked:
    """An index together with the model of what it has to do."""

    def __init__(self) -> None:
        self.store = Store()
        self.index = Index.create(self.store)
        self.segments: list[Segment] = []
        self.pending: dict[str, Doc | None] = {}
        self.numbers = 0

    # -- changes

    def add(self, key: str, text: str) -> None:
        assert self.index.add(key, text) == self.numbers
        self.pending[key] = Doc(self.numbers, key, text)
        self.numbers += 1

    def delete(self, key: str) -> None:
        self.index.delete(key)
        self.pending[key] = None

    def fill(self, texts: Iterable[str]) -> None:
        """Add one document per text and commit them as one segment."""
        for text in texts:
            self.add(f"k{self.numbers}", text)
        self.commit()

    def commit(self) -> None:
        new = sorted((doc for doc in self.pending.values() if doc), key=lambda doc: doc.number)
        live = {doc.key: (segment, doc) for segment in self.segments for doc in segment.docs if doc.live}
        dying = [live[key] for key in self.pending if key in live]
        limit = 64 * len(self.segments) + 256 + sum(40 * doc.bulk for doc in new)
        limit += len(self.pending) * sum(64 + 12 * lb(len(segment.docs)) for segment in self.segments)
        for segment, doc in dying:
            for word in doc.counts:
                level = top_level(len(segment.postings[word]))
                limit += 200 + 24 * lb(len(segment.postings)) + 100 * (1 + level)
            doc.live = False
        for segment in {id(segment): segment for segment, _ in dying}.values():
            limit += 40 * sum(doc.bulk for doc in segment.docs if not doc.live)
        changes = bool(self.pending)
        self.store.meter.reset()
        self.index.commit()
        assert self.store.meter.total <= limit, f"commit cost {self.store.meter.total}, limit {limit}"
        if new:
            self.segments.append(Segment(new))
        self.pending = {}
        if changes:
            self.check_state()

    def merge(self, start: int = 0, stop: int | None = None) -> None:
        chosen = range(len(self.segments))[start:stop]
        old = self.segments[chosen.start : chosen.stop] if chosen else []
        limit = 40 * sum(doc.bulk for segment in old for doc in segment.docs) + 64 * len(self.segments) + 256
        self.store.meter.reset()
        self.index.merge(start, stop)
        assert self.store.meter.total <= limit, f"merge cost {self.store.meter.total}, limit {limit}"
        if old:
            live = [doc for segment in old for doc in segment.docs if doc.live]
            self.segments[chosen.start : chosen.stop] = [Segment(live)] if live else []
            self.check_state()

    def check_state(self) -> None:
        described = [(s.docs[0].number, s.docs[-1].number, len(s.docs), s.dead) for s in self.segments]
        assert [tuple(info) for info in self.index.segments] == described
        assert len(self.index) == sum(len(segment.docs) - segment.dead for segment in self.segments)
        names = self.store.names()
        cells = sum(self.store.size(name) for name in names)
        bulk = sum(doc.bulk for segment in self.segments for doc in segment.docs)
        room = 40 * bulk + 64 * len(self.segments) + 256
        assert cells <= room, f"{cells} cells in the files, limit {room}"
        assert len(names) <= 16 * len(self.segments) + 8, f"{len(names)} files"

    # -- queries

    def search(self, query: Query, k: int = 10, after: tuple[int, int] | None = None) -> list[Hit]:
        ranked = self.matches(query)
        if after is not None:
            ranked = [hit for hit in ranked if (-hit.score, hit.number) > (-after[0], after[1])]
        expected = ranked[:k]
        threshold = (expected[-1].score, expected[-1].number) if len(expected) == k else None
        limit = self.read_limit(query, threshold, expected)
        self.measure(lambda index: index.search(query, k=k, after=after), expected, limit)
        return expected

    def count(self, query: Query) -> None:
        inner = query
        while isinstance(inner, Unscored | Boosted):
            inner = inner.query
        limit = self.read_limit(query, None, [], dictionary_only=isinstance(inner, Term))
        self.measure(lambda index: index.count(query), len(self.matches(query)), limit)

    def measure(self, call: Callable[[Index], object], expected: object, limit: int) -> None:
        """Run a call on the index in use and on one that has just been opened."""
        copy = self.store.copy()
        fresh = Index.open(copy)
        opening = 16 * len(self.segments) + 64
        assert copy.meter.read <= opening, f"open read {copy.meter.read}, limit {opening}"
        for index, store in ((fresh, copy), (self.index, self.store)):
            store.meter.reset()
            assert call(index) == expected
            assert store.meter.written == 0
            assert store.meter.read <= limit, f"read {store.meter.read}, limit {limit}"

    # -- the model

    def statistics(self) -> tuple[int, int, Counter[str]]:
        live = [doc for segment in self.segments for doc in segment.docs if doc.live]
        return len(live), sum(doc.length for doc in live), Counter(word for doc in live for word in doc.counts)

    def scorer(self) -> Callable[[str, int, int], int]:
        total, length, frequency = self.statistics()

        def contribution(word: str, count: int, size: int) -> int:
            df = frequency[word]
            weight = math.floor(1000 * math.log(1 + (total - df + 0.5) / (df + 0.5)))
            return weight * count * 22 * length // ((10 * count + 3) * length + 9 * size * total)

        return contribution

    def matches(self, query: Query) -> list[Hit]:
        contribution = self.scorer()

        def leaf_of(doc: Doc) -> Leaf:
            def leaf(part: Term | Phrase) -> int | None:
                if isinstance(part, Term):
                    count = doc.counts[part.word]
                    return contribution(part.word, count, doc.length) if count else None
                if not all(word in doc.counts for word in part.words):
                    return None
                size = len(part.words)
                count = sum(tuple(doc.words[at : at + size]) == part.words for at in range(doc.length))
                return sum(contribution(word, count, doc.length) for word in part.words) if count else None

            return leaf

        hits = []
        for segment in self.segments:
            for doc in segment.docs:
                if doc.live and (score := combine(query, leaf_of(doc), exact=True)) is not None:
                    hits.append(Hit(score, doc.number, doc.key))
        return sorted(hits, key=lambda hit: (-hit.score, hit.number))

    def read_limit(self, query: Query, threshold: Span | None, hits: list[Hit], dictionary_only: bool = False) -> int:
        """Contract 5.2 and 5.3; ``threshold`` is (score, number) of the k-th hit."""
        contribution = self.scorer()
        words = words_of(query)
        total = 0
        for segment in self.segments:
            for word in words:
                dead = sum(not doc.live for doc in segment.postings.get(word, []))
                total += 200 + 24 * lb(len(segment.postings)) + 24 * dead
            if not dictionary_only:
                total += self.segment_limit(segment, query, words, threshold, contribution)
        for hit in hits:
            segment = next(s for s in self.segments if s.docs[0].number <= hit.number <= s.docs[-1].number)
            total += 64 + 12 * lb(len(segment.docs))
        return total

    def segment_limit(
        self,
        segment: Segment,
        query: Query,
        words: set[str],
        threshold: Span | None,
        contribution: Callable[[str, int, int], int],
    ) -> int:
        levels: dict[str, list[list[Group]]] = {}
        for word in words:
            postings = segment.postings.get(word)
            if not postings:
                continue
            levels[word] = []
            for level in range(top_level(len(postings)) + 1):
                size = 16 * 8**level
                groups = []
                for start in range(0, len(postings), size):
                    members = postings[start : start + size]
                    live = [doc for doc in members if doc.live]
                    ceiling = None
                    if live:
                        count = max(doc.counts[word] for doc in live)
                        ceiling = contribution(word, count, min(doc.length for doc in live))
                    parts = math.ceil(len(members) / (size // 8)) if level else 0
                    groups.append(Group(members[0].number, members[-1].number, ceiling, len(members), parts))
                levels[word].append(groups)

        def promising(level: int) -> list[Span]:
            """The spans of the numbers that are promising at a level (contract 4.4)."""
            here = {word: found[min(level, len(found) - 1)] for word, found in levels.items()}
            starts = {word: [group.first for group in groups] for word, groups in here.items()}
            cuts = sorted({cut for groups in here.values() for g in groups for cut in (g.first, g.last + 1)})
            spans = []
            for low, high in pairwise(cuts):

                def leaf(part: Term | Phrase, low: int = low) -> int | None:
                    total = 0
                    for word in (part.word,) if isinstance(part, Term) else part.words:
                        at = bisect_right(starts.get(word, []), low) - 1
                        if at < 0 or here[word][at].last < low:
                            return None
                        ceiling = here[word][at].ceiling
                        if ceiling is None:
                            return None
                        total += ceiling
                    return total

                bound = combine(query, leaf, exact=False)
                if bound is None:
                    continue
                last = high - 1
                if threshold is not None:
                    score, number = threshold
                    if bound < score:
                        continue
                    if bound == score:
                        last = min(last, number)
                if low <= last:
                    spans.append((low, last))
            return spans

        total = 0
        for level in range(1, max((len(found) for found in levels.values()), default=1)):
            spans = promising(level)
            for found in levels.values():
                if level < len(found):
                    total += sum(16 + 8 * g.parts for g in found[level] if overlaps(spans, g.first, g.last))
        spans = promising(0)
        sizes = {word: len(segment.postings.get(word, [])) for word in words}
        leading = leads(query, sizes)[1]
        candidates = [
            doc
            for doc in segment.docs
            if overlaps(spans, doc.number, doc.number) and any(word in doc.counts for word in leading)
        ]
        numbers = [doc.number for doc in candidates]
        for word, found in levels.items():
            for group in found[0]:
                covers = bisect_left(numbers, group.first) < bisect_right(numbers, group.last)
                if covers or (word in leading and overlaps(spans, group.first, group.last)):
                    total += 16 + 5 * group.postings
        for phrase in {part for part in parts_of(query) if isinstance(part, Phrase)}:
            for doc in candidates:
                if all(word in doc.counts for word in phrase.words):
                    total += sum(16 + 2 * doc.counts[word] for word in set(phrase.words))
        return total
