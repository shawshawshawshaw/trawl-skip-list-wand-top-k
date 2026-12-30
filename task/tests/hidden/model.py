"""A model of docs/CONTRACT.md: what every call of an index returns and the most that it may cost.

It is written from the contract alone, to be read rather than to be fast. Of trawl it uses the query classes, as
descriptions of what is asked. Everything else, the splitting of texts into words included, is done here again.

Where the contract leaves room, the model takes this reading:

* 6.1: "new documents" are those that the commit puts in the new segment. A key counts also if it was only deleted
  and no document had it. The segments in which a key is looked up are those before the commit; "64 for each segment"
  counts those after it, which
  allows a little more than the contract.
* 6.2: "each segment of the index" counts those before the merge.
* 5.2: a phrase that stands in a query twice is counted twice, which allows more than
  the contract.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from trawl import AllOf, AnyOf, BestOf, Boosted, Phrase, Query, Term, Unscored, Without

GROUP = 16  # postings in a group of level 0
FAN_OUT = 8  # groups of level j in a group of level j + 1

Place = tuple[int, int]  # score, number
Ranked = tuple[int, int, str]  # score, number, key
Scorer = Callable[["Document"], int | None]
Bounder = Callable[[list[int]], int]  # from the ceiling of each word (-1: none) to a bound (-1: not possible)


def split_words(text: str) -> list[str]:
    words: list[str] = []
    for chunk in text.lower().split():
        if chunk.isalnum():
            words.append(chunk[:64])
        else:
            words.extend(part[:64] for part in "".join(c if c.isalnum() else " " for c in chunk).split())
    return words


def lb(n: int) -> int:
    return n.bit_length()


def top_level(postings: int) -> int:
    """The lowest level at which a word with this many postings has only one group."""
    level = 0
    while postings > GROUP * FAN_OUT**level:
        level += 1
    return level


def children(query: Query) -> tuple[Query, ...]:
    if isinstance(query, AllOf | AnyOf | BestOf):
        return query.queries
    if isinstance(query, Without):
        return (query.query, query.excluded)
    if isinstance(query, Unscored | Boosted):
        return (query.query,)
    return ()


def nodes(query: Query) -> Iterator[Query]:
    yield query
    for child in children(query):
        yield from nodes(child)


def words_in(query: Query) -> list[str]:
    """The different words of a query."""
    found: dict[str, None] = {}
    for node in nodes(query):
        if isinstance(node, Term):
            found[node.word] = None
        elif isinstance(node, Phrase):
            found.update(dict.fromkeys(node.words))
    return list(found)


class Document:
    def __init__(self, number: int, key: str, text: str) -> None:
        words = split_words(text)
        self.number = number
        self.key = key
        self.length = len(words)
        self.dead = False
        self.positions: dict[str, list[int]] = {}
        for position, word in enumerate(words):
            self.positions.setdefault(word, []).append(position)

    @property
    def bulk(self) -> int:
        return 4 + self.length


@dataclass(frozen=True)
class Group:
    first: int  # number of its first posting
    last: int  # number of its last posting
    count: int  # highest count of the word among its live documents, 0 if it has none
    length: int  # lowest length among its live documents
    parts: int  # groups of the level below, 0 at level 0
    postings: int


def _leaf(word: str, documents: Sequence[Document]) -> Group:
    live = [d for d in documents if not d.dead]
    count = max((len(d.positions[word]) for d in live), default=0)
    length = min((d.length for d in live), default=0)
    return Group(documents[0].number, documents[-1].number, count, length, 0, len(documents))


def _parent(parts: Sequence[Group]) -> Group:
    live = [g for g in parts if g.count]
    count = max((g.count for g in live), default=0)
    length = min((g.length for g in live), default=0)
    return Group(parts[0].first, parts[-1].last, count, length, len(parts), sum(g.postings for g in parts))


class Segment:
    def __init__(self, documents: list[Document]) -> None:
        self.documents = documents  # by number, dead ones included
        self.postings: dict[str, list[Document]] = {}
        for document in documents:
            for word in document.positions:
                self.postings.setdefault(word, []).append(document)
        self.dead = 0
        self.dead_with: Counter[str] = Counter()  # word -> dead documents that contain it
        self._levels: dict[str, list[list[Group]]] = {}

    def kill(self, document: Document) -> None:
        document.dead = True
        self.dead += 1
        for word in document.positions:
            self.dead_with[word] += 1
            self._levels.pop(word, None)

    def levels(self, word: str) -> list[list[Group]]:
        """The groups of a word, level by level, up to the level that has one group."""
        if word not in self._levels:
            postings = self.postings[word]
            level = [_leaf(word, postings[i : i + GROUP]) for i in range(0, len(postings), GROUP)]
            levels = [level]
            while len(level) > 1:
                level = [_parent(level[i : i + FAN_OUT]) for i in range(0, len(level), FAN_OUT)]
                levels.append(level)
            self._levels[word] = levels
        return self._levels[word]

    def info(self) -> tuple[int, int, int, int]:
        return (self.documents[0].number, self.documents[-1].number, len(self.documents), self.dead)


class Intervals:
    """A set of numbers, built from half-open intervals that are added from left to right."""

    def __init__(self) -> None:
        self.starts: list[int] = []
        self.ends: list[int] = []

    def add(self, start: int, end: int) -> None:
        if end <= start:
            return
        if self.ends and self.ends[-1] == start:
            self.ends[-1] = end
        else:
            self.starts.append(start)
            self.ends.append(end)

    def meets(self, first: int, last: int) -> bool:
        """Whether one of the numbers from first to last is in the set."""
        i = bisect_right(self.ends, first)
        return i < len(self.starts) and self.starts[i] <= last


def _size_and_leads(query: Query, segment: Segment) -> tuple[int, set[str]]:
    """Section 4.5."""
    if isinstance(query, Term):
        return len(segment.postings.get(query.word, ())), {query.word}
    if isinstance(query, Phrase):
        word = min(query.words, key=lambda w: len(segment.postings.get(w, ())))  # min takes the first of equals
        return len(segment.postings.get(word, ())), {word}
    if isinstance(query, AllOf):
        return min((_size_and_leads(q, segment) for q in query.queries), key=lambda pair: pair[0])
    if isinstance(query, AnyOf | BestOf):
        at_least = query.at_least if isinstance(query, AnyOf) else 1
        pairs = sorted((_size_and_leads(q, segment) for q in query.queries), key=lambda pair: pair[0])
        kept = pairs[: len(pairs) - (at_least - 1)]  # the sort is stable, so of equals the later is left out
        return sum(size for size, _ in kept), set().union(*(leads for _, leads in kept))
    return _size_and_leads(children(query)[0], segment)


def _bounder(query: Query, slot: dict[str, int]) -> Bounder:
    """Section 4.3: whether the query is possible, and with which bound."""
    if isinstance(query, Term):
        i = slot[query.word]
        return lambda ceilings: ceilings[i]
    if isinstance(query, Phrase):
        at = [slot[w] for w in query.words]

        def phrase(ceilings: list[int]) -> int:
            values = [ceilings[i] for i in at]
            return -1 if min(values) < 0 else sum(values)

        return phrase
    if isinstance(query, Without):
        return _bounder(query.query, slot)
    if isinstance(query, Unscored):
        inner = _bounder(query.query, slot)
        return lambda ceilings: min(inner(ceilings), 0)
    if isinstance(query, Boosted):
        boosted, factor = _bounder(query.query, slot), query.factor

        def times(ceilings: list[int]) -> int:
            bound = boosted(ceilings)
            return bound * factor if bound >= 0 else -1

        return times
    parts = [_bounder(q, slot) for q in children(query)]
    if isinstance(query, AllOf):

        def all_of(ceilings: list[int]) -> int:
            total = 0
            for part in parts:
                bound = part(ceilings)
                if bound < 0:
                    return -1
                total += bound
            return total

        return all_of
    if isinstance(query, AnyOf):
        at_least = query.at_least

        def any_of(ceilings: list[int]) -> int:
            possible = [bound for part in parts if (bound := part(ceilings)) >= 0]
            return sum(possible) if len(possible) >= at_least else -1

        return any_of
    return lambda ceilings: max(part(ceilings) for part in parts)


def _promising(groups: list[list[Group]], ceil: list[list[int]], bound: Bounder, last: Place | None) -> Intervals:
    """The promising numbers of one level (section 4.4). Between two edges of groups nothing changes."""
    events: list[tuple[int, int, int, int]] = []  # number, 0 to leave or 1 to enter, word, ceiling
    for word, (of_word, ceilings) in enumerate(zip(groups, ceil, strict=True)):
        for group, ceiling in zip(of_word, ceilings, strict=True):
            if group.count:
                events.append((group.first, 1, word, ceiling))
                events.append((group.last + 1, 0, word, -1))
    events.sort()
    current = [-1] * len(groups)
    found = Intervals()
    for i, (number, _, word, ceiling) in enumerate(events):
        current[word] = ceiling
        if i + 1 == len(events) or events[i + 1][0] == number:
            continue
        end = events[i + 1][0]
        value = bound(current)
        if value < 0:
            continue
        if last is None or value > last[0]:
            found.add(number, end)
        elif value == last[0]:
            found.add(number, min(end, last[1] + 1))
    return found


@dataclass(frozen=True)
class Change:
    limit: int  # the most the total of the call may be
    changed: bool  # whether section 6.3 is to be checked


class Model:
    def __init__(self) -> None:
        self.segments: list[Segment] = []
        self.next_number = 0
        self.committed_next = 0
        self.new: dict[str, Document] = {}  # added and waiting for a commit
        self.to_delete: set[str] = set()  # keys of committed documents that wait to die
        self.touched: set[str] = set()  # keys added or deleted since the last commit
        self.live: dict[str, tuple[Segment, Document]] = {}
        self.total_length = 0
        self.df: Counter[str] = Counter()
        self._ranked: dict[Query, list[tuple[int, int, str]]] = {}  # matches of queries since the last change

    def __len__(self) -> int:
        return len(self.live)

    def infos(self) -> list[tuple[int, int, int, int]]:
        return [segment.info() for segment in self.segments]

    # Changes

    def add(self, key: str, text: str) -> int:
        number = self.next_number
        self.next_number += 1
        self.delete(key)
        self.new[key] = Document(number, key, text)
        return number

    def delete(self, key: str) -> None:
        self.touched.add(key)
        self.new.pop(key, None)
        if key in self.live:
            self.to_delete.add(key)

    def reopen(self) -> None:
        self.new.clear()
        self.to_delete.clear()
        self.touched.clear()
        self.next_number = self.committed_next

    def commit(self) -> Change:
        """Section 6.1, and then the change itself."""
        self._ranked.clear()
        new = sorted(self.new.values(), key=lambda d: d.number)
        limit = 40 * sum(d.bulk for d in new)
        limit += len(self.touched) * sum(64 + 12 * lb(len(s.documents)) for s in self.segments)
        dying = [self.live.pop(key) for key in self.to_delete]
        for segment, document in dying:
            for word in document.positions:
                level = top_level(len(segment.postings[word]))
                limit += 200 + 24 * lb(len(segment.postings)) + 100 * (1 + level)
        for segment, document in dying:
            segment.kill(document)
            self.total_length -= document.length
            self.df.subtract(document.positions.keys())
        for segment in {segment for segment, _ in dying}:
            limit += 40 * sum(d.bulk for d in segment.documents if d.dead)
        if new:
            self._append(new)
        limit += 64 * len(self.segments) + 256
        self.new.clear()
        self.to_delete.clear()
        self.touched.clear()
        self.committed_next = self.next_number
        return Change(limit, bool(new or dying))

    def _append(self, new: list[Document]) -> None:
        segment = Segment(new)
        self.segments.append(segment)
        for document in new:
            self.live[document.key] = (segment, document)
            self.total_length += document.length
            self.df.update(document.positions.keys())

    def merge(self, start: int = 0, stop: int | None = None) -> Change:
        """Section 6.2, and then the change itself."""
        chosen = range(len(self.segments))[start:stop]
        limit = 64 * len(self.segments) + 256
        if not chosen:
            return Change(limit, False)
        self._ranked.clear()
        merged = self.segments[chosen.start : chosen.stop]
        limit += 40 * sum(d.bulk for s in merged for d in s.documents)
        documents = [d for s in merged for d in s.documents if not d.dead]
        replacement = [Segment(documents)] if documents else []
        self.segments[chosen.start : chosen.stop] = replacement
        for segment in replacement:
            for document in documents:
                self.live[document.key] = (segment, document)
        return Change(limit, True)

    # Limits that do not depend on a query

    def open_limit(self) -> int:
        return 16 * len(self.segments) + 64

    def space_limit(self) -> int:
        bulk = sum(d.bulk for s in self.segments for d in s.documents)
        return 40 * bulk + 64 * len(self.segments) + 256

    def file_limit(self) -> int:
        return 16 * len(self.segments) + 8

    # Results

    def weight(self, word: str) -> int:
        n, df = len(self.live), self.df[word]
        return math.floor(1000 * math.log(1 + (n - df + 0.5) / (df + 0.5)))

    def contribution(self, weight: int, count: int, length: int) -> int:
        n, total = len(self.live), self.total_length
        return weight * count * 22 * total // ((10 * count + 3) * total + 9 * length * n)

    def _scorer(self, query: Query, weights: dict[str, int]) -> Scorer:
        """Section 3.2: the score of a live document, None if the query does not match it."""
        if isinstance(query, Term):
            word, weight = query.word, weights[query.word]

            def term(d: Document) -> int | None:
                at = d.positions.get(word)
                return None if at is None else self.contribution(weight, len(at), d.length)

            return term
        if isinstance(query, Phrase):
            words = query.words

            def phrase(d: Document) -> int | None:
                if not all(w in d.positions for w in words):
                    return None
                starts = set(d.positions[words[0]])
                for offset, w in enumerate(words[1:], 1):
                    starts &= {p - offset for p in d.positions[w]}
                if not starts:
                    return None
                return sum(self.contribution(weights[w], len(starts), d.length) for w in words)

            return phrase
        parts = [self._scorer(q, weights) for q in children(query)]
        if isinstance(query, AllOf | AnyOf | BestOf):
            need = len(parts) if isinstance(query, AllOf) else query.at_least if isinstance(query, AnyOf) else 1
            combine = max if isinstance(query, BestOf) else sum

            def several(d: Document) -> int | None:
                scores = [score for part in parts if (score := part(d)) is not None]
                return combine(scores) if len(scores) >= need else None

            return several
        if isinstance(query, Without):
            kept, excluded = parts
            return lambda d: kept(d) if excluded(d) is None else None
        factor = query.factor if isinstance(query, Boosted) else 0
        inner = parts[0]
        return lambda d: None if (score := inner(d)) is None else factor * score

    def _matches(self, query: Query) -> Iterator[tuple[int, Document]]:
        words = words_in(query)
        scorer = self._scorer(query, {w: self.weight(w) for w in words})
        for segment in self.segments:
            documents = {d.number: d for w in words for d in segment.postings.get(w, ()) if not d.dead}
            for document in documents.values():
                score = scorer(document)
                if score is not None:
                    yield score, document

    def ranked(self, query: Query) -> list[tuple[int, int, str]]:
        """All matches as (-score, number, key), in the order of their ranks."""
        if query not in self._ranked:
            self._ranked[query] = sorted((-score, d.number, d.key) for score, d in self._matches(query))
        return self._ranked[query]

    def search(self, query: Query, k: int = 10, after: Sequence[object] | None = None) -> list[Ranked]:
        ranked = self.ranked(query)
        first = 0
        if after is not None:
            score, number = after[0], after[1]
            assert isinstance(score, int) and isinstance(number, int)
            first = bisect_right(ranked, (-score, number), key=lambda entry: entry[:2])
        return [(-negated, number, key) for negated, number, key in ranked[first : first + k]]

    def count(self, query: Query) -> int:
        return len(self.ranked(query))

    # Limits for reading

    def dictionary_limit(self, query: Query) -> int:
        """The first item of section 5.2."""
        words = words_in(query)
        return sum(200 + 24 * lb(len(s.postings)) + 24 * s.dead_with[w] for s in self.segments for w in words)

    def count_limit(self, query: Query) -> int:
        inner = query
        while isinstance(inner, Unscored | Boosted):
            inner = inner.query
        if isinstance(inner, Term):
            return self.dictionary_limit(query)
        return self.dictionary_limit(query) + sum(self._reading(s, query, None) for s in self.segments)

    def search_limit(self, query: Query, k: int, result: Sequence[Ranked]) -> int:
        last = (result[-1][0], result[-1][1]) if len(result) == k else None
        limit = self.dictionary_limit(query)
        limit += sum(self._reading(s, query, last) for s in self.segments)
        return limit + sum(64 + 12 * lb(len(self.live[key][0].documents)) for _, _, key in result)

    def _reading(self, segment: Segment, query: Query, last: Place | None) -> int:
        """The items of section 5.2 for groups and positions, in one segment."""
        words = words_in(query)
        levels = [segment.levels(w) if w in segment.postings else [[]] for w in words]
        weights = [self.weight(w) for w in words]
        bound = _bounder(query, {w: i for i, w in enumerate(words)})
        promising: list[Intervals] = []
        for level in range(max(len(of_word) for of_word in levels)):
            groups = [of_word[min(level, len(of_word) - 1)] for of_word in levels]
            ceil = [
                [self.contribution(weight, g.count, g.length) if g.count else -1 for g in of_word]
                for weight, of_word in zip(weights, groups, strict=True)
            ]
            promising.append(_promising(groups, ceil, bound, last))

        total = 0
        for of_word in levels:
            for level in range(1, len(of_word)):
                total += sum(16 + 8 * g.parts for g in of_word[level] if promising[level].meets(g.first, g.last))

        leads = _size_and_leads(query, segment)[1]
        candidates = {
            d.number: d for w in leads for d in segment.postings.get(w, ()) if promising[0].meets(d.number, d.number)
        }
        numbers = sorted(candidates)
        for word, of_word in zip(words, levels, strict=True):
            for group in of_word[0]:
                i = bisect_left(numbers, group.first)
                covers_candidate = i < len(numbers) and numbers[i] <= group.last
                if covers_candidate or (word in leads and promising[0].meets(group.first, group.last)):
                    total += 16 + 5 * group.postings

        for node in nodes(query):
            if isinstance(node, Phrase):
                for document in candidates.values():
                    if all(w in document.positions for w in node.words):
                        total += sum(16 + 2 * len(document.positions[w]) for w in set(node.words))
        return total
