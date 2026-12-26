"""Taxes tab routes: payload shape, stored inputs and local-only access."""
from __future__ import annotations

import json
import shutil
import urllib.request
from datetime import date
from pathlib import Path

import pytest

from finance_hub.budget_api import BudgetPayloadCache
from finance_hub.idle_monitor import IdleMonitor
from finance_hub.portfolio_api import PortfolioRefreshJob
from finance_hub.server import make_handler
from finance_hub.tax_year_api import TaxYearInputsStore, TaxYearService, validate_inputs

from .http_server_fixture import request_json, serve

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
FIXTURE = Path(__file__).parent / "fixtures" / "tax_year_payload.json"

# The example Journal's registered-account rows, as a Wealthsimple activity
# export: the Taxes tab reads registered accounts from the Portfolio export only.
EXPORT_HEADER = ("transaction_date,account_type,account_id,activity_type,"
                 "activity_sub_type,net_cash_amount,currency,symbol,name,quantity,"
                 "unit_price,commission,description")
EXPORT_ROWS = [
    ("2026-02-15", "RRSP", "r1", 1500),   # Jan-Mar 1: counts for 2025
    ("2026-03-05", "TFSA", "t1", 3000),
    ("2026-04-01", "FHSA", "f1", 2000),   # first FHSA contribution
    ("2026-09-18", "TFSA", "t1", -500),   # TFSA withdrawal
    ("2026-11-14", "RRSP", "r1", 2000),   # counts for 2026
]


def write_export(folder: Path, rows=EXPORT_ROWS) -> Path:
    lines = [EXPORT_HEADER] + [
        f"{day},{kind},{account},MoneyMovement,EFT,{amount},CAD,,Example deposit,0,0,0,"
        for day, kind, account, amount in rows
    ]
    path = folder / "activities-export-2026-12-01.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def hub(tmp_path):
    workbook = tmp_path / "Personal Budget.xlsx"
    shutil.copy2(EXAMPLES / "Personal Budget Template.xlsx", workbook)
    shutil.copy2(EXAMPLES / "tax_year.json", tmp_path / "tax_year.json")
    write_export(tmp_path)
    payload_path = tmp_path / "portfolio_payload.json"
    handler = make_handler(
        object(), BudgetPayloadCache(workbook),
        PortfolioRefreshJob(tmp_path / "Portfolio.xlsx", payload_path),
        payload_path, IdleMonitor(timeout_seconds=60), workbook,
    )
    with serve(handler) as base_url:
        yield base_url, tmp_path, workbook


def _account(payload, kind):
    return next(a for a in payload["accounts"] if a["kind"] == kind)


def test_payload_has_the_contract_shape(hub):
    base_url, _, _ = hub
    status, payload = request_json(base_url, "GET", "/api/tax-year/payload?year=2026")
    assert status == 200
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(payload) == set(fixture)
    assert [a["kind"] for a in payload["accounts"]] == ["rrsp", "tfsa", "fhsa"]
    for got, want in zip(payload["accounts"], fixture["accounts"]):
        assert list(got) == list(want)
    assert [s["key"] for s in payload["stats"]] == [s["key"] for s in fixture["stats"]]
    assert set(payload["rules"]) == set(fixture["rules"])
    assert payload["years"] == [2025, 2026, 2027]


def test_example_data_gives_the_expected_room(hub):
    base_url, _, _ = hub
    _, payload = request_json(base_url, "GET", "/api/tax-year/payload?year=2026")
    rrsp, tfsa, fhsa = (_account(payload, k) for k in ("rrsp", "tfsa", "fhsa"))
    # Feb 15 RRSP $1,500 counts for 2025; Nov 14 $2,000 counts for 2026.
    assert (rrsp["room"], rrsp["contributed"], rrsp["left"]) == (12000, 2000, 10000)
    assert (tfsa["room"], tfsa["contributed"], tfsa["withdrawn"], tfsa["left"]) == (9500, 3000, 500, 6500)
    assert tfsa["next_year_room"] == 6500 + 7500 + 500
    assert (fhsa["room"], fhsa["contributed"], fhsa["left"]) == (8000, 2000, 6000)
    assert payload["data_date"] == "2026-11-14"
    assert payload["needs_inputs"] == []
    assert "ledger_accounts" not in payload
    assert [s["label"] for s in tfsa["sources"]] == ["TFSA (Portfolio export)"]
    assert payload["defaults"] == {"fhsa": {"opened_year": 2026, "first_contribution": "2026-04-01"}}
    life = {row["kind"]: row for row in payload["lifetime"]["rows"]}
    assert payload["lifetime"]["through"] == "2026-12-31"
    assert (life["rrsp"]["contributed"], life["tfsa"]["net"]) == (3500, 2500)
    assert (life["fhsa"]["contributed"], life["fhsa"]["limit"], life["fhsa"]["left"]) == (2000, 40000, 38000)
    assert [(f["date"], f["direction"], f["amount"]) for f in life["tfsa"]["flows"]] == [
        ("2026-03-05", "in", 3000), ("2026-09-18", "out", 500)]
    assert life["tfsa"]["flows"][0]["label"] == "TFSA (Portfolio export)"

    _, prior = request_json(base_url, "GET", "/api/tax-year/payload?year=2025")
    assert _account(prior, "rrsp")["contributed"] == 1500
    assert _account(prior, "rrsp")["state"] == "needs_input"


def test_a_year_without_a_file_falls_back_and_says_so(hub):
    base_url, _, _ = hub
    _, payload = request_json(base_url, "GET", "/api/tax-year/payload?year=2028")
    assert payload["rules"]["fallback"] is True
    assert payload["rules"]["year"] == 2027
    assert "2028" in payload["rules"]["note"]


def test_bad_year_is_refused(hub):
    base_url, _, _ = hub
    status, body = request_json(base_url, "GET", "/api/tax-year/payload?year=abc")
    assert status == 400 and "year" in body["error"]


def test_inputs_are_saved_beside_the_data_not_in_the_workbook(hub):
    base_url, tmp_path, workbook = hub
    before = workbook.read_bytes()
    body = {
        "schema_version": 1,
        "years": {"2026": {"rrsp": {"deduction_limit": 25000}}},
    }
    status, saved = request_json(base_url, "POST", "/api/tax-year/inputs", body)
    assert status == 200
    assert saved["inputs"]["years"]["2026"]["rrsp"]["deduction_limit"] == 25000
    stored = json.loads((tmp_path / "tax_year.json").read_text(encoding="utf-8"))
    assert stored == saved["inputs"]
    assert workbook.read_bytes() == before
    _, payload = request_json(base_url, "GET", "/api/tax-year/payload?year=2026")
    assert _account(payload, "rrsp")["room"] == 25000
    # Contributions still come from the Portfolio export.
    assert _account(payload, "tfsa")["contributed"] == 3000


def test_old_journal_markings_are_accepted_and_dropped(hub):
    base_url, tmp_path, _ = hub
    body = {
        "schema_version": 1,
        "years": {"2026": {"tfsa": {"jan1_room": 9500}}},
        "journal_accounts": {"TFSA Account": {"kind": "tfsa", "source": "journal"}},
    }
    status, saved = request_json(base_url, "POST", "/api/tax-year/inputs", body)
    assert status == 200
    assert "journal_accounts" not in saved["inputs"]
    stored = json.loads((tmp_path / "tax_year.json").read_text(encoding="utf-8"))
    assert "journal_accounts" not in stored


@pytest.mark.parametrize("body, words", [
    ({"years": {"2026": {"rrsp": {"deduction_limit": -1}}}}, "negative"),
    ({"years": {"26": {}}}, "four digits"),
    ({"years": {"2026": {"resp": {}}}}, "kind"),
    ({"schema_version": 2}, "schema_version"),
    ({"surprise": 1}, "Unknown"),
])
def test_bad_inputs_are_refused_and_nothing_is_written(hub, body, words):
    base_url, tmp_path, _ = hub
    before = (tmp_path / "tax_year.json").read_bytes()
    status, error = request_json(base_url, "POST", "/api/tax-year/inputs", body)
    assert status == 400 and words in error["error"]
    assert (tmp_path / "tax_year.json").read_bytes() == before


def test_requests_from_another_host_are_refused(hub):
    base_url, tmp_path, _ = hub
    before = (tmp_path / "tax_year.json").read_bytes()
    port = base_url.rsplit(":", 1)[1]
    get = urllib.request.Request(base_url + "/api/tax-year/payload",
                                 headers={"Host": f"evil.example:{port}"})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(get)
    assert exc.value.code == 403
    post = urllib.request.Request(
        base_url + "/api/tax-year/inputs", data=b"{}", method="POST",
        headers={"Origin": "http://evil.example", "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(post)
    assert exc.value.code == 403
    assert (tmp_path / "tax_year.json").read_bytes() == before


def test_missing_inputs_file_means_every_room_needs_input(tmp_path):
    service = TaxYearService(
        TaxYearInputsStore(tmp_path / "tax_year.json"),
        portfolio_rows=lambda: ([], []),
        today=lambda: date(2026, 12, 25),
    )
    payload = service.payload()
    assert payload["year"] == 2026
    assert payload["needs_inputs"] == ["rrsp", "tfsa"]
    assert _account(payload, "fhsa")["state"] == "not_open"
    assert payload["data_date"] is None


def test_only_the_portfolio_export_counts(tmp_path):
    store = TaxYearInputsStore(tmp_path / "tax_year.json")
    store.save({"years": {"2026": {"tfsa": {"jan1_room": 20000}}}})
    portfolio = [{
        "date": "2026-03-02", "account": "TFSA|acct1", "type": "CONTRIB",
        "cash_native": 5000.0, "currency": "CAD", "external_flow_native": 5000.0,
    }]
    service = TaxYearService(
        store, portfolio_rows=lambda: (portfolio, []), today=lambda: date(2026, 12, 25),
    )
    payload = service.payload(2026)
    tfsa = _account(payload, "tfsa")
    assert tfsa["contributed"] == 5000
    assert tfsa["left"] == 15000
    assert payload["portfolio_accounts"] == [{"id": "TFSA|acct1", "kind": "tfsa", "label": "TFSA"}]
    assert payload["data_date"] == "2026-03-02"


def test_an_old_inputs_file_with_journal_markings_still_loads(tmp_path):
    path = tmp_path / "tax_year.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "journal_accounts": {"Old TFSA": {"kind": "tfsa", "source": "journal"}},
    }), encoding="utf-8")
    service = TaxYearService(
        TaxYearInputsStore(path), portfolio_rows=lambda: ([], []),
        today=lambda: date(2026, 12, 25),
    )
    payload = service.payload(2026)
    assert "journal_accounts" not in payload["inputs"]
    assert payload["warnings"] == []


def test_fhsa_opening_year_defaults_to_the_first_contribution(tmp_path):
    store = TaxYearInputsStore(tmp_path / "tax_year.json")
    portfolio = [
        {"date": "2025-06-10", "account": "FHSA|f1", "type": "CONTRIB",
         "cash_native": 4000.0, "currency": "CAD", "external_flow_native": 4000.0},
        {"date": "2026-02-01", "account": "FHSA|f1", "type": "CONTRIB",
         "cash_native": 1000.0, "currency": "CAD", "external_flow_native": 1000.0},
    ]
    service = TaxYearService(
        store, portfolio_rows=lambda: (portfolio, []), today=lambda: date(2026, 12, 25),
    )
    payload = service.payload(2026)
    assert payload["defaults"]["fhsa"] == {"opened_year": 2025, "first_contribution": "2025-06-10"}
    assert "fhsa" not in payload["inputs"]
    fhsa = _account(payload, "fhsa")
    # Opened 2025: $8,000 + $4,000 carried forward.
    assert (fhsa["state"], fhsa["room"], fhsa["left"]) == ("estimated", 12000, 11000)

    # A year the user enters replaces the default.
    store.save({"fhsa": {"opened_year": 2026}})
    fhsa = _account(service.payload(2026), "fhsa")
    assert fhsa["room"] == 8000


def _row(day, account, amount, kind="CONTRIB"):
    return {"date": day, "account": account, "type": kind, "cash_native": float(amount),
            "currency": "CAD", "external_flow_native": float(amount)}


def _service(tmp_path, portfolio, inputs=None):
    store = TaxYearInputsStore(tmp_path / "tax_year.json")
    if inputs is not None:
        store.save(inputs)
    return TaxYearService(store, portfolio_rows=lambda: (portfolio, []),
                          today=lambda: date(2026, 12, 25))


def test_year_dropdown_starts_at_the_first_portfolio_year(tmp_path):
    portfolio = [
        _row("2019-05-01", "TFSA|t1", 3000),
        _row("2018-08-20", "Non-registered|n1", 100),  # any Portfolio row counts
        _row("2026-03-05", "TFSA|t1", 1000),
    ]
    payload = _service(tmp_path, portfolio).payload(2026)
    assert payload["years"] == list(range(2018, 2028))


def test_year_dropdown_starts_later_when_the_portfolio_starts_later(tmp_path):
    payload = _service(tmp_path, [_row("2026-05-01", "TFSA|t1", 100)]).payload(2026)
    assert payload["years"] == [2026, 2027]


def test_an_rrsp_contribution_by_mar_1_reaches_back_a_year(tmp_path):
    # Feb 10, 2021 counts for 2020, so 2020 is in the list.
    payload = _service(tmp_path, [_row("2021-02-10", "RRSP|r1", 1000)]).payload(2026)
    assert payload["years"][0] == 2020
    prior = _service(tmp_path, [_row("2021-02-10", "RRSP|r1", 1000)]).payload(2020)
    assert _account(prior, "rrsp")["contributed"] == 1000


def test_without_portfolio_rows_the_list_is_the_parameter_years(tmp_path):
    assert _service(tmp_path, []).payload(2026)["years"] == [2025, 2026, 2027]


def test_a_year_before_the_files_uses_its_own_limits_from_history(tmp_path):
    portfolio = [_row("2019-05-01", "TFSA|t1", 3000), _row("2019-09-01", "TFSA|t1", -500, "WITHDRAW")]
    payload = _service(tmp_path, portfolio, {"schema_version": 1, "birth_year": 1990}).payload(2019)
    assert payload["year"] == 2019
    assert payload["rules"]["fallback"] is True and payload["rules"]["year"] == 2025
    assert "2019 TFSA limit and RRSP dollar limit from the limits history" in payload["rules"]["note"]
    tfsa = _account(payload, "tfsa")
    # 2009-2019 limits: 5,000 x4 + 5,500 x2 + 10,000 + 5,500 x3 + 6,000 (not 2025's 7,000).
    assert (tfsa["state"], tfsa["room"]) == ("estimated", 63500)
    assert tfsa["left"] == 60500
    assert tfsa["next_year_room"] == 60500 + 6000 + 500  # 2020 limit from history
    # FHSA did not exist yet; it stays not open.
    assert _account(payload, "fhsa")["state"] == "not_open"


def test_a_year_with_its_own_file_keeps_the_file_note(tmp_path):
    payload = _service(tmp_path, [_row("2019-05-01", "TFSA|t1", 3000)]).payload(2026)
    assert payload["rules"]["fallback"] is False and payload["rules"]["note"] is None
