"""Load the shared Canadian tax-parameter files (registered room limits).

The files are the schema in ``docs/contracts/tax-parameters.md``: one JSON
file per tax year plus ``index.json`` and ``history.json``. They are written in
the site repo (``data/tax-parameters/ca/``) and copied here by
``app/scripts/sync_tax_params.py``; this module never reads the network.

A requested year without a file falls back to the nearest year that has one
(the latest earlier year, else the earliest) and says so in ``Rules.note``.
Nothing here guesses a value. Standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path(__file__).parent / "tax_parameters" / "ca"

SCHEMA_VERSION = 1
STATUSES = ("final", "announced")
UNITS = ("dollars", "rate", "count", "years", "days", "age", "brackets")
KEY_PATTERN = re.compile(r"^[a-z]{2}(-[a-z]{2})?(\.[a-z0-9_]+){2,}$")
JURISDICTION_PATTERN = re.compile(r"^[a-z]{2}(-[a-z]{2})?$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YEAR_FILE = re.compile(r"^(\d{4})\.json$")

# Keys every year file carries in v1 (registered room only).
V1_KEYS = (
    "ca.rrsp.dollar_limit",
    "ca.rrsp.earned_income_rate",
    "ca.rrsp.window_days_next_year",
    "ca.rrsp.excess_cushion",
    "ca.rrsp.excess_monthly_tax_rate",
    "ca.tfsa.annual_limit",
    "ca.tfsa.min_age",
    "ca.tfsa.excess_monthly_tax_rate",
    "ca.fhsa.annual_limit",
    "ca.fhsa.lifetime_limit",
    "ca.fhsa.carryforward_cap",
    "ca.fhsa.max_years",
    "ca.fhsa.max_age",
    "ca.fhsa.excess_monthly_tax_rate",
)


@dataclass(frozen=True)
class Rules:
    year: int             # the file used
    requested_year: int
    status: str           # "final" | "announced"
    fallback: bool
    note: str | None
    updated: str | None
    values: dict[str, Any]          # key -> value
    sources: dict[str, dict]


# --- validation ---------------------------------------------------------------


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _value_problems(where: str, unit: str, value: Any) -> list[str]:
    if unit == "rate":
        if not _is_number(value):
            return [f"{where}: a rate must be a number"]
        if not 0 <= value <= 1:
            return [f"{where}: a rate must be a decimal from 0 to 1, got {value}"]
        return []
    if unit == "brackets":
        if not isinstance(value, list) or not value:
            return [f"{where}: brackets must be a non-empty list"]
        problems: list[str] = []
        previous = None
        for i, bracket in enumerate(value):
            spot = f"{where}[{i}]"
            if not isinstance(bracket, dict) or set(bracket) != {"from", "rate"}:
                problems.append(f"{spot}: a bracket is {{\"from\": dollars, \"rate\": decimal}}")
                continue
            start, rate = bracket["from"], bracket["rate"]
            if not _is_number(start) or start < 0:
                problems.append(f"{spot}: 'from' must be dollars >= 0")
            elif previous is not None and start <= previous:
                problems.append(f"{spot}: brackets must be listed lowest first")
            else:
                previous = start
            problems += _value_problems(f"{spot}.rate", "rate", rate)
        return problems
    # dollars, count, years, days, age
    if not _is_number(value):
        return [f"{where}: a value in {unit} must be a number"]
    if value < 0:
        return [f"{where}: a value in {unit} must not be negative"]
    return []


def _header_problems(doc: Any) -> list[str]:
    if not isinstance(doc, dict):
        return ["the document must be a JSON object"]
    problems: list[str] = []
    version = doc.get("schema_version")
    if version != SCHEMA_VERSION or isinstance(version, bool):
        problems.append(f"schema_version must be {SCHEMA_VERSION}, got {version!r}")
    jurisdiction = doc.get("jurisdiction")
    if not isinstance(jurisdiction, str) or not JURISDICTION_PATTERN.match(jurisdiction):
        problems.append(f"jurisdiction must be a code such as 'ca', got {jurisdiction!r}")
    updated = doc.get("updated")
    if updated is not None and not (isinstance(updated, str) and DATE_PATTERN.match(updated)):
        problems.append(f"updated must be a YYYY-MM-DD date or null, got {updated!r}")
    return problems


def _sources_problems(sources: Any) -> list[str]:
    if not isinstance(sources, dict) or not sources:
        return ["sources must be a non-empty object"]
    problems: list[str] = []
    for source_id, source in sources.items():
        where = f"sources.{source_id}"
        if not isinstance(source, dict):
            problems.append(f"{where}: must be an object")
            continue
        if not isinstance(source.get("title"), str) or not source["title"].strip():
            problems.append(f"{where}: needs a title")
        url = source.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            problems.append(f"{where}: needs an https url")
        if "retrieved" not in source:
            problems.append(f"{where}: needs 'retrieved' (a date, or null with a note)")
        else:
            retrieved = source["retrieved"]
            if retrieved is None:
                note = source.get("note")
                if not isinstance(note, str) or not note.strip():
                    problems.append(f"{where}: retrieved is null, so it needs a note")
            elif not (isinstance(retrieved, str) and DATE_PATTERN.match(retrieved)):
                problems.append(f"{where}: retrieved must be a YYYY-MM-DD date or null")
        if "note" in source and not isinstance(source["note"], str):
            problems.append(f"{where}: note must be text")
    return problems


def _entry_problems(where: str, key: str, entry: Any, sources: Any) -> list[str]:
    """Problems shared by a year-file parameter and a history series."""
    problems: list[str] = []
    if not KEY_PATTERN.match(key):
        problems.append(f"{where}: key does not match jurisdiction.topic.name")
    if not isinstance(entry, dict):
        return problems + [f"{where}: must be an object"]
    if not isinstance(entry.get("label"), str) or not entry["label"].strip():
        problems.append(f"{where}: needs a label")
    if entry.get("unit") not in UNITS:
        problems.append(f"{where}: unit must be one of {', '.join(UNITS)}, got {entry.get('unit')!r}")
    jurisdiction = entry.get("jurisdiction")
    if not isinstance(jurisdiction, str) or jurisdiction != key.split(".", 1)[0]:
        problems.append(f"{where}: jurisdiction must match the key's first part")
    source = entry.get("source")
    if not isinstance(source, str) or not isinstance(sources, dict) or source not in sources:
        problems.append(f"{where}: source {source!r} is not defined in sources")
    return problems


def validate_year_document(doc: dict) -> list[str]:
    """Return the problems with one ``<year>.json`` document; empty when valid."""
    problems = _header_problems(doc)
    if not isinstance(doc, dict):
        return problems
    year = doc.get("year")
    if not isinstance(year, int) or isinstance(year, bool) or not 1900 <= year <= 2999:
        problems.append(f"year must be a four-digit number, got {year!r}")
    if doc.get("status") not in STATUSES:
        problems.append(f"status must be 'final' or 'announced', got {doc.get('status')!r}")
    sources = doc.get("sources")
    problems += _sources_problems(sources)
    parameters = doc.get("parameters")
    if not isinstance(parameters, dict) or not parameters:
        return problems + ["parameters must be a non-empty object"]
    for key, entry in parameters.items():
        where = f"parameters.{key}"
        problems += _entry_problems(where, key, entry, sources)
        if not isinstance(entry, dict):
            continue
        if "value" not in entry:
            problems.append(f"{where}: needs a value")
        elif entry.get("unit") in UNITS:
            problems += _value_problems(f"{where}.value", entry["unit"], entry["value"])
    return problems


def validate_history_document(doc: dict) -> list[str]:
    """Return the problems with a ``history.json`` document; empty when valid."""
    problems = _header_problems(doc)
    if not isinstance(doc, dict):
        return problems
    sources = doc.get("sources")
    problems += _sources_problems(sources)
    series = doc.get("series")
    if not isinstance(series, dict) or not series:
        return problems + ["series must be a non-empty object"]
    for key, entry in series.items():
        where = f"series.{key}"
        problems += _entry_problems(where, key, entry, sources)
        if not isinstance(entry, dict):
            continue
        values = entry.get("values")
        if not isinstance(values, dict) or not values:
            problems.append(f"{where}: values must be a non-empty object of year -> value")
            continue
        for year_text, value in values.items():
            if not (isinstance(year_text, str) and re.fullmatch(r"\d{4}", year_text)):
                problems.append(f"{where}.values: {year_text!r} is not a four-digit year")
            elif entry.get("unit") in UNITS:
                problems += _value_problems(f"{where}.values.{year_text}", entry["unit"], value)
    return problems


def validate_index_document(doc: dict) -> list[str]:
    """Return the problems with an ``index.json`` document; empty when valid."""
    if not isinstance(doc, dict):
        return ["the document must be a JSON object"]
    problems: list[str] = []
    version = doc.get("schema_version")
    if version != SCHEMA_VERSION or isinstance(version, bool):
        problems.append(f"schema_version must be {SCHEMA_VERSION}, got {version!r}")
    jurisdiction = doc.get("jurisdiction")
    if not isinstance(jurisdiction, str) or not JURISDICTION_PATTERN.match(jurisdiction):
        problems.append(f"jurisdiction must be a code such as 'ca', got {jurisdiction!r}")
    years = doc.get("years")
    if (
        not isinstance(years, list)
        or not years
        or not all(isinstance(y, int) and not isinstance(y, bool) for y in years)
    ):
        problems.append("years must be a non-empty list of years")
    elif years != sorted(set(years)):
        problems.append("years must be listed lowest first, each once")
    current = doc.get("current_year")
    if not isinstance(current, int) or isinstance(current, bool):
        problems.append("current_year must be a year")
    elif isinstance(years, list) and current not in years:
        problems.append("current_year must be one of years")
    history = doc.get("history")
    if history is not None and not (isinstance(history, str) and re.fullmatch(r"[\w.-]+\.json", history)):
        problems.append("history must be a file name such as 'history.json'")
    return problems


# --- loading ------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def available_years(root=DEFAULT_ROOT) -> list[int]:
    """The years that have a ``<year>.json`` file, lowest first."""
    root = Path(root)
    if not root.is_dir():
        return []
    years = []
    for path in root.iterdir():
        match = YEAR_FILE.match(path.name)
        if match and path.is_file():
            years.append(int(match.group(1)))
    return sorted(years)


def _nearest_year(year: int, years: list[int]) -> int:
    earlier = [y for y in years if y <= year]
    return earlier[-1] if earlier else years[0]


def load_rules(year: int, root=DEFAULT_ROOT) -> Rules:
    """Load the rules for ``year``, falling back to the nearest year with a file.

    Raises ``FileNotFoundError`` when there are no year files at all and
    ``ValueError`` when the file used is invalid (including a wrong
    ``schema_version``).
    """
    root = Path(root)
    years = available_years(root)
    if not years:
        raise FileNotFoundError(f"No tax-parameter year files in {root}")
    requested = int(year)
    used = requested if requested in years else _nearest_year(requested, years)
    path = root / f"{used}.json"
    try:
        doc = _read_json(path)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path.name} is not valid JSON: {error}") from error
    problems = validate_year_document(doc)
    if not problems and doc["year"] != used:
        problems.append(f"the file says year {doc['year']}, not {used}")
    if problems:
        raise ValueError(f"{path.name} is not a valid tax-parameter file: " + "; ".join(problems))

    fallback = used != requested
    note = None
    if fallback:
        if used < requested:
            note = f"No {requested} rules yet, so this uses the {used} rules."
        else:
            note = f"No {requested} rules here, so this uses the {used} rules."
    return Rules(
        year=used,
        requested_year=requested,
        status=doc["status"],
        fallback=fallback,
        note=note,
        updated=doc.get("updated"),
        values={key: entry["value"] for key, entry in doc["parameters"].items()},
        sources=dict(doc["sources"]),
    )


def _history_path(root: Path) -> Path:
    index = root / "index.json"
    if index.is_file():
        try:
            name = _read_json(index).get("history")
        except (json.JSONDecodeError, AttributeError):
            name = None
        if isinstance(name, str) and re.fullmatch(r"[\w.-]+\.json", name):
            return root / name
    return root / "history.json"


def load_history(root=DEFAULT_ROOT) -> dict[str, dict[int, Any]]:
    """Load ``history.json`` as ``{series key: {year: value}}`` with int years.

    Raises ``ValueError`` when the document is invalid.
    """
    path = _history_path(Path(root))
    try:
        doc = _read_json(path)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path.name} is not valid JSON: {error}") from error
    problems = validate_history_document(doc)
    if problems:
        raise ValueError(f"{path.name} is not a valid history file: " + "; ".join(problems))
    return {
        key: {int(year): value for year, value in sorted(entry["values"].items())}
        for key, entry in doc["series"].items()
    }
