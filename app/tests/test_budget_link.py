from __future__ import annotations

import json
from datetime import date, datetime
from urllib.parse import quote

import pytest
from openpyxl import Workbook

from finance_hub.budget_api import BudgetPayloadCache
from finance_hub.budget_link import (
    PlanEvaluator,
    ScenarioStore,
    apply_budget_changes,
    compare_scenarios,
    earliest_ready_date,
    merge_saved_inputs,
    summarize_budget_changes,
    validate_budget_changes,
)
from finance_hub.idle_monitor import IdleMonitor
from finance_hub.portfolio_api import PortfolioRefreshJob
from finance_hub.server import make_handler

from .http_server_fixture import request_json as _request, serve

START = date(2026, 1, 1)


def _inputs(**overrides):
    base = {
        "starting_portfolio": 300_000,
        "annual_spending": 40_000,
        "annual_retirement_income": 0,
        "annual_contribution": 20_000,
        "nominal_return": 0.06,
        "inflation_rate": 0.02,
        "effective_tax_rate": 0.0,
        "annual_volatility": 0.12,
        "date_of_birth": "1990-01-01",
        "plan_through_age": 95,
        "retirement_start_date": "2046-01-01",
        "income_streams": [],
        "spending_phases": [],
        "one_time_events": [],
    }
    base.update(overrides)
    return base


def _fake_forecaster(calls=None):
    """Success climbs with retirement year and contributions, falls with
    spending: monotonic, instant, and easy to reason about."""
    def forecast(inputs, *, start_date, simulations=10_000):
        if calls is not None:
            calls.append(inputs["retirement_start_date"])
        retire = date.fromisoformat(inputs["retirement_start_date"])
        if inputs.get("date_of_birth") and retire.year >= 1990 + inputs["plan_through_age"]:
            raise ValueError("plan_through_age must end after retirement starts")
        years = retire.year - start_date.year + (retire.month - start_date.month) / 12
        score = 0.5 + years / 40 + inputs["annual_contribution"] / 400_000 - inputs["annual_spending"] / 400_000
        return {
            "retirement_start_date": retire.isoformat(),
            "probabilistic": {"success_probability": max(0.0, min(1.0, score))},
        }
    return forecast


# ------------------------------------------------------------ budget math --
def test_budget_changes_split_into_savings_and_spending():
    changes = validate_budget_changes({"Salary": 1200, "Food": 600, "Rent": -2400, "Transit": 0})
    assert changes == {"Salary": 1200.0, "Food": 600.0, "Rent": -2400.0}
    summary = summarize_budget_changes(changes)
    # Raising Food's budget from -1000 to -400 is 600 less spending.
    assert summary == {"annual_savings_change": -600.0, "annual_spending_change": 1800.0}


@pytest.mark.parametrize("raw", [{"Nope": 1}, {"Food": "1"}, {"Food": float("nan")}, ["Food"], {"Food": True}])
def test_invalid_budget_changes_are_rejected(raw):
    with pytest.raises(ValueError):
        validate_budget_changes(raw)


def test_apply_budget_changes_moves_contribution_and_spending():
    inputs = _inputs(spending_phases=[
        {"name": "Early", "annual_amount": 50_000, "start_date": "2046-01-01", "end_date": "2056-01-01"},
        {"name": "Late", "annual_amount": 500, "start_date": "2056-01-01", "end_date": None},
    ])
    result = apply_budget_changes(inputs, {"Food": -1200, "Salary": 3000})
    assert result["annual_contribution"] == 21_800
    assert result["annual_spending"] == 41_200
    assert [row["annual_amount"] for row in result["spending_phases"]] == [51_200, 1_700]
    assert inputs["annual_contribution"] == 20_000  # the input is not mutated

    trimmed = apply_budget_changes(inputs, {"Food": 6000})
    assert trimmed["spending_phases"][1]["annual_amount"] == 0  # floored at zero

    kept = apply_budget_changes(inputs, {"Food": -1200}, carry_into_retirement=False)
    assert kept["annual_spending"] == 40_000
    assert kept["annual_contribution"] == 18_800

    floored = apply_budget_changes(inputs, {"Rent": -50_000}, carry_into_retirement=False)
    assert floored["annual_contribution"] == 0


def test_apply_budget_changes_passes_other_inputs_through():
    inputs = _inputs(tax={"province": "ON"}, income_streams=[{"name": "CPP", "tax_treatment": "taxable"}])
    result = apply_budget_changes(inputs, {"Food": 100})
    assert result["tax"] == {"province": "ON"}
    assert result["income_streams"] == inputs["income_streams"]


def test_merge_saved_inputs_matches_the_retirement_tab():
    defaults = _inputs(retirement_start_date="2026-03-01")
    merged = merge_saved_inputs(defaults, {"annual_spending": 1, "retirement_start_date": "2025-01-01"})
    assert merged["annual_spending"] == 1
    assert merged["retirement_start_date"] == "2026-03-01"
    assert merge_saved_inputs(defaults, None) == defaults


def test_merge_saved_inputs_layers_tax_settings_like_the_retirement_tab():
    defaults = _inputs(date_of_birth=None, tax={
        "enabled": True, "province": "ON", "withdrawal_order": "auto",
        "accounts": {"registered": 100, "tfsa": 50},
    })
    assert "tax" not in merge_saved_inputs(defaults, {})  # no date of birth: flat-rate path
    merged = merge_saved_inputs(defaults, {
        "date_of_birth": "1990-01-01",
        "tax": {"province": "BC", "withdrawal_order": "auto", "accounts": {"tfsa": 75}},
    })
    assert merged["tax"] == {
        "province": "BC", "withdrawal_order": "auto", "accounts": {"registered": 100, "tfsa": 75},
    }


# ------------------------------------------------------------ evaluation --
def test_earliest_ready_date_bisects_to_the_first_passing_month():
    calls = []
    ready = earliest_ready_date(_inputs(), start_date=START, target_success=0.9, forecaster=_fake_forecaster(calls))
    # 0.5 + years/40 + 0.05 - 0.1 >= 0.9  ->  years >= 18
    assert ready == date(2044, 1, 1)
    assert len(calls) < 15


def test_earliest_ready_date_steps_back_from_an_invalid_far_end():
    # Plan through age 65 ends in 2055, inside the 45-year search window.
    ready = earliest_ready_date(
        _inputs(plan_through_age=65), start_date=START, target_success=0.9, forecaster=_fake_forecaster()
    )
    assert ready == date(2044, 1, 1)


def test_earliest_ready_date_is_none_when_out_of_reach():
    assert earliest_ready_date(
        _inputs(annual_spending=2_000_000), start_date=START, forecaster=_fake_forecaster()
    ) is None


def test_impact_reports_both_plans_and_the_difference():
    evaluator = PlanEvaluator(_fake_forecaster())
    # Spending 4,000 less a year: +4,000 contributions and -4,000 retirement spending.
    result = evaluator.impact(_inputs(), {"Food": 4000}, start_date=START, target_success=0.9)
    assert result["changes"] == {"annual_savings_change": 4000.0, "annual_spending_change": -4000.0}
    assert result["delta"]["success_probability"] == pytest.approx(0.02)
    assert result["baseline"]["ready_date"] == "2044-01-01"
    assert result["delta"]["ready_months"] < 0
    assert result["scenario"]["ready_age"] == pytest.approx(
        (date.fromisoformat(result["scenario"]["ready_date"]) - date(1990, 1, 1)).days / 365.2425
    )


def test_evaluator_memoizes_the_baseline():
    calls = []
    evaluator = PlanEvaluator(_fake_forecaster(calls))
    evaluator.impact(_inputs(), {"Food": 100}, start_date=START, target_success=0.9)
    first = len(calls)
    evaluator.impact(_inputs(), {"Food": 200}, start_date=START, target_success=0.9)
    assert len(calls) - first < first  # the baseline came from the cache


def test_odds_can_come_before_the_ready_date():
    calls = []
    evaluator = PlanEvaluator(_fake_forecaster(calls))
    quick = evaluator.impact(_inputs(), {"Food": 4000}, start_date=START, target_success=0.9, include_ready=False)
    assert len(calls) == 2
    assert quick["scenario"]["ready_pending"] is True
    assert quick["scenario"]["ready_date"] is None
    assert quick["delta"]["ready_months"] is None
    full = evaluator.impact(_inputs(), {"Food": 4000}, start_date=START, target_success=0.9)
    assert full["scenario"]["ready_pending"] is False
    assert full["baseline"]["ready_date"] == "2044-01-01"
    assert full["delta"]["success_probability"] == quick["delta"]["success_probability"]
    before = len(calls)
    evaluator.impact(_inputs(), {"Food": 4000}, start_date=START, target_success=0.9)
    assert len(calls) == before  # both halves are cached


def test_real_forecaster_rewards_spending_less():
    evaluator = PlanEvaluator()
    result = evaluator.impact(
        _inputs(retirement_start_date="2050-01-01"), {"Food": 6000, "Entertainment": 2000},
        start_date=START, target_success=0.9,
    )
    assert result["delta"]["success_probability"] > 0
    assert result["scenario"]["ready_date"] <= result["baseline"]["ready_date"]


# ------------------------------------------------------------- scenarios --
def test_scenario_store_saves_replaces_and_deletes(tmp_path):
    store = ScenarioStore(tmp_path / "nested" / "scenarios.json")
    assert store.list() == []
    store.save({"name": "  Cut  dining ", "year": 2026, "budget_changes": {"Food": 1200},
                "cells": {"Food": {"2026-01": -100}}})
    store.save({"name": "cut dining", "budget_changes": {"Food": 2400}, "carry_into_retirement": False})
    store.save({"name": "A raise", "budget_changes": {"Salary": 5000}})
    rows = store.list()
    assert [row["name"] for row in rows] == ["A raise", "cut dining"]
    assert rows[1]["budget_changes"] == {"Food": 2400.0}
    assert rows[1]["carry_into_retirement"] is False
    assert json.loads((tmp_path / "nested" / "scenarios.json").read_text())["version"] == 1
    assert store.delete("CUT DINING") is True
    assert store.delete("cut dining") is False
    assert [row["name"] for row in store.list()] == ["A raise"]


@pytest.mark.parametrize("body", [
    {"name": "", "budget_changes": {}},
    {"name": "x" * 61, "budget_changes": {}},
    {"name": "ok", "budget_changes": {"Nope": 1}},
    {"name": "ok", "budget_changes": {}, "carry_into_retirement": "yes"},
    {"name": "ok", "budget_changes": {}, "cells": {"Food": {"Jan": 1}}},
    {"name": "ok", "budget_changes": {}, "year": 12},
])
def test_scenario_store_rejects_bad_scenarios(tmp_path, body):
    with pytest.raises(ValueError):
        ScenarioStore(tmp_path / "s.json").save(body)


def test_compare_scenarios_ranks_against_one_baseline():
    evaluator = PlanEvaluator(_fake_forecaster())
    result = compare_scenarios(evaluator, _inputs(), [
        {"name": "Save more", "budget_changes": {"Food": 8000}},
        {"name": "Spend more", "budget_changes": {"Entertainment": -8000}},
        {"name": "Broken", "budget_changes": {"Nope": 1}},
    ], start_date=START, target_success=0.9)
    by_name = {row["name"]: row for row in result["scenarios"]}
    assert by_name["Save more"]["delta"]["success_probability"] > 0
    assert by_name["Spend more"]["delta"]["success_probability"] < 0
    assert "error" in by_name["Broken"]


# ---------------------------------------------------------------- server --
def _workbook(path):
    workbook = Workbook()
    journal = workbook.active
    journal.title = "Journal"
    journal.append(["Journal"])
    journal.append(["Date", "Debit", "Credit", "Amount", "Note"])
    journal.append([datetime(2026, 2, 28), "Food", "Cash", 590, "Groceries"])
    journal.append([datetime(2026, 2, 28), "Cash", "Salary", 5000, "Pay"])
    budget = workbook.create_sheet("Budget")
    budget.cell(13, 2, datetime(2026, 2, 28))
    ledger = workbook.create_sheet("Ledger")
    ledger.append(["Ledger"])
    ledger.append(["Account", "Beginning Balance"])
    ledger.append(["Cash", 1000])
    workbook.save(path)


@pytest.fixture
def link_server(tmp_path):
    workbook_path = tmp_path / "Personal Budget.xlsx"
    _workbook(workbook_path)
    payload_path = tmp_path / "portfolio_payload.json"
    payload_path.write_text(json.dumps({
        "generated_at": "2026-02-28T12:00:00-05:00",
        "payload": {"as_of_date": "2026-02-28", "total_value_cad": 300_000},
    }), encoding="utf-8")
    handler = make_handler(
        object(), BudgetPayloadCache(workbook_path),
        PortfolioRefreshJob(tmp_path / "portfolio.xlsx", payload_path),
        payload_path, IdleMonitor(timeout_seconds=60), workbook_path,
        plan_evaluator=PlanEvaluator(_fake_forecaster()),
    )
    with serve(handler) as base_url:
        yield base_url, tmp_path


def test_impact_endpoint_accepts_live_or_saved_inputs(link_server):
    base_url, _ = link_server
    status, data = _request(base_url, "POST", "/api/budget-link/impact", {
        "inputs": _inputs(), "budget_changes": {"Food": 4000},
    })
    assert status == 200, data
    assert data["target_success"] == 0.9
    assert data["delta"]["success_probability"] == pytest.approx(0.02)

    status, data = _request(base_url, "POST", "/api/budget-link/impact", {
        "saved_inputs": {"date_of_birth": "1990-01-01", "retirement_start_date": "2040-01-01"},
        "budget_changes": {"Food": 4000}, "target_success": 0.8,
    })
    assert status == 200, data
    assert data["baseline"]["annual_contribution"] >= 0
    assert data["baseline"]["retirement_start_date"] == "2040-01-01"


def test_impact_endpoint_rejects_bad_requests(link_server):
    base_url, _ = link_server
    for body in (
        {"inputs": _inputs(), "budget_changes": {"Nope": 1}},
        {"inputs": _inputs(), "target_success": 1.5},
        {"inputs": _inputs(), "carry_into_retirement": "no"},
    ):
        status, data = _request(base_url, "POST", "/api/budget-link/impact", body)
        assert status == 400 and data["error"]


def test_scenario_endpoints_round_trip(link_server):
    base_url, tmp_path = link_server
    status, saved = _request(base_url, "POST", "/api/scenarios", {
        "name": "Cut dining & fun", "year": 2026, "budget_changes": {"Food": 2400},
    })
    assert status == 200 and saved["name"] == "Cut dining & fun"
    assert (tmp_path / "budget_scenarios.json").is_file()

    status, listing = _request(base_url, "GET", "/api/scenarios")
    assert [row["name"] for row in listing["scenarios"]] == ["Cut dining & fun"]

    status, compared = _request(base_url, "POST", "/api/scenarios/compare", {"inputs": _inputs()})
    assert status == 200
    assert compared["scenarios"][0]["delta"]["success_probability"] > 0

    status, _ = _request(base_url, "DELETE", "/api/scenarios/" + quote("Cut dining & fun"))
    assert status == 200
    status, data = _request(base_url, "DELETE", "/api/scenarios/" + quote("Cut dining & fun"))
    assert status == 400 and "No scenario" in data["error"]


@pytest.mark.parametrize("hint, budget", [
    (date(2043, 6, 1), 8), (date(2044, 1, 1), 8), (date(2044, 9, 1), 8),
    (date(2030, 1, 1), 16), (date(2069, 1, 1), 16),
])
def test_hint_finds_the_same_date_with_fewer_forecasts(hint, budget):
    calls = []
    ready = earliest_ready_date(
        _inputs(), start_date=START, target_success=0.9, forecaster=_fake_forecaster(calls), hint=hint
    )
    assert ready == date(2044, 1, 1)
    assert len(set(calls)) <= budget  # a full search takes about 11


def test_hint_handles_an_out_of_reach_plan():
    assert earliest_ready_date(
        _inputs(annual_spending=2_000_000), start_date=START,
        forecaster=_fake_forecaster(), hint=date(2044, 1, 1),
    ) is None
    assert earliest_ready_date(
        _inputs(annual_spending=0, annual_contribution=400_000), start_date=START,
        forecaster=_fake_forecaster(), hint=date(2044, 1, 1),
    ) == START
