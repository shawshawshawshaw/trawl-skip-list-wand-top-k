"""Results and reading limits of search and count."""

from __future__ import annotations

from test_cost_model import Checked

from trawl import AllOf, AnyOf, BestOf, Boosted, Phrase, Term, Unscored

# 16 postings of "w" whose ceiling is higher than the score of any of them: the highest count
# and the lowest length belong to different documents.
LOOSE_GROUP = ["w w w" + " x" * 30] + ["w x x x"] * 15
BEST = "w w w w w"


def built(*segments: list[str]) -> Checked:
    """One segment per list, and one more without the words searched for, so that their weight is not 0."""
    checked = Checked()
    for texts in segments:
        checked.fill(texts)
    checked.fill(["z z z"] * sum(map(len, segments)))
    return checked


def test_best_documents_at_the_end_of_a_long_list() -> None:
    checked = built(LOOSE_GROUP * 1100 + [BEST] * 10)
    checked.search(Term("w"), k=10)
    checked.search(Term("w"), k=1)
    checked.search(Boosted(Term("w"), 7), k=3)


def test_equal_scores_end_the_search() -> None:
    checked = built(["w x x"] * 8000)
    first = checked.search(Term("w"), k=10)
    checked.search(Term("w"), k=10, after=first[-1])
    checked.search(AnyOf(Term("w"), Term("x")), k=5)


def test_equal_scores_go_to_the_lower_numbers() -> None:
    mixed = ["w x x"] * 16 + ["w x x"] * 4 + ["w w w"] + ["w x x"] * 11
    checked = built(mixed + ["w x x"] * 6000)
    assert [hit.number for hit in checked.search(Term("w"), k=3)] == [20, 0, 1]
    checked.search(Term("w"), k=18)


def test_unscored_matches_stop_after_k() -> None:
    checked = built(["w " * (1 + number // 1500) + "x" for number in range(9000)])
    checked.search(Unscored(Term("w")), k=10)
    checked.search(Boosted(Unscored(Term("w")), 5), k=20)
    checked.count(Unscored(Term("w")))


def test_pages_follow_each_other() -> None:
    checked = built([("w " * (1 + number % 4) + "x " * (number % 7)).strip() for number in range(5000)])
    after: tuple[int, int] | None = None
    for _ in range(4):
        page = checked.search(Term("w"), k=6, after=after)
        after = page[-1].score, page[-1].number
    assert after is not None
    checked.search(Term("w"), k=5, after=(after[0] - 1, 2500))


def test_threshold_is_shared_between_segments() -> None:
    checked = built([BEST] * 10 + LOOSE_GROUP * 100, LOOSE_GROUP * 120, LOOSE_GROUP * 120, LOOSE_GROUP * 120)
    checked.search(Term("w"), k=10)


def test_bounds_follow_the_statistics_of_the_whole_index() -> None:
    rare_here = ["w x x x" if number % 100 == 0 else "y x x x" for number in range(2000)]
    common_here = ["w w w w w" if number % 300 == 7 else "w x x x" for number in range(2000)]
    checked = built(rare_here, common_here)
    hits = checked.search(Term("w"), k=5)
    assert all(hit.number >= 2000 for hit in hits)
    checked.fill(["w"] * 30 + ["z z z z z z z z"] * 3000)
    checked.search(Term("w"), k=40)


def test_rare_word_leads_a_conjunction() -> None:
    texts = ["c x"] * 16000
    for number in (0, 7000, 15999):
        texts[number] = "c r"
    checked = built(texts)
    both = AllOf(Term("c"), Term("r"))
    checked.search(both)
    checked.count(both)
    checked.count(AllOf(AnyOf(Term("c"), Term("x")), Unscored(Term("r"))))


def test_at_least_needs_only_the_leading_words() -> None:
    texts = ["c d"] * 12000
    for number in (5, 4000, 11990):
        texts[number] = "c r"
    checked = built(texts)
    checked.count(AnyOf(Term("c"), Term("r"), at_least=2))
    checked.search(AnyOf(Term("c"), Term("d"), Term("r"), at_least=3))
    checked.search(AnyOf(Term("c"), Term("r"), at_least=2), k=2)


def test_best_of_is_bounded_by_the_highest_part() -> None:
    both = ["a b x x"] * 6000
    checked = built(["a a a a a"] * 10 + both + ["z z z z"] * 6000)
    checked.search(BestOf(Term("a"), Term("b")), k=10)


def test_phrase_positions_only_where_all_words_are() -> None:
    # "a" is the rarer word; most documents that have it do not have "b".
    lone = ["a a a a a a a a", "b", "b"] * 1500
    checked = built([*lone, "a b a", "b a", "a a a b"])
    checked.search(Phrase("a", "b"))
    checked.count(Phrase("a", "b"))
    checked.search(Phrase("a", "a", "a"), k=3)


def test_repeated_words_are_read_once() -> None:
    checked = built(["w v u" + " x" * (number % 5) for number in range(3000)])
    checked.count(AnyOf(*[Term("w") for _ in range(40)]))
    checked.search(AllOf(*[Term("w") for _ in range(20)], Phrase("w", "v")), k=5)
    checked.search(AnyOf(*[Phrase("v", "u") for _ in range(20)]), k=5)


def test_rare_word_in_a_large_vocabulary() -> None:
    checked = built([f"u{number} v{number} common" for number in range(6000)])
    checked.search(Term("u4321"))
    checked.count(Term("v17"))
    checked.count(Term("missing"))
    checked.search(AllOf(Term("u9"), Term("common")))


def test_deeply_nested_query() -> None:
    checked = built(["p q" if number % 2000 == 0 else "p s" for number in range(8000)])
    query = AllOf(Term("p"), Term("q"))
    for level in range(48):
        query = AllOf(query) if level % 2 else AnyOf(query, Term("missing"))
    checked.search(query)
    checked.count(query)
