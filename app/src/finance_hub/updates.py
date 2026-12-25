"""In-app updates for the installed NOFACE.exe.

The launcher builds an :class:`UpdateService` around Velopack and hands it to the
hub, which exposes it at ``/api/update``. The service checks GitHub Releases when
NOFACE starts and again once a day while it stays open. A newer version is
reported as soon as it is found, with its download progress, so the hub can
say it is coming while the package (about 80 MB) downloads in the background;
once downloaded, the hub offers "Restart to update". A downloaded update also
installs when NOFACE closes normally.

The check only asks the public release feed which version is newest: nothing
from the workbooks or the journal is sent. Every failure (not installed,
offline, rate-limited) is kept as status text and never stops the hub.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

UPDATE_REPOSITORY = "https://github.com/benhma94/Personal-Budget-NoFace"
UPDATE_CHANNEL = "win-x64"  # must match --channel in scripts\build_windows.ps1
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
RESTART_DELAY_SECONDS = 0.5  # lets the HTTP reply reach the browser first

IDLE, CHECKING, DOWNLOADING, CURRENT, READY, ERROR = (
    "idle", "checking", "downloading", "current", "ready", "error",
)


def velopack_manager(repository: str = UPDATE_REPOSITORY, channel: str = UPDATE_CHANNEL) -> Any:
    """The Velopack UpdateManager for the installed app (Windows only)."""
    import velopack

    return velopack.UpdateManager(
        velopack.GithubSource(repository),
        velopack.UpdateOptions(
            AllowVersionDowngrade=False,
            MaximumDeltasBeforeFallback=-1,
            ExplicitChannel=channel,
        ),
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class UpdateService:
    """Checks for, downloads and applies NOFACE updates; safe to call from any thread."""

    def __init__(
        self,
        manager_factory: Callable[[], Any] = velopack_manager,
        *,
        repository: str = UPDATE_REPOSITORY,
        interval_seconds: float = CHECK_INTERVAL_SECONDS,
        log: Callable[[str], None] = print,
    ) -> None:
        self._manager_factory = manager_factory
        self._repository = repository
        self._interval = interval_seconds
        self._log = log
        self._lock = threading.Lock()
        self._manager: Any = None
        self._found: Any = None  # newest release found; may still be downloading
        self._update: Any = None  # the same release once fully downloaded
        self._progress: int | None = None
        self._state = IDLE
        self._error: str | None = None
        self._checked_at: str | None = None
        self._current_version: str | None = None
        self._restart_requested = False
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()

    # --------------------------------------------------------------- status --
    def status(self) -> dict:
        with self._lock:
            available = self._available_version()
            return {
                "enabled": True,
                "state": self._state,
                "current_version": self._current_version,
                "available_version": available,
                "release_url": f"{self._repository}/releases/tag/v{available}" if available else None,
                "progress": self._progress,
                "checked_at": self._checked_at,
                "error": self._error,
                "restarting": self._restart_requested,
            }

    def _available_version(self) -> str | None:
        if self._found is None:
            return None
        return str(self._found.TargetFullRelease.Version)

    def _on_progress(self, *args: Any) -> None:
        """Velopack's download callback, given the percent done; never raises."""
        try:
            value = max(0, min(100, int(args[0])))
        except (IndexError, TypeError, ValueError):
            return
        with self._lock:
            if self._state == DOWNLOADING:
                self._progress = value

    # --------------------------------------------------------------- checks --
    def start(self) -> None:
        """Check now, then again every interval until :meth:`stop`."""
        threading.Thread(target=self._loop, name="noface-updates", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.check_now(wait=True)
            if self._stop.wait(self._interval):
                return

    def check_now(self, *, wait: bool = False) -> dict:
        """Start a check unless one is running or an update is already downloaded."""
        with self._lock:
            busy = self._worker is not None and self._worker.is_alive()
            if not busy and self._state != READY and not self._restart_requested:
                self._state, self._error = CHECKING, None
                self._worker = threading.Thread(target=self._check, daemon=True)
                self._worker.start()
            worker = self._worker
        if wait and worker is not None:
            worker.join()
        return self.status()

    def _check(self) -> None:
        try:
            manager = self._manager or self._manager_factory()
            with self._lock:
                self._manager = manager
                if self._current_version is None:
                    self._current_version = str(manager.get_current_version())
            update = manager.check_for_updates()
            if update is None:
                self._finish(CURRENT)
                return
            with self._lock:
                self._found, self._state, self._progress = update, DOWNLOADING, 0
            manager.download_updates(update, progress_callback=self._on_progress)
            with self._lock:
                self._update, self._progress = update, 100
            self._finish(READY)
            self._log(f"NOFACE {update.TargetFullRelease.Version} downloaded; restart to install.")
        except Exception as error:  # noqa: BLE001 - updates must never stop the hub
            with self._lock:
                if self._update is None:  # a failed download is not offered
                    self._found, self._progress = None, None
            self._finish(ERROR, str(error) or type(error).__name__)
            self._log(f"Update check skipped: {error}")

    def _finish(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self._state, self._error, self._checked_at = state, error, _now_iso()

    # -------------------------------------------------------------- install --
    def request_restart(self, shutdown: Callable[[], None]) -> dict:
        """Close the hub so the downloaded update installs and NOFACE reopens."""
        with self._lock:
            if self._update is None:
                raise ValueError("No update has been downloaded yet")
            self._restart_requested = True

        def _later() -> None:
            time.sleep(RESTART_DELAY_SECONDS)
            shutdown()

        threading.Thread(target=_later, daemon=True).start()
        return self.status()

    def apply_on_exit(self, *, restart: bool = False) -> bool:
        """Hand a downloaded update to Velopack, which installs it once NOFACE exits.

        `restart` reopens NOFACE after installing even when no update restart was
        asked for (the Settings panel's "Save and restart"). Returns True when an
        update was handed over, so the caller must not reopen NOFACE itself.
        """
        self.stop()
        with self._lock:
            manager, update = self._manager, self._update
            restart = restart or self._restart_requested
        if update is None:
            return False
        try:
            manager.wait_exit_then_apply_updates(update, silent=True, restart=restart)
        except Exception as error:  # noqa: BLE001
            self._log(f"Update install skipped: {error}")
            return False
        return True
