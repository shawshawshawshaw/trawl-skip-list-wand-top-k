"""The files of a segment and how single things are read from them.

A segment with the id ``i`` has the following files. The first seven are written once; the last
three exist only if documents of the segment have died and are replaced by every commit that
kills more of them.

``i.docs``       a DocRow per document, by number; the place of a row is the *ordinal* of the document
``i.keys``       a search tree over the keys, followed by the ordinals in the same order
``i.words``      a WordRow per word, by word
``i.blocks``     for every word with more than one group: (first, last, count, length) per group,
                 all groups of level 0, then all of level 1, and so on up to below the top group
``i.postings``   (number, count, length, start of positions) per posting, by word and number
``i.positions``  the positions of all postings
``i.forward``    for every document the ordinals of its words in ``i.words``

``i.gone``       a search tree over the ordinals of the dead documents
``i.dead``       a DeadRow per word that is in a dead document, by word
``i.patches``    per such word: the numbers of its dead documents, then (group, count) and
                 (group, length) pairs for the groups whose ceiling is no longer the one in the files above
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple, cast

from trawl.store import Cell, Store

GROUP = 16  # postings of a group of level 0
PARTS = 8  # groups of level j in a group of level j + 1
FAN = 8  # cells of a node of a search tree

FIXED_FILES = ("docs", "keys", "words", "blocks", "postings", "positions", "forward")
DEAD_FILES = ("gone", "dead", "patches")

BLOCK = 4  # cells of a row of ``blocks``
POSTING = 4  # cells of a row of ``postings``


class DocRow(NamedTuple):
    number: int
    length: int
    key: str
    forward_start: int
    words: int


class WordRow(NamedTuple):
    word: str
    postings_start: int
    postings: int
    blocks_start: int
    first: int
    last: int
    top_count: int  # highest count and
    top_length: int  # lowest length of the group of all postings


class DeadRow(NamedTuple):
    word: str
    dead: int
    counts: int  # number of (group, count) pairs
    lengths: int  # number of (group, length) pairs
    start: int


class Patch(NamedTuple):
    """What deaths have changed about one word. A group is numbered by its place in ``blocks``,
    counted from the first block of the word; the group of all postings comes after the last one."""

    dead: list[int]
    counts: dict[int, int]  # 0: the group has no live document
    lengths: dict[int, int]


def file(segment: int, part: str) -> str:
    return f"{segment}.{part}"


def group_counts(postings: int) -> list[int]:
    """The number of groups on each level, up to the level that has only one."""
    counts = [(postings + GROUP - 1) // GROUP]
    while counts[-1] > 1:
        counts.append((counts[-1] + PARTS - 1) // PARTS)
    return counts


def numbers(store: Store, name: str, start: int = 0, stop: int | None = None) -> list[int]:
    """Cells of a file, or of a part of a file, that holds numbers only."""
    return cast("list[int]", store.read(name, start, stop))


def build_tree(items: Sequence[Cell]) -> list[Cell]:
    """A static search tree: the sorted items, then every FAN-th of them, and so on."""
    cells: list[Cell] = []
    level = items
    while level:
        cells += level
        level = level[::FAN] if len(level) > FAN else []
    return cells


def search_tree[Key: (int, str)](store: Store, name: str, items: int, wanted: Key) -> int | None:
    """The place of ``wanted`` among the items of a search tree, reading one node per level."""
    levels = []
    start, size = 0, items
    while size:
        levels.append((start, size))
        start += size
        size = (size + FAN - 1) // FAN if size > FAN else 0
    place = 0
    for start, size in reversed(levels):
        low = place * FAN
        node = cast("list[Key]", store.read(name, start + low, start + min(low + FAN, size)))
        below = sum(cell <= wanted for cell in node)
        if not below:
            return None
        place = low + below - 1
    return place if levels and node[place % FAN] == wanted else None


def find_row[Key: (int, str)](store: Store, name: str, width: int, wanted: Key) -> int | None:
    """Binary search in a file of rows that are sorted by their first cell, one cell per probe."""
    low, high = 0, store.size(name) // width
    while low < high:
        middle = (low + high) // 2
        cell = cast("Key", store.read(name, middle * width, middle * width + 1)[0])
        if cell == wanted:
            return middle
        if cell < wanted:
            low = middle + 1
        else:
            high = middle
    return None


def read_doc(store: Store, segment: int, ordinal: int) -> DocRow:
    width = len(DocRow._fields)
    return DocRow._make(store.read(file(segment, "docs"), ordinal * width, (ordinal + 1) * width))


def read_word(store: Store, segment: int, ordinal: int) -> WordRow:
    width = len(WordRow._fields)
    cells = store.read(file(segment, "words"), ordinal * width, (ordinal + 1) * width)
    return WordRow._make(cells)


def find_word(store: Store, segment: int, word: str) -> WordRow | None:
    width = len(WordRow._fields)
    place = find_row(store, file(segment, "words"), width, word)
    if place is None:
        return None
    rest = store.read(file(segment, "words"), place * width + 1, (place + 1) * width)
    return WordRow._make([word, *rest])


def find_dead(store: Store, segment: int, word: str) -> DeadRow | None:
    width = len(DeadRow._fields)
    place = find_row(store, file(segment, "dead"), width, word)
    if place is None:
        return None
    rest = store.read(file(segment, "dead"), place * width + 1, (place + 1) * width)
    return DeadRow._make([word, *rest])


def patch_cells(row: DeadRow) -> int:
    """The number of cells of the patch of a word."""
    return row.dead + 2 * (row.counts + row.lengths)


def decode_patch(cells: list[int], row: DeadRow) -> Patch:
    """The patch of a word from the cells that start with it."""
    middle = row.dead + 2 * row.counts
    end = middle + 2 * row.lengths
    return Patch(
        cells[: row.dead],
        dict(zip(cells[row.dead : middle : 2], cells[row.dead + 1 : middle : 2], strict=True)),
        dict(zip(cells[middle:end:2], cells[middle + 1 : end : 2], strict=True)),
    )


def read_patch(store: Store, segment: int, row: DeadRow) -> Patch:
    end = row.start + patch_cells(row)
    return decode_patch(numbers(store, file(segment, "patches"), row.start, end), row)
