"""Evaluating ``search`` and ``count``.

All segments share one queue of ranges of numbers, ordered by the highest score that a
document in the range can have (contract 4.3), then by the lowest number. A range knows for
each word the group of its level that covers it, or that none does. Taking the best range and
cutting it along the parts of its groups reads only what the contract allows: nothing is read
for a range unless it is certain that its first number is promising.
"""

from __future__ import annotations

from heapq import heappop, heappush, heappushpop
from typing import NamedTuple

from trawl import layout, statistics
from trawl.layout import BLOCK, GROUP, PARTS, POSTING, Patch
from trawl.plan import Plan, combine, leads, make_plan
from trawl.query import Boosted, Query, Term, Unscored
from trawl.results import Hit, SegmentInfo
from trawl.statistics import Entry
from trawl.store import Store

# A segment as the index knows it: (id, what ``Index.segments`` says about it).
Segment = tuple[int, SegmentInfo]


class Group(NamedTuple):
    first: int
    last: int
    bound: int  # the ceiling
    level: int
    place: int  # among the groups of its level


State = tuple[Group | None, ...]  # per word of the query
# (-bound, first number, place of the segment, last number, level, state)
Range = tuple[int, int, int, int, int, State]


class Statistics(NamedTuple):
    documents: int
    total_length: int


class Word:
    """One word of a query in one segment. What is read is kept until the call returns."""

    def __init__(self, store: Store, segment: int, entry: Entry, weight: int, stats: Statistics) -> None:
        self.store = store
        self.segment = segment
        self.row = entry.row
        self.weight = weight
        self.stats = stats
        self.patch = layout.read_patch(store, segment, entry.dead) if entry.dead else Patch([], {}, {})
        self.dead = set(self.patch.dead)
        self.counts = layout.group_counts(self.row.postings)
        self.offsets = [sum(self.counts[:level]) for level in range(len(self.counts))]
        self._parts: dict[tuple[int, int], list[Group]] = {}
        self._postings: dict[int, dict[int, tuple[int, int, int]]] = {}

    def score(self, count: int, length: int) -> int:
        return statistics.contribution(self.weight, count, length, *self.stats)

    def _group(self, first: int, last: int, count: int, length: int, level: int, place: int) -> Group | None:
        number = self.offsets[level] + place
        count = self.patch.counts.get(number, count)
        if not count:
            return None
        bound = self.score(count, self.patch.lengths.get(number, length))
        return Group(first, last, bound, level, place)

    def top(self) -> Group | None:
        row = self.row
        return self._group(row.first, row.last, row.top_count, row.top_length, len(self.counts) - 1, 0)

    def parts(self, group: Group) -> list[Group]:
        """The parts of a group that have a ceiling."""
        key = (group.level, group.place)
        if key not in self._parts:
            level = group.level - 1
            first = group.place * PARTS
            last = min(first + PARTS, self.counts[level])
            start = self.row.blocks_start + self.offsets[level]
            name = layout.file(self.segment, "blocks")
            cells = layout.numbers(self.store, name, (start + first) * BLOCK, (start + last) * BLOCK)
            found = []
            for index in range(first, last):
                at = (index - first) * BLOCK
                low, high, count, length = cells[at : at + BLOCK]
                part = self._group(low, high, count, length, level, index)
                if part:
                    found.append(part)
            self._parts[key] = found
        return self._parts[key]

    def postings(self, index: int) -> dict[int, tuple[int, int, int]]:
        """number -> (count, length, start of positions) for a group of level 0."""
        if index not in self._postings:
            start = self.row.postings_start + index * GROUP
            end = self.row.postings_start + min((index + 1) * GROUP, self.row.postings)
            name = layout.file(self.segment, "postings")
            cells = layout.numbers(self.store, name, start * POSTING, end * POSTING)
            rows = range(0, len(cells), POSTING)
            self._postings[index] = {cells[i]: (cells[i + 1], cells[i + 2], cells[i + 3]) for i in rows}
        return self._postings[index]


class Matcher:
    """One call of ``search`` (with ``k``) or ``count`` (without)."""

    def __init__(
        self,
        store: Store,
        segments: list[Segment],
        total_length: int,
        query: Query,
        k: int | None = None,
        after: tuple[int, int] | None = None,
    ) -> None:
        self.store = store
        self.segments = segments
        self.k = k
        self.after = after
        self.plan: Plan = make_plan(query)
        self.queue: list[Range] = []
        self.best: list[tuple[int, int]] = []  # heap of (score, -number), worst first
        self.matches = 0
        stats = Statistics(sum(info.documents - info.dead for _, info in segments), total_length)
        entries = [
            [statistics.look_up(store, segment, info, word) for segment, info in segments] for word in self.plan.words
        ]
        weights = [statistics.weight(stats.documents, statistics.document_frequency(each)) for each in entries]
        self.words: list[list[Word | None]] = []  # per segment, per word
        self.leads: list[set[int]] = []
        for place, (segment, _) in enumerate(segments):
            here = []
            for each, word_weight in zip(entries, weights, strict=True):
                entry = each[place]
                here.append(Word(store, segment, entry, word_weight, stats) if entry else None)
            self.words.append(here)
            self.leads.append(leads(self.plan, [word.row.postings if word else 0 for word in here]))

    def run(self) -> None:
        for place, (_, info) in enumerate(self.segments):
            tops = [word.top() if word else None for word in self.words[place]]
            level = max((group.level for group in tops if group), default=0)
            self._cut(place, info.first, info.last, level, [[group] if group else [] for group in tops])
        while self.queue:
            key, first, place, last, level, state = heappop(self.queue)
            if self._too_late(-key, first):
                break
            if level:
                groups = [
                    [] if word is None or group is None else [group] if group.level < level else word.parts(group)
                    for word, group in zip(self.words[place], state, strict=True)
                ]
                self._cut(place, first, last, level - 1, groups)
            else:
                self._evaluate(place, first, last, -key, state)

    def _too_late(self, bound: int, number: int) -> bool:
        """Whether a document with at most this score and at least this number cannot be a hit."""
        if self.k is None or len(self.best) < self.k:
            return False
        score, negated = self.best[0]
        return bound < score or (bound == score and number > -negated)

    def _cut(self, place: int, first: int, last: int, level: int, groups: list[list[Group]]) -> None:
        """Queue the ranges of ``first`` to ``last`` in which every word has one group or none."""
        events: list[tuple[int, int, int, Group | None]] = []
        for word, its_groups in enumerate(groups):
            for group in its_groups:
                if group.first <= last and group.last >= first:
                    events.append((max(group.first, first), 1, word, group))
                    events.append((min(group.last, last) + 1, 0, word, None))
        events.sort(key=lambda event: event[:3])  # at the same number, ends come before starts
        state: list[Group | None] = [None] * len(groups)

        def term(word: int) -> int | None:
            group = state[word]
            return None if group is None else group.bound

        def phrase(words: tuple[int, ...]) -> int | None:
            total = 0
            for word in words:
                group = state[word]
                if group is None:
                    return None
                total += group.bound
            return total

        for at, (start, _, word, change) in enumerate(events):
            state[word] = change
            if at + 1 == len(events) or events[at + 1][0] == start:
                continue
            bound = combine(self.plan, term, phrase, exact=False)
            if bound is not None and not self._too_late(bound, start):
                heappush(self.queue, (-bound, start, place, events[at + 1][0] - 1, level, tuple(state)))

    def _evaluate(self, place: int, first: int, last: int, bound: int, state: State) -> None:
        """Score the documents of a range that contain a lead."""
        words = self.words[place]
        candidates: set[int] = set()
        for lead in self.leads[place]:
            word, group = words[lead], state[lead]
            if word and group:
                candidates.update(n for n in word.postings(group.place) if first <= n <= last and n not in word.dead)
        postings: list[dict[int, tuple[int, int, int]]] = []  # per word, of its group in this range
        for number in sorted(candidates):
            if self._too_late(bound, number):
                break
            if not postings:
                postings = [w.postings(g.place) if w and g else {} for w, g in zip(words, state, strict=True)]
            score = self._score(words, postings, number)
            if score is not None:
                self._collect(score, number)

    def _score(
        self, words: list[Word | None], postings: list[dict[int, tuple[int, int, int]]], number: int
    ) -> int | None:
        positions: dict[int, list[int]] = {}

        def term(i: int) -> int | None:
            word, found = words[i], postings[i].get(number)
            return None if word is None or found is None else word.score(found[0], found[1])

        def phrase(parts: tuple[int, ...]) -> int | None:
            for i in parts:
                holder, here = words[i], postings[i].get(number)
                if holder and here and len(parts) > 1 and i not in positions:
                    name = layout.file(holder.segment, "positions")
                    positions[i] = layout.numbers(self.store, name, here[2], here[2] + here[0])
            found: list[tuple[Word, tuple[int, int, int]]] = []
            for i in parts:
                word, posting = words[i], postings[i].get(number)
                if word is None or posting is None:
                    return None
                found.append((word, posting))
            count = found[0][1][0]
            if len(parts) > 1:
                starts: set[int] | None = None
                for offset, (i, (word, (times, _, where))) in enumerate(zip(parts, found, strict=True)):
                    if i not in positions:
                        name = layout.file(word.segment, "positions")
                        positions[i] = layout.numbers(self.store, name, where, where + times)
                    moved = {position - offset for position in positions[i]}
                    starts = moved if starts is None else starts & moved
                count = len(starts or ())
            return sum(word.score(count, length) for word, (_, length, _) in found) if count else None

        return combine(self.plan, term, phrase, exact=True)

    def _collect(self, score: int, number: int) -> None:
        self.matches += 1
        if self.k is None:
            return
        if self.after is not None and (-score, number) <= (-self.after[0], self.after[1]):
            return
        if len(self.best) < self.k:
            heappush(self.best, (score, -number))
        else:
            heappushpop(self.best, (score, -number))


def _key(store: Store, segments: list[Segment], number: int) -> str:
    segment = next(segment for segment, info in segments if info.first <= number <= info.last)
    width = len(layout.DocRow._fields)
    name = layout.file(segment, "docs")
    place = layout.find_row(store, name, width, number)
    assert place is not None
    at = place * width + layout.DocRow._fields.index("key")
    return str(store.read(name, at, at + 1)[0])


def search(
    store: Store,
    segments: list[Segment],
    total_length: int,
    query: Query,
    k: int,
    after: tuple[int, int] | None,
) -> list[Hit]:
    matcher = Matcher(store, segments, total_length, query, k, after)
    matcher.run()
    ranked = sorted((-score, -negated) for score, negated in matcher.best)
    return [Hit(-score, number, _key(store, segments, number)) for score, number in ranked]


def count(store: Store, segments: list[Segment], total_length: int, query: Query) -> int:
    inner = query
    while isinstance(inner, Unscored | Boosted):
        inner = inner.query
    if isinstance(inner, Term):
        entries = [statistics.look_up(store, segment, info, inner.word) for segment, info in segments]
        return statistics.document_frequency(entries)
    matcher = Matcher(store, segments, total_length, query)
    matcher.run()
    return matcher.matches
