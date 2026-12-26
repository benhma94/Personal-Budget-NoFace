"""Registered room for the Taxes tab: RRSP, TFSA and FHSA for one tax year.

Pure functions over data the caller passes in: the year's flat rules mapping
(parameter key -> value, from ``tax_params``), long history series, what the user
entered from CRA, and the contributions and withdrawals read from the
Portfolio export (the only source of registered accounts). No files, no network, no clock: the shape of
every result is frozen in ``docs/contracts/tax-year-payload.md``.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

KINDS = ("rrsp", "tfsa", "fhsa")
LABELS = {"rrsp": "RRSP", "tfsa": "TFSA", "fhsa": "FHSA"}
SOURCE_LABELS = {"portfolio": "Portfolio export"}
_TFSA_FIRST_YEAR = 2009
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Flow:
    date: date
    kind: str        # "rrsp" | "tfsa" | "fhsa"
    direction: str   # "in" (contribution) | "out" (withdrawal)
    amount: float    # positive dollars
    source: str      # "portfolio"
    account: str     # export id "TFSA|abc123"


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------

def _num(value: float) -> int | float:
    """Dollars rounded to cents; whole amounts as int so JSON reads 20000."""
    rounded = round(float(value), 2)
    if rounded == 0:
        return 0
    return int(rounded) if rounded.is_integer() else rounded


def money(value: float) -> str:
    """"$1,234" for whole dollars, "$1,234.50" otherwise; "-$1,234" below zero."""
    rounded = round(float(value), 2)
    sign = "-" if rounded < 0 else ""
    rounded = abs(rounded)
    text = f"{rounded:,.0f}" if rounded.is_integer() else f"{rounded:,.2f}"
    return f"{sign}${text}"


def day_text(day: date) -> str:
    """"Mar 2, 2026" (no leading zero, no platform-specific strftime flags)."""
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"


def _percent(rate: float) -> str:
    text = f"{float(rate) * 100:.4f}".rstrip("0").rstrip(".")
    return f"{text}%"


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if hasattr(value, "date") and callable(value.date):  # pandas Timestamp
        result = value.date()
        if isinstance(result, date):
            return result
    if isinstance(value, str):
        return date.fromisoformat(value.strip()[:10])
    raise ValueError(f"Not a date: {value!r}")


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result:  # NaN
        return None
    return result


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def portfolio_kind(account_type: str) -> str | None:
    """"RRSP" -> "rrsp", "TFSA" -> "tfsa", "FHSA" -> "fhsa"; anything else None."""
    if not isinstance(account_type, str):
        return None
    kind = account_type.strip().lower()
    return kind if kind in KINDS else None


def flows_from_portfolio(rows: Iterable[Mapping[str, Any]]) -> tuple[list[Flow], list[str]]:
    """Contributions and withdrawals in registered accounts of the Portfolio export.

    The amount is ``external_flow_native`` when the row has that key (any
    non-zero value counts, so in-kind transfers do too); without it, the cash
    of a CONTRIB or WITHDRAW row. The sign gives the direction. INTERNAL moves
    carry no external flow and never count. Non-CAD rows are skipped with a
    warning.
    """
    flows: list[Flow] = []
    warnings: list[str] = []
    for row in rows:
        account = str(row.get("account") or "").strip()
        kind = portfolio_kind(account.split("|", 1)[0])
        if kind is None:
            continue
        row_type = str(row.get("type") or "").strip().upper()
        if "external_flow_native" in row:
            amount = _to_float(row.get("external_flow_native"))
        elif row_type in {"CONTRIB", "WITHDRAW"}:
            amount = _to_float(row.get("cash_native"))
        else:
            amount = None
        if not amount:
            continue
        direction = "in" if amount > 0 else "out"
        day = _to_date(row.get("date"))
        currency = str(row.get("currency") or "CAD").strip().upper() or "CAD"
        if currency != "CAD":
            what = "contribution" if direction == "in" else "withdrawal"
            warnings.append(
                f"Skipped a {currency} {what} to a {LABELS[kind]} on {day.isoformat()}; "
                "only CAD amounts count toward room."
            )
            continue
        flows.append(Flow(day, kind, direction, abs(amount), "portfolio", account))
    return flows, warnings


def _of_kind(flows: Iterable[Flow], kind: str) -> list[Flow]:
    return sorted(
        (f for f in flows if f.kind == kind),
        key=lambda f: (f.date, f.source, f.account, f.direction, f.amount),
    )


def _sum(flows: Iterable[Flow], direction: str) -> float:
    return sum(f.amount for f in flows if f.direction == direction)


def _flow_rows(flows: list[Flow], counts_for: int) -> list[dict]:
    return [
        {"date": f.date.isoformat(), "direction": f.direction, "amount": _num(f.amount),
         "source": f.source, "account": f.account, "counts_for": counts_for}
        for f in flows
    ]


def _source_label(source: str, account: str) -> str:
    name = account.split("|", 1)[0]
    return f"{name} ({SOURCE_LABELS.get(source, source)})"


def _sources(flows: list[Flow]) -> list[dict]:
    totals: dict[tuple[str, str], list[float]] = {}
    for f in flows:
        entry = totals.setdefault((f.source, f.account), [0.0, 0.0])
        entry[0 if f.direction == "in" else 1] += f.amount
    return [
        {"source": source, "account": account, "label": _source_label(source, account),
         "contributed": _num(inn), "withdrawn": _num(out)}
        for (source, account), (inn, out) in sorted(totals.items())
    ]


def _calendar_window(year: int) -> dict:
    return {"start": date(year, 1, 1).isoformat(), "end": date(year, 12, 31).isoformat()}


def _account(kind: str, **fields: Any) -> dict:
    """An <account> dict with every contract key, in contract order."""
    result = {
        "kind": kind, "label": LABELS[kind], "state": None, "room": None,
        "room_note": None, "contributed": 0, "withdrawn": 0, "left": None,
        "rule": None, "warning": None, "window": None, "deadline": None,
        "next_year_room": None, "check": None, "lifetime": None,
        "period_end": None, "sources": [], "flows": [],
    }
    unknown = set(fields) - set(result)
    if unknown:
        raise KeyError(f"Not an account key: {sorted(unknown)}")
    result.update(fields)
    return result


def _monthly_warning(left: float | None, rate: float) -> dict | None:
    if left is None or round(left, 2) >= 0:
        return None
    over = -left
    return {
        "level": "warn",
        "text": f"Over by {money(over)}; the excess is taxed at {_percent(rate)} a month "
                "until it is withdrawn",
        "over": _num(over),
        "penalized": _num(over),
    }


def _entered_amount(entered: Mapping[str, Any] | None, key: str) -> float | None:
    if not entered:
        return None
    return _to_float(entered.get(key))


# --------------------------------------------------------------------------
# RRSP
# --------------------------------------------------------------------------

def rrsp_window(year: int, rules: Mapping[str, Any]) -> tuple[date, date]:
    """Day 61 of ``year`` (Mar 2) through day 60 of the next year (Mar 1, or
    Feb 29 in a leap year)."""
    days = int(rules["ca.rrsp.window_days_next_year"])
    return (date(year, 1, 1) + timedelta(days=days),
            date(year + 1, 1, 1) + timedelta(days=days - 1))


def _rrsp_counts_for(day: date, rules: Mapping[str, Any]) -> int:
    start, _ = rrsp_window(day.year, rules)
    return day.year - 1 if day < start else day.year


def rrsp_room(year: int, rules: Mapping[str, Any], entered: Mapping[str, Any] | None,
              flows: Iterable[Flow]) -> dict:
    start, end = rrsp_window(year, rules)
    counted = [f for f in _of_kind(flows, "rrsp") if _rrsp_counts_for(f.date, rules) == year]
    contributed = _sum(counted, "in")
    withdrawn = _sum(counted, "out")

    limit = _entered_amount(entered, "deduction_limit")
    if limit is None:
        state, room, left, note = "needs_input", None, None, None
    else:
        unused = _entered_amount(entered, "unused_contributions") or 0.0
        state = "full"
        room = limit - unused
        left = room - contributed
        note = f"From your {year - 1} notice of assessment"

    warning = None
    if left is not None and round(left, 2) < 0:
        over = -left
        cushion = float(rules["ca.rrsp.excess_cushion"])
        warning = {
            "level": "warn",
            "text": f"Over by {money(over)}; the first {money(cushion)} of RRSP excess "
                    "has no penalty tax",
            "over": _num(over),
            "penalized": _num(max(0.0, over - cushion)),
        }

    return _account(
        "rrsp",
        state=state,
        room=None if room is None else _num(room),
        room_note=note,
        contributed=_num(contributed),
        withdrawn=_num(withdrawn),
        left=None if left is None else _num(left),
        rule=f"Counts {day_text(start)} to {day_text(end)}",
        warning=warning,
        window={"start": start.isoformat(), "end": end.isoformat()},
        deadline=end.isoformat(),
        sources=_sources(counted),
        flows=_flow_rows(counted, year),
    )


# --------------------------------------------------------------------------
# TFSA
# --------------------------------------------------------------------------

def _series_value(series: Mapping[int, Any], year: int, fallback: Any = None) -> float:
    if year in series:
        return float(series[year])
    if fallback is not None:
        return float(fallback)
    nearest = min(series, key=lambda y: (abs(y - year), -y))
    return float(series[nearest])


def tfsa_history_room(year: int, rules: Mapping[str, Any],
                      history: Mapping[str, Mapping[int, Any]] | None,
                      flows: Iterable[Flow], birth_year: int) -> tuple[float, int] | None:
    """Room on Jan 1 of ``year`` from the annual limits since the first
    eligible year, less earlier contributions, plus earlier withdrawals.
    Returns (room, first eligible year), or None without a history series."""
    series = {int(y): v for y, v in ((history or {}).get("ca.tfsa.annual_limit") or {}).items()}
    if not series:
        return None
    first = max(min(series), int(birth_year) + int(rules["ca.tfsa.min_age"]))
    limits = sum(
        _series_value(series, y, rules.get("ca.tfsa.annual_limit") if y == year else None)
        for y in range(first, year + 1)
    )
    before = [f for f in _of_kind(flows, "tfsa") if f.date.year < year]
    return limits - _sum(before, "in") + _sum(before, "out"), first


def tfsa_room(year: int, rules: Mapping[str, Any],
              history: Mapping[str, Mapping[int, Any]] | None,
              entered: Mapping[str, Any] | None, flows: Iterable[Flow], *,
              birth_year: int | None, next_rules: Mapping[str, Any] | None) -> dict:
    flows = _of_kind(flows, "tfsa")
    this_year = [f for f in flows if f.date.year == year]
    contributed = _sum(this_year, "in")
    withdrawn = _sum(this_year, "out")

    computed = (tfsa_history_room(year, rules, history, flows, birth_year)
                if birth_year is not None else None)
    jan1 = _entered_amount(entered, "jan1_room")
    check = None
    if jan1 is not None:
        state, room, note = "full", jan1, "From CRA My Account, Jan 1"
        if computed is not None:
            check = {"label": f"From your history since {min(computed[1], year)}",
                     "room": _num(computed[0]), "differs_by": _num(jan1 - computed[0])}
    elif computed is not None:
        room = computed[0]
        state, note = "estimated", f"Estimated from your history since {min(computed[1], year)}"
    else:
        state, room, note = "needs_input", None, None

    left = None if room is None else room - contributed
    next_year_room = None
    if left is not None and next_rules is not None:
        next_year_room = _num(left + float(next_rules["ca.tfsa.annual_limit"]) + withdrawn)

    comes_back = day_text(date(year + 1, 1, 1))
    rule = (f"{money(withdrawn)} withdrawn comes back {comes_back}" if withdrawn > 0
            else f"Withdrawals come back {comes_back}")

    return _account(
        "tfsa",
        state=state,
        room=None if room is None else _num(room),
        room_note=note,
        contributed=_num(contributed),
        withdrawn=_num(withdrawn),
        left=None if left is None else _num(left),
        rule=rule,
        warning=_monthly_warning(left, rules["ca.tfsa.excess_monthly_tax_rate"]),
        window=_calendar_window(year),
        next_year_room=next_year_room,
        check=check,
        sources=_sources(this_year),
        flows=_flow_rows(this_year, year),
    )


# --------------------------------------------------------------------------
# FHSA
# --------------------------------------------------------------------------

def _rules_for(year: int, rules: Mapping[str, Any],
               rules_by_year: Mapping[int, Mapping[str, Any]] | None) -> Mapping[str, Any]:
    if not rules_by_year:
        return rules
    if year in rules_by_year:
        return rules_by_year[year]
    nearest = min(rules_by_year, key=lambda y: (abs(y - year), -y))
    return rules_by_year[nearest]


def fhsa_first_contribution(flows: Iterable[Flow]) -> date | None:
    """The day of the first FHSA contribution, the default opening year's source."""
    days = [f.date for f in flows if f.kind == "fhsa" and f.direction == "in"]
    return min(days) if days else None


def fhsa_period_last_year(rules: Mapping[str, Any], fhsa: Mapping[str, Any] | None,
                          birth_year: int | None) -> int | None:
    """The last year of the participation period (it ends Dec 31 of it)."""
    fhsa = fhsa or {}
    candidates = []
    if fhsa.get("opened_year") is not None:
        candidates.append(int(fhsa["opened_year"]) + int(rules["ca.fhsa.max_years"]))
    if birth_year is not None:
        candidates.append(int(birth_year) + int(rules["ca.fhsa.max_age"]))
    if fhsa.get("first_qualifying_withdrawal_year") is not None:
        candidates.append(int(fhsa["first_qualifying_withdrawal_year"]) + 1)
    return min(candidates) if candidates else None


def fhsa_withdrawal_is_taxable(day: date, fhsa: Mapping[str, Any] | None) -> bool:
    """True for a withdrawal that is included in income under ITA s. 146.6(6).

    The export does not mark qualifying (home purchase) withdrawals, so any
    FHSA withdrawal dated before the year of the first qualifying withdrawal
    entered under Your details is treated as taxable; from that year on,
    withdrawals are treated as qualifying and leave room alone. A designated
    withdrawal of an excess (s. 207.01(1) "designated amount") moves room the
    same way as a taxable one that reduces the excess, so it needs no flag.
    """
    first_qualifying = (fhsa or {}).get("first_qualifying_withdrawal_year")
    return first_qualifying is None or day.year < int(first_qualifying)


@dataclass(frozen=True)
class FhsaYear:
    """How one year's FHSA participation room is made up (computed, not entered)."""
    base: float           # annual limit + carry-forward, capped by the lifetime limit
    carried_in: float     # the carry-forward part of ``base``
    restored: float       # re-participation room from taxable withdrawals of earlier years
    excess_in: float      # excess FHSA amount at the end of the year before
    withdrawn: float      # taxable withdrawals in the year
    used_through: float   # contributions counted against the lifetime limit through Dec 31


def fhsa_year(year: int, opened_year: int, rules: Mapping[str, Any],
              rules_by_year: Mapping[int, Mapping[str, Any]] | None,
              flows: Iterable[Flow], fhsa: Mapping[str, Any] | None = None) -> FhsaYear:
    """Walk each year from the opening year and return ``year``'s room parts.

    Taxable withdrawals follow the "excess FHSA amount" formula in ITA
    s. 207.01(1): variable E subtracts the year's s. 146.6(6) inclusions from
    the excess, so a taxable withdrawal first cures any excess and otherwise
    lets the same amount go back in later that year; variable F subtracts, in
    every later year, the part of an earlier inclusion "to the extent that it
    did not reduce what otherwise would have been the individual's excess
    FHSA amount" (CRA calls this FHSA re-participation room). F sits outside
    the $40,000 term of variable D, so contributions that use re-participation
    room do not count against the lifetime limit (CRA, "Definitions for
    FHSAs": lifetime FHSA limit); the s. 146.6(5)(b) deduction stays capped at
    $40,000. Qualifying withdrawals restore nothing. Contributions use
    re-participation room before the year's new room.
    """
    flows = _of_kind(flows, "fhsa")
    carry = restored = excess = counted = 0.0
    result = FhsaYear(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    for y in range(opened_year, year + 1):
        r = _rules_for(y, rules, rules_by_year)
        during = [f for f in flows if f.date.year == y]
        contributed = _sum(during, "in")
        withdrawn = sum(f.amount for f in during
                        if f.direction == "out" and fhsa_withdrawal_is_taxable(f.date, fhsa))
        carried_in, restored_in, excess_in = carry, restored, excess
        base = max(0.0, min(float(r["ca.fhsa.annual_limit"]) + carry,
                            float(r["ca.fhsa.lifetime_limit"]) - counted))
        demand = excess_in + contributed
        from_restored = min(restored_in, demand)
        from_base = min(base, demand - from_restored)
        over = demand - from_restored - from_base
        cures = min(over, withdrawn)
        excess = over - cures
        restored = restored_in - from_restored + (withdrawn - cures)
        counted += from_base
        carry = min(float(r["ca.fhsa.carryforward_cap"]), max(0.0, base - from_base))
        result = FhsaYear(base, carried_in, restored_in, excess_in, withdrawn,
                          counted + excess)
    return result


def fhsa_computed_room(year: int, opened_year: int, rules: Mapping[str, Any],
                       rules_by_year: Mapping[int, Mapping[str, Any]] | None,
                       flows: Iterable[Flow],
                       fhsa: Mapping[str, Any] | None = None) -> tuple[float, float]:
    """(room for ``year`` before its contributions, the part carried forward into it)."""
    if year < opened_year:
        return 0.0, 0.0
    parts = fhsa_year(year, opened_year, rules, rules_by_year, flows, fhsa)
    room = parts.restored + parts.base + parts.withdrawn - parts.excess_in
    return max(0.0, room), parts.carried_in


def _fhsa_room_note(room: float, annual: float, year: int, opened_year: int | None,
                    *, restored: float = 0.0, withdrawn: float = 0.0,
                    excess_in: float = 0.0) -> str:
    base = room - restored - withdrawn + excess_in
    carried = base - annual
    if round(carried, 2) > 0:
        note = f"{money(annual)} plus {money(carried)} carried forward"
    elif opened_year is not None and year == opened_year:
        note = f"First year: {money(base)}"
    else:
        note = money(base)
    extras = []
    if round(restored, 2) > 0:
        extras.append(f"{money(restored)} back from earlier withdrawals")
    if round(withdrawn, 2) > 0:
        extras.append(f"{money(withdrawn)} withdrawn this year")
    if round(excess_in, 2) > 0:
        extras.append(f"less {money(excess_in)} over from {year - 1}")
    return ", ".join([note, *extras])


def fhsa_room(year: int, rules: Mapping[str, Any], entered: Mapping[str, Any] | None,
              fhsa: Mapping[str, Any] | None, flows: Iterable[Flow], *,
              birth_year: int | None,
              rules_by_year: Mapping[int, Mapping[str, Any]] | None) -> dict:
    fhsa = fhsa or {}
    flows = _of_kind(flows, "fhsa")
    this_year = [f for f in flows if f.date.year == year]
    contributed = _sum(this_year, "in")
    withdrawn = _sum(this_year, "out")
    taxable_now = sum(f.amount for f in this_year
                      if f.direction == "out" and fhsa_withdrawal_is_taxable(f.date, fhsa))
    opened_year = fhsa.get("opened_year")
    opened_year = int(opened_year) if opened_year is not None else None

    limit = float(rules["ca.fhsa.lifetime_limit"])
    parts = None
    if opened_year is not None and year >= opened_year:
        parts = fhsa_year(year, opened_year, rules, rules_by_year, flows, fhsa)
        used = parts.used_through
    else:
        used = _sum((f for f in flows if f.date.year <= year), "in")
    lifetime = {"limit": _num(limit), "used": _num(used), "left": _num(max(0.0, limit - used))}
    last_year = fhsa_period_last_year(rules, fhsa, birth_year)
    period_end = date(last_year, 12, 31) if last_year is not None else None
    lifetime_rule = f"Lifetime {money(used)} of {money(limit)} used"
    annual = float(rules["ca.fhsa.annual_limit"])
    participation = _entered_amount(entered, "participation_room")
    available = None  # room - contributed, when the shown room is floored at 0

    if opened_year is None and not flows and participation is None:
        state, room, note, rule = "not_open", None, None, "No FHSA opened"
        lifetime = None
    elif last_year is not None and year > last_year:
        state, room, note = "closed", 0.0, "No room after the period ends"
        rule = f"Period ended {day_text(period_end)}"
    elif participation is not None:
        # CRA's participation room is as of Jan 1; taxable withdrawals made
        # this year can go back in this year (s. 207.01(1) excess, var. E).
        state, room, rule = "full", participation + taxable_now, lifetime_rule
        if round(taxable_now, 2) > 0:
            note = f"{money(participation)} entered, {money(taxable_now)} withdrawn this year"
        else:
            note = _fhsa_room_note(room, annual, year, opened_year)
    elif opened_year is None:
        state, room, note, rule = "needs_input", None, None, lifetime_rule
    elif year < opened_year:
        state, room, note = "not_open", None, None
        rule = f"No FHSA opened in {year}"
    else:
        raw = parts.restored + parts.base + parts.withdrawn - parts.excess_in
        room = max(0.0, raw)
        available = raw
        state, rule = "estimated", lifetime_rule
        note = _fhsa_room_note(raw, annual, year, opened_year, restored=parts.restored,
                               withdrawn=parts.withdrawn, excess_in=parts.excess_in)

    if room is None:
        left = None
    else:
        left = (available if available is not None else room) - contributed
    return _account(
        "fhsa",
        state=state,
        room=None if room is None else _num(room),
        room_note=note,
        contributed=_num(contributed),
        withdrawn=_num(withdrawn),
        left=None if left is None else _num(left),
        rule=rule,
        warning=_monthly_warning(left, rules["ca.fhsa.excess_monthly_tax_rate"]),
        window=_calendar_window(year),
        lifetime=lifetime,
        period_end=None if period_end is None else period_end.isoformat(),
        sources=_sources(this_year),
        flows=_flow_rows(this_year, year),
    )


# --------------------------------------------------------------------------
# Lifetime contributions
# --------------------------------------------------------------------------

def lifetime_totals(year: int, rules: Mapping[str, Any], flows: Iterable[Flow], *,
                    fhsa_used: float | None = None) -> list[dict]:
    """All-time contributions and withdrawals per kind, by calendar date
    through Dec 31 of ``year`` (an RRSP contribution made Jan 1 to Mar 1 of
    the next year is not in the total yet). The FHSA row also shows the
    lifetime limit of ``year``'s rules and what is left of it. ``fhsa_used``
    is the amount counted against that limit (``fhsa_room``'s lifetime
    ``used``): contributions that went back in on re-participation room from
    taxable withdrawals do not count. Without it, every contribution counts.
    Each row lists its flows, oldest first, so the panel can show the
    transactions behind the totals."""
    through = date(year, 12, 31)
    flows = [f for f in flows if f.date <= through]
    rows = []
    for kind in KINDS:
        own = _of_kind(flows, kind)
        contributed = _sum(own, "in")
        withdrawn = _sum(own, "out")
        limit = left = None
        if kind == "fhsa":
            limit = float(rules["ca.fhsa.lifetime_limit"])
            used = contributed if fhsa_used is None else fhsa_used
            left = max(0.0, limit - used)
        rows.append({
            "kind": kind,
            "label": LABELS[kind],
            "contributed": _num(contributed),
            "withdrawn": _num(withdrawn),
            "net": _num(contributed - withdrawn),
            "first_year": own[0].date.year if own else None,
            "count": len(own),
            "limit": None if limit is None else _num(limit),
            "left": None if left is None else _num(left),
            "flows": [
                {"date": f.date.isoformat(), "direction": f.direction,
                 "amount": _num(f.amount), "source": f.source, "account": f.account,
                 "label": _source_label(f.source, f.account)}
                for f in own
            ],
        })
    return rows


# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------

def _left_stat(key: str, label: str, account: dict, detail: str) -> dict:
    left = account["left"]
    if account["state"] == "needs_input":
        value, detail = None, "Enter your room"
    elif account["state"] == "not_open":
        value, detail = None, "No FHSA opened"
    else:
        value = left
    tone = "warn" if isinstance(value, (int, float)) and value < 0 else None
    return {"key": key, "label": label, "unit": "dollars", "value": value,
            "detail": detail, "tone": tone}


def _stats(year: int, rrsp: dict, tfsa: dict, fhsa: dict) -> list[dict]:
    rrsp_detail = (f"of {money(rrsp['room'])} for {year}" if rrsp["room"] is not None else "")
    if tfsa["withdrawn"]:
        tfsa_detail = f"{money(tfsa['withdrawn'])} comes back Jan 1"
    else:
        tfsa_detail = f"of {money(tfsa['room'])} for {year}" if tfsa["room"] is not None else ""
    if fhsa["state"] == "closed":
        fhsa_detail = fhsa["rule"]
    elif fhsa["lifetime"] is not None:
        fhsa_detail = f"{money(fhsa['lifetime']['left'])} lifetime left"
    else:
        fhsa_detail = ""
    return [
        _left_stat("rrsp_left", "RRSP room left", rrsp, rrsp_detail),
        _left_stat("tfsa_left", "TFSA room left", tfsa, tfsa_detail),
        _left_stat("fhsa_left", "FHSA room left", fhsa, fhsa_detail),
        {"key": "rrsp_deadline", "label": "RRSP deadline", "unit": "date",
         "value": rrsp["deadline"], "detail": f"For {year} contributions", "tone": None},
    ]


def summarize(year: int, rules: Mapping[str, Any],
              history: Mapping[str, Mapping[int, Any]] | None,
              inputs: Mapping[str, Any] | None, flows: Iterable[Flow], *,
              rules_by_year: Mapping[int, Mapping[str, Any]] | None) -> dict:
    inputs = inputs or {}
    flows = list(flows)
    # The FHSA opening year defaults to the year of the first FHSA
    # contribution; a year the user entered always wins.
    first = fhsa_first_contribution(flows)
    fhsa_inputs = dict(inputs.get("fhsa") or {})
    if fhsa_inputs.get("opened_year") is None and first is not None:
        fhsa_inputs["opened_year"] = first.year
    entered = ((inputs.get("years") or {}).get(str(year))) or {}
    birth_year = inputs.get("birth_year")
    birth_year = int(birth_year) if birth_year is not None else None
    next_rules = (rules_by_year or {}).get(year + 1)

    rrsp = rrsp_room(year, rules, entered.get("rrsp"), flows)
    tfsa = tfsa_room(year, rules, history, entered.get("tfsa"), flows,
                     birth_year=birth_year, next_rules=next_rules)
    fhsa = fhsa_room(year, rules, entered.get("fhsa"), fhsa_inputs, flows,
                     birth_year=birth_year, rules_by_year=rules_by_year)
    accounts = [rrsp, tfsa, fhsa]
    return {
        "accounts": accounts,
        "lifetime": {"through": date(year, 12, 31).isoformat(),
                     "rows": lifetime_totals(
                         year, rules, flows,
                         fhsa_used=(fhsa["lifetime"] or {}).get("used"))},
        "stats": _stats(year, rrsp, tfsa, fhsa),
        "needs_inputs": [a["kind"] for a in accounts if a["state"] == "needs_input"],
        "defaults": {"fhsa": {
            "opened_year": None if first is None else first.year,
            "first_contribution": None if first is None else first.isoformat(),
        }},
    }
