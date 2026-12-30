"""Writing segments, and marking documents of a segment as dead."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from trawl import layout
from trawl.layout import BLOCK, GROUP, PARTS, DeadRow, Patch, WordRow
from trawl.store import Cell, Store


class Document(NamedTuple):
    number: int
    key: str
    length: int


# For each word, in the order of the documents: (ordinal of the document, positions).
Postings = Mapping[str, list[tuple[int, list[int]]]]


def _ceiling(members: list[tuple[int, int]]) -> tuple[int, int]:
    """Highest count and lowest length of (count, length) pairs; (0, 0) if there are none."""
    if not members:
        return 0, 0
    return max(count for count, _ in members), min(length for _, length in members)


def write_segment(store: Store, segment: int, docs: list[Document], postings: Postings) -> None:
    """Write the files of a new segment. ``docs`` are in the order of their numbers."""
    words: list[Cell] = []
    blocks: list[Cell] = []
    rows: list[Cell] = []
    positions: list[int] = []
    forward: list[list[int]] = [[] for _ in docs]
    for ordinal, word in enumerate(sorted(postings)):
        entries = postings[word]
        postings_start = len(rows) // layout.POSTING
        blocks_start = len(blocks) // BLOCK
        level: list[tuple[int, int, int, int]] = []  # (first, last, count, length) per group
        for start in range(0, len(entries), GROUP):
            group = entries[start : start + GROUP]
            count, length = _ceiling([(len(where), docs[doc].length) for doc, where in group])
            level.append((docs[group[0][0]].number, docs[group[-1][0]].number, count, length))
        while len(level) > 1:
            for block in level:
                blocks += block
            above = []
            for start in range(0, len(level), PARTS):
                parts = level[start : start + PARTS]
                count, length = _ceiling([(part[2], part[3]) for part in parts])
                above.append((parts[0][0], parts[-1][1], count, length))
            level = above
        words += WordRow(word, postings_start, len(entries), blocks_start, *level[0])
        for doc, where in entries:
            rows += (docs[doc].number, len(where), docs[doc].length, len(positions))
            positions += where
            forward[doc].append(ordinal)
    table: list[Cell] = []
    flat: list[int] = []
    for document, its_words in zip(docs, forward, strict=True):
        table += layout.DocRow(document.number, document.length, document.key, len(flat), len(its_words))
        flat += its_words
    by_key = sorted(range(len(docs)), key=lambda ordinal: docs[ordinal].key)
    keys: list[Cell] = [*layout.build_tree([docs[ordinal].key for ordinal in by_key]), *by_key]
    contents: tuple[Iterable[Cell], ...] = (table, keys, words, blocks, rows, positions, flat)
    for part, cells in zip(layout.FIXED_FILES, contents, strict=True):
        store.write(layout.file(segment, part), cells)


def kill(store: Store, segment: int, dead: int, ordinals: list[int]) -> int:
    """Mark documents as dead, of which the segment has had ``dead`` before. Returns their total length."""
    patches = _read_patches(store, segment) if dead else {}
    total = 0
    dying: dict[int, list[int]] = {}  # word ordinal -> numbers of the documents that die
    for ordinal in ordinals:
        doc = layout.read_doc(store, segment, ordinal)
        total += doc.length
        if doc.words:
            name = layout.file(segment, "forward")
            for word in layout.numbers(store, name, doc.forward_start, doc.forward_start + doc.words):
                dying.setdefault(word, []).append(doc.number)
    for word, numbers in sorted(dying.items()):
        row = layout.read_word(store, segment, word)
        patch = patches.setdefault(row.word, Patch([], {}, {}))
        patch.dead.extend(numbers)
        patch.dead.sort()
        _lower_ceilings(store, segment, row, patch, numbers)
    gone = layout.numbers(store, layout.file(segment, "gone"), 0, dead) if dead else []
    store.replace(layout.file(segment, "gone"), layout.build_tree(sorted([*gone, *ordinals])))
    _write_patches(store, segment, patches)
    return total


def _read_patches(store: Store, segment: int) -> dict[str, Patch]:
    cells = store.read(layout.file(segment, "dead"))
    data = layout.numbers(store, layout.file(segment, "patches"))
    width = len(DeadRow._fields)
    result = {}
    for start in range(0, len(cells), width):
        row = DeadRow._make(cells[start : start + width])
        result[row.word] = layout.decode_patch(data[row.start : row.start + layout.patch_cells(row)], row)
    return result


def _write_patches(store: Store, segment: int, patches: dict[str, Patch]) -> None:
    rows: list[Cell] = []
    data: list[int] = []
    for word in sorted(patches):
        dead, counts, lengths = patches[word]
        rows += DeadRow(word, len(dead), len(counts), len(lengths), len(data))
        data += dead
        for pairs in (counts, lengths):
            for group, value in sorted(pairs.items()):
                data += (group, value)
    store.replace(layout.file(segment, "dead"), rows)
    store.replace(layout.file(segment, "patches"), data)


def _lower_ceilings(store: Store, segment: int, row: WordRow, patch: Patch, numbers: list[int]) -> None:
    """Recompute the ceilings of the groups that contain the documents which die now.

    Only the groups on the way from the top to these documents, and their parts, are read.
    """
    counts = layout.group_counts(row.postings)
    offsets = [sum(counts[:level]) for level in range(len(counts))]
    top = len(counts) - 1
    parts: dict[tuple[int, int], list[list[int]]] = {}  # (level, index) -> rows of its parts
    touched: list[set[int]] = [set() for _ in counts]
    base = {offsets[top]: (row.top_count, row.top_length)}
    touched[top].add(0)
    for level in range(top, 0, -1):
        for index in sorted(touched[level]):
            first = index * PARTS
            last = min(first + PARTS, counts[level - 1])
            start = row.blocks_start + offsets[level - 1]
            name = layout.file(segment, "blocks")
            cells = layout.numbers(store, name, (start + first) * BLOCK, (start + last) * BLOCK)
            rows = [cells[i : i + BLOCK] for i in range(0, len(cells), BLOCK)]
            parts[level, index] = rows
            ends = [block[1] for block in rows]
            for number in numbers:
                if rows[0][0] <= number <= ends[-1]:
                    child = first + bisect_left(ends, number)
                    touched[level - 1].add(child)
            for child, block in enumerate(rows, first):
                base[offsets[level - 1] + child] = (block[2], block[3])

    def set_ceiling(group: int, ceiling: tuple[int, int]) -> None:
        for patched, value, original in zip((patch.counts, patch.lengths), ceiling, base[group], strict=True):
            if value != original and ceiling[0]:
                patched[group] = value
            else:
                patched.pop(group, None)
        if not ceiling[0]:
            patch.counts[group] = 0

    gone = set(patch.dead)
    for index in touched[0]:
        start = row.postings_start + index * GROUP
        end = row.postings_start + min((index + 1) * GROUP, row.postings)
        name = layout.file(segment, "postings")
        cells = layout.numbers(store, name, start * layout.POSTING, end * layout.POSTING)
        live = [(cells[i + 1], cells[i + 2]) for i in range(0, len(cells), layout.POSTING) if cells[i] not in gone]
        set_ceiling(offsets[0] + index, _ceiling(live))
    for level in range(1, top + 1):
        for index in touched[level]:
            members = []
            for child, block in enumerate(parts[level, index], index * PARTS):
                group = offsets[level - 1] + child
                count = patch.counts.get(group, block[2])
                if count:
                    members.append((count, patch.lengths.get(group, block[3])))
            set_ceiling(offsets[level] + index, _ceiling(members))
