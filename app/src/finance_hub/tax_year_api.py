"""Taxes tab: stored inputs and the /api/tax-year payload.

Joins the parameter files (tax_params), the room engine (tax_year), the
owner's entered opening room (tax_year.json beside the portfolio payload
cache, never in a workbook) and the year's contributions and withdrawals from
the Portfolio export and the Journal. The shape is frozen in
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
_SOURCES = ("journal", "portfolio")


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
    known = {"schema_version", "birth_year", "years", "fhsa", "journal_accounts"}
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

    marks = body.get("journal_accounts") or {}
    if not isinstance(marks, dict):
        raise ValueError("journal_accounts must be an object")
    clean_marks: dict[str, Any] = {}
    for name, mark in marks.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Account names must be text")
        if not isinstance(mark, dict):
            raise ValueError(f"The marking for {name} must be an object")
        kind = mark.get("kind")
        source = mark.get("source", "journal")
        if kind not in tax_year.KINDS:
            raise ValueError(f"{name}: kind must be rrsp, tfsa or fhsa")
        if source not in _SOURCES:
            raise ValueError(f"{name}: source must be journal or portfolio")
        clean_marks[name.strip()] = {"kind": kind, "source": source}
    if clean_marks:
        out["journal_accounts"] = clean_marks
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
    warning, never a failure: the Journal may still have the data."""
    from portfolio_tracker.io_csv import export_files, read_wealthsimple_csvs

    files = export_files(folder)
    if not files:
        return [], []
    try:
        frame, _warnings, _counts = read_wealthsimple_csvs(files)
    except Exception as exc:  # noqa: BLE001 - a bad export must not break the tab
        return [], [f"Couldn't read the Portfolio export, so only the Journal was used ({exc})."]
    return frame.to_dict("records"), []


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
        journal_rows: Callable[[], list[dict[str, Any]]],
        ledger_accounts: Callable[[], dict[str, str]],
        portfolio_rows: Callable[[], tuple[list[dict[str, Any]], list[str]]],
        params_root: str | Path = tax_params.DEFAULT_ROOT,
        today: Callable[[], date] = date.today,
    ):
        self._inputs = inputs_store
        self._journal_rows = journal_rows
        self._ledger_accounts = ledger_accounts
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

        years = tax_params.available_years(self._root)
        rules = tax_params.load_rules(year, self._root)
        rules_by_year = {y: tax_params.load_rules(y, self._root).values for y in years}
        history = tax_params.load_history(self._root)
        inputs = self._inputs.load()

        try:
            ledger = self._ledger_accounts()
        except (FileNotFoundError, KeyError, ValueError) as exc:
            ledger, journal = {}, []
            warnings.append(f"Couldn't read the Ledger, so Journal transfers weren't counted ({exc}).")
        else:
            try:
                journal = self._journal_rows()
            except (FileNotFoundError, ValueError) as exc:
                journal = []
                warnings.append(f"Couldn't read the Journal, so its transfers weren't counted ({exc}).")

        portfolio, portfolio_warnings = self._portfolio_rows()
        warnings.extend(portfolio_warnings)

        marks = inputs.get("journal_accounts", {})
        counted_kinds = {
            name: mark["kind"] for name, mark in marks.items()
            if mark["source"] == "journal" and name in ledger
        }
        balance = {name for name, kind in ledger.items() if kind in ("asset", "liability")}
        for name in sorted(set(marks) - set(ledger)):
            warnings.append(f"{name} is marked as {marks[name]['kind'].upper()} but isn't in the Ledger.")

        portfolio_flows, flow_warnings = tax_year.flows_from_portfolio(portfolio)
        warnings.extend(flow_warnings)
        flows = portfolio_flows + tax_year.flows_from_journal(journal, counted_kinds, balance)
        flows.sort(key=lambda f: (f.date, f.kind, f.source, f.account))

        summary = tax_year.summarize(
            year, rules.values, history, inputs, flows, rules_by_year=rules_by_year,
        )

        portfolio_accounts: dict[str, dict[str, Any]] = {}
        for row in portfolio:
            account = str(row.get("account") or "")
            account_type = account.split("|", 1)[0].strip()
            kind = tax_year.portfolio_kind(account_type)
            if kind and account not in portfolio_accounts:
                portfolio_accounts[account] = {"id": account, "kind": kind, "label": account_type}

        latest = [d for d in (_latest_date(journal), _latest_date(portfolio)) if d is not None]
        return {
            "year": year,
            "years": years,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "data_date": max(latest).isoformat() if latest else None,
            "rules": {
                "year": rules.year,
                "requested_year": rules.requested_year,
                "status": rules.status,
                "fallback": rules.fallback,
                "note": rules.note,
                "updated": rules.updated,
            },
            "accounts": summary["accounts"],
            "stats": summary["stats"],
            "needs_inputs": summary["needs_inputs"],
            "inputs": inputs,
            "ledger_accounts": [
                {
                    "name": name,
                    "kind": marks.get(name, {}).get("kind"),
                    "source": marks.get(name, {}).get("source"),
                }
                for name, kind in ledger.items() if kind == "asset"
            ],
            "portfolio_accounts": sorted(portfolio_accounts.values(), key=lambda a: a["id"]),
            "warnings": warnings,
            "disclaimer": DISCLAIMER,
        }
