"""Deleting, replacing and merging: results, costs and the size of the files."""

from __future__ import annotations

from test_cost_model import Checked

from trawl import AnyOf, Term


def test_deleting_the_best_documents_lowers_the_ceilings() -> None:
    checked = Checked()
    texts = ["w x x x x x x x"] * 4800
    spikes = range(20, len(texts), 16)
    for number in spikes:
        texts[number] = "w w w w w w"
    checked.fill(["w w x"] * 10 + texts)
    checked.fill(["z z z"] * 5000)
    for number in spikes:
        checked.delete(f"k{number + 10}")
    checked.commit()
    checked.search(Term("w"), k=10)


def test_deleting_lowers_the_ceilings_of_all_levels() -> None:
    checked = Checked()
    texts = ["w x x x x x x x"] * 16384
    spikes = range(64, len(texts), 128)
    for number in spikes:
        texts[number] = "w w w w w w w w"
    texts[0] = "w w"
    checked.fill(texts)
    checked.fill(["z z z"] * 16000)
    for number in spikes:
        checked.delete(f"k{number}")
    checked.commit()
    checked.search(Term("w"), k=1)


def test_dead_documents_do_not_count() -> None:
    checked = Checked()
    checked.fill(["w" + " x" * (30 if number % 2 else 2) for number in range(6000)])
    checked.fill(["z z z"] * 3000)
    for number in range(1, 3000, 2):
        checked.delete(f"k{number}")
    checked.commit()
    checked.count(Term("w"))
    checked.count(Term("x"))
    checked.search(Term("w"), k=5)
    checked.search(AnyOf(Term("w"), Term("x")), k=5)


def test_dead_documents_of_other_words_are_not_read() -> None:
    checked = Checked()
    checked.fill(["z y"] * 5000 + ["rare y"] * 3)
    for number in range(0, 5000, 2):
        checked.delete(f"k{number}")
    checked.commit()
    checked.search(Term("rare"))
    checked.count(Term("rare"))


def test_replacing_one_document_is_cheap() -> None:
    checked = Checked()
    checked.fill(["w x"] * 20000)
    checked.delete("k11111")
    checked.commit()
    checked.add("k5", "w x y")
    checked.commit()
    checked.delete("no such key")
    checked.commit()
    checked.add("new", "w")
    checked.delete("new")
    checked.commit()
    checked.count(Term("w"))


def test_merging_reads_once_and_removes_the_old_segments() -> None:
    checked = Checked()
    for part in range(5):
        checked.fill([f"all p{part} u{part}x{number} v{number}" for number in range(400)])
    for number in range(0, 2000, 3):
        checked.delete(f"k{number}")
    checked.commit()
    checked.merge(1, 4)
    checked.search(Term("all"), k=7)
    checked.merge()
    checked.merge()
    checked.count(Term("all"))
    checked.search(AnyOf(Term("p0"), Term("u4x7")), k=3)


def test_whole_segments_can_die() -> None:
    checked = Checked()
    checked.fill([f"gone g{number}" for number in range(1500)])
    checked.fill([f"kept g{number}" for number in range(1500)])
    for number in range(1500):
        checked.delete(f"k{number}")
    checked.commit()
    checked.search(AnyOf(Term("gone"), Term("kept")), k=3)
    checked.merge(0, 1)
    checked.search(Term("g7"))
