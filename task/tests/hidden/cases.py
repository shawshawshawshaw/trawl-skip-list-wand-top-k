"""The scenarios of the hidden tests. Each is built so that the obvious shortcut costs far more than the limit."""

from __future__ import annotations

import itertools
import random
from collections.abc import Callable, Iterable
from typing import Any

from trawl import AllOf, AnyOf, BestOf, Boosted, Index, Phrase, Query, Store, Term, Unscored, Without

from programs import Harness, run_program


def doc(*words: str, length: int = 0) -> str:
    """A text with these words, filled up to ``length`` with a word that no query asks for."""
    return " ".join(words) + " pad" * (length - len(words))


def fill(harness: Harness, texts: Iterable[str]) -> list[str]:
    """Add the texts under new keys and commit them as one segment."""
    keys = []
    for text in texts:
        keys.append(f"d{harness.model.next_number}")
        harness.add(keys[-1], text)
    harness.commit()
    return keys


def delete_all(harness: Harness, keys: Iterable[str]) -> None:
    for key in keys:
        harness.delete(key)
    harness.commit()


# 01


def words_and_open() -> None:
    harness = Harness("words_and_open")
    harness.raises(LookupError, "open an empty store", lambda: Index.open(Store()))
    vocabulary = [f"w{i:05d}" for i in range(24_000)]
    keys = fill(
        harness, (doc(*vocabulary[4 * i : 4 * i + 4], "every" if i % 2 == 0 else "odd", "the") for i in range(6000))
    )
    for part in range(5):
        fill(harness, (doc(f"w{part * 900 + i:05d}", f"new{part}n{i}", "the", "every") for i in range(60)))
    special = ["Straße", "ÉCOLE", "日本語", "a_b-c", "x" * 70, "0", "zz9"]
    keys += fill(harness, (doc(word, "the") for word in special))
    delete_all(harness, keys[10:400:7] + keys[5990:6000])
    harness.reopen()

    sample = ["w00000", "w00001", "w00040", "w11999", "w12000", "w23958", "w23999", "w00900", "w04559", "new3n59"]
    sample += ["strasse", "straße", "école", "日本語", "a", "b", "c", "x" * 64, "0", "zz9"]
    sample += ["every", "odd", "the", "pad", "0000", "w", "w00000a", "w12000x", "w24000", "zzzz", "new", "ü"]
    for word in sample:
        harness.count(Term(word))
        harness.count(Unscored(Term(word)))
        harness.search(Term(word), 1)
    for word in ("the", "every", "w00040", "absent"):
        harness.count(Boosted(Unscored(Boosted(Term(word), 7)), 3))
        harness.search(Term(word), 3)
        harness.search(Boosted(Term(word), 1000), 2)

    harness.begin("add and delete before a commit")
    harness.add("fresh", "every word w00000 is here")
    harness.delete(keys[0])
    harness.check_state()
    harness.count(Term("w00000"))
    harness.commit()
    harness.count(Term("w00000"))

    harness.raises(ValueError, "create in a store with files", lambda: Index.create(harness.store.copy()))
    other = Harness("words_and_open, bad arguments")
    fill(other, ["a b c"])
    for bad in ("", "k" * 65, 5):
        _refuses_key(other, bad)
    for k in (0, -1):
        _refuses_k(other, k)


def _refuses_key(harness: Harness, key: Any) -> None:
    harness.raises(ValueError, f"add with the key {key!r:.20}", lambda: harness.index.add(key, "a"))
    harness.raises(ValueError, f"delete with the key {key!r:.20}", lambda: harness.index.delete(key))


def _refuses_k(harness: Harness, k: int) -> None:
    harness.raises(ValueError, f"search with k={k}", lambda: harness.index.search(Term("a"), k))


# 02

_LAYOUTS: dict[str, Callable[[float], float]] = {
    "good at the end": lambda x: x,
    "good in the middle": lambda x: 1 - abs(2 * x - 1),
    "good in several places": lambda x: 0.5 * (x * 8 % 1) + 0.5 * int(x * 8) / 7,
}


def top_k_any() -> None:
    documents = 3200
    for number, (name, quality) in enumerate(_LAYOUTS.items()):
        rng = random.Random(number)
        harness = Harness(f"top_k_any, {name}")
        texts = []
        for i in range(documents):
            words = [word for word in ("a", "b", "c") if rng.random() < 0.5]
            texts.append(doc(*words, length=16 + round(200 * (1 - quality(i / (documents - 1))))))
        fill(harness, texts)
        any_three = AnyOf(Term("a"), Term("b"), Term("c"))
        for k in (1, 3, 10):
            harness.search(any_three, k)
        harness.search(AnyOf(Term("a"), Term("b")), 10)
        harness.search(Term("a"), 5)
        harness.search(AnyOf(Term("a"), Term("b"), Term("c"), at_least=2), 3)
        harness.search(BestOf(Term("a"), Boosted(Term("b"), 2)), 3)


# 03


def _weak_and_strong(harness: Harness, strong_in: dict[int, int], seed: int) -> list[str]:
    """Eight segments. In all of them a or b are often frequent, but only the strong documents have both."""
    rng = random.Random(seed)
    strong_keys = []
    for segment in range(8):
        size = 1600
        strong = set(rng.sample(range(size), strong_in.get(segment, 0)))
        texts = []
        for i in range(size):
            at = i % 16
            if i in strong:
                texts.append(doc(*["a"] * 20, *["b"] * 20, length=40))
            elif at < 2:
                texts.append(doc(*["ab"[at]] * 4, length=12))
            else:
                texts.append(doc("a" if at < 9 else "b", length=12))
        keys = fill(harness, texts)
        strong_keys += [keys[i] for i in sorted(strong)]
    return strong_keys


def top_k_across_segments() -> None:
    query = AnyOf(Term("a"), Term("b"))
    scattered = Harness("top_k_across_segments, two good documents in each segment")
    strong = _weak_and_strong(scattered, dict.fromkeys(range(8), 2), 1)
    for k in (1, 8, 10, 16):
        scattered.search(query, k)
    scattered.pages(query, 4, most=3)

    late = Harness("top_k_across_segments, good documents in the last segment only")
    _weak_and_strong(late, {7: 6}, 2)
    for k in (1, 5):
        late.search(query, k)

    delete_all(scattered, strong[::2])
    scattered.search(query, 8)
    scattered.merge(2, 5)
    scattered.search(query, 8)


# 04


def conjunctions() -> None:
    harness = Harness("conjunctions")

    def text(i: int, rare: bool) -> str:
        words = []
        if i % 2 == 0:
            words += ["common", "often"] if i % 3 == 0 else ["common"]
        elif i % 3 == 0:
            words += ["often"]
        if rare and i % 1663 == 7:
            words.append("rare")
        if rare and i % 2221 == 40:
            words.append("scarce")
        return doc(*words, length=8)

    fill(harness, (text(i, rare=True) for i in range(20_000)))
    fill(harness, (text(i, rare=False) + (" only" if i % 601 == 0 else "") for i in range(6000)))
    common, often, rare, scarce = Term("common"), Term("often"), Term("rare"), Term("scarce")
    queries = [
        AllOf(rare, common),
        AllOf(common, rare),
        AllOf(AllOf(common, often), rare),
        AllOf(often, AllOf(rare, common), common),
        AllOf(AnyOf(rare, scarce), common),
        AllOf(Boosted(common, 5), Unscored(rare)),
        AllOf(rare, Phrase("common", "often")),
        AllOf(common, Term("only")),
        AllOf(common, rare, Term("absent")),
        AllOf(rare, scarce, common),
        AllOf(common, rare, common),
    ]
    for query in queries:
        harness.count(query)
        harness.search(query, 10)
        harness.search(query, 1)


# 05


def at_least_and_best() -> None:
    harness = Harness("at_least_and_best, leads")
    c1, c2, r1, r2 = Term("c1"), Term("c2"), Term("r1"), Term("r2")

    def text(i: int) -> str:
        words = ["c1"] if i % 2 == 0 else []
        if i % 2 == 1 or i % 3 == 0:
            words.append("c2")
        if i % 1061 == 5:
            words.append("r1")
        if i % 1063 == 500:
            words.append("r2")
        return doc(*words, length=8)

    fill(harness, (text(i) for i in range(16_000)))
    queries = [
        AnyOf(c1, c2, r1, r2, at_least=3),
        AnyOf(r1, c1, r2, c2, at_least=3),
        AnyOf(c1, c2, r1, r2, at_least=4),
        AnyOf(c1, r1, at_least=2),
        AnyOf(c1, c1, r1, at_least=3),
        AnyOf(AnyOf(c1, c2, at_least=2), AnyOf(r1, r2), at_least=2),
        AnyOf(AllOf(c1, r1), AllOf(c2, r2), c1, at_least=2),
        AnyOf(BestOf(r1, r2), c1, c2, at_least=3),
    ]
    for query in queries:
        harness.count(query)
        harness.search(query, 5)

    best = Harness("at_least_and_best, BestOf")
    x, y = Term("x"), Term("y")
    strong = {101, 4001, 7801}
    both, neither, top = doc("x", "y", length=10), doc(length=10), doc(*["x"] * 8, length=10)
    fill(best, (top if i in strong else both if i % 2 == 0 else neither for i in range(8000)))
    for either in (BestOf(x, y), BestOf(y, x), BestOf(x, y, x), BestOf(BestOf(x, y), Unscored(x))):
        best.search(either, 3)
        best.search(either, 1)
    best.search(BestOf(Boosted(x, 2), Boosted(y, 3)), 3)
    best.search(AnyOf(x, y), 3)

    boost = Harness("at_least_and_best, Boosted")
    fill(boost, (doc("c", length=200 - i // 25) if i % 2 else doc("d", length=6) for i in range(4000)))
    fill(boost, (doc("c", "d", length=30) if i % 500 == 0 else doc("e", length=6) for i in range(3000)))
    c, d = Term("c"), Term("d")
    for factor in (1, 2, 3, 1000):
        boost.search(AnyOf(Boosted(c, factor), d), 5)
        boost.search(AnyOf(c, Boosted(d, factor)), 5)
        boost.search(BestOf(Boosted(c, factor), d), 2)
    boost.search(Boosted(AnyOf(c, Boosted(d, 2), at_least=2), 1000), 3)
    boost.search(AllOf(Boosted(c, 7), Boosted(d, 1)), 3)


# 06


def without_and_unscored() -> None:
    harness = Harness("without_and_unscored")
    c1, c2, rare = Term("c1"), Term("c2"), Term("r")

    def text(i: int) -> str:
        words = ["c1"] if i % 2 == 0 else []
        if i % 3 == 0:
            words.append("c2")
        if i % 1201 == 600:
            words.append("r")
        return doc(*words, length=8)

    first = fill(harness, (text(i) for i in range(7000)))
    for segment in (1, 2):
        fill(harness, (text(7000 * segment + i) for i in range(7000)))
    delete_all(harness, first[:40:2] + first[41:50])

    unscored = Unscored(AnyOf(c1, c2))
    for k in (1, 10, 100):
        harness.search(unscored, k)
        harness.search(Unscored(c1), k)
    harness.pages(unscored, 25, most=4)
    harness.search(unscored, 5, (0, 90))
    harness.search(unscored, 5, (0, 9000))
    harness.search(unscored, 5, (1, 20_000))
    harness.search(Unscored(Boosted(Unscored(AllOf(c1, c2)), 9)), 10)
    harness.search(BestOf(Unscored(c1), Unscored(c2)), 10)

    for query in (AllOf(Unscored(c1), rare), Without(rare, c1), Without(rare, AnyOf(c1, c2)), Without(rare, rare)):
        harness.count(query)
        harness.search(query, 5)
    harness.search(Without(Unscored(c1), c2), 10)
    harness.search(Without(c1, rare), 10)
    harness.search(Without(c1, c2), 10)
    harness.search(AnyOf(Unscored(c1), rare), 15)
    harness.search(AnyOf(Unscored(c1), rare), 3)
    harness.count(Without(c2, c1))
    harness.count(Unscored(c1))


# 07


def phrases() -> None:
    small = Harness("phrases, small")
    fill(small, ["to be or not to be", "a a a a a", "be be or or to to", "to to be be", "not to be", "to be", "be", ""])
    rng = random.Random(7)
    fill(small, (" ".join(rng.choices("abc", k=rng.randint(0, 14))) for _ in range(300)))
    queries: list[Query] = [Phrase("to", "be", "or", "not", "to", "be"), Phrase("be", "absent"), Phrase("absent")]
    queries += [Phrase(*words) for n in (1, 2, 3) for words in itertools.product(("a", "b", "c"), repeat=n)]
    queries += [Phrase(*"aaaa"), Phrase(*"abab"), Phrase("to", "be"), Phrase("be", "to"), Phrase("to", "to")]
    for query in queries:
        small.count(query)
        small.search(query, 3)
    a, ab = Term("a"), Phrase("a", "b")
    for query in (
        AllOf(ab, Phrase("b", "a")),
        AnyOf(ab, ab, a, at_least=2),
        Without(a, ab),
        BestOf(Phrase("a", "a"), ab, a),
        Boosted(Phrase("c", "c", "c"), 100),
        Unscored(Phrase("a", "c")),
    ):
        small.count(query)
        small.search(query, 7)

    # "the" is in every document many times: its positions are read only where all words of a phrase are.
    big = Harness("phrases, positions")

    def text(i: int) -> str:
        head = []
        if 1000 <= i < 1200:
            head = ["red", "fox"] if i % 40 == 0 else ["fox"]
        elif 1200 <= i < 1400:
            head = ["red"]
        return " ".join([*head, *["the"] * 60])

    fill(big, (text(i) for i in range(5000)))
    for query in (Phrase("red", "fox"), Phrase("red", "fox", "the"), Phrase("fox", "the"), Phrase("the", "red")):
        big.count(query)
        big.search(query, 3)
    big.count(AllOf(Term("fox"), Phrase("red", "the")))

    order = Harness("phrases, best ones at the end")
    documents = 4000
    texts = []
    for i in range(documents):
        head = ["big", "cat"] if i % 3 == 0 else ["cat", "big"] if i % 3 == 1 else ["big"]
        texts.append(doc(*head, length=16 + 200 * (documents - 1 - i) // documents))
    fill(order, texts)
    order.search(Phrase("big", "cat"), 3)
    order.search(Phrase("big", "cat"), 10)
    order.search(Phrase("cat", "big"), 1)


# 08


def ties_and_paging() -> None:
    ties = Harness("ties_and_paging, equal documents")
    for _ in range(3):
        fill(ties, (doc("tie", "a", length=6) if i % 2 == 0 else doc("other", length=6) for i in range(4000)))
    tie = Term("tie")
    for query in (tie, AnyOf(tie, Term("a")), AllOf(tie, Term("a")), BestOf(tie, Term("a"))):
        first = ties.search(query, 1)
        page = ties.search(query, 10)
        ties.search(query, 3, first[0])
        ties.search(query, 3, page[-1])
        ties.search(query, 5, (page[0].score, 101))
        ties.search(query, 5, (page[0].score, 3999, "any"))
    ties.pages(tie, 3, most=8)

    paging = Harness("ties_and_paging, pages")
    rng = random.Random(8)
    keys: list[str] = []

    def few_kinds() -> str:
        words = ["a"] * rng.randint(1, 3) + ["b"] * rng.randint(0, 1)
        return doc(*words, length=rng.choice((4, 6, 9)))

    for _ in range(3):
        keys += fill(paging, (few_kinds() for _ in range(260)))
    delete_all(paging, rng.sample(keys, 80))
    query = AnyOf(Term("a"), Term("b"))
    everything = paging.search(query, 10**6)
    for k, most in ((7, 1000), (64, 1000), (1, 40)):
        found = paging.pages(query, k, most)
        paging.same(f"pages of {k} put together", everything[: len(found)], found)
    middle = everything[len(everything) // 2]
    places: list[tuple[object, ...]] = [
        (middle.score + 1, 0),
        (middle.score, 0),
        (middle.score, 10**12),
        (middle.score, middle.number, "another key"),
        (middle.score - 1, middle.number),
        (10**30, 0),
        (0, 10**12),
    ]
    for place in places:
        paging.search(query, 10, place)
    paging.search(query, 10**6, middle)

    # the place of a document that is gone
    delete_all(paging, [middle.key, everything[0].key])
    paging.search(query, 10, middle)
    paging.search(query, 10, everything[0])
    paging.merge()
    paging.search(query, 10, middle)


# 09


def changing_statistics() -> None:
    harness = Harness("changing_statistics")
    a, b = Term("a"), Term("b")

    def text(i: int) -> str:
        tail = ["b"] if i % 3 == 1 else []
        if 1000 <= i < 1008:
            return doc(*["a"] * 12, length=120)
        if 5000 <= i < 5008:
            return doc("a", length=4)
        return doc(*(["a"] if i % 2 == 0 else []), *tail, length=12)

    fill(harness, (text(i) for i in range(6000)))

    def look(stage: str) -> None:
        harness.label = f"changing_statistics, {stage}"
        for query in (a, AnyOf(a, b), BestOf(a, b), AllOf(a, b), Without(a, b)):
            harness.search(query, 5)
        harness.search(a, 1)
        harness.search(a, 12)
        harness.count(a)

    look("at first")
    huge = fill(harness, (doc(length=1500) for _ in range(300)))
    look("after very long documents were added")
    delete_all(harness, huge)
    look("after they were deleted")
    short = fill(harness, (doc("b", length=2) for _ in range(9000)))
    look("after b has become common")
    fill(harness, (doc("z", length=2) for _ in range(5000)))
    look("after documents without a and b")
    delete_all(harness, short)
    look("after b has become rare again")
    harness.reopen()
    harness.merge(1, None)
    look("after a merge")


# 10


def deletions_lower_ceilings() -> None:
    harness = Harness("deletions_lower_ceilings, stars")
    x, y = Term("x"), Term("y")
    documents = 16_000

    def text(i: int) -> str:
        if i % 32 == 0:  # in every group of x one document that lifts its ceiling
            return doc(*["x"] * 9, length=12) if i < documents // 2 else doc("x", length=2)
        return doc("x" if i % 2 == 0 else "y", length=12)

    keys = fill(harness, (text(i) for i in range(documents)))
    fill(harness, (doc("x", "x", length=12) for _ in range(8)))
    stars = keys[::32]
    for batch in range(4):
        delete_all(harness, stars[batch::4])
        harness.search(x, 5)
        harness.search(AnyOf(x, y), 8)
    harness.search(x, 1)
    harness.search(x, 8)
    harness.search(AllOf(x, x), 3)
    harness.count(x)
    harness.reopen()
    harness.search(x, 5)

    groups = Harness("deletions_lower_ceilings, whole groups and segments")
    keys = fill(groups, (doc("x", "x", "x", length=5 + i // 40) for i in range(6000)))
    best = fill(groups, (doc(*["x"] * 20, length=20) for _ in range(300)))
    fill(groups, (doc("x", length=40) for _ in range(500)))
    groups.search(x, 5)
    delete_all(groups, keys[:2048])
    groups.search(x, 5)
    delete_all(groups, keys[2560:2576] + keys[3000:4100])
    groups.search(x, 5)
    delete_all(groups, best)  # a segment with dead documents only
    groups.search(x, 5)
    groups.search(x, 1000)
    groups.count(x)
    groups.count(AnyOf(x, y))
    groups.search(AllOf(x, x), 5)
    groups.merge()
    groups.search(x, 5)


# 11


def replacing_and_commit_cost() -> None:
    harness = Harness("replacing_and_commit_cost", changes=True)

    def text(i: int) -> str:
        return doc(f"v{i % 5000}", "common", f"g{i % 37}", length=4)

    keys = fill(harness, (text(i) for i in range(20_000)))
    harness.label += ", one document replaced"
    harness.add(keys[17], "v17 common other")
    harness.commit()
    harness.label = "replacing_and_commit_cost, one document deleted"
    delete_all(harness, [keys[9999]])
    harness.label = "replacing_and_commit_cost, a key that no document has"
    delete_all(harness, ["nobody"])
    harness.label = "replacing_and_commit_cost, many changes of one key"
    for round_ in range(20):
        harness.add(keys[42], f"round {round_}")
        harness.delete(keys[42])
        harness.add(keys[42], f"round {round_} again")
        harness.add("twice", "common")
        harness.add("twice", f"common v{round_}")
    harness.commit()
    harness.label = "replacing_and_commit_cost, documents that never get committed"
    for i in range(5):
        harness.add(f"short-lived {i}", doc("common", length=1000))
        harness.delete(f"short-lived {i}")
    harness.commit()
    harness.add("never", "common")
    harness.delete("never")
    harness.commit()
    harness.reopen()
    harness.add("after", "common after")  # the number goes on after those never committed
    harness.commit()
    harness.add("lost", "common lost")
    harness.delete(keys[1])
    harness.reopen()  # without a commit: number and documents as they were
    harness.add("after reopening", "common after")
    harness.commit()

    harness.label = "replacing_and_commit_cost, many commits"
    for i in range(30):
        harness.add(keys[100 + 601 * i], f"common new{i} v3")
        harness.commit()
    harness.add("last", "common last")
    harness.commit()
    delete_all(harness, [keys[5], keys[19_999]])
    for word in ("common", "v17", "v4999", "new7", "other", "g0", "after", "lost"):
        harness.count(Term(word))
        harness.search(Term(word), 5)


# 12


def merging() -> None:
    harness = Harness("merging", changes=True)
    rng = random.Random(12)
    vocabulary = [f"w{i}" for i in range(300)]

    def texts(count: int, longest: int = 12) -> list[str]:
        pools = (vocabulary, vocabulary[:30])
        return [" ".join(rng.choices(pools[i % 2], k=rng.randint(0, longest))) for i in range(count)]

    w1, w2, w3, w4 = (Term(f"w{i}") for i in range(1, 5))
    queries: list[Query] = [w1, AnyOf(w1, w2, Term("w250")), AllOf(w3, w4), Phrase("w1", "w2")]

    def look() -> None:
        for query in queries:
            harness.search(query, 5)
            harness.count(query)

    big = fill(harness, texts(8000))
    medium = [fill(harness, texts(200)) for _ in range(4)]
    fill(harness, [""] * 40)
    alone = fill(harness, texts(3))
    tiny = [fill(harness, texts(3, 4)) for _ in range(12)]
    delete_all(harness, rng.sample(big, 900) + medium[1][::3] + medium[2] + alone + tiny[0])
    look()

    # changes that wait for a commit while segments are merged
    waiting = [f"waiting {i}" for i in range(30)]
    for key, text in zip(waiting, texts(30), strict=True):
        harness.add(key, text)
    for key in medium[0][:20] + tiny[11] + big[:5]:
        harness.delete(key)

    harness.merge(-3, None)  # small ones only
    harness.merge(1, 1)
    harness.merge(4, 2)
    harness.merge(500)
    harness.merge(0, -500)
    look()
    harness.merge(7, 8)  # the segment whose documents are all dead
    harness.merge(2, 3)  # one segment with dead documents
    harness.merge(2, 3)  # and again, now without
    look()
    harness.merge(1, -2)
    look()
    harness.commit()
    look()

    for i in range(25):  # small changes over and over: neither files nor cells may pile up
        harness.delete(big[10 + 7 * i])
        harness.add(f"small {i}", "w1 w2")
        harness.commit()
    harness.merge(-20, None)
    look()

    harness.add("lost", "w1")
    harness.merge()
    harness.reopen()  # as of the merge, and numbers go on as of the last commit
    harness.check_state()
    harness.add("found", "w1 w2")
    harness.commit()
    harness.merge()
    harness.merge()
    harness.merge(1, None)
    harness.merge(0, 1)
    look()
    harness.reopen()
    look()
    delete_all(harness, [d.key for s in harness.model.segments for d in s.documents if not d.dead])
    look()
    harness.merge()
    look()
    fill(harness, texts(5))
    look()


# 13


def large_and_deep() -> None:
    harness = Harness("large_and_deep, long lists")
    big, rare = Term("big"), Term("rare")
    documents = 48_000

    def text(i: int) -> str:
        words = ["big"] if i % 2 == 0 else []
        if i in (24_000, 47_000):
            words.append("rare")
        if i % 9000 == 4000:
            words += ["big"] * 5
        return doc(*words, length=3 if words else 2)

    keys = fill(harness, (text(i) for i in range(documents)))
    harness.count(AllOf(big, rare))
    harness.search(AllOf(big, rare), 1)
    harness.count(AllOf(rare, big))
    harness.search(big, 1)
    harness.search(big, 5)
    harness.search(AnyOf(rare, big), 2)
    harness.count(Without(rare, big))
    harness.count(AnyOf(rare, big, at_least=2))
    harness.count(big)
    delete_all(harness, keys[4000::9000])
    harness.search(big, 1)
    harness.count(AllOf(big, rare))

    deep = Harness("large_and_deep, deep queries")
    rng = random.Random(13)
    names = ["u", "v", "x", "y", "z"]

    def text_of_names() -> str:
        return " ".join(rng.choices(names, k=rng.randint(1, 8)))

    fill(deep, (text_of_names() for _ in range(3000)))
    fill(deep, (text_of_names() + (" r" if i % 100 == 0 else "") for i in range(3000)))
    u, v, x, y, z = (Term(name) for name in names)
    same: Query = Term("r")
    mixed: Query = AnyOf(x, y)
    boosted: Query = x
    for level in range(47):  # with what is put around them below, no query is deeper than 50
        same = AllOf(same, u)
        wraps = [
            AllOf(mixed, x),
            AnyOf(mixed, y),
            Boosted(mixed, 3),
            Without(mixed, AllOf(y, z, u, v)),
            BestOf(mixed, z),
            AnyOf(mixed, u, v, at_least=2),
        ]
        mixed = wraps[level % len(wraps)]
    for level in range(23):
        boosted = Boosted(AnyOf(boosted, v), 1000 if level % 2 else 999)  # scores far beyond 64 bits
    for query in (same, mixed, boosted, Unscored(mixed), AllOf(same, Unscored(boosted))):
        deep.count(query)
        deep.search(query, 3)
        deep.search(query, 30)
    deep.pages(boosted, 2, most=3)
    shared: Query = AnyOf(Term("r"), u)
    for _ in range(8):
        shared = AllOf(shared, shared)  # few objects, 1023 parts written out
    deep.count(shared)
    deep.search(shared, 5)
    wide_all = AllOf(*[x, y] * 100)
    deep.search(wide_all, 5)
    deep.count(wide_all)

    wide = Harness("large_and_deep, wide queries")
    fill(wide, (" ".join([f"q{i % 700}", f"q{i % 301}", "filler"]) for i in range(5000)))
    parts = [Term(f"q{i}") for i in range(150)]
    for query in (AnyOf(*parts), AnyOf(*parts, at_least=2), BestOf(*parts), AllOf(parts[1], AnyOf(*parts[:80]))):
        wide.count(query)
        wide.search(query, 10)


# 14

PROGRAMS = (("small", 56), ("medium", 8), ("large", 2))


def random_programs(seed: int) -> None:
    for size, count in PROGRAMS:
        for i in range(count):
            run_program(seed * 1000 + i, size)
