"""Calls made on trawl and on the model side by side, and programs of calls that are drawn from a seed.

Every call is checked for what it returns (BehaviourError) and for what it costs (CostError). Reading calls are made
twice: on an Index that was just opened on a copy of the store, and on the one that has been in use all along.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Callable, Sequence

from trawl import (
    AllOf,
    AnyOf,
    BestOf,
    Boosted,
    Hit,
    Index,
    Phrase,
    Query,
    SegmentInfo,
    Store,
    Term,
    Unscored,
    Without,
)

from model import Model, Ranked


class BehaviourError(AssertionError):
    """A call gave something else than the contract says."""


class CostError(AssertionError):
    """A call read, wrote or kept more than the contract allows."""


def short(value: object) -> str:
    text = repr(value)
    return text if len(text) <= 400 else f"{text[:400]}... ({len(text)} characters)"


class Harness:
    """An index and its model. Limits for commit, merge and space are only checked with ``changes``.

    So a test about searching does not fail because of what a commit costs, which other tests check.
    """

    def __init__(self, label: str, changes: bool = False) -> None:
        self.label = label
        self.changes = changes
        self.step = 0
        self.call: tuple[object, ...] = ("create",)
        self.model = Model()
        self.store = Store()
        self.index = Index.create(self.store)
        self.commit()  # from here on the store holds an index that can be opened

    # Reporting

    def where(self) -> str:
        return f"[{self.label}, step {self.step}: {', '.join(short(part) for part in self.call)}]"

    def begin(self, *call: object) -> None:
        self.step += 1
        self.call = call

    def same(self, what: str, expected: object, actual: object) -> None:
        if expected != actual:
            raise BehaviourError(f"{self.where()} {what}: expected {short(expected)}, got {short(actual)}")

    def within(self, what: str, spent: int, limit: int) -> None:
        if spent > limit:
            raise CostError(f"{self.where()} {what}: {spent}, at most {limit} allowed")

    def run[T](self, call: Callable[[], T]) -> T:
        try:
            return call()
        except Exception as error:
            error.add_note(self.where())
            raise

    # Changes

    def add(self, key: str, text: str) -> int:
        self.begin("add", key, text)
        self.store.meter.reset()
        number = self.run(lambda: self.index.add(key, text))
        self.same("number", self.model.add(key, text), number)
        self.within("cells used by add", self.store.meter.total, 0)
        return number

    def delete(self, key: str) -> None:
        self.begin("delete", key)
        self.store.meter.reset()
        self.run(lambda: self.index.delete(key))
        self.model.delete(key)
        self.within("cells used by delete", self.store.meter.total, 0)

    def commit(self) -> None:
        self.begin("commit")
        change = self.model.commit()
        self.store.meter.reset()
        self.run(self.index.commit)
        spent = self.store.meter.total
        self.check_state()
        if self.changes:
            self.within("total of commit", spent, change.limit)
            if change.changed:
                self.check_space()

    def merge(self, start: int = 0, stop: int | None = None) -> None:
        self.begin("merge", start, stop)
        change = self.model.merge(start, stop)
        self.store.meter.reset()
        self.run(lambda: self.index.merge(start, stop))
        spent = self.store.meter.total
        self.check_state()
        if self.changes:
            self.within("total of merge", spent, change.limit)
            if change.changed:
                self.check_space()

    def reopen(self) -> None:
        self.begin("open")
        self.model.reopen()
        self.index = self.open(self.store)

    def open(self, store: Store) -> Index:
        store.meter.reset()
        index = self.run(lambda: Index.open(store))
        self.within("cells read by open", store.meter.read, self.model.open_limit())
        return index

    def check_space(self) -> None:
        names = self.store.names()
        self.within("cells in all files", sum(self.store.size(n) for n in names), self.model.space_limit())
        self.within("number of files", len(names), self.model.file_limit())

    def check_state(self) -> None:
        """len and segments, of the index in use and of a new one."""
        copy = self.store.copy()
        self._check_state_of("index in use", self.store, self.index)
        self._check_state_of("new index", copy, self.open(copy))

    def _check_state_of(self, name: str, store: Store, index: Index) -> None:
        store.meter.reset()
        length = self.run(index.__len__)
        segments = self.run(lambda: index.segments)
        self.same(f"len of the {name}", len(self.model), length)
        shape_is_right = isinstance(segments, tuple) and all(isinstance(s, SegmentInfo) for s in segments)
        self.same(f"segments of the {name} are a tuple of SegmentInfo", True, shape_is_right)
        self.same(f"segments of the {name}", self.model.infos(), [tuple(s) for s in segments])
        self.within(f"cells used by len and segments of the {name}", store.meter.total, 0)

    # Reading

    def read(self, call: Callable[[Index], object], expected: object, limit: int) -> None:
        copy = self.store.copy()
        self._read_on("new index", copy, self.open(copy), call, expected, limit)
        self._read_on("index in use", self.store, self.index, call, expected, limit)

    def _read_on(
        self, name: str, store: Store, index: Index, call: Callable[[Index], object], expected: object, limit: int
    ) -> None:
        store.meter.reset()
        result = self.run(lambda: call(index))
        read, written = store.meter.read, store.meter.written
        self.same(f"result of the {name}", expected, result)
        self.within(f"cells read by the {name}", read, limit)
        self.within(f"cells written by the {name}", written, 0)

    def search(self, query: Query, k: int = 10, after: Sequence[object] | None = None) -> list[Hit]:
        self.begin("search", query, k, after)
        expected: list[Ranked] = self.model.search(query, k, after)
        limit = self.model.search_limit(query, k, expected)

        def call(index: Index) -> object:
            result = index.search(query, k, after)  # type: ignore[arg-type]
            if isinstance(result, list) and all(isinstance(hit, Hit) for hit in result):
                return [tuple(hit) for hit in result]
            return ("not a list of Hit", result)

        self.read(call, expected, limit)
        return [Hit(*entry) for entry in expected]

    def count(self, query: Query) -> int:
        self.begin("count", query)
        expected = self.model.count(query)
        self.read(lambda index: index.count(query), expected, self.model.count_limit(query))
        return expected

    def pages(self, query: Query, k: int, most: int = 1_000_000) -> list[Hit]:
        """Follow ``after`` from page to page, at most ``most`` pages."""
        found: list[Hit] = []
        after: Hit | None = None
        for _ in range(most):
            page = self.search(query, k, after)
            found += page
            if len(page) < k:
                break
            after = page[-1]
        return found

    def raises(self, error: type[Exception], what: str, call: Callable[[], object]) -> None:
        self.begin(what)
        try:
            call()
        except error:
            return
        except Exception as other:
            raise BehaviourError(f"{self.where()} expected {error.__name__}, got {other!r}") from other
        raise BehaviourError(f"{self.where()} expected {error.__name__}, nothing was raised")


# Random programs

SPECIAL_WORDS = ("é", "straße", "日本語", "42", "0", "x" * 64)
SEPARATORS = (" ", "  ", ", ", ". ", "_", "-", "\n", " -- ")


class Corpus:
    """Where the words and the documents of one program come from."""

    def __init__(self, rng: random.Random, vocabulary: int) -> None:
        self.rng = rng
        self.words = [f"w{i}" for i in range(vocabulary)]
        for special in rng.sample(SPECIAL_WORDS, rng.randrange(len(SPECIAL_WORDS))):
            self.words[rng.randrange(vocabulary)] = special
        exponent = rng.choice((0.0, 0.7, 1.0, 1.4, 2.0))
        self.weights = list(itertools.accumulate((rank + 1) ** -exponent for rank in range(vocabulary)))
        self.shortest, self.longest = rng.choice(((0, 4), (1, 12), (3, 30), (8, 8), (0, 60)))
        self.long_every = rng.choice((0, 0, 7, 40))
        self.trend = rng.choice(("up", "down", "clusters", "none", "steps"))
        self.boost = rng.choice((0, 2, 8, 30))
        self.favourites = self.words[: rng.randrange(1, 4)]
        self.made = 0
        self.samples: list[list[str]] = []

    def quality(self, number: int) -> float:
        if self.trend == "up":
            return min(1.0, number / 2000)
        if self.trend == "down":
            return max(0.0, 1 - number / 2000)
        if self.trend == "clusters":
            return 1.0 if (number // 48) % 5 == 2 else 0.1
        if self.trend == "steps":
            return ((number // 100) % 4) / 3
        return self.rng.random()

    def text(self) -> str:
        rng = self.rng
        quality = self.quality(self.made)
        self.made += 1
        length = rng.randint(self.shortest, self.longest)
        if self.long_every and rng.randrange(self.long_every) == 0:
            length = rng.randint(100, 300)
        words = rng.choices(self.words, cum_weights=self.weights, k=max(0, length - int(quality * length / 2)))
        if words and rng.random() < 0.3 + 0.6 * quality:
            favourite = rng.choice(self.favourites)
            words += [favourite] * int(quality * self.boost * rng.random())
            rng.shuffle(words)
        if words and rng.random() < 0.2:
            run = rng.choice(words)
            at = rng.randrange(len(words))
            words[at:at] = [run] * rng.randint(1, 3)
        if len(words) > 1 and len(self.samples) < 200:
            self.samples.append(words)
        separator = rng.choice(SEPARATORS)
        if rng.random() < 0.1:
            return separator.join(w.upper() if w.isascii() else w for w in words)
        return separator.join(words)

    def word(self) -> str:
        roll = self.rng.random()
        if roll < 0.06:
            return "absent"
        if roll < 0.2:
            return self.rng.choice(self.words)
        if roll < 0.35:
            return self.rng.choice(self.favourites)
        return self.rng.choices(self.words, cum_weights=self.weights)[0]

    def phrase(self) -> Phrase:
        size = self.rng.choice((1, 2, 2, 2, 3, 4))
        if self.samples and self.rng.random() < 0.8:
            words = self.rng.choice(self.samples)
            at = self.rng.randrange(max(1, len(words) - size + 1))
            return Phrase(*words[at : at + size])
        word = self.word()
        return Phrase(*[word if self.rng.random() < 0.4 else self.word() for _ in range(size)])

    def query(self, depth: int = 0) -> Query:
        rng = self.rng
        if depth >= 3 or rng.random() < (0.25 if depth == 0 else 0.55):
            return self.phrase() if rng.random() < 0.2 else Term(self.word())
        kind = rng.choice((AllOf, AllOf, AnyOf, AnyOf, AnyOf, BestOf, Without, Unscored, Boosted))
        if kind is Without:
            return Without(self.query(depth + 1), self.query(depth + 1))
        if kind is Unscored:
            return Unscored(self.query(depth + 1))
        if kind is Boosted:
            return Boosted(self.query(depth + 1), rng.choice((1, 2, 3, 10, 1000, rng.randint(1, 1000))))
        parts = [self.query(depth + 1) for _ in range(rng.choice((1, 2, 2, 3, 3, 5)))]
        if rng.random() < 0.15:
            parts.append(rng.choice(parts))
        if kind is AnyOf:
            return AnyOf(*parts, at_least=rng.randint(1, len(parts)) if rng.random() < 0.6 else 1)
        return AllOf(*parts) if kind is AllOf else BestOf(*parts)


class Program:
    def __init__(self, seed: int, size: str) -> None:
        self.rng = rng = random.Random(f"{size}-{seed}")
        self.harness = Harness(f"random program seed={seed} size={size}", changes=True)
        vocabulary = {"small": (2, 4, 12, 60, 400), "medium": (8, 60, 500, 3000), "large": (30, 1000, 8000)}[size]
        self.corpus = Corpus(rng, rng.choice(vocabulary))
        self.batch = {"small": (1, 90), "medium": (250, 900), "large": (1500, 3000)}[size]
        self.rounds = {"small": rng.randint(3, 7), "medium": rng.randint(3, 5), "large": 3}[size]
        self.questions = {"small": 9, "medium": 7, "large": 5}[size]
        self.pages = {"small": 6, "medium": 3, "large": 2}[size]
        self.key_of: list[str] = []  # by number
        self.spare = ["k" * 64, "é", " ", "a b"]

    def add(self) -> None:
        rng = self.rng
        roll = rng.random()
        if roll < 0.08 and self.key_of:
            key = rng.choice(self.key_of)
        elif roll < 0.1:
            key = rng.choice(self.spare)
        else:
            key = f"key-{len(self.key_of)}"
        self.harness.add(key, self.corpus.text())
        self.key_of.append(key)

    def delete(self) -> None:
        rng = self.rng
        if not self.key_of:
            return
        how = rng.choice(("some", "some", "run", "run", "segment", "most", "none", "again"))
        keys: list[str] = []
        if how == "some":
            keys = rng.sample(self.key_of, rng.randint(1, max(1, len(self.key_of) // 8)))
        elif how == "run":  # documents with numbers next to each other: whole groups die
            size = rng.choice((5, 16, 40, 150, 600))
            start = rng.randrange(len(self.key_of))
            keys = self.key_of[start : start + size]
        elif how == "segment" and self.harness.model.segments:
            keys = [d.key for d in rng.choice(self.harness.model.segments).documents if not d.dead]
        elif how == "most":
            keys = rng.sample(self.key_of, len(self.key_of) * 3 // 4)
        elif how == "again":
            keys = [rng.choice(self.key_of), "nobody"] * 2
        for key in keys:
            self.harness.delete(key)

    def question(self) -> None:
        rng = self.rng
        harness = self.harness
        query = self.corpus.query()
        roll = rng.random()
        if roll < 0.18:
            harness.count(query)
        elif roll < 0.28:
            harness.pages(query, rng.choice((1, 2, 3, 7, 30)), most=rng.randint(2, self.pages))
        elif roll < 0.36:
            first = harness.search(query, rng.choice((3, 20)))
            score = rng.choice(first).score if first else 0
            number = rng.randrange(len(self.key_of) + 5)
            place: tuple[object, ...] = (max(0, score + rng.choice((-1, 0, 0, 1))), number)
            if rng.random() < 0.3:
                place = (*place, "any")
            harness.search(query, rng.choice((1, 4, 50)), place)
        else:
            harness.search(query, rng.choice((1, 1, 2, 3, 5, 10, 10, 40, 100_000)))

    def run(self) -> None:
        rng = self.rng
        harness = self.harness
        for _ in range(self.rounds):
            for _ in range(rng.randint(*self.batch)):
                self.add()
            if rng.random() < 0.8:
                self.delete()
            if rng.random() < 0.2:
                self.question()  # changes that wait for a commit must not show
                self.question()
            if rng.random() < 0.9:
                harness.commit()
            if rng.random() < 0.35:
                segments = len(harness.model.segments)
                start = rng.randint(-segments - 1, segments)
                stop = rng.choice((None, rng.randint(-segments - 1, segments + 1), start + 1, start + 2))
                if rng.random() < 0.25:
                    start, stop = 0, None
                harness.merge(start, stop)
            if rng.random() < 0.3:
                harness.reopen()
            for _ in range(self.questions):
                self.question()
        if rng.random() < 0.5:
            self.delete()
            harness.commit()
            for _ in range(self.questions):
                self.question()


def run_program(seed: int, size: str) -> None:
    Program(seed, size).run()
