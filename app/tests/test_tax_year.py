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


def flow(day, kind, direction, amount, source="portfolio", account=None):
    if isinstance(day, str):
        day = date.fromisoformat(day)
    return Flow(day, kind, direction, amount, source, account or f"{kind.upper()}|a1")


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
        "source": "portfolio", "account": "RRSP|a1", "label": "RRSP (Portfolio export)",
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


def test_fhsa_lifetime_cap_and_taxable_withdrawal_restores_room():
    flows = [
        flow("2023-02-01", "fhsa", "in", 8000),
        flow("2024-02-01", "fhsa", "in", 8000),
        flow("2025-02-01", "fhsa", "in", 8000),
        flow("2026-02-01", "fhsa", "in", 8000),
        flow("2026-06-01", "fhsa", "out", 5000),  # taxable: no qualifying withdrawal yet
    ]
    acct = ty.fhsa_room(2027, RULES_2027, None, {"opened_year": 2023}, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    # 40,000 - 32,000 before 2027, plus 5,000 re-participation room
    # (ITA s. 207.01(1) "excess FHSA amount", variable F).
    assert acct["room"] == 13000
    assert acct["room_note"] == "$8,000, $5,000 back from earlier withdrawals"
    later = ty.fhsa_room(2027, RULES_2027, None, {"opened_year": 2023},
                         flows + [flow("2027-01-15", "fhsa", "in", 13000)],
                         birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert later["left"] == 0 and later["warning"] is None
    # The 5,000 that went back in on re-participation room is outside the
    # $40,000 lifetime limit.
    assert later["lifetime"] == {"limit": 40000, "used": 40000, "left": 0}


def test_fhsa_taxable_withdrawal_can_go_back_in_the_same_year():
    flows = [
        flow("2025-03-01", "fhsa", "in", 8000),
        flow("2025-06-01", "fhsa", "out", 3000),
        flow("2025-09-01", "fhsa", "in", 3000),
    ]
    acct = ty.fhsa_room(2025, RULES_2025, None, {"opened_year": 2025}, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["room"] == 11000
    assert acct["room_note"] == "First year: $8,000, $3,000 withdrawn this year"
    assert acct["left"] == 0 and acct["warning"] is None
    # It was used in 2025, so it gives no re-participation room in 2026.
    nxt = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2025}, flows,
                       birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert nxt["room"] == 8000
    assert nxt["lifetime"]["used"] == 8000


def test_fhsa_taxable_withdrawal_cures_an_excess_first():
    flows = [flow("2025-03-01", "fhsa", "in", 9000), flow("2025-10-01", "fhsa", "out", 1000)]
    acct = ty.fhsa_room(2025, RULES_2025, None, {"opened_year": 2025}, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["left"] == 0 and acct["warning"] is None
    nxt = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2025}, flows,
                       birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert nxt["room"] == 8000  # nothing restored: the withdrawal cured the excess
    assert nxt["lifetime"]["used"] == 8000


def test_fhsa_excess_carries_into_the_next_year():
    flows = [flow("2025-03-01", "fhsa", "in", 9000)]
    acct = ty.fhsa_room(2026, RULES_2026, None, {"opened_year": 2025}, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["room"] == 7000
    assert acct["room_note"] == "$8,000, less $1,000 over from 2025"
    assert acct["lifetime"]["used"] == 9000


def test_fhsa_qualifying_withdrawals_restore_nothing():
    flows = [flow("2025-03-01", "fhsa", "in", 8000), flow("2026-05-01", "fhsa", "out", 8000)]
    fhsa = {"opened_year": 2025, "first_qualifying_withdrawal_year": 2026}
    acct = ty.fhsa_room(2026, RULES_2026, None, fhsa, flows,
                        birth_year=None, rules_by_year=RULES_BY_YEAR)
    assert acct["room"] == 8000 and acct["left"] == 8000
    assert acct["room_note"] == "$8,000"
    assert ty.fhsa_withdrawal_is_taxable(date(2025, 12, 31), fhsa)
    assert not ty.fhsa_withdrawal_is_taxable(date(2026, 1, 1), fhsa)


def test_fhsa_entered_room_adds_this_years_taxable_withdrawals():
    flows = [flow("2026-05-01", "fhsa", "out", 2000), flow("2026-07-01", "fhsa", "in", 9000)]
    acct = ty.fhsa_room(2026, RULES_2026, {"participation_room": 8000},
                        {"opened_year": 2025}, flows, birth_year=None,
                        rules_by_year=RULES_BY_YEAR)
    assert acct["state"] == "full"
    assert acct["room"] == 10000 and acct["left"] == 1000
    assert acct["room_note"] == "$8,000 entered, $2,000 withdrawn this year"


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
        "only CAD amounts count toward room."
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
    flows = [
        flow("2015-01-05", "tfsa", "in", 100000, account="TFSA|t1"),
        flow("2020-06-01", "tfsa", "out", 6000, account="TFSA|t1"),
        flow("2025-05-01", "fhsa", "in", 3000, account="FHSA|f1"),
        flow("2026-02-03", "tfsa", "in", 10000, account="TFSA|t1"),
        flow("2026-02-15", "rrsp", "in", 5000, account="RRSP|r1"),
        flow("2026-04-01", "fhsa", "in", 13000, account="FHSA|f1"),
        flow("2026-09-18", "tfsa", "out", 4000, account="TFSA|t1"),
        flow("2026-11-14", "rrsp", "in", 8000, account="RRSP|r1"),
        flow("2027-02-10", "rrsp", "in", 3000, account="RRSP|r1"),
    ]
    result = ty.summarize(2026, RULES_2026, HISTORY, inputs, flows, rules_by_year=RULES_BY_YEAR)
    assert list(result) == ["accounts", "lifetime", "stats", "needs_inputs", "defaults"]
    assert result["defaults"] == fixture["defaults"]
    assert result["accounts"] == fixture["accounts"]
    assert result["lifetime"] == fixture["lifetime"]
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
    # The FHSA opening year defaults to the first contribution's year, so
    # only RRSP and TFSA still need entering.
    assert result["needs_inputs"] == ["rrsp", "tfsa"]
    assert result["defaults"] == {"fhsa": {"opened_year": 2026, "first_contribution": "2026-04-01"}}
    stats = {s["key"]: s for s in result["stats"]}
    assert [s["key"] for s in result["stats"]] == [
        "rrsp_left", "tfsa_left", "fhsa_left", "rrsp_deadline"]
    for key in ("rrsp_left", "tfsa_left"):
        assert stats[key]["value"] is None
        assert stats[key]["detail"] == "Enter your room"
        assert stats[key]["tone"] is None
    assert stats["fhsa_left"]["value"] == 7000  # $8,000 first-year room less $1,000
    assert stats["rrsp_deadline"] == {
        "key": "rrsp_deadline", "label": "RRSP deadline", "unit": "date",
        "value": "2027-03-01", "detail": "For 2026 contributions", "tone": None}


def test_summarize_fhsa_needs_input_without_a_contribution_or_year():
    inputs = {"years": {"2026": {"fhsa": {}}}}
    flows = [flow("2026-04-01", "fhsa", "out", 500)]
    result = ty.summarize(2026, RULES_2026, HISTORY, inputs, flows, rules_by_year=RULES_BY_YEAR)
    assert result["defaults"] == {"fhsa": {"opened_year": None, "first_contribution": None}}
    assert "fhsa" in result["needs_inputs"]


def test_summarize_entered_fhsa_year_wins_over_the_default():
    inputs = {"fhsa": {"opened_year": 2025}}
    flows = [flow("2026-04-01", "fhsa", "in", 1000)]
    result = ty.summarize(2026, RULES_2026, HISTORY, inputs, flows, rules_by_year=RULES_BY_YEAR)
    fhsa = result["accounts"][2]
    assert fhsa["room"] == 16000  # $8,000 plus $8,000 carried from 2025
    assert result["defaults"]["fhsa"]["opened_year"] == 2026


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


# --- lifetime contributions --------------------------------------------------

def test_lifetime_totals_all_years_through_the_year_shown():
    flows = [
        flow("2012-03-01", "tfsa", "in", 5000),
        flow("2020-06-01", "tfsa", "out", 1500),
        flow("2026-02-03", "tfsa", "in", 7000),
        flow("2025-05-01", "fhsa", "in", 8000),
        flow("2026-04-01", "fhsa", "in", 8000),
        flow("2026-08-01", "fhsa", "out", 500),
        flow("2019-02-10", "rrsp", "in", 4000),
        flow("2026-11-14", "rrsp", "in", 2000.5),
        flow("2027-02-10", "rrsp", "in", 3000),  # after Dec 31, 2026: not yet in the total
    ]
    rrsp, tfsa, fhsa = ty.lifetime_totals(2026, RULES_2026, flows)
    rrsp_flows = rrsp.pop("flows")
    assert rrsp == {"kind": "rrsp", "label": "RRSP", "contributed": 6000.5, "withdrawn": 0,
                    "net": 6000.5, "first_year": 2019, "count": 2, "limit": None, "left": None}
    # The transactions behind the totals, oldest first, through Dec 31 only.
    assert rrsp_flows == [
        {"date": "2019-02-10", "direction": "in", "amount": 4000, "source": "portfolio",
         "account": "RRSP|a1", "label": "RRSP (Portfolio export)"},
        {"date": "2026-11-14", "direction": "in", "amount": 2000.5, "source": "portfolio",
         "account": "RRSP|a1", "label": "RRSP (Portfolio export)"},
    ]
    assert [(f["date"], f["direction"]) for f in tfsa["flows"]] == [
        ("2012-03-01", "in"), ("2020-06-01", "out"), ("2026-02-03", "in")]
    assert all(len(row["flows"]) == row["count"] for row in (tfsa, fhsa))
    assert (tfsa["contributed"], tfsa["withdrawn"], tfsa["net"], tfsa["first_year"]) == (12000, 1500, 10500, 2012)
    assert tfsa["limit"] is None and tfsa["left"] is None
    # Without the room walk every FHSA contribution counts against the limit.
    assert (fhsa["contributed"], fhsa["withdrawn"], fhsa["net"]) == (16000, 500, 15500)
    assert (fhsa["limit"], fhsa["left"], fhsa["first_year"]) == (40000, 24000, 2025)
    later = ty.lifetime_totals(2027, RULES_2027, flows)
    assert later[0]["contributed"] == 9000.5


def test_lifetime_totals_empty_and_capped():
    rows = ty.lifetime_totals(2026, RULES_2026, [])
    assert [r["kind"] for r in rows] == ["rrsp", "tfsa", "fhsa"]
    assert all(r["count"] == 0 and r["contributed"] == 0 and r["first_year"] is None for r in rows)
    assert all(r["flows"] == [] for r in rows)
    assert rows[2]["left"] == 40000
    over = ty.lifetime_totals(2026, RULES_2026, [flow("2026-01-05", "fhsa", "in", 45000)])
    assert over[2]["left"] == 0
    restored = ty.lifetime_totals(2026, RULES_2026, [flow("2026-01-05", "fhsa", "in", 45000)],
                                  fhsa_used=35000)
    assert restored[2]["left"] == 5000


def test_summarize_lifetime_row_uses_the_fhsa_room_walk():
    flows = [
        flow("2023-02-01", "fhsa", "in", 8000),
        flow("2024-02-01", "fhsa", "in", 8000),
        flow("2025-02-01", "fhsa", "in", 8000),
        flow("2026-02-01", "fhsa", "in", 8000),
        flow("2026-06-01", "fhsa", "out", 5000),
        flow("2027-01-15", "fhsa", "in", 13000),
    ]
    result = ty.summarize(2027, RULES_2027, None, {"fhsa": {"opened_year": 2023}}, flows,
                          rules_by_year=RULES_BY_YEAR)
    fhsa = result["lifetime"]["rows"][2]
    assert (fhsa["contributed"], fhsa["withdrawn"], fhsa["left"]) == (45000, 5000, 0)


def test_summarize_lifetime_through_date():
    result = ty.summarize(2025, RULES_2025, HISTORY, {}, [flow("2026-01-05", "tfsa", "in", 100)],
                          rules_by_year=RULES_BY_YEAR)
    assert result["lifetime"]["through"] == "2025-12-31"
    assert result["lifetime"]["rows"][1]["count"] == 0
