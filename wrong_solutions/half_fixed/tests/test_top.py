from trawl import Hit, Index, Store, Term


def built(store: Store) -> Index:
    index = Index.create(store)
    for number in range(4000):
        index.add(f"k{number}", "w x x x")
    for number in range(4000, 4010):
        index.add(f"k{number}", "w w w w w")
    for number in range(4010, 8000):
        index.add(f"k{number}", "z z z z")
    index.commit()
    return index


def test_best_documents_are_found() -> None:
    index = built(Store())
    assert [hit.number for hit in index.search(Term("w"), k=10)] == list(range(4000, 4010))


def test_a_page_after_a_hit() -> None:
    index = built(Store())
    first, second = index.search(Term("w"), k=2)
    assert index.search(Term("w"), k=1, after=first) == [second]
    assert isinstance(second, Hit)


def test_top_of_a_long_list_does_not_read_it_all() -> None:
    store = Store()
    built(store)
    index = Index.open(store)
    store.meter.reset()
    index.search(Term("w"), k=10)
    assert store.meter.read < 12000
