"""Tests for editing the PriceOverrides sheet from the Portfolio tab."""
from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook

from finance_hub.idle_monitor import IdleMonitor
from finance_hub.portfolio_api import (
    PortfolioRefreshJob,
    list_price_overrides,
    save_price_overrides,
)
from finance_hub.server import make_handler
from portfolio_tracker.cli import _apply_price_overrides
from portfolio_tracker.io_excel import read_price_overrides, write_price_overrides

from .http_server_fixture import request_json, serve


@pytest.fixture
def workbook(tmp_path):
    path = tmp_path / "portfolio.xlsx"
    wb = Workbook()
    wb.active.title = "Config"
    wb["Config"].append(["key", "value"])
    wb["Config"].append(["base_currency", "CAD"])
    po = wb.create_sheet("PriceOverrides")
    po.append(["ticker", "currency", "price", "note"])
    po.append(["WSRI", "CAD", 52.0, "from statement"])
    po.append(["WSGB", "CAD", 22.0, None])
    wb.save(path)
    return path


def _override_series(updated, trades):
    index = pd.date_range("2024-01-01", "2024-01-11", freq="D")
    txns = pd.DataFrame(
        [{"date": pd.Timestamp(d), "ticker": "WSRI", "type": "BUY", "price_native": p, "currency": "CAD"}
         for d, p in trades],
        columns=["date", "ticker", "type", "price_native", "currency"],
    )
    info = {"currency": "CAD", "price": 100.0, "updated": updated}
    return _apply_price_overrides(
        pd.DataFrame(index=index), index, {"WSRI": info}, txns, {"CAD": lambda _ts: 1.0}
    )["WSRI"]


def test_manual_price_history_starts_at_the_purchase_price():
    series = _override_series("", [("2024-01-01", 60.0)])
    assert series.iloc[0] == 60.0
    assert series.iloc[5] == pytest.approx(80.0)
    assert series.iloc[-1] == 100.0


def test_manual_price_is_flat_from_its_updated_date():
    series = _override_series("2024-01-06", [("2024-01-01", 60.0), ("2024-01-08", 90.0)])
    assert (series.loc["2024-01-06":] == 100.0).all()
    assert series.iloc[0] == 60.0


def test_manual_price_without_trades_is_constant():
    assert (_override_series("2024-01-06", []) == 100.0).all()


def test_write_keeps_updated_date_for_unchanged_prices(workbook):
    write_price_overrides(workbook, [
        {"ticker": "WSRI", "price": 52.0, "note": "from statement"},
        {"ticker": "WSGB", "price": 22.0},
    ], today=date(2026, 11, 1))
    write_price_overrides(workbook, [
        {"ticker": "WSRI", "price": 53.5, "note": "Nov statement"},
        {"ticker": "WSGB", "price": 22.0},
        {"ticker": "WSRD", "price": 35.56},
    ], today=date(2026, 11, 21))

    got = read_price_overrides(workbook)
    assert got["WSRI"] == {"currency": "CAD", "price": 53.5, "note": "Nov statement", "updated": "2026-11-21"}
    assert got["WSGB"]["updated"] == "2026-11-01"
    assert got["WSRD"]["updated"] == "2026-11-21"


def test_write_removes_dropped_rows_and_keeps_other_sheets(workbook):
    write_price_overrides(workbook, [{"ticker": "WSGB", "price": 21.6}])

    assert set(read_price_overrides(workbook)) == {"WSGB"}
    wb = load_workbook(workbook)
    assert wb["Config"]["A2"].value == "base_currency"
    assert not list(workbook.parent.glob("*.tmp.xlsx"))


def test_write_creates_missing_sheet(tmp_path):
    path = tmp_path / "portfolio.xlsx"
    Workbook().save(path)
    write_price_overrides(path, [{"ticker": "WSRI", "price": 50}], today=date(2026, 1, 2))
    assert read_price_overrides(path)["WSRI"]["updated"] == "2026-01-02"


def test_list_is_sorted_and_tolerates_missing_workbook(workbook, tmp_path):
    assert [o["ticker"] for o in list_price_overrides(workbook)["overrides"]] == ["WSGB", "WSRI"]
    assert list_price_overrides(tmp_path / "missing.xlsx") == {"overrides": []}


@pytest.mark.parametrize("rows, message", [
    ("nope", "must be a list"),
    ([{"ticker": " ", "price": 1}], "needs a ticker"),
    ([{"ticker": "A", "price": 1}, {"ticker": "A", "price": 2}], "more than once"),
    ([{"ticker": "A", "price": "abc"}], "must be a number"),
    ([{"ticker": "A", "price": 0}], "greater than zero"),
    ([{"ticker": "A", "price": float("nan")}], "greater than zero"),
    ([{"ticker": "A", "price": 1, "note": 5}], "must be text"),
])
def test_save_rejects_invalid_rows(workbook, rows, message):
    with pytest.raises(ValueError, match=message):
        save_price_overrides(workbook, rows)
    assert set(read_price_overrides(workbook)) == {"WSRI", "WSGB"}


def test_http_round_trip_and_refusal_during_refresh(workbook, tmp_path):
    job = PortfolioRefreshJob(workbook, tmp_path / "portfolio_payload.json")
    handler = make_handler(
        None, None, job, tmp_path / "portfolio_payload.json",
        IdleMonitor(timeout_seconds=60), tmp_path / "budget.xlsx",
    )
    with serve(handler) as base_url:
        status, body = request_json(base_url, "GET", "/api/portfolio/price-overrides")
        assert status == 200 and len(body["overrides"]) == 2

        status, body = request_json(base_url, "POST", "/api/portfolio/price-overrides", {
            "overrides": [{"ticker": "WSRI", "price": 54.1, "note": ""}],
        })
        assert status == 200
        assert [(o["ticker"], o["price"]) for o in body["overrides"]] == [("WSRI", 54.1)]

        status, body = request_json(base_url, "POST", "/api/portfolio/price-overrides", {
            "overrides": [{"ticker": "WSRI", "price": -1}],
        })
        assert status == 400

        job._state = "running"
        status, body = request_json(base_url, "POST", "/api/portfolio/price-overrides", {
            "overrides": [{"ticker": "WSRI", "price": 60}],
        })
        assert status == 500 and "refresh is running" in body["error"]
    assert read_price_overrides(workbook)["WSRI"]["price"] == 54.1
