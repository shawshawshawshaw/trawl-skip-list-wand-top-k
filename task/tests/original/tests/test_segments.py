from trawl import AnyOf, Index, SegmentInfo, Store, Term


def three_segments() -> Index:
    index = Index.create(Store())
    for batch in range(3):
        for item in range(3):
            index.add(f"{batch}-{item}", "word " * (item + 1) + f"batch{batch}")
        index.commit()
    return index


def test_each_commit_appends_one_segment() -> None:
    index = three_segments()
    assert index.segments == (SegmentInfo(0, 2, 3, 0), SegmentInfo(3, 5, 3, 0), SegmentInfo(6, 8, 3, 0))


def test_commit_without_new_documents_only_marks_the_dead() -> None:
    index = three_segments()
    index.delete("1-1")
    index.commit()
    assert [info.dead for info in index.segments] == [0, 1, 0]
    assert len(index) == 8


def test_merge_drops_dead_documents() -> None:
    index = three_segments()
    index.delete("0-0")
    index.delete("2-2")
    index.commit()
    index.merge()
    assert index.segments == (SegmentInfo(1, 7, 7, 0),)
    assert len(index) == 7


def test_merge_of_a_slice_keeps_the_others() -> None:
    index = three_segments()
    index.merge(1, 3)
    assert index.segments == (SegmentInfo(0, 2, 3, 0), SegmentInfo(3, 8, 6, 0))
    index.merge(-2, -1)
    assert index.segments == (SegmentInfo(0, 2, 3, 0), SegmentInfo(3, 8, 6, 0))


def test_merge_of_a_single_segment_and_of_nothing() -> None:
    index = three_segments()
    index.delete("0-1")
    index.commit()
    index.merge(0, 1)
    assert index.segments[0] == SegmentInfo(0, 2, 2, 0)
    before = index.segments
    index.merge(2, 2)
    index.merge(7)
    assert index.segments == before


def test_segment_without_live_documents_disappears() -> None:
    index = three_segments()
    for item in range(3):
        index.delete(f"1-{item}")
    index.commit()
    assert index.segments[1] == SegmentInfo(3, 5, 3, 3)
    index.merge(1, 2)
    assert [info.first for info in index.segments] == [0, 6]


def test_merging_changes_no_results() -> None:
    index = three_segments()
    index.delete("1-0")
    index.commit()
    query = AnyOf(Term("word"), Term("batch1"))
    before = index.search(query, k=20), index.count(query), len(index)
    index.merge(0, 2)
    assert (index.search(query, k=20), index.count(query), len(index)) == before
    index.merge()
    assert (index.search(query, k=20), index.count(query), len(index)) == before


def test_merge_leaves_waiting_changes_alone() -> None:
    index = three_segments()
    index.add("new", "word")
    index.delete("0-0")
    index.merge()
    assert len(index) == 9
    index.commit()
    assert len(index) == 9
    assert [info.documents for info in index.segments] == [9, 1]
    assert [info.dead for info in index.segments] == [1, 0]


def test_merged_index_can_be_reopened() -> None:
    store = Store()
    index = Index.create(store)
    for key in "abc":
        index.add(key, "same words here")
        index.commit()
    index.merge()
    again = Index.open(store)
    assert again.segments == index.segments
    assert again.count(Term("words")) == 3
