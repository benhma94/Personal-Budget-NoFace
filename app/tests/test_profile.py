from __future__ import annotations

import json

import pytest

from budget_dashboard.profile import DEFAULT_PROFILE, add_account, load_profile


def test_local_profile_can_replace_account_names(tmp_path):
    profile = json.loads(json.dumps(DEFAULT_PROFILE))
    profile["asset_accounts"][4] = "Custom Brokerage"
    profile["month_close"]["investment"]["account"] = "Custom Brokerage"
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")

    loaded = load_profile(path)

    assert "Custom Brokerage" in loaded["asset_accounts"]
    assert loaded["month_close"]["investment"]["account"] == "Custom Brokerage"


def test_explicit_profile_path_must_exist(tmp_path):
    with pytest.raises(FileNotFoundError, match="Profile not found"):
        load_profile(tmp_path / "missing.json")


def test_month_close_account_must_be_an_asset(tmp_path):
    profile = json.loads(json.dumps(DEFAULT_PROFILE))
    profile["month_close"]["transit"]["account"] = "Unlisted Account"
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(profile), encoding="utf-8")

    with pytest.raises(ValueError, match="not an asset account"):
        load_profile(path)


def test_add_account_creates_missing_profile_and_updates_loaded_lists(tmp_path):
    loaded = load_profile(_write_default(tmp_path / "base.json"))
    target = tmp_path / "new" / "profile.json"

    add_account("  Travel Savings ", "asset", path=target, profile=loaded)

    assert loaded["asset_accounts"][-1] == "Travel Savings"
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved == {"asset_accounts": loaded["asset_accounts"]}
    assert load_profile(target)["asset_accounts"][-1] == "Travel Savings"


def test_add_account_keeps_other_profile_fields(tmp_path):
    path = _write_default(tmp_path / "profile.json")
    loaded = load_profile(path)

    add_account("Line of Credit", "liability", path=path, profile=loaded)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["liability_accounts"][-1] == "Line of Credit"
    assert saved["month_close"] == DEFAULT_PROFILE["month_close"]
    assert not path.with_name("profile.json.tmp").exists()


@pytest.mark.parametrize("name, kind, message", [
    ("cash", "asset", "already an account"),
    ("Food", "liability", "already an account"),
    ("Investment Income", "asset", "already an account"),
    ("  ", "asset", "required"),
    ("Thing", "income", "asset or liability"),
])
def test_add_account_rejects_bad_input_without_writing(tmp_path, name, kind, message):
    path = _write_default(tmp_path / "profile.json")
    before = path.read_text(encoding="utf-8")
    loaded = load_profile(path)

    with pytest.raises(ValueError, match=message):
        add_account(name, kind, path=path, profile=loaded)

    assert path.read_text(encoding="utf-8") == before


def _write_default(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(DEFAULT_PROFILE), encoding="utf-8")
    return path
