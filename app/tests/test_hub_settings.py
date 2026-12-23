from __future__ import annotations

import json
import threading

import pytest

from finance_hub import settings as settings_module
from finance_hub.idle_monitor import IdleMonitor
from finance_hub.portfolio_api import PortfolioRefreshJob
from finance_hub.server import make_handler
from finance_hub.settings import DataFolderService, app_version

from .http_server_fixture import request_json, serve

WORKBOOK = "Personal Budget.xlsx"


def _service(current, *, choose=None):
    saved, seeded = [], []

    def seed(folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / WORKBOOK).write_bytes(b"example")
        seeded.append(folder)
        return [WORKBOOK]

    service = DataFolderService(current, save=saved.append, seed=seed, choose=choose)
    return service, saved, seeded


def _folder_with_workbook(path):
    path.mkdir(parents=True, exist_ok=True)
    (path / WORKBOOK).write_bytes(b"x")
    return path


# ------------------------------------------------------------- version --
def test_version_comes_from_the_package_metadata():
    assert app_version() and app_version().count(".") == 2


def test_version_falls_back_to_the_updater(monkeypatch):
    def missing(_name):
        raise settings_module.PackageNotFoundError

    class Updater:
        def status(self):
            return {"current_version": "9.9.9"}

    monkeypatch.setattr(settings_module, "dist_version", missing)
    assert app_version(Updater()) == "9.9.9"
    assert app_version() is None


# ------------------------------------------------------------ service --
def test_check_reports_whether_the_workbook_is_there(tmp_path):
    current = _folder_with_workbook(tmp_path / "now")
    other = _folder_with_workbook(tmp_path / "other")
    service, _, _ = _service(current)
    assert service.check(str(other)) == {
        "folder": str(other), "exists": True, "has_workbook": True, "is_current": False,
    }
    assert service.check(str(current))["is_current"] is True
    empty = service.check(str(tmp_path / "missing"))
    assert empty["exists"] is False and empty["has_workbook"] is False


@pytest.mark.parametrize("raw", ["", "   ", None, 5, "relative/folder"])
def test_check_needs_a_full_path(tmp_path, raw):
    service, _, _ = _service(tmp_path)
    with pytest.raises(ValueError):
        service.check(raw)


def test_save_remembers_a_folder_that_holds_the_workbook(tmp_path):
    current = _folder_with_workbook(tmp_path / "now")
    other = _folder_with_workbook(tmp_path / "other")
    service, saved, seeded = _service(current)
    result = service.save(f'"{other}"')  # pasted "Copy as path" keeps its quotes
    assert saved == [other] and seeded == []
    assert result["next_folder"] == str(other) and result["has_workbook"] is True


def test_save_refuses_a_folder_without_the_workbook_unless_examples_are_asked(tmp_path):
    service, saved, seeded = _service(_folder_with_workbook(tmp_path / "now"))
    target = tmp_path / "new"
    with pytest.raises(ValueError, match="isn't in"):
        service.save(str(target))
    assert saved == [] and seeded == []
    result = service.save(str(target), use_examples=True)
    assert seeded == [target] and saved == [target]
    assert result["seeded"] == [WORKBOOK]


def test_save_refuses_a_file(tmp_path):
    service, saved, _ = _service(tmp_path)
    file = tmp_path / "notes.txt"
    file.write_text("x")
    with pytest.raises(ValueError, match="is a file"):
        service.save(str(file), use_examples=True)
    assert saved == []


def test_restart_needs_a_different_saved_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_module, "RESTART_DELAY_SECONDS", 0)
    current = _folder_with_workbook(tmp_path / "now")
    service, _, _ = _service(current)
    with pytest.raises(ValueError):
        service.request_restart(lambda: None)
    service.save(str(current))
    with pytest.raises(ValueError):
        service.request_restart(lambda: None)
    service.save(str(_folder_with_workbook(tmp_path / "other")))
    stopped = threading.Event()
    assert service.request_restart(stopped.set)["restarting"] is True
    assert stopped.wait(2)
    assert service.restart_requested is True


def test_browse_uses_the_picker_when_there_is_one(tmp_path):
    other = _folder_with_workbook(tmp_path / "other")
    service, _, _ = _service(tmp_path, choose=lambda _title: other)
    assert service.browse()["folder"] == str(other)
    cancelled, _, _ = _service(tmp_path, choose=lambda _title: None)
    assert cancelled.browse() == {"folder": None}
    no_picker, _, _ = _service(tmp_path)
    assert no_picker.status()["can_browse"] is False
    with pytest.raises(ValueError):
        no_picker.browse()


# ------------------------------------------------------------- routes --
def _handler(tmp_path, data_settings=None):
    payload = tmp_path / "portfolio_payload.json"
    return make_handler(
        object(), object(), PortfolioRefreshJob(tmp_path / "portfolio.xlsx", payload),
        payload, IdleMonitor(timeout_seconds=60), tmp_path / WORKBOOK,
        data_settings=data_settings, db_path=tmp_path / "journal_entry.sqlite",
    )


def test_dev_run_shows_the_paths_read_only(tmp_path, monkeypatch):
    monkeypatch.delenv("NOFACE_HOME", raising=False)
    (tmp_path / WORKBOOK).write_bytes(b"x")
    with serve(_handler(tmp_path)) as base:
        status, body = request_json(base, "GET", "/api/settings")
        assert status == 200
        assert body["version"] == app_version()
        data = body["data"]
        assert data["folder"] == str(tmp_path)
        assert data["editable"] is False and "command line" in data["locked_reason"]
        files = {f["label"]: f for f in data["files"]}
        assert files["Budget workbook"]["exists"] is True
        assert files["Journal database"]["exists"] is False
        assert set(files) == {"Budget workbook", "Portfolio workbook", "Journal database", "Portfolio cache"}
        for path in ("/api/settings/data-folder", "/api/settings/data-folder/check",
                     "/api/settings/data-folder/browse", "/api/settings/restart"):
            status, body = request_json(base, "POST", path, {"folder": str(tmp_path)})
            assert status == 400 and "installed app" in body["error"]


def test_installed_app_can_check_save_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_module, "RESTART_DELAY_SECONDS", 0)
    current = _folder_with_workbook(tmp_path)
    service, saved, _ = _service(current)
    other = _folder_with_workbook(tmp_path / "other")
    with serve(_handler(tmp_path, service)) as base:
        data = request_json(base, "GET", "/api/settings")[1]["data"]
        assert data["editable"] is True and data["next_folder"] is None
        checked = request_json(base, "POST", "/api/settings/data-folder/check", {"folder": str(other)})
        assert checked == (200, {"folder": str(other), "exists": True, "has_workbook": True, "is_current": False})
        status, body = request_json(base, "POST", "/api/settings/data-folder", {"folder": "relative"})
        assert status == 400
        status, body = request_json(base, "POST", "/api/settings/data-folder", {"folder": str(other)})
        assert status == 200 and saved == [other]
        assert request_json(base, "GET", "/api/settings")[1]["data"]["next_folder"] == str(other)
        status, body = request_json(base, "POST", "/api/settings/restart")
        assert status == 200 and body["restarting"] is True
    assert service.restart_requested is True


def test_use_examples_must_be_a_real_true(tmp_path):
    service, saved, seeded = _service(_folder_with_workbook(tmp_path))
    with serve(_handler(tmp_path, service)) as base:
        status, _ = request_json(base, "POST", "/api/settings/data-folder",
                                 {"folder": str(tmp_path / "new"), "use_examples": "yes"})
        assert status == 400 and seeded == []


# ----------------------------------------------------------- launcher --
def test_launcher_saves_the_folder_for_the_next_start(tmp_path, monkeypatch):
    from .test_hub_cli import launch

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"other": 1}), encoding="utf-8")
    monkeypatch.setattr(launch, "load_settings", lambda: json.loads(path.read_text()))
    monkeypatch.setattr(launch, "save_settings", lambda settings: path.write_text(json.dumps(settings)))
    launch.save_data_dir(tmp_path / "Finance")
    assert json.loads(path.read_text()) == {"other": 1, "data_dir": str(tmp_path / "Finance")}


def test_launcher_gives_no_folder_controls_when_noface_home_pins_it(tmp_path, monkeypatch):
    from .test_hub_cli import launch

    monkeypatch.setenv("NOFACE_HOME", str(tmp_path))
    assert launch.data_folder_service(tmp_path) is None
    monkeypatch.delenv("NOFACE_HOME")
    service = launch.data_folder_service(tmp_path)
    assert isinstance(service, DataFolderService) and service.status()["can_browse"] is True


# ------------------------------------------------- foreign-site requests --
def _raw(base, method, path, headers):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(base + path, data=b"{}" if method == "POST" else None,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_another_site_cannot_post_to_the_hub(tmp_path):
    service, saved, _ = _service(_folder_with_workbook(tmp_path))
    with serve(_handler(tmp_path, service)) as base:
        host = base.split("//", 1)[1]
        evil = {"Origin": "https://example.com", "Content-Type": "text/plain"}
        assert _raw(base, "POST", "/api/settings/data-folder", evil) == 403
        assert _raw(base, "POST", "/api/settings/restart", evil) == 403
        assert _raw(base, "DELETE", "/api/scenarios/x", evil) == 403
        assert saved == [] and service.restart_requested is False
        # The hub's own page sends its own origin.
        own = {"Origin": f"http://{host}", "Content-Type": "application/json"}
        assert _raw(base, "POST", "/api/settings/data-folder/check", own) == 400  # no folder: handled, not refused


def test_dns_rebinding_hosts_are_refused(tmp_path):
    with serve(_handler(tmp_path)) as base:
        port = base.rsplit(":", 1)[1]
        assert _raw(base, "GET", "/api/settings", {"Host": f"evil.example:{port}"}) == 403
        assert _raw(base, "GET", "/api/settings", {"Host": f"localhost:{port}"}) == 200


def test_local_request_rules():
    from finance_hub.server import is_local_request

    assert is_local_request({"Host": "127.0.0.1:8765"}, write=True)
    assert is_local_request({"Host": "[::1]:8765", "Origin": "http://[::1]:8765"}, write=True)
    assert not is_local_request({}, write=False)
    assert not is_local_request({"Host": "127.0.0.1:8765", "Origin": "null"}, write=True)
    assert not is_local_request({"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:9999"}, write=True)
    assert is_local_request({"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:9999"}, write=False)
