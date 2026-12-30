import pytest

from trawl import AnyOf, Hit, Index, Store, Term, Unscored


@pytest.fixture
def index() -> Index:
    made = Index.create(Store())
    for number in range(30):
        made.add(f"k{number}", "tide " * (1 + number % 3) + "shore")
        if number % 10 == 9:
            made.commit()
    return made


def test_ranking_is_by_score_then_number(index: Index) -> None:
    hits = index.search(Term("tide"), k=30)
    assert hits == sorted(hits, key=lambda hit: (-hit.score, hit.number))
    assert len(hits) == 30
    assert hits[0] == Hit(hits[0].score, 2, "k2")


def test_k_limits_the_result(index: Index) -> None:
    assert len(index.search(Term("tide"))) == 10
    assert index.search(Term("tide"), k=3) == index.search(Term("tide"), k=30)[:3]
    assert len(index.search(Term("tide"), k=1000)) == 30


def test_k_below_one_is_rejected(index: Index) -> None:
    with pytest.raises(ValueError):
        index.search(Term("tide"), k=0)


def test_after_pages_through_all_matches(index: Index) -> None:
    query = AnyOf(Term("tide"), Term("shore"))
    pages: list[Hit] = []
    after = None
    while page := index.search(query, k=7, after=after):
        pages += page
        after = page[-1]
    assert pages == index.search(query, k=100)


def test_after_may_be_any_place(index: Index) -> None:
    every = index.search(Unscored(Term("tide")), k=100)
    index.delete("k4")
    index.commit()
    later = index.search(Unscored(Term("tide")), k=100, after=(0, 4))
    assert later == every[5:]
    assert index.search(Term("tide"), k=1, after=[10**9, 0]) == index.search(Term("tide"), k=1)


def test_count_counts_every_match(index: Index) -> None:
    assert index.count(Term("tide")) == 30
    index.delete("k0")
    index.commit()
    assert index.count(Term("tide")) == 29


def test_empty_index_and_unknown_words_find_nothing(index: Index) -> None:
    assert index.search(Term("zebra")) == []
    index = Index.create(Store())
    assert index.search(Term("tide")) == []
    assert index.count(Term("tide")) == 0
    assert len(index) == 0
