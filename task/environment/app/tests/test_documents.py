from pathlib import Path

import pytest

from trawl import Index, Store, Term


def made(*texts: str) -> Index:
    index = Index.create(Store())
    for number, text in enumerate(texts):
        index.add(f"d{number}", text)
    index.commit()
    return index


def keys(index: Index, word: str) -> list[str]:
    return [hit.key for hit in index.search(Term(word))]


def test_numbers_are_given_in_order() -> None:
    index = Index.create(Store())
    assert [index.add("a", "x"), index.add("b", "x"), index.add("a", "x")] == [0, 1, 2]


def test_changes_are_invisible_until_commit() -> None:
    index = made("old")
    index.add("new", "old")
    index.delete("d0")
    assert len(index) == 1
    assert keys(index, "old") == ["d0"]
    index.commit()
    assert keys(index, "old") == ["new"]


def test_adding_a_key_in_use_replaces_the_document() -> None:
    index = made("apple")
    index.add("d0", "pear")
    index.commit()
    assert len(index) == 1
    assert keys(index, "apple") == []
    assert keys(index, "pear") == ["d0"]


def test_order_of_add_and_delete_counts() -> None:
    index = Index.create(Store())
    index.add("a", "first")
    index.delete("a")
    index.add("a", "second")
    index.commit()
    assert len(index) == 1
    assert keys(index, "second") == ["a"]


def test_document_deleted_before_commit_leaves_only_its_number() -> None:
    index = Index.create(Store())
    index.add("a", "x")
    index.delete("a")
    index.commit()
    assert len(index) == 0
    assert index.segments == ()
    assert index.add("b", "x") == 1


@pytest.mark.parametrize("key", ["", "k" * 65])
def test_bad_keys_are_rejected(key: object) -> None:
    index = Index.create(Store())
    with pytest.raises(ValueError):
        index.add(key, "x")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        index.delete(key)  # type: ignore[arg-type]


def test_longest_key_and_empty_text() -> None:
    index = Index.create(Store())
    index.add("k" * 64, "")
    index.commit()
    assert len(index) == 1
    assert index.segments[0].documents == 1


def test_create_needs_an_empty_store_and_open_needs_an_index() -> None:
    store = Store()
    with pytest.raises(LookupError):
        Index.open(store)
    Index.create(store)
    with pytest.raises(ValueError):
        Index.create(store)


def test_reopening_shows_the_last_commit() -> None:
    store = Store()
    index = Index.create(store)
    index.add("a", "x")
    index.commit()
    index.add("b", "x")
    again = Index.open(store)
    assert len(again) == 1
    assert again.add("c", "x") == 1


def test_numbers_go_on_after_the_last_commit() -> None:
    store = Store()
    index = Index.create(store)
    index.add("a", "x")
    index.delete("a")
    index.commit()
    index.add("b", "x")
    index.merge()
    assert Index.open(store).add("c", "x") == 1


def test_store_survives_saving_and_loading(tmp_path: Path) -> None:
    store = Store()
    index = Index.create(store)
    index.add("a", "Grüße aus Köln")
    index.commit()
    path = tmp_path / "store.json"
    store.save(path)
    assert keys(Index.open(Store.load(path)), "köln") == ["a"]
