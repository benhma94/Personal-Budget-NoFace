from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from finance_hub import updates
from finance_hub.idle_monitor import IdleMonitor
from finance_hub.portfolio_api import PortfolioRefreshJob
from finance_hub.server import make_handler
from finance_hub.updates import UpdateService

from .http_server_fixture import request_json, serve


class FakeManager:
    def __init__(self, newer: str | None = None, error: Exception | None = None) -> None:
        self.newer, self.error = newer, error
        self.checks = 0
        self.downloaded = []
        self.applied = []

    def get_current_version(self) -> str:
        return "0.1.15"

    def check_for_updates(self):
        self.checks += 1
        if self.error is not None:
            raise self.error
        if self.newer is None:
            return None
        return SimpleNamespace(TargetFullRelease=SimpleNamespace(Version=self.newer))

    def download_updates(self, update, progress_callback=None) -> None:
        self.downloaded.append(update)

    def wait_exit_then_apply_updates(self, update, silent=False, restart=True) -> None:
        self.applied.append((update.TargetFullRelease.Version, silent, restart))


def _service(manager: FakeManager) -> UpdateService:
    return UpdateService(lambda: manager, log=lambda _message: None)


def test_up_to_date_reports_current_version():
    service = _service(FakeManager())
    status = service.check_now(wait=True)
    assert status["state"] == "current"
    assert status["current_version"] == "0.1.15"
    assert status["available_version"] is None
    assert status["checked_at"]


def test_newer_version_is_downloaded_and_offered():
    manager = FakeManager(newer="0.1.16")
    service = _service(manager)
    status = service.check_now(wait=True)
    assert status["state"] == "ready"
    assert status["available_version"] == "0.1.16"
    assert status["release_url"].endswith("/releases/tag/v0.1.16")
    assert len(manager.downloaded) == 1
    # Once downloaded, another check doesn't fetch it again.
    assert service.check_now(wait=True)["state"] == "ready"
    assert manager.checks == 1


class SlowDownloadManager(FakeManager):
    """A newer release whose download takes a while, like the real ~80 MB package."""

    def __init__(self, newer: str) -> None:
        super().__init__(newer=newer)
        self.started = threading.Event()
        self.release = threading.Event()

    def download_updates(self, update, progress_callback=None) -> None:
        self.started.set()
        if progress_callback is not None:
            progress_callback(42)
        assert self.release.wait(5)
        self.downloaded.append(update)


def test_newer_version_is_offered_while_it_downloads():
    # The hub used to say nothing about a newer release until the whole package
    # had downloaded, so NOFACE opened with no prompt and a short session never
    # offered the update at all.
    manager = SlowDownloadManager(newer="0.1.21")
    service = _service(manager)
    service.check_now()
    assert manager.started.wait(5)
    status = service.status()
    assert status["state"] == "downloading"
    assert status["available_version"] == "0.1.21"
    assert status["release_url"].endswith("/releases/tag/v0.1.21")
    assert status["progress"] == 42
    # It can't be installed until the download finishes.
    with pytest.raises(ValueError):
        service.request_restart(lambda: None)
    assert service.apply_on_exit() is False
    manager.release.set()
    service._worker.join(5)
    status = service.status()
    assert status["state"] == "ready"
    assert status["available_version"] == "0.1.21"
    assert status["progress"] == 100


def test_failed_download_is_not_offered():
    class BrokenDownload(FakeManager):
        def download_updates(self, update, progress_callback=None) -> None:
            raise OSError("connection reset")

    service = _service(BrokenDownload(newer="0.1.21"))
    status = service.check_now(wait=True)
    assert status["state"] == "error"
    assert status["available_version"] is None
    assert service.apply_on_exit() is False


def test_failed_check_is_reported_not_raised():
    service = _service(FakeManager(error=OSError("offline")))
    status = service.check_now(wait=True)
    assert status["state"] == "error"
    assert status["error"] == "offline"


def test_failure_building_the_manager_is_reported():
    def broken():
        raise ImportError("velopack is not installed")

    status = UpdateService(broken, log=lambda _m: None).check_now(wait=True)
    assert status["state"] == "error"
    assert "velopack" in status["error"]


def test_close_without_restart_installs_silently_without_reopening():
    manager = FakeManager(newer="0.1.16")
    service = _service(manager)
    service.check_now(wait=True)
    service.apply_on_exit()
    assert manager.applied == [("0.1.16", True, False)]


def test_settings_restart_reopens_after_installing_a_downloaded_update():
    manager = FakeManager(newer="0.1.16")
    service = _service(manager)
    service.check_now(wait=True)
    assert service.apply_on_exit(restart=True) is True
    assert manager.applied == [("0.1.16", True, True)]


def test_settings_restart_without_a_download_is_left_to_the_launcher():
    service = _service(FakeManager())
    service.check_now(wait=True)
    assert service.apply_on_exit(restart=True) is False


def test_nothing_downloaded_means_nothing_applied():
    manager = FakeManager()
    service = _service(manager)
    service.apply_on_exit()
    service.check_now(wait=True)
    service.apply_on_exit()
    assert manager.applied == []


def test_restart_needs_a_download():
    service = _service(FakeManager())
    service.check_now(wait=True)
    with pytest.raises(ValueError):
        service.request_restart(lambda: None)


def test_restart_shuts_the_hub_down_then_reopens_after_install(monkeypatch):
    monkeypatch.setattr(updates, "RESTART_DELAY_SECONDS", 0)
    manager = FakeManager(newer="0.1.16")
    service = _service(manager)
    service.check_now(wait=True)
    stopped = threading.Event()
    status = service.request_restart(stopped.set)
    assert status["restarting"] is True
    assert stopped.wait(2)
    # No more checks start once a restart is under way.
    assert service.check_now()["state"] == "ready"
    service.apply_on_exit()
    assert manager.applied == [("0.1.16", True, True)]


def test_periodic_checks_repeat_until_stopped():
    manager = FakeManager()
    service = UpdateService(lambda: manager, interval_seconds=0.01, log=lambda _m: None)
    service.start()
    deadline = threading.Event()
    for _ in range(200):
        if manager.checks >= 3:
            break
        deadline.wait(0.01)
    service.stop()
    assert manager.checks >= 3


# ------------------------------------------------------------- HTTP routes --
class FakeUpdater:
    def __init__(self) -> None:
        self.shutdown = None

    def status(self) -> dict:
        return {"enabled": True, "state": "ready", "available_version": "0.1.16"}

    def check_now(self) -> dict:
        return {"enabled": True, "state": "checking"}

    def request_restart(self, shutdown) -> dict:
        self.shutdown = shutdown
        return {"enabled": True, "state": "ready", "restarting": True}


def _handler(tmp_path, updater):
    payload = tmp_path / "portfolio_payload.json"
    return make_handler(
        object(), object(), PortfolioRefreshJob(tmp_path / "portfolio.xlsx", payload),
        payload, IdleMonitor(timeout_seconds=60), tmp_path / "Personal Budget.xlsx",
        updater=updater,
    )


def test_dev_run_reports_updates_disabled(tmp_path):
    with serve(_handler(tmp_path, None)) as base:
        assert request_json(base, "GET", "/api/update") == (200, {"enabled": False})
        assert request_json(base, "POST", "/api/update/check") == (200, {"enabled": False})
        status, body = request_json(base, "POST", "/api/update/restart")
        assert status == 400 and "installed app" in body["error"]


def test_update_routes_reach_the_updater(tmp_path):
    updater = FakeUpdater()
    with serve(_handler(tmp_path, updater)) as base:
        assert request_json(base, "GET", "/api/update")[1]["available_version"] == "0.1.16"
        assert request_json(base, "POST", "/api/update/check")[1]["state"] == "checking"
        status, body = request_json(base, "POST", "/api/update/restart")
        assert status == 200 and body["restarting"] is True
        assert callable(updater.shutdown)


# ------------------------------------------------------------- hub banner --
_HUB_JS = Path(__file__).parent.parent / "src" / "finance_hub" / "assets" / "hub.js"
_BANNER_HARNESS = Path(__file__).parent / "js" / "update_banner.js"


def _banner(statuses: list[dict]) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    run = subprocess.run(
        [node, str(_BANNER_HARNESS), str(_HUB_JS)],
        input=json.dumps(statuses), capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(run.stdout)


def test_banner_announces_a_newer_version_while_it_downloads():
    release = "https://github.com/benhma94/Personal-Budget-NoFace/releases/tag/v0.1.21"
    seen = _banner([
        {"enabled": True, "state": "idle", "current_version": "0.1.20"},
        {"enabled": True, "state": "downloading", "current_version": "0.1.20",
         "available_version": "0.1.21", "progress": 42, "release_url": release},
        {"enabled": True, "state": "ready", "current_version": "0.1.20",
         "available_version": "0.1.21", "progress": 100, "release_url": release},
    ])
    idle, downloading, ready = seen
    # Before the first check starts, the page looks again within seconds,
    # not after the ten-minute idle poll.
    assert idle["banner"] is False and idle["next_poll_ms"] == 2000
    assert downloading["banner"] is True
    assert downloading["title"] == "NOFACE 0.1.21 is available."
    assert "42%" in downloading["detail"]
    assert downloading["restart"] is False
    assert downloading["foot"] == "Downloading NOFACE 0.1.21 (42%)\u2026"
    assert ready["banner"] is True and ready["restart"] is True
    assert ready["title"] == "NOFACE 0.1.21 is ready."


def test_banner_stays_hidden_when_up_to_date():
    seen = _banner([{"enabled": True, "state": "current", "current_version": "0.1.21",
                     "checked_at": "2026-12-25T22:00:00+00:00"}])
    assert seen[0]["banner"] is False
