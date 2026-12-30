"""Putting the live documents of some segments into one."""

from __future__ import annotations

from trawl import layout
from trawl.layout import DocRow, WordRow
from trawl.store import Store
from trawl.writer import Document


def read_live(
    store: Store, segments: list[tuple[int, int]]
) -> tuple[list[Document], dict[str, list[tuple[int, list[int]]]]]:
    """The live documents and postings of segments given as (id, number of dead documents)."""
    docs: list[Document] = []
    postings: dict[str, list[tuple[int, list[int]]]] = {}
    for segment, dead in segments:
        gone = set(store.read(layout.file(segment, "gone"), 0, dead)) if dead else set()
        table = store.read(layout.file(segment, "docs"))
        ordinals = {}  # number -> ordinal among the live documents
        for ordinal, start in enumerate(range(0, len(table), len(DocRow._fields))):
            if ordinal not in gone:
                row = DocRow._make(table[start : start + len(DocRow._fields)])
                ordinals[row.number] = len(docs)
                docs.append(Document(row.number, row.key, row.length))
        words = store.read(layout.file(segment, "words"))
        rows = layout.numbers(store, layout.file(segment, "postings"))
        positions = layout.numbers(store, layout.file(segment, "positions"))
        for start in range(0, len(words), len(WordRow._fields)):
            word = WordRow._make(words[start : start + len(WordRow._fields)])
            first = word.postings_start * layout.POSTING
            entries = []
            for at in range(first, first + word.postings * layout.POSTING, layout.POSTING):
                number, count, _, where = rows[at : at + layout.POSTING]
                if number in ordinals:
                    entries.append((ordinals[number], positions[where : where + count]))
            if entries:
                postings.setdefault(word.word, []).extend(entries)
    return docs, postings
