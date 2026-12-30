"""The command line: a few measured demonstrations and a small tool to index and search files.

``top``, ``both``, ``replace`` and ``merge`` each build a made-up corpus, the same one on every
run, do one thing with it and report what that cost in cells. ``index`` and ``search`` work on
text files and keep the store in one file on disk.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from trawl.analysis import tokenize
from trawl.index import Index
from trawl.query import AllOf, AnyOf, Query, Term
from trawl.results import Hit
from trawl.store import Store

SHOWN = 3
FILLER = ("amber", "basin", "cedar", "delta", "ember", "fjord", "grove", "heron", "inlet", "jetty", "knoll", "larch")
RARE = 10
PER_SEGMENT = 200


def made_up_text(number: int, total: int) -> str:
    """The text of document ``number`` of a corpus of ``total`` documents.

    Most documents mention the river and the stone. The last tenth mentions them more often and
    is shorter, so that the best matches for them sit at the end. About ten mention a lantern.
    """
    late = number >= total - total // 10
    words = ["river"] * (4 + number % 3 if late else 1)
    if number % 4:
        words += ["stone"] * (3 if late else 1)
    if number % max(1, total // RARE) == 5:
        words.append("lantern")
    fill = 3 if late else 8 + number % 9
    words += [FILLER[(number * 7 + step * step) % len(FILLER)] for step in range(fill)]
    words += [f"item{number}", f"shelf{number}"]
    return " ".join(words)


def build_corpus(store: Store, documents: int, segment_size: int) -> Index:
    """An index of made-up documents, committed every ``segment_size`` documents."""
    index = Index.create(store)
    for number in range(documents):
        index.add(f"doc-{number}", made_up_text(number, documents))
        if (number + 1) % segment_size == 0:
            index.commit()
    index.commit()
    return index


def _report(index: Index, hits: list[Hit], cells: int) -> None:
    print(f"documents: {len(index)} in {len(index.segments)} segment(s)")
    for hit in hits[:SHOWN]:
        print(f"  {hit.key}  score {hit.score}")
    print(f"cells read: {cells}")


def _measured_search(documents: int, query: Query) -> None:
    store = Store()
    index = build_corpus(store, documents, max(1, documents // 4))
    store.meter.reset()
    hits = index.search(query, k=10)
    _report(index, hits, store.meter.read)


def run_top(arguments: argparse.Namespace) -> None:
    """The ten best documents for either of two common words."""
    _measured_search(arguments.documents, AnyOf(Term("river"), Term("stone")))


def run_both(arguments: argparse.Namespace) -> None:
    """The documents with a rare word and a common one."""
    _measured_search(arguments.documents, AllOf(Term("lantern"), Term("river")))


def run_replace(arguments: argparse.Namespace) -> None:
    """Replace one document and commit."""
    store = Store()
    index = build_corpus(store, arguments.documents, max(1, arguments.documents // 4))
    index.add("doc-0", "river stone lantern")
    store.meter.reset()
    index.commit()
    cells, total = store.meter.read, store.meter.total
    _report(index, index.search(Term("lantern")), cells)
    print(f"commit total: {total}")


def run_merge(arguments: argparse.Namespace) -> None:
    """Merge all segments of an index."""
    store = Store()
    index = build_corpus(store, arguments.segments * PER_SEGMENT, PER_SEGMENT)
    store.meter.reset()
    index.merge()
    cells, total = store.meter.read, store.meter.total
    _report(index, index.search(Term("lantern")), cells)
    print(f"merge total: {total}")


def run_index(arguments: argparse.Namespace) -> None:
    """Add text files to the index kept at a path, creating it if needed."""
    path = Path(arguments.path)
    if path.exists():
        store = Store.load(path)
        index = Index.open(store)
    else:
        store = Store()
        index = Index.create(store)
    for name in arguments.files:
        index.add(Path(name).name, Path(name).read_text(encoding="utf-8"))
    index.commit()
    store.save(path)
    print(f"documents: {len(index)}")


def run_search(arguments: argparse.Namespace) -> None:
    """Search the index kept at a path for documents with all of some words."""
    words = tokenize(" ".join(arguments.words))
    if not words:
        raise ValueError("there is no word to search for")
    index = Index.open(Store.load(arguments.path))
    query = AllOf(*(Term(word) for word in words))
    print(f"matches: {index.count(query)}")
    for hit in index.search(query):
        print(f"  {hit.key}  score {hit.score}")


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m trawl", description="A small full-text search engine.")
    commands = parser.add_subparsers(dest="command", required=True)

    for name, run in (("top", run_top), ("both", run_both), ("replace", run_replace)):
        command = commands.add_parser(name, help=run.__doc__)
        command.add_argument("--documents", type=_positive, default=2000, help="size of the made-up corpus")
        command.set_defaults(run=run)

    command = commands.add_parser("merge", help=run_merge.__doc__)
    command.add_argument("--segments", type=_positive, default=12, help="segments of the made-up corpus")
    command.set_defaults(run=run_merge)

    command = commands.add_parser("index", help=run_index.__doc__)
    command.add_argument("path", help="file that holds the store")
    command.add_argument("files", nargs="+", help="text files, each a document with its file name as key")
    command.set_defaults(run=run_index)

    command = commands.add_parser("search", help=run_search.__doc__)
    command.add_argument("path", help="file that holds the store")
    command.add_argument("words", nargs="+", help="words that a document has to contain")
    command.set_defaults(run=run_search)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return the exit status."""
    arguments = _parser().parse_args(argv)
    try:
        arguments.run(arguments)
    except (OSError, LookupError, ValueError) as error:
        print(f"trawl: {error}", file=sys.stderr)
        return 1
    return 0
