import math

import pytest

from trawl import AllOf, AnyOf, BestOf, Boosted, Index, Phrase, Query, Store, Term, Unscored, Without

TEXTS = {
    "a": "red fox jumps over the lazy dog",
    "b": "the dog sleeps",
    "c": "a red red red rose",
    "d": "fox and dog and fox",
}


@pytest.fixture
def index() -> Index:
    made = Index.create(Store())
    for key, text in TEXTS.items():
        made.add(key, text)
    made.commit()
    return made


def scores(index: Index, query: Query) -> dict[str, int]:
    return {hit.key: hit.score for hit in index.search(query, k=100)}


def test_term_scores_follow_the_formula(index: Index) -> None:
    n_docs, total = 4, 20
    weight = math.floor(1000 * math.log(1 + (n_docs - 2 + 0.5) / (2 + 0.5)))
    expected = {
        key: weight * count * 22 * total // ((10 * count + 3) * total + 9 * length * n_docs)
        for key, count, length in (("a", 1, 7), ("c", 3, 5))
    }
    assert scores(index, Term("red")) == expected


def test_dead_documents_do_not_influence_scores(index: Index) -> None:
    fresh = Index.create(Store())
    for key in "abc":
        fresh.add(key, TEXTS[key])
    fresh.commit()
    index.delete("d")
    index.commit()
    query = AnyOf(Term("fox"), Term("dog"), Term("red"))
    assert scores(index, query) == scores(fresh, query)


def test_phrase_needs_adjacent_words(index: Index) -> None:
    assert list(scores(index, Phrase("lazy", "dog"))) == ["a"]
    assert scores(index, Phrase("dog", "lazy")) == {}
    assert scores(index, Phrase("red", "missing")) == {}


def test_overlapping_phrase_occurrences_and_repeated_words() -> None:
    index = Index.create(Store())
    index.add("a", "go go go")
    index.add("b", "go stop go")
    index.commit()
    # "go go" stands twice in "a", overlapping, and each of its two words adds its share.
    n_docs, total = 2, 6
    weight = math.floor(1000 * math.log(1 + (n_docs - 2 + 0.5) / (2 + 0.5)))
    share = weight * 2 * 22 * total // ((10 * 2 + 3) * total + 9 * 3 * n_docs)
    assert scores(index, Phrase("go", "go")) == {"a": 2 * share}


def test_phrase_of_one_word_is_the_term(index: Index) -> None:
    assert scores(index, Phrase("fox")) == scores(index, Term("fox"))


def test_all_of_adds_the_scores(index: Index) -> None:
    fox, dog = scores(index, Term("fox")), scores(index, Term("dog"))
    assert scores(index, AllOf(Term("fox"), Term("dog"))) == {key: fox[key] + dog[key] for key in ("a", "d")}


def test_any_of_with_a_minimum(index: Index) -> None:
    query = AnyOf(Term("red"), Term("fox"), Term("dog"), at_least=2)
    assert set(scores(index, query)) == {"a", "d"}
    assert index.count(AnyOf(Term("red"), Term("sleeps"))) == 3


def test_repeated_queries_count_each_time(index: Index) -> None:
    once = scores(index, Term("fox"))
    assert scores(index, AllOf(Term("fox"), Term("fox"))) == {key: 2 * score for key, score in once.items()}
    assert set(scores(index, AnyOf(Term("fox"), Term("fox"), at_least=2))) == set(once)


def test_best_of_takes_the_highest_score(index: Index) -> None:
    fox, red = scores(index, Term("fox")), scores(index, Term("red"))
    expected = {key: max(fox.get(key, 0), red.get(key, 0)) for key in {*fox, *red}}
    assert scores(index, BestOf(Term("fox"), Term("red"))) == expected


def test_without_unscored_and_boosted(index: Index) -> None:
    dog = scores(index, Term("dog"))
    assert scores(index, Without(Term("dog"), Term("fox"))) == {"b": dog["b"]}
    assert scores(index, Unscored(Term("dog"))) == dict.fromkeys(dog, 0)
    assert scores(index, Boosted(Term("dog"), 3)) == {key: 3 * score for key, score in dog.items()}


def test_fifty_levels_of_nesting(index: Index) -> None:
    query: Query = Term("dog")
    for _ in range(50):
        query = AllOf(Boosted(query, 1), Term("dog"))
    assert index.count(query) == 3
    assert scores(index, query) == {key: 51 * score for key, score in scores(index, Term("dog")).items()}


def test_queries_take_single_words() -> None:
    for word in ("Fox", "two words", "", "dash-ed"):
        with pytest.raises(ValueError):
            Term(word)
