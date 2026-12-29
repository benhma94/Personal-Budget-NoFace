from __future__ import annotations

from datetime import date

import pytest

from finance_hub.retirement import build_retirement_defaults, forecast_retirement

START = date(2026, 1, 1)


def _inputs(**overrides) -> dict:
    values = {
        "starting_portfolio": 600_000.0,
        "annual_spending": 50_000.0,
        "annual_retirement_income": 0.0,
        "nominal_return": 0.05,
        "inflation_rate": 0.02,
        "annual_volatility": 0.10,
        "date_of_birth": "1961-01-01",
        "plan_through_age": 95,
        "retirement_start_date": "2026-01-01",
        "income_streams": [
            {"name": "CPP", "annual_amount": 12_000, "start_date": "2026-01-01", "tax_treatment": "cpp"},
            {"name": "OAS", "annual_amount": 9_000, "start_date": "2026-01-01", "tax_treatment": "oas"},
        ],
        "tax": {
            "province": "ON",
            "accounts": {
                "registered": 300_000,
                "tfsa": 100_000,
                "non_registered": 200_000,
                "non_registered_cost_base": 150_000,
            },
        },
    }
    values.update(overrides)
    return values


def test_tax_mode_returns_legacy_shape_plus_tax_detail():
    result = forecast_retirement(_inputs(), start_date=START)

    assert {row["key"] for row in result["scenarios"]} == {"conservative", "base", "optimistic"}
    assert 0 <= result["probabilistic"]["success_probability"] <= 1
    tax = result["tax"]
    assert tax["province"] == "ON"
    assert len(tax["strategies"]) == 4
    assert sum(row["selected"] for row in tax["strategies"]) == 1
    assert tax["years"][0]["age"] == 65
    assert tax["years"][0]["tax"] > 0
    assert result["summary"]["first_year_tax"] > 0


def test_auto_picks_the_order_that_lasts_longest_then_largest_estate():
    tax = forecast_retirement(_inputs(), start_date=START)["tax"]
    selected = next(row for row in tax["strategies"] if row["selected"])

    def rank(row):
        lasts = float("inf") if row["lasts_full_plan"] else row["depletion_age"]
        return (lasts, row["after_tax_estate"])

    assert rank(selected) == max(rank(row) for row in tax["strategies"])
    assert tax["selected_strategy"] == tax["best_strategy"]


def test_pinned_order_is_used():
    inputs = _inputs()
    inputs["tax"]["withdrawal_order"] = "rrsp_nonreg_tfsa"
    tax = forecast_retirement(inputs, start_date=START)["tax"]
    assert tax["selected_strategy"] == "rrsp_nonreg_tfsa"
    first = tax["years"][0]["withdrawals"]
    assert first["registered"] > 0 and first["tfsa"] == 0


def test_tfsa_only_with_no_growth_matches_tax_free_spending():
    inputs = _inputs(
        starting_portfolio=100_000,
        annual_spending=10_000,
        nominal_return=0.0,
        inflation_rate=0.0,
        annual_volatility=0.0,
        income_streams=[],
        tax={"province": "ON", "accounts": {"tfsa": 1}},
    )
    result = forecast_retirement(inputs, start_date=START)
    base = next(row for row in result["scenarios"] if row["key"] == "base")
    assert result["tax"]["years"][0]["tax"] == pytest.approx(0)
    assert base["depletion_date"] == "2036-01-01"


def test_registered_money_costs_more_than_tfsa_money():
    common = dict(income_streams=[], nominal_return=0.03, inflation_rate=0.02, annual_volatility=0.0)
    tfsa = forecast_retirement(
        _inputs(**common, tax={"province": "ON", "accounts": {"tfsa": 1}}), start_date=START
    )
    rrsp = forecast_retirement(
        _inputs(**common, tax={"province": "ON", "accounts": {"registered": 1}}), start_date=START
    )
    tfsa_base = next(row for row in tfsa["scenarios"] if row["key"] == "base")
    rrsp_base = next(row for row in rrsp["scenarios"] if row["key"] == "base")
    assert rrsp["summary"]["gross_annual_draw"] > tfsa["summary"]["gross_annual_draw"]
    assert rrsp_base["depletion_date"] < tfsa_base["depletion_date"]


def test_rrif_minimum_forces_withdrawals_from_age_71():
    inputs = _inputs(
        annual_spending=0,
        income_streams=[],
        date_of_birth="1955-06-01",
        tax={"province": "ON", "accounts": {"registered": 1}, "withdrawal_order": "nonreg_tfsa_rrsp"},
    )
    years = forecast_retirement(inputs, start_date=START)["tax"]["years"]
    at_71 = next(row for row in years if row["age"] == 71)
    assert at_71["withdrawals"]["registered"] == pytest.approx(at_71["rrif_minimum"])
    assert at_71["rrif_minimum"] > 0
    # After-tax surplus from a forced minimum is reinvested, not lost.
    assert at_71["reinvested"] > 0


def test_tax_mode_requires_date_of_birth_and_valid_inputs():
    with pytest.raises(ValueError, match="date_of_birth is required"):
        forecast_retirement(_inputs(date_of_birth=None), start_date=START)
    with pytest.raises(ValueError, match="province must be one of"):
        forecast_retirement(_inputs(tax={"province": "ZZ"}), start_date=START)
    with pytest.raises(ValueError, match="withdrawal_order"):
        forecast_retirement(_inputs(tax={"withdrawal_order": "random"}), start_date=START)
    with pytest.raises(ValueError, match="tax_treatment"):
        forecast_retirement(_inputs(income_streams=[{
            "name": "x", "annual_amount": 1, "start_date": "2026-01-01", "tax_treatment": "bogus",
        }]), start_date=START)


def test_without_tax_object_the_flat_rate_path_is_unchanged():
    inputs = _inputs(effective_tax_rate=0.0)
    inputs.pop("tax")
    result = forecast_retirement(inputs, start_date=START)
    assert "tax" not in result


def test_province_changes_lifetime_tax():
    on = forecast_retirement(_inputs(), start_date=START)["tax"]
    inputs = _inputs()
    inputs["tax"]["province"] = "AB"
    ab = forecast_retirement(inputs, start_date=START)["tax"]
    assert ab["province_name"] == "Alberta"
    on_tax = next(r for r in on["strategies"] if r["key"] == "nonreg_rrsp_tfsa")["lifetime_tax"]
    ab_tax = next(r for r in ab["strategies"] if r["key"] == "nonreg_rrsp_tfsa")["lifetime_tax"]
    assert on_tax != ab_tax


def test_defaults_bucket_portfolio_accounts_for_tax():
    budget = {
        "latest_period": "2026-06",
        "latest_transaction_date": "2026-06-30",
        "ytd": {"2026-06": {"spending": 20_000, "income": 0}},
        "monthly": {"2026-06": {"income": 0, "savings_rate": None}},
        "periods": ["2026-06"],
    }
    portfolio = {"payload": {
        "as_of_date": "2026-06-30",
        "total_value_cad": 400_000,
        "account_breakdown": [
            {"account_type": "RRSP", "value_cad": 100_000},
            {"account_type": "LIRA", "value_cad": 50_000},
            {"account_type": "TFSA", "value_cad": 80_000},
            {"account_type": "Non-registered", "value_cad": 150_000},
            {"account_type": "RESP", "value_cad": 20_000},
        ],
        "account_positions": [
            {"account_type": "Non-registered", "value_cad": 140_000, "total_acb": 90_000},
        ],
    }}
    tax = build_retirement_defaults(budget, portfolio)["defaults"]["tax"]
    assert tax["province"] == "ON"
    assert tax["accounts"]["registered"] == 150_000
    assert tax["accounts"]["tfsa"] == 80_000
    assert tax["accounts"]["non_registered"] == 150_000
    # 90k ACB on positions plus 10k of cash at cost.
    assert tax["accounts"]["non_registered_cost_base"] == 100_000


def test_tax_monte_carlo_median_compounds_at_the_entered_return():
    # No spending and no income: the accounts just grow, so the median path
    # should land on the Base scenario, which compounds at the entered return.
    inputs = _inputs(annual_spending=0.0, income_streams=[], annual_volatility=0.15, plan_through_age=70)

    result = forecast_retirement(inputs, start_date=START, simulations=4_000)

    base = next(row for row in result["scenarios"] if row["key"] == "base")
    median = result["probabilistic"]["ending_balance_percentiles"]["p50"]
    assert median == pytest.approx(base["ending_balance"], rel=0.05)


def test_each_years_sources_add_up_to_its_uses_for_the_drill_down():
    """The Retirement drill-down shows a year's sources beside spending, tax and
    reinvested money; while savings last the two totals are the same."""
    years = forecast_retirement(_inputs(), start_date=START)["tax"]["years"]
    funded = [row for row in years if not row["shortfall"]]
    assert len(funded) > 10
    for row in funded:
        sources = (sum(row["withdrawals"].values()) + row["cpp"] + row["oas"]
                   + row["other_taxable_income"] + row["after_tax_income"])
        uses = row["spending"] + row["tax"] + row["reinvested"]
        if sum(row["balances"].values()) > 1.0:
            assert sources == pytest.approx(uses, abs=0.01), row["age"]
