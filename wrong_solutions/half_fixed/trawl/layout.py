"""The files of an index: what they are called, what is in them, how they are read and written.

One file, ``manifest``, names the segments. Each segment has six files:

``documents``
    for each document, by number: number, key, length
``forward``
    for each document, by number: number, how many different words it has, those words
``words``
    the dictionary, sorted by word: word, number of postings, first posting, first position
``blocks``
    for each word of the dictionary, for each 16 of its postings: first and last number, highest
    count, lowest length
``postings``
    for each word of the dictionary, for each document that contains it: number, count, length
``positions``
    the positions of the words, in the order of the postings
``dead``
    the numbers of the dead documents, in ascending order

A dictionary row also says where the blocks of its word start.

``first posting`` counts postings, not cells; ``first position`` counts cells.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import NamedTuple, cast

from trawl.store import Cell, Store

FORMAT = 1
MANIFEST = "manifest"
PARTS = ("documents", "forward", "words", "blocks", "postings", "positions", "dead")

HEADER_CELLS = 4
SEGMENT_CELLS = 9
DOCUMENT_CELLS = 3
WORD_CELLS = 5
BLOCK_CELLS = 4
BLOCK = 16
POSTING_CELLS = 3


@dataclass
class Segment:
    """The manifest's description of one segment."""

    name: int
    first: int
    last: int
    documents: int
    dead: int
    words: int
    postings: int
    positions: int
    length: int  # of the live documents together

    def file(self, part: str) -> str:
        """The name of one of the files of the segment."""
        return f"s{self.name}.{part}"


@dataclass
class Manifest:
    """The state of an index as of its last commit or merge."""

    next_number: int = 0
    next_segment: int = 0
    segments: list[Segment] = field(default_factory=list)

    def take_segment_name(self) -> int:
        """A name that no segment of this index has had before."""
        name = self.next_segment
        self.next_segment += 1
        return name


class DocumentRow(NamedTuple):
    """One entry of the document table."""

    number: int
    key: str
    length: int


class WordEntry(NamedTuple):
    """One entry of the dictionary."""

    postings: int  # how many postings the word has
    first_posting: int
    first_position: int
    first_block: int


class Block(NamedTuple):
    """What the directory says about a run of postings of a word."""

    first: int
    last: int
    highest: int  # count
    lowest: int  # length


class Posting(NamedTuple):
    """One document that contains a word."""

    number: int
    times: int  # how often the word occurs in it
    length: int


@dataclass
class SegmentContents:
    """Everything that goes into the files of a new segment."""

    documents: list[DocumentRow] = field(default_factory=list)
    forward: list[tuple[int, list[str]]] = field(default_factory=list)
    postings: dict[str, list[Posting]] = field(default_factory=dict)
    positions: dict[str, list[int]] = field(default_factory=dict)

    def add_posting(self, word: str, posting: Posting, positions: Iterable[int]) -> None:
        """Append a posting of a word; postings of one word have to arrive by number."""
        self.postings.setdefault(word, []).append(posting)
        self.positions.setdefault(word, []).extend(positions)


def read_manifest(store: Store) -> Manifest:
    """Read the manifest; ``LookupError`` if the store holds no index."""
    if MANIFEST not in store.names():
        raise LookupError("there is no index in this store")
    cells = cast("list[int]", store.read(MANIFEST))
    if not cells or cells[0] != FORMAT:
        raise LookupError("the store holds no index of a known format")
    _, next_number, next_segment, count = cells[:HEADER_CELLS]
    segments = []
    for index in range(count):
        start = HEADER_CELLS + index * SEGMENT_CELLS
        segments.append(Segment(*cells[start : start + SEGMENT_CELLS]))
    return Manifest(next_number, next_segment, segments)


def write_manifest(store: Store, manifest: Manifest) -> None:
    """Replace the manifest in one step."""
    cells: list[Cell] = [FORMAT, manifest.next_number, manifest.next_segment, len(manifest.segments)]
    for segment in manifest.segments:
        cells += [
            segment.name,
            segment.first,
            segment.last,
            segment.documents,
            segment.dead,
            segment.words,
            segment.postings,
            segment.positions,
            segment.length,
        ]
    store.replace(MANIFEST, cells)


def write_segment(store: Store, name: int, contents: SegmentContents) -> Segment:
    """Write the files of a new segment without dead documents and describe it."""
    words: list[Cell] = []
    postings: list[Cell] = []
    positions: list[Cell] = []
    blocks: list[Cell] = []
    for word in sorted(contents.postings):
        entries = contents.postings[word]
        words += [word, len(entries), len(postings) // POSTING_CELLS, len(positions), len(blocks) // BLOCK_CELLS]
        for start in range(0, len(entries), BLOCK):
            run = entries[start : start + BLOCK]
            highest = max(posting.times for posting in run)
            blocks += [run[0].number, run[-1].number, highest, min(posting.length for posting in run)]
        for posting in entries:
            postings += posting
        positions += contents.positions[word]

    documents: list[Cell] = []
    for row in contents.documents:
        documents += row
    forward: list[Cell] = []
    for number, different in contents.forward:
        forward += [number, len(different), *different]

    segment = Segment(
        name=name,
        first=contents.documents[0].number,
        last=contents.documents[-1].number,
        documents=len(contents.documents),
        dead=0,
        words=len(contents.postings),
        postings=len(postings) // POSTING_CELLS,
        positions=len(positions),
        length=sum(row.length for row in contents.documents),
    )
    files = {
        "documents": documents,
        "forward": forward,
        "words": words,
        "blocks": blocks,
        "postings": postings,
        "positions": positions,
        "dead": [],
    }
    for part, cells in files.items():
        store.write(segment.file(part), cells)
    return segment


def remove_segment(store: Store, segment: Segment) -> None:
    """Remove the files of a segment."""
    for part in PARTS:
        store.remove(segment.file(part))


def read_documents(store: Store, segment: Segment) -> list[DocumentRow]:
    """The document table of a segment."""
    cells = store.read(segment.file("documents"))
    numbers = cast("list[int]", cells[0::DOCUMENT_CELLS])
    keys = cast("list[str]", cells[1::DOCUMENT_CELLS])
    lengths = cast("list[int]", cells[2::DOCUMENT_CELLS])
    return [DocumentRow(*row) for row in zip(numbers, keys, lengths, strict=True)]


def read_forward(store: Store, segment: Segment) -> list[tuple[int, list[str]]]:
    """For each document of a segment, its number and its different words."""
    cells = store.read(segment.file("forward"))
    entries = []
    at = 0
    while at < len(cells):
        number, size = cast("list[int]", cells[at : at + 2])
        entries.append((number, cast("list[str]", cells[at + 2 : at + 2 + size])))
        at += 2 + size
    return entries


def read_key(store: Store, segment: Segment, number: int) -> str:
    """The key of a document of a segment."""
    name = segment.file("documents")
    low, high = 0, segment.documents
    while low < high:
        middle = (low + high) // 2
        found = cast("int", store.read(name, middle * DOCUMENT_CELLS, middle * DOCUMENT_CELLS + 1)[0])
        if found == number:
            return str(store.read(name, middle * DOCUMENT_CELLS + 1, middle * DOCUMENT_CELLS + 2)[0])
        if found < number:
            low = middle + 1
        else:
            high = middle
    raise KeyError(number)


def read_dead(store: Store, segment: Segment) -> set[int]:
    """The numbers of the dead documents of a segment."""
    return set(cast("list[int]", store.read(segment.file("dead"))))


def write_dead(store: Store, segment: Segment, dead: set[int]) -> None:
    """Record which documents of a segment are dead."""
    store.replace(segment.file("dead"), sorted(dead))


def find_word(store: Store, segment: Segment, word: str) -> WordEntry | None:
    """The dictionary entry of a word, or ``None`` if no document of the segment contains it."""
    name = segment.file("words")
    low, high = 0, segment.words
    while low < high:
        middle = (low + high) // 2
        found = cast("str", store.read(name, middle * WORD_CELLS, middle * WORD_CELLS + 1)[0])
        if found == word:
            cells = store.read(name, middle * WORD_CELLS + 1, (middle + 1) * WORD_CELLS)
            return WordEntry(*cast("list[int]", cells))
        if found < word:
            low = middle + 1
        else:
            high = middle
    return None


def read_blocks(store: Store, segment: Segment, entry: WordEntry) -> list[Block]:
    """The directory of a word."""
    start = entry.first_block * BLOCK_CELLS
    stop = start + (entry.postings + BLOCK - 1) // BLOCK * BLOCK_CELLS
    cells = cast("list[int]", store.read(segment.file("blocks"), start, stop))
    return [Block(*cells[at : at + BLOCK_CELLS]) for at in range(0, len(cells), BLOCK_CELLS)]


def read_block(store: Store, segment: Segment, entry: WordEntry, block: int) -> list[Posting]:
    """The postings of one block of a word."""
    start = (entry.first_posting + block * BLOCK) * POSTING_CELLS
    stop = (entry.first_posting + min((block + 1) * BLOCK, entry.postings)) * POSTING_CELLS
    cells = cast("list[int]", store.read(segment.file("postings"), start, stop))
    return [Posting(*cells[at : at + POSTING_CELLS]) for at in range(0, len(cells), POSTING_CELLS)]


def read_postings(store: Store, segment: Segment, entry: WordEntry) -> list[Posting]:
    """All postings of a word, those of dead documents included."""
    start = entry.first_posting * POSTING_CELLS
    stop = start + entry.postings * POSTING_CELLS
    cells = cast("list[int]", store.read(segment.file("postings"), start, stop))
    return [Posting(*cells[at : at + POSTING_CELLS]) for at in range(0, len(cells), POSTING_CELLS)]


def read_positions(store: Store, segment: Segment, entry: WordEntry, postings: list[Posting]) -> list[list[int]]:
    """For each of the postings of a word, the positions of the word in that document."""
    stop = entry.first_position + sum(posting.times for posting in postings)
    cells = cast("list[int]", store.read(segment.file("positions"), entry.first_position, stop))
    positions = []
    at = 0
    for posting in postings:
        positions.append(cells[at : at + posting.times])
        at += posting.times
    return positions
