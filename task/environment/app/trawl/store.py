"""The storage that an index lives in, and the meter that counts what is read and written.

A store holds named files. A file is a sequence of cells; a cell is one whole number or one
short string. Every read and write is counted by ``store.meter``, so that the cost of an
operation is a reproducible number that depends neither on the machine nor on its load.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

Cell = int | str

CALL = 8  # cells that every read or write costs on top of those it transfers
MAX_NUMBER = 2**40
MAX_STRING = 64


class Meter:
    """Cells read from and written to a store since the last ``reset``."""

    def __init__(self) -> None:
        self.read = 0
        self.written = 0

    @property
    def total(self) -> int:
        return self.read + self.written

    def reset(self) -> None:
        self.read = 0
        self.written = 0


class Store:
    """Named files of cells, kept in memory; ``save`` and ``load`` move them to and from disk."""

    def __init__(self) -> None:
        self.meter = Meter()
        self._files: dict[str, tuple[Cell, ...]] = {}

    def write(self, name: str, cells: Iterable[Cell]) -> None:
        """Create a file. Files cannot be changed, only replaced or removed."""
        if name in self._files:
            raise FileExistsError(name)
        self.replace(name, cells)

    def replace(self, name: str, cells: Iterable[Cell]) -> None:
        """Create a file, or put a new one in the place of an old one, in one step."""
        content = tuple(cells)
        if not 0 < len(name) <= MAX_STRING:
            raise ValueError(f"bad file name {name!r}")
        for cell in content:
            if type(cell) is int:
                if not 0 <= cell < MAX_NUMBER:
                    raise ValueError(f"number out of range: {cell}")
            elif type(cell) is not str or len(cell) > MAX_STRING:
                raise ValueError(f"not a cell: {cell!r:.80}")
        self.meter.written += CALL + len(content)
        self._files[name] = content

    def read(self, name: str, start: int = 0, stop: int | None = None) -> list[Cell]:
        """The cells ``start`` to ``stop`` (not included) of a file, by default all of them."""
        content = self._content(name)
        end = len(content) if stop is None else stop
        if not 0 <= start <= end <= len(content):
            raise ValueError(f"{name}: no cells {start} to {end}, the file has {len(content)}")
        self.meter.read += CALL + end - start
        return list(content[start:end])

    def size(self, name: str) -> int:
        """The number of cells of a file. Costs nothing."""
        return len(self._content(name))

    def remove(self, name: str) -> None:
        """Remove a file. Costs nothing."""
        self._content(name)
        del self._files[name]

    def names(self) -> list[str]:
        """The names of all files, sorted. Costs nothing."""
        return sorted(self._files)

    def copy(self) -> Store:
        """A separate store with the same files and a meter of its own. Costs nothing."""
        other = Store()
        other._files = dict(self._files)
        return other

    def save(self, path: str | Path) -> None:
        """Write all files to one JSON file on disk. Costs nothing."""
        text = json.dumps(self._files, ensure_ascii=False, separators=(",", ":"))
        Path(path).write_text(text, encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> Store:
        """Read what ``save`` has written. Costs nothing."""
        store = cls()
        files = json.loads(Path(path).read_text(encoding="utf-8"))
        store._files = {name: tuple(cells) for name, cells in files.items()}
        return store

    def _content(self, name: str) -> tuple[Cell, ...]:
        try:
            return self._files[name]
        except KeyError:
            raise FileNotFoundError(name) from None
