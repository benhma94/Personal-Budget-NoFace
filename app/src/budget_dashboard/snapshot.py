"""One shared read of the budget workbook per version of the file.

The Report payload, the Budget-plan source, the Ledger account list and the
month-close balances all read the same sheets of the same workbook. Each
used to open it with openpyxl on its own, so one Journal post followed by
both views parsed the whole file several times over.

``load_snapshot`` parses the Journal, Budget and Ledger sheets once per
version of the file (its path, modification time and size) and hands every
reader the same cell values. The snapshot is read-only: rows are tuples, and
it offers only the slice of the openpyxl read-only API those readers use
(``sheetnames``, ``wb[name]``, ``iter_rows(..., values_only=True)``, and a
no-op ``close``).

Code that must see the file as it is on disk right now, such as the check
that a write landed, keeps calling openpyxl directly.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterator

from openpyxl import load_workbook

SNAPSHOT_SHEETS = ("Journal", "Budget", "Ledger")
_MAX_FILES = 4  # the hub uses one budget workbook; tests use many

_lock = threading.Lock()
_snapshots: OrderedDict[str, tuple[tuple[int, int], "WorkbookSnapshot"]] = OrderedDict()


class SheetSnapshot:
    """Every row of one sheet as a tuple of cell values, row 1 first."""

    def __init__(self, rows: list[tuple[Any, ...]]):
        self._rows = rows

    def iter_rows(
        self,
        min_row: int = 1,
        max_row: int | None = None,
        min_col: int = 1,
        max_col: int | None = None,
        values_only: bool = True,
    ) -> Iterator[tuple[Any, ...]]:
        if not values_only:
            raise ValueError("a workbook snapshot holds values only")
        stop = len(self._rows) if max_row is None else min(max_row, len(self._rows))
        for row in self._rows[min_row - 1:stop]:
            cells = row[min_col - 1:max_col]
            if max_col is not None:
                width = max_col - min_col + 1
                if len(cells) < width:
                    cells = cells + (None,) * (width - len(cells))
            yield cells


class WorkbookSnapshot:
    def __init__(self, sheets: dict[str, SheetSnapshot]):
        self._sheets = sheets
        self.sheetnames = list(sheets)

    def __getitem__(self, name: str) -> SheetSnapshot:
        return self._sheets[name]

    def close(self) -> None:
        """Nothing to release; kept so readers can treat it like a workbook."""


def _version(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def _read(path: Path) -> WorkbookSnapshot:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = {
            name: SheetSnapshot(list(workbook[name].iter_rows(values_only=True)))
            for name in workbook.sheetnames
            if name in SNAPSHOT_SHEETS
        }
    finally:
        workbook.close()
    return WorkbookSnapshot(sheets)


def load_snapshot(workbook_path: str | Path) -> WorkbookSnapshot:
    """The Journal, Budget and Ledger sheets of this version of the file."""
    path = Path(workbook_path)
    key = str(path.resolve())
    with _lock:
        version = _version(path)
        cached = _snapshots.get(key)
        if cached is not None and cached[0] == version:
            _snapshots.move_to_end(key)
            return cached[1]
        snapshot = _read(path)
        # The file may have changed while it was read; keep it only if not.
        if _version(path) == version:
            _snapshots[key] = (version, snapshot)
            _snapshots.move_to_end(key)
            while len(_snapshots) > _MAX_FILES:
                _snapshots.popitem(last=False)
        return snapshot


def invalidate_snapshot(workbook_path: str | Path | None = None) -> None:
    """Forget the shared read of one workbook, or of all of them."""
    with _lock:
        if workbook_path is None:
            _snapshots.clear()
        else:
            _snapshots.pop(str(Path(workbook_path).resolve()), None)
