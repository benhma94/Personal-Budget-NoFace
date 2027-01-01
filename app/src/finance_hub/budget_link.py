"""Link Budget-plan edits to the retirement forecast, and keep named scenarios.

A budget change is a signed annual delta per category, in the Budget sheet's
own sign convention (income positive, expenses negative). The sum of every
delta is the change in yearly savings, which moves pre-retirement
contributions. The expense part, flipped to a positive spending amount, can
also carry into retirement spending.

Everything that touches the retirement model's input shape lives in
``apply_budget_changes`` so a change to that model is a one-place edit.
"""
from __future__ import annotations

import calendar
import json
import math
import os
import tempfile
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from budget_dashboard.workbook import EXPENSE_CATEGORIES, INCOME_CATEGORIES

from .retirement import forecast_retirement

DEFAULT_TARGET_SUCCESS = 0.90
MAX_SCENARIOS = 50
MAX_NAME_LENGTH = 60
# The earliest-date search never looks further out than this from the
# forecast start, which keeps it inside the model's 60-year horizon.
READY_SEARCH_YEARS = 45
# The date search runs many forecasts, so it uses fewer Monte Carlo paths
# (same seed, so neighbouring dates share draws). The odds shown for the
# chosen retirement date still use the model's full count.
SEARCH_SIMULATIONS = 2_000
_KNOWN_CATEGORIES = frozenset((*INCOME_CATEGORIES, *EXPENSE_CATEGORIES))
_EXPENSE_CATEGORIES = frozenset(EXPENSE_CATEGORIES)

Forecaster = Callable[..., dict[str, Any]]


# ------------------------------------------------------------ budget math --
def validate_budget_changes(raw: Any) -> dict[str, float]:
    """Return {category: signed annual delta}, dropping zero rows."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("budget_changes must be an object of category: annual change")
    result: dict[str, float] = {}
    for category, value in raw.items():
        if category not in _KNOWN_CATEGORIES:
            raise ValueError(f"Unknown budget category: {category}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"budget_changes[{category}] must be a finite number")
        if value:
            result[category] = float(value)
    return result


def summarize_budget_changes(changes: dict[str, float]) -> dict[str, float]:
    """Yearly savings change and yearly spending change (spending positive)."""
    savings = sum(changes.values())
    spending = -sum(value for category, value in changes.items() if category in _EXPENSE_CATEGORIES)
    return {"annual_savings_change": savings, "annual_spending_change": spending}


def apply_budget_changes(
    inputs: dict[str, Any],
    changes: dict[str, float],
    *,
    carry_into_retirement: bool = True,
) -> dict[str, Any]:
    """Return a copy of retirement inputs with the budget changes applied."""
    summary = summarize_budget_changes(changes)
    result = dict(inputs)
    contribution = float(inputs.get("annual_contribution") or 0.0)
    result["annual_contribution"] = max(0.0, contribution + summary["annual_savings_change"])
    if carry_into_retirement and summary["annual_spending_change"]:
        delta = summary["annual_spending_change"]
        result["annual_spending"] = max(0.0, float(inputs.get("annual_spending") or 0.0) + delta)
        phases = inputs.get("spending_phases")
        if isinstance(phases, list):
            result["spending_phases"] = [
                {**phase, "annual_amount": max(0.0, float(phase.get("annual_amount") or 0.0) + delta)}
                if isinstance(phase, dict) else phase
                for phase in phases
            ]
    return result


def merge_saved_inputs(defaults: dict[str, Any], saved: Any) -> dict[str, Any]:
    """Merge the Retirement tab's browser-saved values over live defaults,
    the same way the Retirement tab does on load."""
    merged = dict(defaults)
    if isinstance(saved, dict):
        merged.update(saved)
        saved_start = saved.get("retirement_start_date")
        default_start = defaults.get("retirement_start_date")
        if saved_start and default_start and str(saved_start) < str(default_start):
            merged["retirement_start_date"] = default_start
    # Tax-aware planning: saved tax settings layer over the live defaults,
    # account by account, and apply only with a date of birth (as on the tab).
    default_tax = defaults.get("tax") if isinstance(defaults.get("tax"), dict) else {}
    saved_tax = saved.get("tax") if isinstance(saved, dict) and isinstance(saved.get("tax"), dict) else {}
    if merged.get("date_of_birth") and (default_tax or saved_tax):
        tax = {**default_tax, **saved_tax}
        tax.pop("enabled", None)
        tax["accounts"] = {**(default_tax.get("accounts") or {}), **(saved_tax.get("accounts") or {})}
        merged["tax"] = tax
    else:
        merged.pop("tax", None)
    return merged


# ------------------------------------------------------------ evaluation --
def _add_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year, month = value.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def _success(forecaster: Forecaster, inputs: dict[str, Any], start: date) -> float | None:
    try:
        result = forecaster(inputs, start_date=start, simulations=SEARCH_SIMULATIONS)
    except ValueError:
        return None
    return float(result["probabilistic"]["success_probability"])


def earliest_ready_date(
    inputs: dict[str, Any],
    *,
    start_date: date,
    target_success: float = DEFAULT_TARGET_SUCCESS,
    forecaster: Forecaster = forecast_retirement,
    hint: date | None = None,
) -> date | None:
    """Earliest retirement date, in whole months from the forecast start,
    whose success meets the target.

    Assumes success rises as retirement moves later (more saving, fewer
    retired years) and bisects on months. A ``hint`` (such as the baseline's
    answer) brackets the search near it first, so a small budget change
    costs a few forecasts instead of a full search. Returns None when even
    the latest searchable date falls short.
    """
    cache: dict[int, float | None] = {}

    def success_at(months: int) -> float | None:
        if months not in cache:
            trial = {**inputs, "retirement_start_date": _add_months(start_date, months).isoformat()}
            cache[months] = _success(forecaster, trial, start_date)
        return cache[months]

    def ok(months: int) -> bool:
        value = success_at(months)
        return value is not None and value >= target_success

    limit = READY_SEARCH_YEARS * 12
    low, high = -1, None  # low always fails (or is before the start); high passes
    if hint is not None:
        guess = (hint.year - start_date.year) * 12 + hint.month - start_date.month
        if 0 <= guess <= limit:
            step = 6
            if ok(guess):
                high = guess
                while high - step > 0 and ok(high - step):
                    high -= step
                    step *= 2
                low = max(-1, high - step)
            else:
                low = guess
                while low + step < limit and not ok(low + step):
                    low += step
                    step *= 2
                if low + step < limit:
                    high = low + step
    if high is None:
        # A plan-through age can end before the far end of the search, which
        # the model rejects; step back a year at a time to the latest valid date.
        high = limit
        far = success_at(high)
        while far is None and high > max(low, 0):
            high -= 12
            far = success_at(high)
        if far is None or far < target_success:
            return None
    if low < 0:
        if ok(0):
            return start_date
        low = 0
    while high - low > 1:
        middle = (low + high) // 2
        if ok(middle):
            high = middle
        else:
            low = middle
    return _add_months(start_date, high)


def _age_at(birth: Any, point: date | None) -> float | None:
    if not birth or point is None:
        return None
    try:
        born = date.fromisoformat(str(birth))
    except ValueError:
        return None
    return (point - born).days / 365.2425


def _months_between(left: str | None, right: str | None) -> int | None:
    if not left or not right:
        return None
    a, b = date.fromisoformat(left), date.fromisoformat(right)
    return (b.year - a.year) * 12 + (b.month - a.month)


def _target(raw: Any) -> float:
    if raw is None:
        return DEFAULT_TARGET_SUCCESS
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0.5 <= raw <= 0.99:
        raise ValueError("target_success must be between 0.5 and 0.99")
    return float(raw)


class PlanEvaluator:
    """Evaluates plans and memoizes results by their exact inputs, so the
    Budget tab can re-ask for the unchanged baseline on every keystroke.

    Success odds take one forecast; the ready date takes several, so the two
    are cached apart and a caller can ask for the odds first
    (``include_ready=False``) and the ready date in a follow-up request."""

    def __init__(self, forecaster: Forecaster = forecast_retirement, *, max_entries: int = 64):
        self._forecaster = forecaster
        self._max_entries = max_entries
        self._success: dict[str, dict[str, Any]] = {}
        self._ready: dict[str, date | None] = {}
        self._lock = threading.Lock()

    def _remember(self, cache: dict[str, Any], key: str, value: Any) -> None:
        with self._lock:
            if len(cache) >= self._max_entries:
                cache.pop(next(iter(cache)))
            cache[key] = value

    def evaluate(
        self,
        inputs: dict[str, Any],
        *,
        start_date: date,
        target_success: float,
        hint: date | None = None,
        include_ready: bool = True,
    ) -> dict[str, Any]:
        key = json.dumps([inputs, start_date.isoformat()], sort_keys=True, default=str)
        with self._lock:
            success = self._success.get(key)
        if success is None:
            result = self._forecaster(inputs, start_date=start_date)
            success = {
                "success_probability": float(result["probabilistic"]["success_probability"]),
                "retirement_start_date": result["retirement_start_date"],
            }
            self._remember(self._success, key, success)
        value = {
            **success,
            "annual_contribution": float(inputs.get("annual_contribution") or 0.0),
            "annual_spending": float(inputs.get("annual_spending") or 0.0),
            "ready_pending": not include_ready,
            "ready_date": None,
            "ready_age": None,
        }
        if include_ready:
            ready_key = json.dumps([key, target_success])
            with self._lock:
                known = ready_key in self._ready
                ready = self._ready.get(ready_key)
            if not known:
                ready = earliest_ready_date(
                    inputs, start_date=start_date, target_success=target_success,
                    forecaster=self._forecaster, hint=hint,
                )
                self._remember(self._ready, ready_key, ready)
            value["ready_date"] = ready.isoformat() if ready else None
            value["ready_age"] = _age_at(inputs.get("date_of_birth"), ready)
        return value

    def impact(
        self,
        base_inputs: dict[str, Any],
        changes: dict[str, float],
        *,
        start_date: date,
        carry_into_retirement: bool = True,
        target_success: float = DEFAULT_TARGET_SUCCESS,
        include_ready: bool = True,
    ) -> dict[str, Any]:
        baseline = self.evaluate(
            base_inputs, start_date=start_date, target_success=target_success,
            include_ready=include_ready,
        )
        adjusted = apply_budget_changes(base_inputs, changes, carry_into_retirement=carry_into_retirement)
        scenario = (
            baseline if adjusted == base_inputs
            else self.evaluate(
                adjusted, start_date=start_date, target_success=target_success,
                hint=date.fromisoformat(baseline["ready_date"]) if baseline["ready_date"] else None,
                include_ready=include_ready,
            )
        )
        return {
            "target_success": target_success,
            "changes": summarize_budget_changes(changes),
            "carry_into_retirement": carry_into_retirement,
            "baseline": baseline,
            "scenario": scenario,
            "delta": {
                "success_probability": scenario["success_probability"] - baseline["success_probability"],
                "ready_months": _months_between(baseline["ready_date"], scenario["ready_date"]),
            },
        }


def resolve_request(
    body: Any, defaults_payload: Callable[[], dict[str, Any]]
) -> tuple[dict[str, Any], float]:
    """Base retirement inputs and target from a request body.

    ``inputs`` (the Retirement tab's live form) wins; otherwise
    ``saved_inputs`` (its browser-saved values) is merged over live defaults.
    """
    if not isinstance(body, dict):
        raise ValueError("Request body must be an object")
    target = _target(body.get("target_success"))
    if isinstance(body.get("inputs"), dict):
        return dict(body["inputs"]), target
    defaults = defaults_payload()["defaults"]
    if defaults.get("starting_portfolio") is None:
        raise ValueError("Refresh the Portfolio tab first: the forecast needs a starting portfolio.")
    return merge_saved_inputs(defaults, body.get("saved_inputs")), target


# ------------------------------------------------------------- scenarios --
def _clean_name(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Scenario name is required")
    name = " ".join(raw.split())
    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"Scenario name must be {MAX_NAME_LENGTH} characters or fewer")
    return name


def _clean_cells(raw: Any) -> dict[str, dict[str, float | None]]:
    """Staged grid edits ({category: {YYYY-MM: value}}) so a scenario can be
    loaded back into the Budget grid."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("cells must be an object")
    result: dict[str, dict[str, float | None]] = {}
    for category, months in raw.items():
        if category not in _KNOWN_CATEGORIES or not isinstance(months, dict):
            raise ValueError(f"cells[{category}] is not a known category of month values")
        row = {}
        for month, value in months.items():
            if not (isinstance(month, str) and len(month) == 7 and month[4] == "-"):
                raise ValueError(f"cells[{category}] has an invalid month: {month}")
            if value is None:  # a cleared cell
                row[month] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"cells[{category}][{month}] must be a finite number")
            row[month] = float(value)
        if row:
            result[category] = row
    return result


class ScenarioStore:
    """Named budget scenarios in one local JSON file, written atomically."""

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def _read(self) -> list[dict[str, Any]]:
        if not self._path.is_file():
            return []
        data = json.loads(self._path.read_text(encoding="utf-8"))
        scenarios = data.get("scenarios") if isinstance(data, dict) else None
        return scenarios if isinstance(scenarios, list) else []

    def _write(self, scenarios: list[dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "scenarios": scenarios}, indent=2)
        fd, temp = tempfile.mkstemp(prefix=".scenarios-", suffix=".json", dir=self._path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(temp, self._path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._read()

    def save(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("Scenario must be an object")
        name = _clean_name(body.get("name"))
        changes = validate_budget_changes(body.get("budget_changes"))
        carry = body.get("carry_into_retirement", True)
        if not isinstance(carry, bool):
            raise ValueError("carry_into_retirement must be true or false")
        year = body.get("year")
        if year is not None and (isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= 9999):
            raise ValueError("year must be between 1900 and 9999")
        scenario = {
            "name": name,
            "year": year,
            "budget_changes": changes,
            "carry_into_retirement": carry,
            "cells": _clean_cells(body.get("cells")),
            "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self._lock:
            scenarios = [row for row in self._read() if row.get("name", "").casefold() != name.casefold()]
            if len(scenarios) >= MAX_SCENARIOS:
                raise ValueError(f"Keep at most {MAX_SCENARIOS} scenarios; delete one first")
            scenarios.append(scenario)
            scenarios.sort(key=lambda row: row["name"].casefold())
            self._write(scenarios)
        return scenario

    def delete(self, name: str) -> bool:
        key = name.casefold()
        with self._lock:
            scenarios = self._read()
            kept = [row for row in scenarios if row.get("name", "").casefold() != key]
            if len(kept) == len(scenarios):
                return False
            self._write(kept)
            return True


def compare_scenarios(
    evaluator: PlanEvaluator,
    base_inputs: dict[str, Any],
    scenarios: list[dict[str, Any]],
    *,
    start_date: date,
    target_success: float,
) -> dict[str, Any]:
    baseline = evaluator.evaluate(base_inputs, start_date=start_date, target_success=target_success)
    rows = []
    for scenario in scenarios:
        try:
            changes = validate_budget_changes(scenario.get("budget_changes"))
        except ValueError as exc:
            rows.append({"name": scenario.get("name"), "error": str(exc)})
            continue
        result = evaluator.impact(
            base_inputs, changes, start_date=start_date,
            carry_into_retirement=bool(scenario.get("carry_into_retirement", True)),
            target_success=target_success,
        )
        rows.append({
            "name": scenario.get("name"),
            "year": scenario.get("year"),
            "saved_at": scenario.get("saved_at"),
            "carry_into_retirement": result["carry_into_retirement"],
            "changes": result["changes"],
            "result": result["scenario"],
            "delta": result["delta"],
        })
    return {"target_success": target_success, "baseline": baseline, "scenarios": rows}
