"""Wealthsimple activity CSV importer.

Reads an `activities-export-YYYY-MM-DD.csv` file and returns transactions
in the standard schema used by the rest of the package.

Activity-type mapping (Wealthsimple → standard type):
- Trade/BUY                            → BUY
- Trade/SELL                           → SELL  (units sign-flipped to negative)
- Dividend / Interest / ReturnOfCapital / BrokenDividend
                                       → DIV
- AdministrativePayment / BonusPayment → DIV (internal credits)
- Fee / Tax                            → FEE
- MoneyMovement/EFT or TRANSFER (+)    → CONTRIB
- MoneyMovement/EFT or TRANSFER (-)    → WITHDRAW
- MoneyMovement/TRANSFER_TF            → INTERNAL (between user's own accounts)
- CorporateAction/SUBDIVISION          → BUY at price=0 (stock split)
- StockDividend                        → BUY at price=0
- SecurityTransfer                     → BUY/SELL at price=0 plus an external
                                         in-kind contribution/withdrawal value
- NonCashDistribution / Switch / Correction / LegacyCorporateAction
                                       → warned + skipped (manual handling if needed)
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from .symbols import SYMBOLS

_US_LISTED = SYMBOLS["us_listed"]
_TICKER_OVERRIDES = SYMBOLS["ticker_overrides"]
_WS_INTERNAL = SYMBOLS["internal_tickers"]


_EXCHANGE_SUFFIXES = (".TO", ".V", ".NE", ".CN")


def normalize_ticker(symbol: str, us_listed: bool = False) -> str:
    """Map a Wealthsimple display symbol to a Yahoo-compatible ticker.

    `us_listed` marks a symbol the export shows as traded in USD. Without it a
    bare symbol is assumed TSX-listed. Share-class/unit suffixes (EMP.A,
    CRR.UN, BRK.B) become Yahoo's dash form.
    """
    s = (symbol or "").strip()
    if not s:
        return ""
    if s in _TICKER_OVERRIDES:
        return _TICKER_OVERRIDES[s]
    if s in _US_LISTED:
        return s
    if s in _WS_INTERNAL:
        return s
    if s.upper().endswith(_EXCHANGE_SUFFIXES):  # already suffixed (e.g. ZSP.TO)
        return s
    # ".U" is a TSX USD-quoted line (FIH.U): FX-tagged, but still on the TSX.
    us_listed = us_listed and not s.upper().endswith(".U")
    s = s.replace(".", "-")
    return s if us_listed else f"{s}.TO"


# Activity type dispatch — returns the standard type or None to skip
def _map_activity(activity_type: str, sub_type: str, cash: float) -> str | None:
    at = (activity_type or "").strip()
    sub = (sub_type or "").strip()

    if at == "Trade":
        if sub == "BUY":
            return "BUY"
        if sub == "SELL":
            return "SELL"
        return None
    if at in {"Dividend", "Interest", "ReturnOfCapital", "BrokenDividend"}:
        return "DIV"
    if at in {"AdministrativePayment", "BonusPayment"}:
        return "DIV"
    if at in {"Fee", "Tax"}:
        return "FEE"
    if at == "MoneyMovement":
        if sub == "TRANSFER_TF":
            return "INTERNAL"
        if sub in {"EFT", "TRANSFER"}:
            return "CONTRIB" if cash >= 0 else "WITHDRAW"
        return None
    if at == "CorporateAction" and sub == "SUBDIVISION":
        return "BUY"
    if at == "StockDividend":
        return "BUY"
    if at == "SecurityTransfer":
        return "BUY"  # caller flips sign for outgoing transfers
    return None


_ZERO_CASH_TYPES = {"CorporateAction", "StockDividend", "SecurityTransfer"}


def read_wealthsimple_csv(source) -> tuple[pd.DataFrame, list[str]]:
    """Parse a Wealthsimple activities export.

    `source` may be a file path or any object pandas.read_csv accepts.
    Returns a (DataFrame, warnings) tuple. The DataFrame matches the
    standard Transactions schema used by io_excel.read_transactions.
    """
    return _parse_raw(_read_raw(source))


# Fields that identify one activity across overlapping exports. Numbers are
# compared rounded so "0.0023" and "0.00230000" match.
_DEDUP_TEXT = ("account_id", "activity_type", "activity_sub_type", "symbol", "currency")
_DEDUP_NUMBERS = ("quantity", "unit_price", "net_cash_amount")


def _dedup_keys(raw: pd.DataFrame) -> pd.DataFrame:
    """One row per activity: its identifying fields plus an occurrence number.

    The occurrence number (1st, 2nd… identical row in the same file) keeps
    genuinely repeated activities while letting overlapping files collapse.
    """
    keys = pd.DataFrame({"date": raw["_transaction_date"].dt.date.astype(str)}, index=raw.index)
    for col in _DEDUP_TEXT:
        keys[col] = raw[col].str.strip() if col in raw.columns else ""
    for col in _DEDUP_NUMBERS:
        values = raw[col] if col in raw.columns else pd.Series("", index=raw.index)
        keys[col] = values.map(lambda v: f"{_to_float(v):.6f}")
    keys["occurrence"] = keys.groupby(list(keys.columns)).cumcount()
    return keys


def _new_rows(raw: pd.DataFrame, seen: set[tuple]) -> pd.DataFrame:
    """Rows of one whole export whose keys aren't in `seen`; adds its keys to `seen`.

    Keys must come from the whole file so occurrence numbers line up across
    files (a row repeated 3 times in two files is still kept 3 times).
    """
    if raw.empty:
        return raw
    keys = [tuple(k) for k in _dedup_keys(raw).itertuples(index=False)]
    mask = [k not in seen for k in keys]
    seen.update(keys)
    return raw[mask]


def export_files(folder) -> list[Path]:
    """`activities-export-*.csv` files in `folder`, oldest first.

    Same-day uploads are saved as `…-YYYY-MM-DD-2.csv`, `-3`, …; plain
    filename order would put those before the day's first file.
    """
    def order(path: Path) -> tuple[str, int]:
        stem = path.stem.removeprefix("activities-export-")
        day, sep, n = stem.rpartition("-")
        if sep and n.isdigit() and day.count("-") == 2:  # YYYY-MM-DD-N
            return day, int(n)
        return stem, 1

    return sorted(Path(folder).glob("activities-export-*.csv"), key=order)


def count_new_rows(existing_sources, source) -> int:
    """How many activities in `source` the `existing_sources` exports lack."""
    seen: set[tuple] = set()
    for existing in existing_sources:
        _new_rows(_read_raw(existing), seen)
    return len(_new_rows(_read_raw(source), seen))


def read_wealthsimple_csvs(sources) -> tuple[pd.DataFrame, list[str], list[int]]:
    """Merge several (possibly overlapping) exports into one transaction set.

    Files are read oldest first; each adds only activities the earlier files
    lack, so a short recent export can sit beside an older full-history one.
    Parsing happens once over the merged rows, because US-listing detection
    and transfer matching need the whole history. Returns (df, warnings,
    new_rows_per_file).
    """
    frames: list[pd.DataFrame] = []
    new_counts: list[int] = []
    seen: set[tuple] = set()
    for source in sources:
        added = _new_rows(_read_raw(source), seen)
        frames.append(added)
        new_counts.append(len(added))
    frames = [f for f in frames if not f.empty]
    raw = pd.concat(frames, ignore_index=True).fillna("") if frames else pd.DataFrame()
    if not raw.empty:
        raw = raw.sort_values("_transaction_date", kind="stable")
    df, warnings = _parse_raw(raw)
    return df, warnings, new_counts


def _read_raw(source) -> pd.DataFrame:
    """Read an export as text and add a normalized `_transaction_date`."""
    # keep_default_na=False: "NA" (National Bank) is a real symbol, not NaN.
    raw = pd.read_csv(source, dtype=str, keep_default_na=False).fillna("")

    # Wealthsimple's date column has been renamed twice: transaction_date ->
    # effective_at (single ISO timestamp) -> effective_date (split into a
    # separate effective_date/effective_time pair) in its 2026 exports.
    date_column = next(
        (c for c in ("transaction_date", "effective_at", "effective_date") if c in raw.columns),
        None,
    )
    if date_column is None:
        raise ValueError(
            "Wealthsimple CSV requires transaction_date, effective_at, or effective_date"
        )
    parsed_dates = pd.to_datetime(raw[date_column], errors="coerce", utc=True).dt.tz_localize(None).dt.normalize()
    raw = raw[parsed_dates.notna()].copy()
    raw["_transaction_date"] = parsed_dates[parsed_dates.notna()]
    return raw


def _parse_raw(raw: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Map raw export rows (from `_read_raw`) to the standard schema."""
    if raw.empty:
        raw = pd.DataFrame(columns=["_transaction_date"])

    # US-listed securities bought from a CAD account carry "FX Rate:" in the
    # trade description. Key by (symbol, name) because a direct-indexed
    # account can hold both e.g. T (AT&T) and T (Telus). Only trades decide,
    # so a USD dividend on a TSX stock doesn't flip it.
    us_keys: set[tuple[str, str]] = set()
    if {"description", "activity_type"} <= set(raw.columns):
        for _, r in raw[raw["activity_type"].str.strip() == "Trade"].iterrows():
            if "FX Rate" in _safe_str(r.get("description")):
                us_keys.add((_safe_str(r.get("symbol")), _safe_str(r.get("name"))))

    warnings: list[str] = []
    out_rows: list[dict[str, Any]] = []

    for _, r in raw.iterrows():
        cash = _to_float(r.get("net_cash_amount"))
        units_raw = _to_float(r.get("quantity"))
        price = _to_float(r.get("unit_price"))
        fees = _to_float(r.get("commission"))
        symbol = _safe_str(r.get("symbol"))
        activity = _safe_str(r.get("activity_type"))
        sub = _safe_str(r.get("activity_sub_type"))

        std_type = _map_activity(activity, sub, cash)
        if std_type is None:
            warnings.append(
                f"Unsupported activity {activity}/{sub} on {r['_transaction_date']} ({symbol})"
            )
            continue

        # A security transfer moves units without moving account cash. Its
        # exported net amount is retained separately as an external in-kind
        # flow for money-weighted returns.
        external_flow = cash if std_type in {"CONTRIB", "WITHDRAW"} else 0.0
        if activity == "SecurityTransfer":
            direction = _safe_str(r.get("direction")).upper()
            is_outgoing = cash < 0 or units_raw < 0 or direction in {"OUT", "SHORT"}
            std_type = "SELL" if is_outgoing else "BUY"
            if cash != 0:
                external_flow = cash
            else:
                transfer_value = abs(units_raw * price)
                external_flow = -transfer_value if is_outgoing else transfer_value

        # SELL: flip sign so my schema's units are negative for outgoing
        if std_type == "SELL":
            units = -abs(units_raw)
        else:
            units = units_raw

        # Activity types that move units but no cash
        if activity in _ZERO_CASH_TYPES:
            cash = 0.0
            price = 0.0

        # Dividends and other cash-only events don't change units
        if std_type in {"DIV", "FEE", "CONTRIB", "WITHDRAW", "INTERNAL"}:
            units = 0.0

        ccy = _safe_str(r.get("currency")) or "CAD"
        out_rows.append({
            "date": pd.to_datetime(r["_transaction_date"]),
            "account": f"{_safe_str(r.get('account_type'))}|{_safe_str(r.get('account_id'))}",
            "ticker": normalize_ticker(
                symbol, us_listed=(symbol, _safe_str(r.get("name"))) in us_keys
            ),
            "type": std_type,
            "units": float(units),
            "price_native": float(price),
            "currency": ccy.upper(),
            "cash_native": float(cash),
            "external_flow_native": float(external_flow),
            "fees": float(fees),
            "is_split": activity == "CorporateAction" and sub == "SUBDIVISION",
            "note": _safe_str(r.get("name")),
        })

    _flag_unmatched_internal_transfers(out_rows, warnings)

    df = pd.DataFrame(out_rows)
    if df.empty:
        df = pd.DataFrame(columns=[
            "date", "account", "ticker", "type", "units",
            "price_native", "currency", "cash_native", "external_flow_native",
            "fees", "is_split", "note",
        ])
    return df, warnings


_TRANSFER_MATCH_DAYS = 3
_TRANSFER_MATCH_TOLERANCE = 0.01


def _flag_unmatched_internal_transfers(rows: list[dict[str, Any]], warnings: list[str]) -> None:
    """Treat an INTERNAL transfer whose other leg is absent as an external flow.

    Wealthsimple exports can omit some accounts (e.g. managed private-credit
    accounts). A transfer out of an omitted account then arrives as a lone
    incoming leg, which would otherwise count as investment gain.
    """
    internal = [r for r in rows if r["type"] == "INTERNAL"]
    matched: set[int] = set()
    for i, a in enumerate(internal):
        if i in matched:
            continue
        for j in range(i + 1, len(internal)):
            b = internal[j]
            if (
                j not in matched
                and a["account"] != b["account"]
                and a["currency"] == b["currency"]
                and abs(a["cash_native"] + b["cash_native"]) <= _TRANSFER_MATCH_TOLERANCE
                and abs((a["date"] - b["date"]).days) <= _TRANSFER_MATCH_DAYS
            ):
                matched.update((i, j))
                break
    for i, r in enumerate(internal):
        if i in matched:
            continue
        r["external_flow_native"] = r["cash_native"]
        warnings.append(
            f"Unmatched internal transfer {r['date'].date()} {r['account']} "
            f"{r['cash_native']:+,.2f} {r['currency']}: counterpart account missing "
            "from export, treated as external flow"
        )


def _safe_str(v) -> str:
    if v is None:
        return ""
    s = str(v)
    if s == "nan":
        return ""
    return s.strip()


def _to_float(v) -> float:
    if v is None:
        return 0.0
    s = str(v).strip()
    if not s or s.lower() == "nan":
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0
