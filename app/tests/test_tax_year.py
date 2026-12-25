"""Engine tests for the Taxes tab (registered room), hand-worked on stub rules.

The rules dicts copy the contract's key table (docs/contracts/tax-parameters.md)
so these tests do not depend on the parameter loader.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from finance_hub import tax_year as ty
from finance_hub.tax_year import Flow

FIXTURE = Path(__file__).parent / "fixtures" / "tax_year_payload.json"


def _rules(rrsp_limit, tfsa_limit):
    return {
        "ca.rrsp.dollar_limit": rrsp_limit,
        "ca.rrsp.earned_income_rate": 0.18,
        "ca.rrsp.window_days_next_year": 60,
        "ca.rrsp.excess_cushion": 2000,
        "ca.rrsp.excess_monthly_tax_rate": 0.01,
        "ca.tfsa.annual_limit": tfsa_limit,
        "ca.tfsa.min_age": 18,
        "ca.tfsa.excess_monthly_tax_rate": 0.01,
        "ca.fhsa.annual_limit": 8000,
        "ca.fhsa.lifetime_limit": 40000,
        "ca.fhsa.carryforward_cap": 8000,
        "ca.fhsa.max_years": 15,
        "ca.fhsa.max_age": 71,
        "ca.fhsa.excess_monthly_tax_rate": 0.01,
    }


RULES_2025 = _rules(32490, 7000)
RULES_2026 = _rules(33810, 7000)
RULES_2027 = _rules(35390, 7500)
RULES_BY_YEAR = {2025: RULES_2025, 2026: RULES_2026, 2027: RULES_2027}

_TFSA_LIMITS = {
    2009: 5000, 2010: 5000, 2011: 5000, 2012: 5000, 2013: 5500, 2014: 5500,
    2015: 10000, 2016: 5500, 2017: 5500, 2018: 5500, 2019: 6000, 2020: 6000,
    2021: 6000, 2022: 6000, 2023: 6500, 2024: 7000, 2025: 7000, 2026: 7000,
    2027: 7500,
}
HISTORY = {"ca.tfsa.annual_limit": dict(_TFSA_LIMITS)}  # sums to 109,000 through 2026

ACCOUNT_KEYS = [
    "kind", "label", "state", "room", "room_note", "contributed", "withdrawn",
    "left", "rule", "warning", "window", "deadline", "next_year_room", "check",
    "lifetime", "period_end", "sources", "flows",
]


def flow(day, kind, direction, amount, source="journal", account=None):
    if isinstance(day, str):
        day = date.fromisoformat(day)
    return Flow(day, kind, direction, amount, source, account or f"{kind.upper()} Account")


# --- formatting --------------------------------------------------------------

def test_money_and_dates():
    assert ty.money(1234) == "$1,234"
    assert ty.money(1234.5) == "$1,234.50"
    assert ty.money(-2500) == "-$2,500"
    assert ty.day_text(date(2026, 3, 2)) == "Mar 2, 2026"


# --- RRSP --------------------------------------------------------------------

def test_rrsp_window_and_counts_for():
    flows = [
        flow("2026-02-15", "rrsp", "in", 5000),
        flow("2026-11-14", "rrsp", "in", 8000),
        flow("2027-02-10", "rrsp", "in", 3000),
    ]
    entered = {"deduction_limit": 20000, "unused_contributions": 0}
    acct = ty.rrsp_room(2026, RULES_2026, entered, flows)
    assert list(acct) == ACCOUNT_KEYS
    assert acct["state"] == "full"
    assert acct["window"] == {"start": "2026-03-02", "end": "2027-03-01"}
    assert acct["deadline"] == "2027-03-01"
    assert acct["rule"] == "Counts Mar 2, 2026 to Mar 1, 2027"
    assert acct["room_note"] == "From your 2025 notice of assessment"
    assert acct["contributed"] == 11000
    assert acct["left"] == 9000
    assert acct["warning"] is None
    assert [f["date"] for f in acct["flows"]] == ["2026-11-14", "2027-02-10"]
    assert all(f["counts_for"] == 2026 for f in acct["flows"])

    prior = ty.rrsp_room(2025, RULES_2025, None, flows)
    assert [f["date"] for f in prior["flows"]] == ["2026-02-15"]
    assert prior["contributed"] == 5000
    assert prior["flows"][0]["counts_for"] == 2025


def test_rrsp_window_boundaries_and_leap_year():
    assert ty.rrsp_window(2026, RULES_2026) == (date(2026, 3, 2), date(2027, 3, 1))
    start, end = ty.rrsp_window(2027, RULES_2027)
    assert end == date(2028, 2, 29)
    acct = ty.rrsp_room(2027, RULES_2027, None, [])
    assert acct["rule"] == "Counts Mar 2, 2027 to Feb 29, 2028"
    # Mar 1, 2026 counts for 2025; Mar 2, 2026 for 2026.
    flows = [flow("2026-03-01", "rrsp", "in", 100), flow("2026-03-02", "rrsp", "in", 200)]
    assert ty.rrsp_room(2025, RULES_2025, None, flows)["contributed"] == 100
    assert ty.rrsp_room(2026, RULES_2026, None, flows)["contributed"] == 200


def test_rrsp_excess_warning():
    flows = [flow("2026-06-01", "rrsp", "in", 22500)]
    acct = ty.rrsp_room(2026, RULES_2026, {"deduction_limit": 20000}, flows)
    assert acct["left"] == -2500
    assert acct["warning"] == {
        "level": "warn",
        "text": "Over by $2,500; the first $2,000 of RRSP excess has no penalty tax",
        "over": 2500,
        "penalized": 500,
    }


def test_rrsp_unused_contributions_and_withdrawals_do_not_restore():
    flows = [flow("2026-05-01", "rrsp", "in", 4000), flow("2026-07-01", "rrsp", "out", 3000)]
    entered = {"deduction_limit": 20000, "unused_contributions": 1500}
    acct = ty.rrsp_room(2026, RULES_2026, entered, flows)
    assert acct["room"] == 18500
    assert acct["withdrawn"] == 3000
    assert acct["left"] == 14500


def test_rrsp_needs_input_still_shows_flows():
    flows = [flow("2026-05-01", "rrsp", "in", 4000)]
    acct = ty.rrsp_room(2026, RULES_2026, None, flows)
    assert acct["state"] == "needs_input"
    assert acct["room"] is None and acct["left"] is None
    assert acct["contributed"] == 4000
    assert acct["sources"] == [{
        "source": "journal", "account": "RRSP Account", "label": "RRSP Account (Journal)",
        "contributed": 4000, "withdrawn": 0,
    }]


# --- TFSA --------------------------------------------------------------------

def test_tfsa_entered_room_and_next_year():
    flows = [flow("2026-02-03", "tfsa", "in", 10000), flow("2026-09-18", "tfsa", "out", 4000)]
    acct = ty.tfsa_room(2026, RULES_2026, HISTORY, {"jan1_room": 15000}, flows,
                        birth_year=None, next_rules=RULES_2027)
    assert list(acct) == ACCOUNT_KEYS
    assert acct["state"] == "full"
    assert acct["room_note"] == "From CRA My Account, Jan 1"
    assert acct["left"] == 5000
    assert acct["next_year_room"] == 16500
    assert acct["rule"] == "$4,000 withdrawn comes back Jan 1, 2027"
    assert acct["check"] is None
    assert acct["window"] == {"start": "2026-01-01", "end": "2026-12-31"}


def test_tfsa_no_next_rules_and_no_withdrawals():
    flows = [flow("2026-02-03", "tfsa", "in", 1000)]
    acct = ty.tfsa_room(2027, RULES_2027, HISTORY, {"jan1_room": 15000}, flows,
                        birth_year=None, next_rules=None)
    assert acct["next_year_room"] is None
    assert acct["rule"] == "Withdrawals come back Jan 1, 2028"
    assert acct["contributed"] == 0


def test_tfsa_computed_from_history():
    flows = [
        flow("2015-01-05", "tfsa", "in", 100000),
        flow("2020-06-01", "tfsa", "out", 6000),
        flow("2026-02-03", "tfsa", "in", 10000),
    ]
    acct = ty.tfsa_room(2026, RULES_2026, HISTORY, None, flows,
                        birth_year=1990, next_rules=RULES_2027)
    assert acct["state"] == "estimated"
    assert acct["room"] == 15000  # 109,000 - 100,000 + 6,000
    assert acct["room_note"] == "Estimated from your history since 2009"
    assert acct["left"] == 5000
    assert acct["check"] is None


def test_tfsa_first_eligible_year_after_2009():
    acct = ty.tfsa_room(2026, RULES_2026, HISTORY, None, [], birth_year=2000, next_rules=None)
    # Turns 18 in 2018: 2018 through 2026.
    assert acct["room"] == 5500 + 6000 * 4 + 6500 + 7000 * 3
    assert acct["room_note"] == "Estimated from your history since 2018"


def test_tfsa_check_differs_by():
    flows = [flow("2015-01-05", "tfsa", "in", 100000)]
    acct = ty.tfsa_room(2026, RULES_2026, HISTORY, {"jan1_room": 10000}, flows,
                        birth_year=1990, next_rules=RULES_2027)
    assert acct["state"] == "full"
    assert acct["room"] == 10000
    assert acct["check"] == {"label": "From your history since 2009", "room": 9000,
                             "differs_by": 1000}


def test_tfsa_needs_input_and_over_warning():
    acct = ty.tfsa_room(2026, RULES_2026, HISTORY, None, [], birth_year=None,
                        next_rules=RULES_2027)
    assert acct["state"] == "needs_input"
    assert acct["room"] is None and acct["left"] is None
    assert acct["next_year_room"] is None

    over = ty.tfsa_room(2026, RULES_2026, HISTORY, {"jan1_room": 7000},
                        [flow("2026-03-01", "tfsa", "in", 8000)],
                        birth_year=None, next_rules=RULES_2027)
    assert over["left"] == -1000
    assert over["warning"] == {
        "level": "warn",
        "text": "Over by $1,000; the excess is taxed at 1% a month until it is withdrawn",
        "over": 1000,
        "penalized": 1000,
    }


# --- FHSA --------------------------------------------------------------------

def test_fhsa_carry_forward():
    flows = [flow("2025-05-01", "fhsa", "in", 3000), flow("2026-04-01", "fhsa", "in", 13000)]
    acct = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2025}, flows,
                        birth_year=1990, rules_by_year=RULES_BY_YEAR)
    assert list(acct) == ACCOUNT_KEYS
    assert acct["state"] == "estimated"
    assert acct["room"] == 13000
    assert acct["room_note"] == "$8,000 plus $5,000 carried forward"
    assert acct["left"] == 0
    assert acct["lifetime"] == {"limit": 40000, "used": 16000, "left": 24000}
    assert acct["rule"] == "Lifetime $16,000 of $40,000 used"
    assert acct["period_end"] == "2040-12-31"

    first = ty.fhsa_room(2025, RULES_2025, None, {"opened_year": 2025}, flows,
                         birth_year=1990, rules_by_year=RULES_BY_YEAR)
    assert first["room"] == 8000
    assert first["room_note"] == "First year: $8,000"
    assert first["lifetime"]["used"] == 3000


def test_fhsa_carry_forward_cap():
    acct = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2024}, [],
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["room"] == 16000  # not 24,000
    assert acct["room_note"] == "$8,000 plus $8,000 carried forward"


def test_fhsa_lifetime_cap_and_withdrawals_do_not_restore():
    flows = [
        flow("2023-02-01", "fhsa", "in", 8000),
        flow("2024-02-01", "fhsa", "in", 8000),
        flow("2025-02-01", "fhsa", "in", 8000),
        flow("2026-02-01", "fhsa", "in", 8000),
        flow("2026-06-01", "fhsa", "out", 5000),
    ]
    acct = ty.fhsa_room(2027, RULES_2027, None, {"opened_year": 2023}, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["room"] == 8000  # 40,000 - 32,000 before 2027
    later = ty.fhsa_room(2027, RULES_2027, None, {"opened_year": 2023},
                         flows + [flow("2027-01-15", "fhsa", "in", 8000)],
                         birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert later["left"] == 0
    assert later["lifetime"] == {"limit": 40000, "used": 40000, "left": 0}


def test_fhsa_period_ended():
    acct = ty.fhsa_room(2039, RULES_2027, None, {"opened_year": 2023}, [],
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["state"] == "closed"
    assert acct["room"] == 0 and acct["left"] == 0
    assert acct["rule"] == "Period ended Dec 31, 2038"
    assert acct["period_end"] == "2038-12-31"


def test_fhsa_period_end_earliest_of_three():
    fhsa = {"opened_year": 2025, "first_qualifying_withdrawal_year": 2030}
    acct = ty.fhsa_room(2026, RULES_2026, None, fhsa, [], birth_year=1960,
                        rules_by_year=RULES_BY_YEAR)
    assert acct["period_end"] == "2031-12-31"
    acct = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2025}, [], birth_year=1960,
                        rules_by_year=RULES_BY_YEAR)
    assert acct["period_end"] == "2031-12-31"  # turns 71 in 2031
    acct = ty.fhsa_room(2032, RULES_2027, None, {"opened_year": 2025}, [], birth_year=1960,
                        rules_by_year=RULES_BY_YEAR)
    assert acct["state"] == "closed"


def test_fhsa_entered_not_open_and_needs_input():
    entered = ty.fhsa_room(2026, RULES_2026, {"participation_room": 13000},
                           {"opened_year": 2025}, [], birth_year=None,
                           rules_by_year=RULES_BY_YEAR)
    assert entered["state"] == "full"
    assert entered["room"] == 13000 and entered["left"] == 13000

    not_open = ty.fhsa_room(2026, RULES_2026, None, {}, [], birth_year=1990,
                            rules_by_year=RULES_BY_YEAR)
    assert not_open["state"] == "not_open"
    assert not_open["room"] is None
    assert not_open["rule"] == "No FHSA opened"

    needs = ty.fhsa_room(2026, RULES_2026, None, {},
                         [flow("2026-04-01", "fhsa", "in", 1000)], birth_year=None,
                         rules_by_year=RULES_BY_YEAR)
    assert needs["state"] == "needs_input"
    assert needs["room"] is None and needs["contributed"] == 1000


def test_fhsa_over_warning():
    acct = ty.fhsa_room(2025, RULES_2025, None, {"opened_year": 2025},
                        [flow("2025-04-01", "fhsa", "in", 9000)], birth_year=None,
                        rules_by_year=RULES_BY_YEAR)
    assert acct["left"] == -1000
    assert acct["warning"]["text"] == (
        "Over by $1,000; the excess is taxed at 1% a month until it is withdrawn")
    assert acct["warning"]["penalized"] == 1000


# --- flows from the Journal -------------------------------------------------

BALANCES = ["Primary Checking", "Savings Account", "RRSP Account", "TFSA Account",
            "FHSA Account", "Other TFSA"]
KINDS_BY_ACCOUNT = {"RRSP Account": "rrsp", "TFSA Account": "tfsa", "FHSA Account": "fhsa",
                    "Other TFSA": "tfsa"}


def jrow(day, debit, credit, amount):
    return {"date": day, "debit": debit, "credit": credit, "amount": amount, "note": ""}


def test_journal_flows():
    rows = [
        jrow("2026-02-03", "TFSA Account", "Primary Checking", 10000),   # in
        jrow("2026-09-18", "Primary Checking", "TFSA Account", 4000),    # out
        jrow("2026-10-01", "TFSA Account", "Investment Income", 300),    # income: ignored
        jrow("2026-10-02", "Fees", "TFSA Account", 25),                  # expense: ignored
        jrow("2026-10-03", "Other TFSA", "TFSA Account", 500),           # same kind: ignored
        jrow("2026-10-04", "RRSP Account", "Primary Checking", -700),    # negative: out
        jrow("2026-10-05", "FHSA Account", "RRSP Account", 900),         # RRSP out, FHSA in
        jrow("2026-10-06", "Savings Account", "Primary Checking", 50),   # unmarked: ignored
        jrow("2026-10-07", "TFSA Account", "Primary Checking", 0),       # zero: ignored
    ]
    flows = ty.flows_from_journal(rows, KINDS_BY_ACCOUNT, BALANCES)
    assert flows == [
        Flow(date(2026, 2, 3), "tfsa", "in", 10000, "journal", "TFSA Account"),
        Flow(date(2026, 9, 18), "tfsa", "out", 4000, "journal", "TFSA Account"),
        Flow(date(2026, 10, 4), "rrsp", "out", 700, "journal", "RRSP Account"),
        Flow(date(2026, 10, 5), "fhsa", "in", 900, "journal", "FHSA Account"),
        Flow(date(2026, 10, 5), "rrsp", "out", 900, "journal", "RRSP Account"),
    ]


def test_journal_unmarked_account_not_counted():
    # A portfolio-sourced TFSA is not in account_kinds, so its rows don't count here.
    rows = [jrow("2026-02-03", "Wealthsimple TFSA", "Primary Checking", 1000)]
    flows = ty.flows_from_journal(rows, {}, BALANCES + ["Wealthsimple TFSA"])
    assert flows == []


# --- flows from the Portfolio export ---------------------------------------

class FakeTimestamp:
    def __init__(self, d):
        self._d = d

    def date(self):
        return self._d


def test_portfolio_kind():
    assert ty.portfolio_kind("RRSP") == "rrsp"
    assert ty.portfolio_kind("tfsa") == "tfsa"
    assert ty.portfolio_kind("FHSA") == "fhsa"
    assert ty.portfolio_kind("Spousal RRSP") is None
    assert ty.portfolio_kind("NON_REGISTERED") is None


def test_portfolio_flows():
    rows = [
        {"date": FakeTimestamp(date(2026, 2, 3)), "account": "TFSA|abc", "type": "CONTRIB",
         "currency": "CAD", "cash_native": 5000.0, "external_flow_native": 5000.0},
        {"date": datetime(2026, 5, 1, 9, 30), "account": "TFSA|abc", "type": "WITHDRAW",
         "currency": "CAD", "cash_native": -1000.0, "external_flow_native": -1000.0},
        {"date": "2026-06-01", "account": "RRSP|r1", "type": "BUY", "currency": "CAD",
         "cash_native": 0.0, "external_flow_native": 2500.0},             # in-kind
        {"date": "2026-06-02", "account": "TFSA|abc", "type": "INTERNAL", "currency": "CAD",
         "cash_native": 300.0, "external_flow_native": 0.0},
        {"date": "2026-06-03", "account": "NON_REGISTERED|n1", "type": "CONTRIB",
         "currency": "CAD", "cash_native": 900.0, "external_flow_native": 900.0},
        {"date": "2026-03-01", "account": "TFSA|abc", "type": "CONTRIB", "currency": "USD",
         "cash_native": 200.0, "external_flow_native": 200.0},
        {"date": "2026-06-04", "account": "FHSA|f1", "type": "DIV", "currency": "CAD",
         "cash_native": 12.0, "external_flow_native": 0.0},
    ]
    flows, warnings = ty.flows_from_portfolio(rows)
    assert flows == [
        Flow(date(2026, 2, 3), "tfsa", "in", 5000.0, "portfolio", "TFSA|abc"),
        Flow(date(2026, 5, 1), "tfsa", "out", 1000.0, "portfolio", "TFSA|abc"),
        Flow(date(2026, 6, 1), "rrsp", "in", 2500.0, "portfolio", "RRSP|r1"),
    ]
    assert warnings == [
        "Skipped a USD contribution to a TFSA on 2026-03-01; "
        "enter CAD amounts in the Journal instead."
    ]


def test_portfolio_flows_without_external_column():
    rows = [
        {"date": "2026-02-03", "account": "FHSA|f1", "type": "CONTRIB", "currency": "CAD",
         "cash_native": 4000.0},
        {"date": "2026-02-04", "account": "FHSA|f1", "type": "DIV", "currency": "CAD",
         "cash_native": 10.0},
    ]
    flows, warnings = ty.flows_from_portfolio(rows)
    assert flows == [Flow(date(2026, 2, 3), "fhsa", "in", 4000.0, "portfolio", "FHSA|f1")]
    assert warnings == []
    acct = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2026}, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["sources"][0]["label"] == "FHSA (Portfolio export)"


# --- summarize --------------------------------------------------------------

def test_summarize_reproduces_fixture():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    inputs = fixture["inputs"]
    rows = [
        jrow("2015-01-05", "TFSA Account", "Savings Account", 100000),
        jrow("2020-06-01", "Savings Account", "TFSA Account", 6000),
        jrow("2025-05-01", "FHSA Account", "Primary Checking", 3000),
        jrow("2026-02-03", "TFSA Account", "Primary Checking", 10000),
        jrow("2026-02-15", "RRSP Account", "Primary Checking", 5000),
        jrow("2026-04-01", "FHSA Account", "Savings Account", 13000),
        jrow("2026-09-18", "Primary Checking", "TFSA Account", 4000),
        jrow("2026-11-14", "RRSP Account", "Primary Checking", 8000),
        jrow("2027-02-10", "RRSP Account", "Primary Checking", 3000),
        jrow("2026-12-24", "Groceries", "Primary Checking", 80),
    ]
    account_kinds = {name: m["kind"] for name, m in inputs["journal_accounts"].items()
                     if m["source"] == "journal"}
    balances = [a["name"] for a in fixture["ledger_accounts"]]
    flows = ty.flows_from_journal(rows, account_kinds, balances)
    result = ty.summarize(2026, RULES_2026, HISTORY, inputs, flows, rules_by_year=RULES_BY_YEAR)
    assert list(result) == ["accounts", "stats", "needs_inputs"]
    assert result["accounts"] == fixture["accounts"]
    assert result["stats"] == fixture["stats"]
    assert result["needs_inputs"] == fixture["needs_inputs"]
    # Same JSON text too (ints stay ints).
    assert json.dumps(result["accounts"]) == json.dumps(fixture["accounts"])
    for acct in result["accounts"]:
        assert list(acct) == ACCOUNT_KEYS


def test_summarize_needs_inputs_and_stats():
    flows = [flow("2026-04-01", "fhsa", "in", 1000), flow("2026-04-02", "tfsa", "in", 500)]
    result = ty.summarize(2026, RULES_2026, HISTORY, {"schema_version": 1}, flows,
                          rules_by_year=RULES_BY_YEAR)
    assert result["needs_inputs"] == ["rrsp", "tfsa", "fhsa"]
    stats = {s["key"]: s for s in result["stats"]}
    assert [s["key"] for s in result["stats"]] == [
        "rrsp_left", "tfsa_left", "fhsa_left", "rrsp_deadline"]
    for key in ("rrsp_left", "tfsa_left", "fhsa_left"):
        assert stats[key]["value"] is None
        assert stats[key]["detail"] == "Enter your room"
        assert stats[key]["tone"] is None
    assert stats["rrsp_deadline"] == {
        "key": "rrsp_deadline", "label": "RRSP deadline", "unit": "date",
        "value": "2027-03-01", "detail": "For 2026 contributions", "tone": None}


def test_summarize_not_open_and_warn_tone():
    inputs = {"years": {"2026": {"rrsp": {"deduction_limit": 1000},
                                 "tfsa": {"jan1_room": 15000}}}}
    flows = [flow("2026-05-01", "rrsp", "in", 1500)]
    result = ty.summarize(2026, RULES_2026, HISTORY, inputs, flows, rules_by_year=RULES_BY_YEAR)
    stats = {s["key"]: s for s in result["stats"]}
    assert stats["rrsp_left"]["value"] == -500
    assert stats["rrsp_left"]["tone"] == "warn"
    assert stats["rrsp_left"]["detail"] == "of $1,000 for 2026"
    assert stats["tfsa_left"]["detail"] == "of $15,000 for 2026"
    assert stats["fhsa_left"]["value"] is None
    assert stats["fhsa_left"]["detail"] == "No FHSA opened"
    assert result["needs_inputs"] == []
