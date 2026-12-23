"""The hub's Settings panel: the app version and where the data is loaded from.

The installed NOFACE.exe hands the hub a :class:`DataFolderService` built by
the launcher, so the panel can point the app at another data folder. The choice
is saved in the launcher's settings file and used from the next start, because
the journal store, caches and cross-PC lock are all opened at start. The panel
offers "Save and restart" for that. Dev runs (``finance-hub --workbook ...``)
get no service: the panel then shows the paths read-only.
"""
from __future__ import annotations

import threading
import time
from importlib.metadata import PackageNotFoundError, version as dist_version
from pathlib import Path
from typing import Any, Callable

DISTRIBUTION = "portfolio-tracker"  # [project] name in pyproject.toml
RESTART_DELAY_SECONDS = 0.5  # lets the HTTP reply reach the browser first
WORKBOOK = "Personal Budget.xlsx"


def app_version(updater: Any = None) -> str | None:
    """The running NOFACE version: package metadata, else what Velopack reports."""
    try:
        return dist_version(DISTRIBUTION)
    except PackageNotFoundError:
        pass
    if updater is not None:
        try:
            return updater.status().get("current_version")
        except Exception:  # noqa: BLE001 - the version line must never break Settings
            return None
    return None


def describe_files(files: list[tuple[str, Path]]) -> list[dict]:
    return [{"label": label, "path": str(path), "exists": path.exists()} for label, path in files]


class DataFolderService:
    """Checks, saves and switches to another data folder; safe from any thread.

    `save` stores the folder for the next start, `seed` copies the example
    workbooks into a folder that has none, and `choose` (optional) opens the
    Windows folder picker and returns the picked folder or None.
    """

    def __init__(
        self,
        current: Path,
        *,
        save: Callable[[Path], None],
        seed: Callable[[Path], list[str]],
        choose: Callable[[str], Path | None] | None = None,
        workbook_name: str = WORKBOOK,
    ) -> None:
        self.current = Path(current)
        self._save = save
        self._seed = seed
        self._choose = choose
        self._workbook = workbook_name
        self._lock = threading.Lock()
        self._next: Path | None = None
        self.restart_requested = False

    # --------------------------------------------------------------- status --
    def status(self) -> dict:
        with self._lock:
            pending = self._next if self._next is not None and self._next != self.current else None
            return {
                "editable": True,
                "can_browse": self._choose is not None,
                "workbook_name": self._workbook,
                "next_folder": str(pending) if pending else None,
                "restarting": self.restart_requested,
            }

    def check(self, raw: object) -> dict:
        """What is in `raw`: whether it exists and holds the budget workbook."""
        folder = self._folder(raw)
        return {
            "folder": str(folder),
            "exists": folder.is_dir(),
            "has_workbook": (folder / self._workbook).is_file(),
            "is_current": folder == self.current,
        }

    def browse(self) -> dict:
        if self._choose is None:
            raise ValueError("The folder picker is only available in the installed app")
        picked = self._choose(f"Choose the folder that holds {self._workbook}")
        return {"folder": None} if picked is None else self.check(str(picked))

    # ----------------------------------------------------------------- save --
    def save(self, raw: object, *, use_examples: bool = False) -> dict:
        """Remember `raw` for the next start, seeding the examples when asked."""
        folder = self._folder(raw)
        if folder.exists() and not folder.is_dir():
            raise ValueError(f"{folder} is a file, not a folder")
        seeded: list[str] = []
        if not (folder / self._workbook).is_file():
            if not use_examples:
                raise ValueError(
                    f"{self._workbook} isn't in {folder}. "
                    "Choose another folder, or start there with the example workbooks."
                )
            seeded = self._seed(folder)
        self._save(folder)
        with self._lock:
            self._next = folder
        return {**self.check(str(folder)), "seeded": seeded, **self.status()}

    def request_restart(self, shutdown: Callable[[], None]) -> dict:
        """Close the hub; the launcher reopens NOFACE on the saved folder."""
        with self._lock:
            if self._next is None or self._next == self.current:
                raise ValueError("Save a different data folder first")
            self.restart_requested = True

        def _later() -> None:
            time.sleep(RESTART_DELAY_SECONDS)
            shutdown()

        threading.Thread(target=_later, daemon=True).start()
        return self.status()

    # -------------------------------------------------------------- helpers --
    @staticmethod
    def _folder(raw: object) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("folder is required")
        text = raw.strip().strip('"')
        folder = Path(text).expanduser()
        if not folder.is_absolute():
            raise ValueError("Enter the full path of the folder, for example D:\\Finance")
        return folder
