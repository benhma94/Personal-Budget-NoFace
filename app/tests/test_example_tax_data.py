"""The synthetic example data exercises every Taxes tab rule (plan Step 6)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from budget_dashboard.workbook import build_dashboard_data
from journal_entry.accounts import read_ledger_accounts


APP = Path(__file__).resolve().parents[1]
TEMPLATE = APP / "examples/Personal Budget Template.xlsx"
TAX_YEAR = APP / "examples/tax_year.json"
PROFILE = APP / "src/budget_dashboard/profile.example.json"
REGISTERED = {"RRSP Account": "rrsp", "TFSA Account": "tfsa", "FHSA Account": "fhsa"}

# (date, debit, credit, amount): debit receives the money, credit is where it leaves.
TAX_ROWS = [
    ("2026-02-15", "RRSP Account", "Primary Checking", 1500.0),  # Jan-Mar 1: counts for 2025
    ("2026-03-05", "TFSA Account", "Primary Checking", 3000.0),
    ("2026-04-01", "FHSA Account", "Primary Checking", 2000.0),  # first-year FHSA
    ("2026-09-18", "Primary Checking", "TFSA Account", 500.0),   # TFSA withdrawal
    ("2026-11-14", "RRSP Account", "Primary Checking", 2000.0),  # counts for 2026
]


def _template_copy(tmp_path: Path) -> Path:
    workbook = tmp_path / "Personal Budget.xlsx"
    shutil.copy2(TEMPLATE, workbook)
    return workbook


def test_example_journal_has_the_registered_account_rows(tmp_path):
    _, transactions = build_dashboard_data(_template_copy(tmp_path))
    touching = [
        (tx["date"], tx["debit"], tx["credit"], tx["amount"])
        for tx in transactions
        if tx["debit"] in REGISTERED or tx["credit"] in REGISTERED
    ]
    assert touching == TAX_ROWS
    notes = [tx["note"] for tx in transactions if tx["debit"] in REGISTERED or tx["credit"] in REGISTERED]
    assert all(note.startswith("Example ") for note in notes)


def test_example_balances_stay_sensible(tmp_path):
    report, _ = build_dashboard_data(_template_copy(tmp_path))
    for period, balances in report["balances"].items():
        assets = {row["account"]: row["balance"] for row in balances["assets"]}
        assert assets["Primary Checking"] >= 0, period
    november = {row["account"]: row["balance"] for row in report["balances"]["2026-11"]["assets"]}
    assert november["RRSP Account"] == 3500
    assert november["TFSA Account"] == 2500
    assert november["FHSA Account"] == 2000


def test_registered_accounts_are_in_ledger_and_profile(tmp_path):
    ledger = read_ledger_accounts(_template_copy(tmp_path))
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    for name in REGISTERED:
        assert name in ledger
        assert name in profile["asset_accounts"]


def test_example_tax_year_inputs_mark_exactly_the_registered_accounts():
    inputs = json.loads(TAX_YEAR.read_text(encoding="utf-8"))
    assert inputs["schema_version"] == 1
    assert inputs["birth_year"] == 1995
    assert inputs["fhsa"] == {"opened_year": 2026, "first_qualifying_withdrawal_year": None}
    assert inputs["years"]["2026"] == {
        "rrsp": {"deduction_limit": 12000, "unused_contributions": 0},
        "tfsa": {"jan1_room": 9500},
        "fhsa": {"participation_room": 8000},
    }
    assert inputs["journal_accounts"] == {
        name: {"kind": kind, "source": "journal"} for name, kind in REGISTERED.items()
    }
