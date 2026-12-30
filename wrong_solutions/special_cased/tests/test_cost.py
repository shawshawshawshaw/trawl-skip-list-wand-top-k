from trawl import Index, Store, Term


def test_search_reads_little() -> None:
    store = Store()
    index = Index.create(store)
    for number in range(4000):
        index.add(f"k{number}", "w x")
    index.commit()
    store.meter.reset()
    assert len(index.search(Term("w"), k=3)) == 3
    assert store.meter.read < 1000


def test_replacing_writes_little() -> None:
    store = Store()
    index = Index.create(store)
    for number in range(4000):
        index.add(f"k{number}", "w x")
    index.commit()
    store.meter.reset()
    index.add("k7", "w y")
    index.commit()
    assert store.meter.total < 3000
