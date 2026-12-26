"""Taxes tab: stored inputs and the /api/tax-year payload.

Joins the parameter files (tax_params), the room engine (tax_year), the
owner's entered opening room (tax_year.json beside the portfolio payload
cache, never in a workbook) and the year's contributions and withdrawals from
the Portfolio export, which is where registered accounts live. The shape is frozen in
docs/contracts/tax-year-payload.md.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from . import tax_params, tax_year

SCHEMA_VERSION = 1
DISCLAIMER = (
    "Estimates from what you entered and your transactions. Your notice of "
    "assessment and CRA My Account show your official room. Not tax advice."
)
_YEAR_KEY = re.compile(r"^\d{4}$")
# Opening-room fields per kind (decision D3); anything else is refused.
_ROOM_FIELDS = {
    "rrsp": ("deduction_limit", "unused_contributions"),
    "tfsa": ("jan1_room",),
    "fhsa": ("participation_room",),
}
# Older inputs files may still hold this key from when the tab marked Ledger
# accounts as registered. It is accepted and dropped, so they keep loading.
_RETIRED_FIELDS = {"journal_accounts"}


# ---------------------------------------------------------------- inputs --

def _amount(where: str, value: Any) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} must be a number")
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"{where} must be a number")
    if value < 0:
        raise ValueError(f"{where} can't be negative")
    return int(value) if float(value).is_integer() else round(float(value), 2)


def _year_value(where: str, value: Any, *, today: date) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} must be a four-digit year")
    if not 1900 <= value <= today.year + 1:
        raise ValueError(f"{where} must be between 1900 and {today.year + 1}")
    return value


def validate_inputs(body: Any, *, today: date | None = None) -> dict[str, Any]:
    """Check a whole inputs object and return its normalized form."""
    today = today or date.today()
    if not isinstance(body, dict):
        raise ValueError("Inputs must be an object")
    version = body.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise ValueError(f"Unsupported inputs schema_version {version!r}")
    known = {"schema_version", "birth_year", "years", "fhsa"} | _RETIRED_FIELDS
    extra = sorted(set(body) - known)
    if extra:
        raise ValueError(f"Unknown input field: {extra[0]}")

    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    birth = _year_value("birth_year", body.get("birth_year"), today=today)
    if birth is not None:
        if birth > today.year:
            raise ValueError(f"birth_year can't be after {today.year}")
        out["birth_year"] = birth

    years = body.get("years") or {}
    if not isinstance(years, dict):
        raise ValueError("years must be an object")
    clean_years: dict[str, Any] = {}
    for key, kinds in years.items():
        if not isinstance(key, str) or not _YEAR_KEY.match(key):
            raise ValueError(f"Year {key!r} must be four digits")
        if not isinstance(kinds, dict):
            raise ValueError(f"years.{key} must be an object")
        clean_kinds: dict[str, Any] = {}
        for kind, fields in kinds.items():
            if kind not in _ROOM_FIELDS:
                raise ValueError(f"Unknown account kind {kind!r} in {key}")
            if not isinstance(fields, dict):
                raise ValueError(f"years.{key}.{kind} must be an object")
            clean: dict[str, Any] = {}
            for name, value in fields.items():
                if name not in _ROOM_FIELDS[kind]:
                    raise ValueError(f"Unknown field {kind}.{name} in {key}")
                if value is not None:
                    clean[name] = _amount(f"{key} {kind} {name}", value)
            if clean:
                clean_kinds[kind] = clean
        if clean_kinds:
            clean_years[key] = clean_kinds
    if clean_years:
        out["years"] = dict(sorted(clean_years.items()))

    fhsa = body.get("fhsa")
    if fhsa is not None:
        if not isinstance(fhsa, dict):
            raise ValueError("fhsa must be an object")
        extra = sorted(set(fhsa) - {"opened_year", "first_qualifying_withdrawal_year"})
        if extra:
            raise ValueError(f"Unknown FHSA field: {extra[0]}")
        out["fhsa"] = {
            "opened_year": _year_value("FHSA opening year", fhsa.get("opened_year"), today=today),
            "first_qualifying_withdrawal_year": _year_value(
                "FHSA qualifying withdrawal year",
                fhsa.get("first_qualifying_withdrawal_year"), today=today,
            ),
        }
    return out


class TaxYearInputsStore:
    """tax_year.json: the owner's entered room. Written atomically."""

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"schema_version": SCHEMA_VERSION}
        try:
            return validate_inputs(json.loads(self._path.read_text(encoding="utf-8")))
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"{self._path.name} can't be read: {exc}") from None

    def save(self, body: Any) -> dict[str, Any]:
        inputs = validate_inputs(body)
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".tax_year-", suffix=".json", dir=self._path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(inputs, handle, indent=2)
                    handle.write("\n")
                os.replace(tmp, self._path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        return inputs


# ----------------------------------------------------------------- flows --

def read_portfolio_rows(folder: str | Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Transactions from the activities-export-*.csv files beside the
    Portfolio workbook, as plain dicts. A missing or unreadable export is a
    warning, never a failure: the entered room still shows."""
    from portfolio_tracker.io_csv import export_files, read_wealthsimple_csvs

    files = export_files(folder)
    if not files:
        return [], []
    try:
        frame, _warnings, _counts = read_wealthsimple_csvs(files)
    except Exception as exc:  # noqa: BLE001 - a bad export must not break the tab
        return [], [f"Couldn't read the Portfolio export, so no contributions were counted ({exc})."]
    return frame.to_dict("records"), []


def _first_date(rows: Iterable[dict[str, Any]]) -> date | None:
    first: date | None = None
    for row in rows:
        try:
            day = tax_year._to_date(row.get("date"))  # noqa: SLF001
        except (TypeError, ValueError):
            continue
        if first is None or day < first:
            first = day
    return first


def year_options(param_years: list[int], portfolio: Iterable[dict[str, Any]],
                 flows: Iterable[tax_year.Flow], rules: dict[str, Any]) -> list[int]:
    """The Tax year dropdown: every year from the first Portfolio year through
    the last year with a parameter file, lowest first.

    The first Portfolio year is the year of the earliest row in the Portfolio
    export, or the year before it when the earliest RRSP contribution was made
    by Mar 1 and so counts for the year before. Without Portfolio rows the
    list is the parameter-file years. Years before the first file use that
    file's rules with the year's limits from history.json (see payload).
    """
    if not param_years:
        return []
    first = _first_date(portfolio)
    if first is None:
        return list(param_years)
    start = first.year
    for flow in flows:
        if flow.kind == "rrsp":
            start = min(start, tax_year._rrsp_counts_for(flow.date, rules))  # noqa: SLF001
    end = max(param_years)
    start = min(start, end)
    return list(range(start, end + 1))


def _history_rules(values: dict[str, Any], year: int,
                   history: dict[str, dict[int, Any]]) -> tuple[dict[str, Any], list[str]]:
    """``values`` with each yearly limit that history.json has for ``year``
    put in place of the borrowed file's. Returns (values, keys replaced)."""
    out = dict(values)
    replaced = []
    for key, series in (history or {}).items():
        if key in out and year in series:
            out[key] = series[year]
            replaced.append(key)
    return out, replaced


_HISTORY_LABELS = {
    "ca.tfsa.annual_limit": "TFSA limit",
    "ca.rrsp.dollar_limit": "RRSP dollar limit",
}


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _latest_date(rows: Iterable[dict[str, Any]]) -> date | None:
    latest: date | None = None
    for row in rows:
        value = row.get("date")
        try:
            day = tax_year._to_date(value)  # noqa: SLF001 - same date rules as the engine
        except (TypeError, ValueError):
            continue
        if latest is None or day > latest:
            latest = day
    return latest


# --------------------------------------------------------------- payload --

class TaxYearService:
    """Builds the payload. Every data source is passed in, so tests can run
    it on fixtures and the server on the owner's files."""

    def __init__(
        self,
        inputs_store: TaxYearInputsStore,
        *,
        portfolio_rows: Callable[[], tuple[list[dict[str, Any]], list[str]]],
        params_root: str | Path = tax_params.DEFAULT_ROOT,
        today: Callable[[], date] = date.today,
    ):
        self._inputs = inputs_store
        self._portfolio_rows = portfolio_rows
        self._root = Path(params_root)
        self._today = today

    def save_inputs(self, body: Any) -> dict[str, Any]:
        return {"inputs": self._inputs.save(body)}

    def payload(self, year: int | None = None) -> dict[str, Any]:
        today = self._today()
        if year is None:
            year = today.year
        if not 1900 <= year <= 9999:
            raise ValueError("year must be between 1900 and 9999")
        warnings: list[str] = []

        param_years = tax_params.available_years(self._root)
        rules = tax_params.load_rules(year, self._root)
        history = tax_params.load_history(self._root)
        inputs = self._inputs.load()

        portfolio, portfolio_warnings = self._portfolio_rows()
        warnings.extend(portfolio_warnings)

        flows, flow_warnings = tax_year.flows_from_portfolio(portfolio)
        warnings.extend(flow_warnings)
        flows.sort(key=lambda f: (f.date, f.kind, f.source, f.account))

        years = year_options(param_years, portfolio, flows, rules.values)
        # A year with no file borrows the nearest file's rules; its own yearly
        # limits (TFSA, RRSP dollar limit) come from history.json when it has them.
        rules_by_year = {}
        for y in sorted(set(param_years) | set(years)):
            loaded = tax_params.load_rules(y, self._root)
            rules_by_year[y] = (_history_rules(loaded.values, y, history)[0]
                                if loaded.fallback else loaded.values)
        values, replaced = ((_history_rules(rules.values, year, history)) if rules.fallback
                            else (rules.values, []))
        note = rules.note
        if replaced:
            labels = _and([_HISTORY_LABELS.get(key, key) for key in replaced])
            note = (f"No {year} rules file, so this uses the {rules.year} rules "
                    f"with the {year} {labels} from the limits history.")

        summary = tax_year.summarize(
            year, values, history, inputs, flows, rules_by_year=rules_by_year,
        )

        portfolio_accounts: dict[str, dict[str, Any]] = {}
        for row in portfolio:
            account = str(row.get("account") or "")
            account_type = account.split("|", 1)[0].strip()
            kind = tax_year.portfolio_kind(account_type)
            if kind and account not in portfolio_accounts:
                portfolio_accounts[account] = {"id": account, "kind": kind, "label": account_type}

        latest = _latest_date(portfolio)
        return {
            "year": year,
            "years": years,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "data_date": latest.isoformat() if latest else None,
            "rules": {
                "year": rules.year,
                "requested_year": rules.requested_year,
                "status": rules.status,
                "fallback": rules.fallback,
                "note": note,
                "updated": rules.updated,
            },
            "accounts": summary["accounts"],
            "stats": summary["stats"],
            "lifetime": summary["lifetime"],
            "needs_inputs": summary["needs_inputs"],
            "defaults": summary["defaults"],
            "inputs": inputs,
            "portfolio_accounts": sorted(portfolio_accounts.values(), key=lambda a: a["id"]),
            "warnings": warnings,
            "disclaimer": DISCLAIMER,
        }
