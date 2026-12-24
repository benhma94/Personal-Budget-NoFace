"""Tax-aware retirement forecast across RRSP/RRIF, TFSA and non-registered money.

Runs on yearly periods in today's dollars. Each retirement year it works out
the cash still needed after spending, after-tax income and CPP/OAS, then draws
it from the accounts in a chosen order, paying real federal and provincial tax
(``canada_tax``) on CPP, OAS, registered withdrawals and the taxable part of
non-registered capital gains. RRIF minimums are forced from age 71.

Several withdrawal orders are compared on the base return; the one whose money
lasts longest (ties: larger after-tax estate) is used for the stress cases and
the Monte Carlo. Every order runs in one vectorized batch, and the Monte Carlo
taxes all paths at once.
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any

import numpy as np

from . import canada_tax as ct

REGISTERED, NON_REGISTERED, TFSA = 0, 1, 2
ACCOUNT_KEYS = ("registered", "non_registered", "tfsa")
TAX_TREATMENTS = ("after_tax", "taxable", "cpp", "oas")
BRACKET_FILL_TARGET = ct.FEDERAL.brackets[0][0]
_BISECTION_STEPS = 24
_EPSILON = 1e-6

STRATEGIES: dict[str, dict[str, Any]] = {
    "nonreg_rrsp_tfsa": {
        "label": "Non-registered, then RRSP/RRIF, then TFSA",
        "short": "Non-reg → RRSP → TFSA",
        "order": (NON_REGISTERED, REGISTERED, TFSA),
        "fill": False,
    },
    "rrsp_nonreg_tfsa": {
        "label": "RRSP/RRIF first, then non-registered, then TFSA",
        "short": "RRSP → Non-reg → TFSA",
        "order": (REGISTERED, NON_REGISTERED, TFSA),
        "fill": False,
    },
    "nonreg_tfsa_rrsp": {
        "label": "Non-registered, then TFSA, RRSP/RRIF last",
        "short": "Non-reg → TFSA → RRSP",
        "order": (NON_REGISTERED, TFSA, REGISTERED),
        "fill": False,
    },
    "bracket_fill": {
        "label": "Fill the lowest bracket from RRSP/RRIF each year, then non-registered, then TFSA",
        "short": "Fill low bracket from RRSP",
        "order": (NON_REGISTERED, TFSA, REGISTERED),
        "fill": True,
    },
}
DEFAULT_WITHDRAWAL_ORDER = "auto"
_DAYS_PER_YEAR = 365.2425


# ---------------------------------------------------------------- inputs --
def parse_tax_inputs(raw: Any, starting_portfolio: float) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("tax must be an object")
    juris = ct.province(raw.get("province"))
    order = str(raw.get("withdrawal_order") or DEFAULT_WITHDRAWAL_ORDER)
    if order != "auto" and order not in STRATEGIES:
        raise ValueError(f"tax.withdrawal_order must be auto or one of {', '.join(STRATEGIES)}")
    accounts_raw = raw.get("accounts") or {}
    if not isinstance(accounts_raw, dict):
        raise ValueError("tax.accounts must be an object")
    values = {}
    for key in (*ACCOUNT_KEYS, "non_registered_cost_base"):
        value = accounts_raw.get(key, 0.0)
        if value is None:
            value = 0.0
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"tax.accounts.{key} must be a number")
        if value < 0:
            raise ValueError(f"tax.accounts.{key} must be non-negative")
        values[key] = float(value)
    values["non_registered_cost_base"] = min(
        values["non_registered_cost_base"], values["non_registered"]
    )

    entered_total = sum(values[key] for key in ACCOUNT_KEYS)
    if entered_total > 0:
        scale = starting_portfolio / entered_total
        mix = {key: values[key] / entered_total for key in ACCOUNT_KEYS}
        cost_share = (
            values["non_registered_cost_base"] / values["non_registered"]
            if values["non_registered"] > 0 else 1.0
        )
        mix_source = "accounts"
    else:
        scale = 1.0
        mix = {"registered": 0.0, "non_registered": 1.0, "tfsa": 0.0}
        cost_share = 1.0
        mix_source = "no account balances entered; treated as non-registered at cost"
    balances = {key: starting_portfolio * mix[key] for key in ACCOUNT_KEYS}
    return {
        "province": juris.code,
        "withdrawal_order": order,
        "entered_accounts": values,
        "scale_to_starting_portfolio": scale,
        "mix": mix,
        "mix_source": mix_source,
        "balances": balances,
        "cost_base": balances["non_registered"] * cost_share,
    }


# ------------------------------------------------------------- periods --
def _rate(rows: list[dict[str, Any]], point: date, treatment: str | None = None) -> float:
    return sum(
        row["annual_amount"] for row in rows
        if (treatment is None or row.get("tax_treatment", "after_tax") == treatment)
        and row["start_date"] <= point
        and (row["end_date"] is None or point < row["end_date"])
    )


def _average_rates(
    start: date, end: date, streams: list[dict[str, Any]], phases: list[dict[str, Any]]
) -> dict[str, float]:
    """Time-weighted annual rates over [start, end)."""
    boundaries = {start, end}
    for row in (*streams, *phases):
        for boundary in (row["start_date"], row["end_date"]):
            if boundary is not None and start < boundary < end:
                boundaries.add(boundary)
    ordered = sorted(boundaries)
    total_days = (end - start).days
    result = {"spending": 0.0, **{key: 0.0 for key in TAX_TREATMENTS}}
    if total_days <= 0:
        return result
    for left, right in zip(ordered, ordered[1:]):
        weight = (right - left).days / total_days
        result["spending"] += _rate(phases, left) * weight
        for key in TAX_TREATMENTS:
            result[key] += _rate(streams, left, key) * weight
    return result


def _boundaries(forecast_start: date, retirement_start: date, plan_end: date, add_years) -> list[date]:
    points = [forecast_start]
    year = 1
    while True:
        point = add_years(forecast_start, year)
        if point >= plan_end:
            break
        points.append(point)
        year += 1
    points.append(plan_end)
    if forecast_start < retirement_start < plan_end and retirement_start not in points:
        points.append(retirement_start)
        points.sort()
    return points


def _age_years(birth: date, point: date) -> int:
    years = point.year - birth.year
    if (point.month, point.day) < (birth.month, birth.day):
        years -= 1
    return years


# ------------------------------------------------------------ simulate --
class _Context:
    def __init__(self, *, province_code: str, periods: list[dict[str, Any]]):
        self.province = province_code
        self.periods = periods


def _tax(ctx: _Context, taxable, age, pension, oas):
    return ct.total_tax(
        taxable, province_code=ctx.province, age=age, pension_income=pension, oas_income=oas
    )


def _simulate(
    ctx: _Context,
    *,
    growth: np.ndarray,          # (n, periods) real growth factor per period
    deflator: np.ndarray,        # (periods,) inflation factor per period (for cost base)
    order: np.ndarray,           # (n, 3) account ids in withdrawal order
    fill: np.ndarray,            # (n,) bool, bracket-fill strategy
    start_balances: dict[str, float],
    start_cost_base: float,
    contribution_mix: dict[str, float],
    record: bool = False,
) -> dict[str, Any]:
    n = growth.shape[0]
    reg = np.full(n, start_balances["registered"], dtype=float)
    non = np.full(n, start_balances["non_registered"], dtype=float)
    tfsa = np.full(n, start_balances["tfsa"], dtype=float)
    acb = np.full(n, start_cost_base, dtype=float)
    alive = np.ones(n, dtype=bool)
    depleted_on = np.full(n, -1.0)  # ordinal of depletion date
    lifetime_tax = np.zeros(n)
    rows: list[dict[str, Any]] = []
    totals = [reg + non + tfsa]

    def apply_event(amount: float) -> None:
        nonlocal reg, non, tfsa, acb
        if amount >= 0:
            non = non + amount
            acb = acb + amount
            return
        total = reg + non + tfsa
        share = np.where(total > 0, np.clip(1 + amount / np.where(total > 0, total, 1), 0, 1), 0.0)
        reg, non, tfsa, acb = reg * share, non * share, tfsa * share, acb * share

    first = ctx.periods[0] if ctx.periods else None
    if first is not None and first["opening_event"]:
        apply_event(first["opening_event"])
        totals[0] = reg + non + tfsa

    for index, period in enumerate(ctx.periods):
        f = period["fraction"]
        if not period["retired"]:
            reg *= growth[:, index]
            non *= growth[:, index]
            tfsa *= growth[:, index]
            acb /= deflator[index]
            contribution = period["contribution"] * f
            reg += contribution * contribution_mix["registered"]
            tfsa += contribution * contribution_mix["tfsa"]
            non += contribution * contribution_mix["non_registered"]
            acb += contribution * contribution_mix["non_registered"]
            for amount in period["events"]:
                apply_event(amount)
            totals.append(reg + non + tfsa)
            continue

        # ---- retirement year: all amounts annualized, cash = annual * f ----
        rates = period["rates"]
        age = period["age"]
        negative_events = -sum(a for a in period["events"] if a < 0)
        base_taxable = rates["taxable"] + rates["cpp"] + rates["oas"]
        need = (
            rates["spending"] + negative_events / f
            - rates["after_tax"] - base_taxable
        )
        avail = np.stack([reg, non, tfsa]) / f            # (3, n) annualized capacity
        gain_share = np.where(non > 0, np.clip(1 - acb / np.where(non > 0, non, 1), 0, 1), 0.0)
        incl = np.stack([
            np.ones(n), ct.CAPITAL_GAINS_INCLUSION * gain_share, np.zeros(n)
        ])                                                 # taxable share per $ withdrawn
        draw = np.zeros((3, n))

        forced = ct.rrif_minimum_factor(age) * reg         # annual minimum on balance
        rrif_minimum = np.minimum(forced, avail[REGISTERED]) * f
        if np.any(fill):
            topup = np.maximum(BRACKET_FILL_TARGET - base_taxable, 0.0)
            forced = np.where(fill, np.maximum(forced, topup), forced)
        draw[REGISTERED] = np.minimum(forced, avail[REGISTERED])
        draw *= alive

        def taxable_of(d):
            return base_taxable + d[REGISTERED] + incl[NON_REGISTERED] * d[NON_REGISTERED]

        def tax_of(d):
            return _tax(ctx, taxable_of(d), age, d[REGISTERED], rates["oas"])

        remaining = need + tax_of(draw) - draw.sum(axis=0)
        remaining = np.where(alive, remaining, 0.0)

        for slot in range(3):
            account = order[:, slot]
            todo = remaining > _EPSILON
            if not np.any(todo):
                break
            cols = np.arange(n)
            cap = avail[account, cols] - draw[account, cols]
            share = incl[account, cols]
            base_draw = draw.copy()
            base_tax = tax_of(base_draw)

            def net_of(x):
                trial = base_draw.copy()
                trial[account, cols] += x
                return x - (tax_of(trial) - base_tax)

            full_net = net_of(cap)
            take_all = todo & (full_net <= remaining + _EPSILON)
            solve = todo & ~take_all
            x = np.where(take_all, cap, 0.0)
            if np.any(solve):
                tax_free = share <= 0
                x = np.where(solve & tax_free, remaining, x)
                bisect = solve & ~tax_free
                if np.any(bisect):
                    lo = np.where(bisect, remaining, 0.0)
                    hi = np.where(bisect, cap, 0.0)
                    for _ in range(_BISECTION_STEPS):
                        mid = (lo + hi) / 2
                        too_little = net_of(mid) < remaining
                        lo = np.where(bisect & too_little, mid, lo)
                        hi = np.where(bisect & ~too_little, mid, hi)
                    x = np.where(bisect, hi, x)
            x = np.where(todo, x, 0.0)
            draw[account, cols] += x
            remaining = np.where(todo, need + tax_of(draw) - draw.sum(axis=0), remaining)

        year_tax_annual = tax_of(draw)
        short = alive & (remaining > max(_EPSILON, 1e-7 * abs(need)))
        surplus = np.where(alive, np.maximum(-remaining, 0.0), 0.0)
        surplus = np.minimum(surplus, draw.sum(axis=0))  # only reinvest forced draws

        cash = draw * f
        sold_share = np.where(non > 0, np.clip(cash[NON_REGISTERED] / np.where(non > 0, non, 1), 0, 1), 0.0)
        reg = np.maximum(reg - cash[REGISTERED], 0.0)
        non = np.maximum(non - cash[NON_REGISTERED], 0.0)
        acb = acb * (1 - sold_share)
        tfsa = np.maximum(tfsa - cash[TFSA], 0.0)
        deposit = surplus * f
        to_tfsa = np.minimum(deposit, ct.TFSA_ANNUAL_LIMIT * f)
        tfsa += to_tfsa
        non += deposit - to_tfsa
        acb += deposit - to_tfsa
        lifetime_tax += np.where(alive, year_tax_annual * f, 0.0)

        if np.any(short):
            funded = np.clip(
                (draw.sum(axis=0) - year_tax_annual + 0.0) / max(need, _EPSILON), 0.0, 1.0
            )
            span = period["end"].toordinal() - period["start"].toordinal()
            depleted_on = np.where(
                short, period["start"].toordinal() + funded * span, depleted_on
            )
            alive = alive & ~short
            reg = np.where(short, 0.0, reg)
            non = np.where(short, 0.0, non)
            tfsa = np.where(short, 0.0, tfsa)
            acb = np.where(short, 0.0, acb)

        for amount in period["events"]:
            if amount > 0:
                apply_event(amount)
        reg *= growth[:, index]
        non *= growth[:, index]
        tfsa *= growth[:, index]
        acb /= deflator[index]
        reg, non, tfsa = reg * alive, non * alive, tfsa * alive
        totals.append(reg + non + tfsa)

        if record:
            taxable_annual = taxable_of(draw)
            rows.append({
                "start": period["start"],
                "end": period["end"],
                "age": age,
                "fraction": f,
                "spending": rates["spending"] * f + negative_events,
                "after_tax_income": rates["after_tax"] * f,
                "taxable_income_other": rates["taxable"] * f,
                "cpp": rates["cpp"] * f,
                "oas": rates["oas"] * f,
                "rrif_minimum": rrif_minimum.copy(),
                "withdrawals": cash.copy(),
                "reinvested": deposit.copy(),
                "taxable_income": taxable_annual * f,
                "tax": year_tax_annual * f,
                "oas_clawback": ct.income_tax(
                    taxable_annual, province_code=ctx.province, age=age,
                    pension_income=draw[REGISTERED], oas_income=rates["oas"],
                )["oas_clawback"] * f,
                "taxable_income_annual": taxable_annual,
                "marginal_rate": ct.marginal_rate(
                    taxable_annual, province_code=ctx.province, age=age,
                    pension_income=draw[REGISTERED], oas_income=rates["oas"],
                ),
                "balances": np.stack([reg, non, tfsa]).copy(),
                "shortfall": short.copy(),
            })

    final_age = ctx.periods[-1]["end_age"] if ctx.periods else 0
    gain = np.maximum(non - acb, 0.0)
    estate_tax = _tax(ctx, reg + ct.CAPITAL_GAINS_INCLUSION * gain, final_age, 0.0, 0.0)
    estate_after_tax = reg + non + tfsa - estate_tax
    return {
        "alive": alive,
        "depleted_on": depleted_on,
        "totals": np.stack(totals, axis=1),  # (n, periods + 1)
        "ending": {"registered": reg, "non_registered": non, "tfsa": tfsa},
        "estate_after_tax": estate_after_tax,
        "lifetime_tax": lifetime_tax,
        "rows": rows,
    }


# ------------------------------------------------------------- forecast --
def forecast_with_tax(
    tax_raw: Any,
    *,
    starting_portfolio: float,
    annual_contribution: float,
    nominal_return: float,
    annual_volatility: float,
    inflation_rate: float,
    forecast_start: date,
    retirement_start: date,
    plan_end: date,
    birth_date: date | None,
    income_streams: list[dict[str, Any]],
    spending_phases: list[dict[str, Any]],
    one_time_events: list[dict[str, Any]],
    scenario_spread: float,
    simulations: int,
    seed: int,
    helpers: dict[str, Any],
) -> dict[str, Any]:
    if birth_date is None:
        raise ValueError("date_of_birth is required for tax-aware planning")
    add_years, add_months = helpers["add_years"], helpers["add_months"]
    settings = parse_tax_inputs(tax_raw, starting_portfolio)
    juris = ct.province(settings["province"])

    points = _boundaries(forecast_start, retirement_start, plan_end, add_years)
    periods = []
    for left, right in zip(points, points[1:]):
        # A full anniversary year counts as exactly one year (leap days aside).
        fraction = 1.0 if right == add_years(left, 1) else (right - left).days / _DAYS_PER_YEAR
        retired = left >= retirement_start
        periods.append({
            "start": left,
            "end": right,
            "fraction": fraction,
            "retired": retired,
            "age": _age_years(birth_date, left),
            "end_age": _age_years(birth_date, right),
            "contribution": annual_contribution,
            "events": [row["amount"] for row in one_time_events if left < row["date"] <= right],
            "opening_event": sum(row["amount"] for row in one_time_events if row["date"] == forecast_start),
            "rates": _average_rates(left, right, income_streams, spending_phases) if retired else None,
        })
    ctx = _Context(province_code=juris.code, periods=periods)
    fractions = np.array([p["fraction"] for p in periods])
    deflator = (1 + inflation_rate) ** fractions
    mix = settings["mix"]
    contribution_mix = mix if sum(mix.values()) > 0 else {"registered": 0, "non_registered": 0, "tfsa": 1}

    # ---- deterministic: every strategy x every scenario in one batch ----
    scenario_defs = (
        ("conservative", "Conservative", -scenario_spread),
        ("base", "Base", 0.0),
        ("optimistic", "Optimistic", scenario_spread),
    )
    keys = list(STRATEGIES)
    growth_rows, order_rows, fill_rows, labels = [], [], [], []
    for scenario_key, _, offset in scenario_defs:
        real = (1 + nominal_return + offset) / (1 + inflation_rate) - 1
        for key in keys:
            growth_rows.append((1 + real) ** fractions)
            order_rows.append(STRATEGIES[key]["order"])
            fill_rows.append(STRATEGIES[key]["fill"])
            labels.append((scenario_key, key))
    det = _simulate(
        ctx,
        growth=np.array(growth_rows),
        deflator=deflator,
        order=np.array(order_rows),
        fill=np.array(fill_rows),
        start_balances=settings["balances"],
        start_cost_base=settings["cost_base"],
        contribution_mix=contribution_mix,
        record=True,
    )
    plan_end_ordinal = plan_end.toordinal()

    def lasts_until(i: int) -> float:
        return det["depleted_on"][i] if det["depleted_on"][i] >= 0 else plan_end_ordinal + 1

    strategy_rows = []
    for i, (scenario_key, key) in enumerate(labels):
        if scenario_key != "base":
            continue
        depleted = det["depleted_on"][i] >= 0
        depletion_date = date.fromordinal(int(det["depleted_on"][i])) if depleted else None
        strategy_rows.append({
            "key": key,
            "label": STRATEGIES[key]["label"],
            "short_label": STRATEGIES[key]["short"],
            "index": i,
            "lasts_full_plan": not depleted,
            "depletion_date": depletion_date.isoformat() if depletion_date else None,
            "depletion_age": (
                (depletion_date - birth_date).days / _DAYS_PER_YEAR if depletion_date else None
            ),
            "after_tax_estate": float(det["estate_after_tax"][i]),
            "lifetime_tax": float(det["lifetime_tax"][i]),
            "_rank": (lasts_until(i), float(det["estate_after_tax"][i])),
        })
    best = max(strategy_rows, key=lambda row: row["_rank"])
    selected_key = best["key"] if settings["withdrawal_order"] == "auto" else settings["withdrawal_order"]
    for row in strategy_rows:
        row["best"] = row["key"] == best["key"]
        row["selected"] = row["key"] == selected_key
    selected_order = STRATEGIES[selected_key]["order"]
    selected_fill = STRATEGIES[selected_key]["fill"]

    # ---- scenarios in the legacy shape, for the selected strategy ----
    scenarios = []
    for scenario_key, scenario_label, offset in scenario_defs:
        i = labels.index((scenario_key, selected_key))
        real = (1 + nominal_return + offset) / (1 + inflation_rate) - 1
        balances = [
            {
                "elapsed_years": (point - forecast_start).days / _DAYS_PER_YEAR,
                "date": point.isoformat(),
                "value_cad": float(det["totals"][i, j]),
            }
            for j, point in enumerate(points)
        ]
        retirement_index = points.index(retirement_start) if retirement_start in points else len(points) - 1
        depleted = det["depleted_on"][i] >= 0
        depletion_date = date.fromordinal(int(det["depleted_on"][i])) if depleted else None
        depletion_months = (
            max(0, round((depletion_date - retirement_start).days / (_DAYS_PER_YEAR / 12)))
            if depletion_date else None
        )
        scenarios.append({
            "key": scenario_key,
            "label": scenario_label,
            "nominal_return": nominal_return + offset,
            "real_return": real,
            "retirement_start_balance": float(det["totals"][i, retirement_index]),
            "depletion_months": depletion_months,
            "depletion_date": depletion_date.isoformat() if depletion_date else None,
            "ending_balance": float(det["totals"][i, -1]),
            "after_tax_estate": float(det["estate_after_tax"][i]),
            "balances": balances,
        })

    # ---- Monte Carlo for the selected strategy ----
    rng = np.random.default_rng(seed)
    # Compound (geometric) yearly return, as in the fixed-return scenarios, so
    # the median path matches the Base case.
    log_mean = math.log1p(nominal_return)
    shocks = np.stack([
        rng.normal(log_mean * f, annual_volatility * math.sqrt(f), simulations) for f in fractions
    ], axis=1) if len(fractions) else np.zeros((simulations, 0))
    mc_growth = np.exp(shocks) / deflator
    mc = _simulate(
        ctx,
        growth=mc_growth,
        deflator=deflator,
        order=np.tile(np.array(selected_order), (simulations, 1)),
        fill=np.full(simulations, selected_fill),
        start_balances=settings["balances"],
        start_cost_base=settings["cost_base"],
        contribution_mix=contribution_mix,
    )
    percentile_paths = [
        {
            "date": point.isoformat(),
            "age": (point - birth_date).days / _DAYS_PER_YEAR,
            **_percentiles(mc["totals"][:, j]),
        }
        for j, point in enumerate(points)
    ]
    failed = mc["depleted_on"][mc["depleted_on"] >= 0]
    depletion_percentiles = (
        _percentiles((failed - birth_date.toordinal()) / _DAYS_PER_YEAR) if failed.size else None
    )
    probabilistic = {
        "simulations": simulations,
        "seed": seed,
        "success_probability": float(np.mean(mc["alive"])),
        "ending_balance_percentiles": _percentiles(mc["totals"][:, -1]),
        "after_tax_estate_percentiles": _percentiles(mc["estate_after_tax"]),
        "depletion_age_percentiles": depletion_percentiles,
        "balance_percentiles": percentile_paths,
    }

    # ---- year-by-year table (base scenario, selected strategy) ----
    base_index = labels.index(("base", selected_key))
    years = []
    for row in det["rows"]:
        w = row["withdrawals"][:, base_index]
        b = row["balances"][:, base_index]
        tax = float(row["tax"][base_index])
        taxable = float(row["taxable_income"][base_index])
        gross_income = float(row["cpp"] + row["oas"] + row["taxable_income_other"]
                             + row["after_tax_income"] + w.sum())
        years.append({
            "date": row["start"].isoformat(),
            "age": row["age"],
            "fraction": row["fraction"],
            "spending": float(row["spending"]),
            "cpp": float(row["cpp"]),
            "oas": float(row["oas"]),
            "other_taxable_income": float(row["taxable_income_other"]),
            "after_tax_income": float(row["after_tax_income"]),
            "withdrawals": {key: float(w[k]) for k, key in enumerate(ACCOUNT_KEYS)},
            "rrif_minimum": float(row["rrif_minimum"][base_index]),
            "reinvested": float(row["reinvested"][base_index]),
            "taxable_income": taxable,
            "tax": tax,
            "oas_clawback": float(row["oas_clawback"][base_index]),
            "average_tax_rate": tax / gross_income if gross_income > 0 else 0.0,
            "marginal_rate": float(row["marginal_rate"][base_index]),
            "balances": {key: float(b[k]) for k, key in enumerate(ACCOUNT_KEYS)},
            "shortfall": bool(row["shortfall"][base_index]),
        })

    first = years[0] if years else None
    first_draw = sum(first["withdrawals"].values()) / first["fraction"] if first else 0.0
    base_scenario = next(row for row in scenarios if row["key"] == "base")
    retirement_balance = base_scenario["retirement_start_balance"]
    first_rates = next((p["rates"] for p in periods if p["retired"]), None) or {
        "spending": 0.0, **{key: 0.0 for key in TAX_TREATMENTS}
    }
    income_at_retirement = sum(first_rates[key] for key in TAX_TREATMENTS)
    summary = {
        "annual_spending_at_retirement": first_rates["spending"],
        "annual_income_at_retirement": income_at_retirement,
        "net_spending_gap": max(first_rates["spending"] - income_at_retirement, 0.0),
        "gross_annual_draw": first_draw,
        "initial_withdrawal_rate": first_draw / retirement_balance if retirement_balance > 0 else None,
        "base_retirement_balance": retirement_balance,
        "first_year_tax": first["tax"] / first["fraction"] if first else 0.0,
    }

    for row in strategy_rows:
        row.pop("_rank")
        row.pop("index")
    return {
        "summary": summary,
        "scenarios": scenarios,
        "probabilistic": probabilistic,
        "tax": {
            "tax_year": ct.TAX_YEAR,
            "province": juris.code,
            "province_name": juris.name,
            "province_notes": list(juris.notes),
            "withdrawal_order": settings["withdrawal_order"],
            "selected_strategy": selected_key,
            "best_strategy": best["key"],
            "strategies": strategy_rows,
            "starting_accounts": settings["balances"],
            "starting_cost_base": settings["cost_base"],
            "mix_source": settings["mix_source"],
            "years": years,
        },
    }


def _percentiles(values: np.ndarray) -> dict[str, float]:
    p10, p50, p90 = np.percentile(values, [10, 50, 90])
    return {"p10": float(p10), "p50": float(p50), "p90": float(p90)}
