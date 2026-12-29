"""LSEG Workspace market data, Lipper fund data, and Yahoo fallback routing."""
from __future__ import annotations

import os
import warnings
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from portfolio_tracker.data.base import DataSource, FundSnapshot
from portfolio_tracker.data.cache import MAX_TRAILING_GAP_DAYS, Cache, merge_tail, tail_start


_PRICE_ADJUSTMENTS = [
    "exchangeCorrection", "manualCorrection", "CCH", "CRE", "RPO", "RTS",
]
_ASSET_MAP = {
    "EQUITY": "Equity",
    "FIXED INCOME": "Debt",
    "CASH": "Cash",
    "OTHER": "Other",
}
_ALLOCATION_FIELDS = {
    "geography": "TR.FundCountryAllocation",
    "sector": "TR.FundIndustrySectorAllocation",
    "asset_class": "TR.FundAssetAllocation",
}

# How long a RIC LSEG can't serve is skipped before it is asked again. Misses
# are keyed by RIC, so adding an InstrumentMap row retries straight away.
_MISS_TTL_DAYS = 7
_PERMANENT_ERROR_TEXT = (
    "notpermission", "no permission", "universe is not found", "not found",
    "unable to resolve",
)


def _is_permanent(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(text in message for text in _PERMANENT_ERROR_TEXT)


# RICs per batched LSEG request.
_BATCH_SIZE = 50
_METADATA_FIELDS = [
    "TR.CommonName", "TR.AssetCategory", "TR.HeadquartersCountry",
    "TR.TRBCIndustryGroup", "TR.PriceClose.currency", "TR.FundType",
]
# A batched metadata row with none of these filled means LSEG didn't resolve the RIC.
_PAYLOAD_SIGNAL_COLUMNS = (
    "Company Common Name", "TR.CommonName", "Currency", "TR.PriceClose.currency",
    "Asset Category Description", "TR.AssetCategory",
)

_DEFAULT_YAHOO_FALLBACKS = {
    # XIC adjusted prices include distributions and provide an investable
    # approximation when the direct Canadian total-return index is unavailable.
    ".TRGSPTSE": "XIC.TO",
    # Direct LSEG index history may require a separate FTSE fixed-income
    # entitlement. XBB tracks this same index and keeps reports operational.
    ".FT26045CADT": "XBB.TO",
}


class IdentifierMap:
    def __init__(self, mappings: dict[str, dict[str, str]] | None = None):
        self._mappings = mappings or {}

    def lseg(self, ticker: str) -> str:
        return self._mappings.get(ticker, {}).get("lseg_ric") or ticker

    def yahoo(self, ticker: str) -> str:
        return (
            self._mappings.get(ticker, {}).get("yahoo_ticker")
            or _DEFAULT_YAHOO_FALLBACKS.get(ticker.upper())
            or ticker
        )


class LSEGDataSource(DataSource):
    """LSEG-first source using a lazy Workspace desktop session."""

    def __init__(
        self,
        identifiers: IdentifierMap,
        cache: Cache | None = None,
        classification_ttl_days: int = 7,
        refresh_funds: bool = False,
        ld_module: Any | None = None,
    ):
        self.identifiers = identifiers
        self.cache = cache
        self.classification_ttl_days = classification_ttl_days
        self.refresh_funds = refresh_funds
        self._ld = ld_module
        self._session = None
        self._session_error: Exception | None = None
        self.warnings: list[str] = []

    def _library(self):
        if self._ld is None:
            import lseg.data as ld
            self._ld = ld
        return self._ld

    def _ensure_session(self):
        if self._session is not None:
            return self._session
        if self._session_error is not None:
            raise RuntimeError(f"LSEG session unavailable: {self._session_error}")
        try:
            ld = self._library()
            app_key = os.environ.get("LSEG_APP_KEY")
            if not app_key:
                raise RuntimeError("LSEG_APP_KEY is not set")
            self._session = ld.session.desktop.Definition(app_key=app_key).get_session()
            self._session.open()
            ld.session.set_default(self._session)
            return self._session
        except Exception as exc:
            self._session_error = exc
            raise

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def _request(self, operation: str, callback):
        """Retry one transient Workspace/API failure; do not retry entitlement gaps."""
        try:
            return callback()
        except Exception as exc:
            if _is_permanent(exc):
                raise
            self.warnings.append(f"Retrying transient LSEG {operation} request: {exc}")
            return callback()

    def _known_miss(self, kind: str, ric: str) -> bool:
        return bool(self.cache) and self.cache.is_miss("lseg", kind, ric, _MISS_TTL_DAYS)

    def _record_miss(self, kind: str, ric: str) -> None:
        if self.cache:
            self.cache.put_miss("lseg", kind, ric)

    def _fetch(self, kind: str, ric: str, callback):
        """Run a request, remembering RICs LSEG permanently can't serve."""
        try:
            return self._request(kind, callback)
        except Exception as exc:
            if _is_permanent(exc):
                self._record_miss(kind, ric)
            raise

    def get_prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        """Histories for the tickers LSEG can serve; the rest are left out.

        Uncached RICs are requested in chunks of `_BATCH_SIZE`, one round trip
        per chunk instead of per ticker. A ticker whose cache only lacks its
        newest closes has just those days requested (see `merge_tail`).
        """
        results: dict[str, pd.Series] = {}
        todo: dict[str, list[str]] = {}
        heads: dict[str, pd.Series] = {}
        tails: dict[str, list[str]] = {}
        for ticker in tickers:
            cached = self.cache.get_prices(
                ticker, start, end, provider="lseg", max_edge_gap_days=7,
                max_trailing_gap_days=MAX_TRAILING_GAP_DAYS,
            ) if self.cache else None
            if cached is not None:
                results[ticker] = cached
                continue
            ric = self.identifiers.lseg(ticker)
            if self._known_miss("price", ric):
                continue
            head = self.cache.get_price_head(
                ticker, start, end, provider="lseg", max_edge_gap_days=7,
            ) if self.cache else None
            if head is not None:
                heads[ticker] = head
                tails.setdefault(ric, []).append(ticker)
            else:
                todo.setdefault(ric, []).append(ticker)
        if todo or tails:
            try:
                self._ensure_session()
            except Exception as exc:
                self.warnings.append(f"LSEG session unavailable for prices: {exc}")
                todo, tails = {}, {}

        fresh_tails: dict[str, pd.Series] = {}
        if tails:
            first = min(tail_start(heads[t], start) for group in tails.values() for t in group)
            tail_rics = list(tails)
            fetched_tails: dict[str, pd.Series] = {}
            for i in range(0, len(tail_rics), _BATCH_SIZE):
                fetched_tails.update(self._history_chunk(tail_rics[i:i + _BATCH_SIZE], first, end))
            for ric, group in tails.items():
                tail = fetched_tails.get(ric, pd.Series(dtype=float))
                for ticker in group:
                    merged = merge_tail(heads[ticker], tail)
                    if merged is None:
                        # History was rewritten, or nothing came back: refetch in full.
                        todo.setdefault(ric, []).append(ticker)
                        continue
                    fresh_tails[ticker] = tail
                    results[ticker] = merged.rename(ticker)

        fetched: dict[str, pd.Series] = {}
        rics = list(todo)
        for i in range(0, len(rics), _BATCH_SIZE):
            fetched.update(self._history_chunk(rics[i:i + _BATCH_SIZE], start, end))
        new_tickers = [t for ric in fetched for t in todo[ric]] + list(fresh_tails)
        if new_tickers:
            self.prefetch_classifications(new_tickers)
        to_store = [(t, series) for ric, series in fetched.items() for t in todo[ric]]
        to_store += list(fresh_tails.items())
        for ticker, series in to_store:
            try:
                currency = self.get_classification(ticker).get("currency") or ""
            except Exception as exc:
                currency = ""
                self.warnings.append(f"Price retrieved but LSEG currency metadata failed for {ticker}: {exc}")
            if self.cache:
                self.cache.put_prices(ticker, series, currency, provider="lseg")
            if ticker not in fresh_tails:
                results[ticker] = series.rename(ticker)
        return pd.DataFrame({t: results[t] for t in tickers if t in results})

    def _history_request(self, universe, start: date, end: date):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            return self._library().get_history(
                universe=universe, fields=["TRDPRC_1"], interval="daily",
                start=start, end=end, adjustments=_PRICE_ADJUSTMENTS,
            )

    def _history_chunk(self, rics: list[str], start: date, end: date) -> dict[str, pd.Series]:
        """Fetch one chunk; RICs with no data are recorded as misses.

        A chunk that fails as a whole, or comes back in an unrecognised
        layout, is retried one RIC at a time.
        """
        if len(rics) == 1:
            ric = rics[0]
            try:
                df = self._fetch("price", ric, lambda: self._history_request(ric, start, end))
            except Exception as exc:
                self.warnings.append(f"LSEG price request failed for {ric}: {exc}")
                return {}
            series = _history_series(df, "TRDPRC_1")
            if series.empty:
                self._record_miss("price", ric)
                return {}
            return {ric: series}
        try:
            df = self._request("price", lambda: self._history_request(rics, start, end))
            split = _split_history(df, rics, "TRDPRC_1")
        except Exception:
            split = None
        if split is None:
            out: dict[str, pd.Series] = {}
            for ric in rics:
                out.update(self._history_chunk([ric], start, end))
            return out
        for ric in rics:
            if ric not in split:
                self._record_miss("price", ric)
        return split

    def get_fx(self, base: str, quote: str, start: date, end: date) -> pd.Series:
        pair = f"{base}/{quote}"
        cached = self.cache.get_fx(
            pair, start, end, provider="lseg", max_edge_gap_days=7,
            max_trailing_gap_days=MAX_TRAILING_GAP_DAYS,
        ) if self.cache else None
        if cached is not None:
            return cached
        self._ensure_session()
        ric = self.identifiers.lseg(pair)
        if ric == pair:
            raise KeyError(f"No LSEG RIC mapping for FX pair {pair}")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            df = self._request("FX", lambda: self._library().get_history(
                universe=ric, fields=["MID_PRICE"], interval="daily", start=start, end=end
            ))
        series = _history_series(df, "MID_PRICE")
        if series.empty:
            raise KeyError(f"LSEG returned no FX history for {pair} ({ric})")
        if self.cache:
            self.cache.put_fx(pair, series, provider="lseg")
        return series

    def get_classification(self, ticker: str) -> dict:
        cached = (
            self.cache.get_classification(ticker, self.classification_ttl_days, provider="lseg")
            if self.cache else None
        )
        if cached:
            return cached
        ric = self.identifiers.lseg(ticker)
        if self._known_miss("metadata", ric):
            raise KeyError(f"LSEG has no metadata for {ticker} ({ric}) (cached miss)")
        self._ensure_session()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            df = self._fetch(
                "metadata", ric,
                lambda: self._library().get_data(universe=ric, fields=_METADATA_FIELDS),
            )
        if df is None or df.empty:
            self._record_miss("metadata", ric)
            raise KeyError(f"LSEG returned no metadata for {ticker} ({ric})")
        payload = _classification_payload(df.iloc[0], ticker, ric)
        if self.cache:
            self.cache.put_classification(ticker, payload, provider="lseg")
        return payload

    def prefetch_classifications(self, tickers: list[str]) -> None:
        """Fill the metadata cache in chunks (one `get_data` per chunk)."""
        if not self.cache:
            return
        todo: dict[str, list[str]] = {}
        for ticker in dict.fromkeys(tickers):
            if self.cache.get_classification(ticker, self.classification_ttl_days, provider="lseg"):
                continue
            ric = self.identifiers.lseg(ticker)
            if not self._known_miss("metadata", ric):
                todo.setdefault(ric, []).append(ticker)
        if len(todo) < 2:
            return  # get_classification handles a single ticker
        try:
            self._ensure_session()
        except Exception:
            return
        rics = list(todo)
        for i in range(0, len(rics), _BATCH_SIZE):
            chunk = rics[i:i + _BATCH_SIZE]
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", FutureWarning)
                    df = self._request(
                        "metadata", lambda: self._library().get_data(universe=chunk, fields=_METADATA_FIELDS)
                    )
            except Exception as exc:
                self.warnings.append(f"Batched LSEG metadata request failed; falling back per ticker: {exc}")
                continue  # get_classification fetches these one at a time
            instrument = _find_column(df, "Instrument") if df is not None and not df.empty else None
            if instrument is None:
                continue
            rows = {str(r[instrument]).strip(): r for _, r in df.iterrows()}
            for ric in chunk:
                row = rows.get(ric)
                if row is None or not _value(row, *_PAYLOAD_SIGNAL_COLUMNS):
                    self._record_miss("metadata", ric)
                    continue
                for ticker in todo[ric]:
                    self.cache.put_classification(
                        ticker, _classification_payload(row, ticker, ric), provider="lseg"
                    )

    def _fresh_fund_snapshot(self, ticker: str):
        """The cached snapshot and whether it is young enough to reuse.

        Lipper allocations change monthly at most, so they are kept as long
        as classifications instead of being refetched every day.
        """
        cached = self.cache.get_fund_snapshot(ticker, provider="lseg") if self.cache else None
        fresh = bool(cached) and not self.refresh_funds and (
            datetime.now() - cached[0] < timedelta(days=self.classification_ttl_days)
        )
        return cached, fresh

    def prefetch_fund_snapshots(self, tickers: list[str]) -> None:
        """Fill the fund-snapshot cache with one `get_data` per allocation and chunk.

        Fetching one fund at a time costs three round trips per fund. RICs
        that come back with no allocation at all are recorded as misses.
        """
        if not self.cache:
            return
        todo: dict[str, list[str]] = {}
        for ticker in dict.fromkeys(tickers):
            if self._fresh_fund_snapshot(ticker)[1]:
                continue
            ric = self.identifiers.lseg(ticker)
            if self.refresh_funds or not self._known_miss("fund", ric):
                todo.setdefault(ric, []).append(ticker)
        if not todo:
            return
        try:
            self._ensure_session()
        except Exception:
            return
        rics = list(todo)
        fetched_at = datetime.now()
        for i in range(0, len(rics), _BATCH_SIZE):
            chunk = rics[i:i + _BATCH_SIZE]
            allocations: dict[str, dict[str, dict[str, float]]] = {ric: {} for ric in chunk}
            notes: dict[str, list[str]] = {ric: [] for ric in chunk}
            try:
                for dimension, field in _ALLOCATION_FIELDS.items():
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", FutureWarning)
                        df = self._request(f"{dimension} allocation", lambda: self._library().get_data(
                            universe=chunk, fields=[field, "TR.FundAllocationName"]
                        ))
                    instrument = _find_column(df, "Instrument") if df is not None and not df.empty else None
                    if df is not None and not df.empty and instrument is None:
                        raise ValueError("no Instrument column in batched allocation result")
                    groups = dict(list(df.groupby(instrument, sort=False))) if instrument else {}
                    for ric in chunk:
                        rows = groups.get(ric)
                        allocations[ric][dimension] = _allocation_distribution(
                            rows.drop(columns=[instrument]) if rows is not None else None,
                            ric, dimension, notes[ric],
                        )
            except Exception as exc:
                self.warnings.append(f"Batched Lipper request failed; fetching funds one at a time: {exc}")
                continue  # get_fund_snapshot fetches these one at a time
            for ric in chunk:
                found = allocations[ric]
                if not any(found.values()):
                    self._record_miss("fund", ric)
                    continue
                for ticker in todo[ric]:
                    snapshot = FundSnapshot(
                        ticker=ticker, ric=ric,
                        geography=found["geography"], sector=found["sector"],
                        asset_class=found["asset_class"],
                        sources={name: "lseg" if values else "" for name, values in found.items()},
                        fetched_at=fetched_at, warnings=list(notes[ric]),
                    )
                    self.cache.put_fund_snapshot(
                        ticker, _snapshot_to_payload(snapshot), fetched_at, provider="lseg"
                    )

    def get_fund_snapshot(self, ticker: str) -> FundSnapshot:
        cached, fresh = self._fresh_fund_snapshot(ticker)
        if fresh:
            return _snapshot_from_payload(ticker, cached[0], cached[1])
        ric = self.identifiers.lseg(ticker)
        if not cached and not self.refresh_funds and self._known_miss("fund", ric):
            raise KeyError(f"No Lipper fund data for {ticker} ({ric}) (cached miss)")
        try:
            snapshot = self._fetch_fund_snapshot(ticker)
            if self.cache:
                self.cache.put_fund_snapshot(
                    ticker, _snapshot_to_payload(snapshot), snapshot.fetched_at or datetime.now(), provider="lseg"
                )
            return snapshot
        except Exception as exc:
            if cached:
                snapshot = _snapshot_from_payload(ticker, cached[0], cached[1])
                age = datetime.now() - cached[0]
                snapshot.warnings.append(
                    f"Using stale LSEG fund snapshot for {ticker} ({age.days} days old): {exc}"
                )
                return snapshot
            raise

    def _fetch_fund_snapshot(self, ticker: str) -> FundSnapshot:
        self._ensure_session()
        ric = self.identifiers.lseg(ticker)
        fetched_at = datetime.now()
        snapshot_warnings: list[str] = []
        allocations = {
            dimension: self._fetch_allocation(ric, field, dimension, snapshot_warnings)
            for dimension, field in _ALLOCATION_FIELDS.items()
        }
        if not any(allocations.values()):
            raise KeyError(f"No Lipper fund data for {ticker} ({ric})")
        sources = {
            name: "lseg" if values else ""
            for name, values in allocations.items()
        }
        return FundSnapshot(
            ticker=ticker,
            ric=ric,
            geography=allocations["geography"],
            sector=allocations["sector"],
            asset_class=allocations["asset_class"],
            sources=sources,
            fetched_at=fetched_at,
            warnings=snapshot_warnings,
        )

    def _fetch_allocation(
        self, ric: str, field: str, dimension: str, snapshot_warnings: list[str]
    ) -> dict[str, float]:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                df = self._request(f"{dimension} allocation", lambda: self._library().get_data(
                    universe=ric, fields=[field, "TR.FundAllocationName"]
                ))
        except Exception as exc:
            snapshot_warnings.append(f"{dimension} allocation unavailable for {ric}: {exc}")
            return {}
        return _allocation_distribution(df, ric, dimension, snapshot_warnings)


def _allocation_distribution(
    df: pd.DataFrame | None, ric: str, dimension: str, snapshot_warnings: list[str]
) -> dict[str, float]:
    """Normalised {bucket: weight} from one fund's allocation rows."""
    if df is None or df.empty:
        return {}
    name_col = _find_column(df, "Allocation Name", "TR.FundAllocationName")
    value_col = next((c for c in df.columns if c not in {"Instrument", name_col}), None)
    if name_col is None or value_col is None:
        return {}
    values = pd.to_numeric(df[value_col], errors="coerce") / 100.0
    distribution: dict[str, float] = {}
    for label, weight in zip(df[name_col], values):
        if pd.isna(weight) or float(weight) <= 0:
            continue
        name = str(label).strip() if not pd.isna(label) else "Unknown"
        if not name:
            name = "Unknown"
        if dimension == "asset_class":
            name = _ASSET_MAP.get(name.upper(), name.title())
        else:
            name = name.title()
        distribution[name] = distribution.get(name, 0.0) + float(weight)
    if not distribution:
        return {}
    total = sum(distribution.values())
    if total > 1.0:
        distribution = {k: v / total for k, v in distribution.items()}
    elif total < 1.0 - 1e-9:
        distribution["Unknown"] = distribution.get("Unknown", 0.0) + (1.0 - total)
        snapshot_warnings.append(
            f"{dimension} allocation for {ric} reported {total:.2%}; residual assigned to Unknown"
        )
    return distribution


class MissingPrices(KeyError):
    """Some tickers had no price from any provider; `.found` holds the rest."""

    def __init__(self, missing: list[str], found: pd.DataFrame):
        super().__init__(f"No provider price for: {', '.join(missing)}")
        self.missing = missing
        self.found = found


class ProviderChain(DataSource):
    """Route each request through LSEG first and Yahoo second."""

    def __init__(self, primary: LSEGDataSource, fallback: DataSource, identifiers: IdentifierMap):
        self.primary = primary
        self.fallback = fallback
        self.identifiers = identifiers
        self.provenance: dict[str, str] = {}
        self.warnings: list[str] = []
        self._fund_snapshots: dict[str, FundSnapshot] = {}

    def close(self) -> None:
        self.primary.close()

    def _warn(self, operation: str, ticker: str, exc: Exception) -> None:
        self.warnings.append(f"LSEG {operation} fallback for {ticker}: {exc}")

    def get_prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        """One batched LSEG request, then one batched Yahoo request for the rest.

        Raises KeyError naming the tickers neither provider could price.
        """
        return self._route_prices("get_prices", tickers, start, end)

    def get_total_return_prices(self, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        return self._route_prices("get_total_return_prices", tickers, start, end)

    def _route_prices(self, method: str, tickers: list[str], start: date, end: date) -> pd.DataFrame:
        out = {}
        try:
            primary = getattr(self.primary, method)(list(tickers), start, end)
        except Exception as exc:
            self.warnings.append(f"LSEG price request failed; using Yahoo: {exc}")
            primary = pd.DataFrame()
        fallback_tickers: list[str] = []
        for ticker in tickers:
            if ticker in primary.columns and not primary[ticker].dropna().empty:
                out[ticker] = primary[ticker].dropna()
                self.provenance[f"price:{ticker}"] = "lseg"
            else:
                fallback_tickers.append(ticker)
        missing: list[str] = []
        if fallback_tickers:
            yahoo_names = {t: self.identifiers.yahoo(t) for t in fallback_tickers}
            df = getattr(self.fallback, method)(list(dict.fromkeys(yahoo_names.values())), start, end)
            for ticker, yahoo_ticker in yahoo_names.items():
                if yahoo_ticker in df.columns and not df[yahoo_ticker].dropna().empty:
                    out[ticker] = df[yahoo_ticker]
                    self.provenance[f"price:{ticker}"] = "yahoo"
                else:
                    missing.append(ticker)
        if missing:
            raise MissingPrices(missing, pd.DataFrame(out))
        return pd.DataFrame(out)

    def price_currency(self, ticker: str) -> str:
        """Currency of the price `get_prices` returned, from the provider that supplied it.

        LSEG metadata can describe a different listing than the Yahoo price
        (bare RIC NVDA resolved to a COP-quoted line), so never mix them.
        """
        if self.provenance.get(f"price:{ticker}") != "yahoo":
            try:
                currency = self.primary.get_classification(ticker).get("currency")
                if currency:
                    return currency
            except Exception as exc:
                self._warn("currency", ticker, exc)
        return self.fallback.get_classification(self.identifiers.yahoo(ticker)).get("currency") or "USD"

    def prefetch_classifications(self, tickers: list[str]) -> None:
        """Warm the metadata caches: batched LSEG first, threaded Yahoo for the rest."""
        tickers = list(dict.fromkeys(tickers))
        try:
            self.primary.prefetch_classifications(tickers)
        except Exception as exc:
            self.warnings.append(f"Batched LSEG metadata prefetch failed: {exc}")
        cache = getattr(self.primary, "cache", None)
        ttl = getattr(self.primary, "classification_ttl_days", 7)
        needs_yahoo = [
            t for t in tickers
            if self.provenance.get(f"price:{t}") == "yahoo"
            or not (cache and cache.get_classification(t, ttl, provider="lseg"))
        ]
        prefetch = getattr(self.fallback, "prefetch_classifications", None)
        if prefetch and needs_yahoo:
            prefetch([self.identifiers.yahoo(t) for t in needs_yahoo])

    def prefetch_fund_snapshots(self, tickers: list[str]) -> None:
        """Batch-fetch Lipper allocations for the tickers that are funds."""
        funds = []
        for ticker in dict.fromkeys(tickers):
            try:
                quote_type = self.get_classification(ticker).get("quote_type", "")
            except Exception:
                continue
            if quote_type in {"ETF", "MUTUALFUND"}:
                funds.append(ticker)
        try:
            self.primary.prefetch_fund_snapshots(funds)
        except Exception as exc:
            self.warnings.append(f"Batched Lipper prefetch failed: {exc}")

    def get_fx(self, base: str, quote: str, start: date, end: date) -> pd.Series:
        pair = f"{base}/{quote}"
        try:
            result = self.primary.get_fx(base, quote, start, end)
            self.provenance[f"fx:{pair}"] = "lseg"
            return result
        except Exception as exc:
            self._warn("FX", pair, exc)
            result = self.fallback.get_fx(base, quote, start, end)
            self.provenance[f"fx:{pair}"] = "yahoo"
            return result

    def get_classification(self, ticker: str) -> dict:
        try:
            result = self.primary.get_classification(ticker)
            self.provenance[f"metadata:{ticker}"] = "lseg"
            return result
        except Exception as exc:
            self._warn("metadata", ticker, exc)
            yahoo_ticker = self.identifiers.yahoo(ticker)
            result = self.fallback.get_classification(yahoo_ticker).copy()
            self.provenance[f"metadata:{ticker}"] = "yahoo"
            return result

    def _store_fund_snapshot(self, ticker: str, snapshot: FundSnapshot) -> FundSnapshot:
        for warning in snapshot.warnings:
            if warning not in self.warnings:
                self.warnings.append(warning)
        for dimension, provider in snapshot.sources.items():
            if provider and dimension in {"geography", "sector", "asset_class"}:
                self.provenance[f"fund_{dimension}:{ticker}"] = provider
        self._fund_snapshots[ticker] = snapshot
        return snapshot

    def get_fund_snapshot(self, ticker: str) -> FundSnapshot:
        if ticker in self._fund_snapshots:
            return self._fund_snapshots[ticker]
        primary_snapshot = None
        try:
            primary_snapshot = self.primary.get_fund_snapshot(ticker)
        except Exception as exc:
            self._warn("fund data", ticker, exc)

        need_fallback = primary_snapshot is None or any(
            not getattr(primary_snapshot, d) for d in ("geography", "sector", "asset_class")
        )
        fallback_snapshot = None
        if need_fallback:
            try:
                yahoo_ticker = self.identifiers.yahoo(ticker)
                fallback_snapshot = self.fallback.get_fund_snapshot(yahoo_ticker)
            except Exception as exc:
                self.warnings.append(f"Yahoo fund fallback unavailable for {ticker}: {exc}")

        if primary_snapshot is None:
            if fallback_snapshot is None:
                return self._store_fund_snapshot(ticker, FundSnapshot(ticker=ticker))
            fallback_snapshot.ticker = ticker
            fallback_snapshot.ric = self.identifiers.lseg(ticker)
            fallback_snapshot.sources = {
                k: "yahoo" for k in ("geography", "sector", "asset_class")
                if getattr(fallback_snapshot, k)
            }
            return self._store_fund_snapshot(ticker, fallback_snapshot)

        if fallback_snapshot is not None:
            for dimension in ("geography", "sector", "asset_class"):
                if not getattr(primary_snapshot, dimension) and getattr(fallback_snapshot, dimension):
                    setattr(primary_snapshot, dimension, getattr(fallback_snapshot, dimension))
                    primary_snapshot.sources[dimension] = "yahoo"
        return self._store_fund_snapshot(ticker, primary_snapshot)


def _classification_payload(row: pd.Series, ticker: str, ric: str) -> dict:
    """Map one LSEG metadata row to the cached classification payload."""
    asset = _value(row, "Asset Category Description", "TR.AssetCategory")
    fund_type = _value(row, "Fund Type", "TR.FundType")
    asset_upper = asset.upper()
    if fund_type or "ETF" in asset_upper:
        quote_type = "ETF"
    elif "FUND" in asset_upper:
        quote_type = "MUTUALFUND"
    elif "BOND" in asset_upper or "FIXED INCOME" in asset_upper:
        quote_type = "BOND"
    elif asset:
        quote_type = "EQUITY"
    else:
        quote_type = ""
    return {
        "quote_type": quote_type,
        "country": _value(row, "Country of Headquarters", "TR.HeadquartersCountry"),
        "sector": _value(row, "TRBC Industry Group Name", "TR.TRBCIndustryGroup"),
        "currency": _value(row, "Currency", "TR.PriceClose.currency"),
        "long_name": _value(row, "Company Common Name", "TR.CommonName") or ticker,
        "asset_category": asset,
        "fund_type": fund_type,
        "ric": ric,
    }


def _split_history(df: pd.DataFrame | None, rics: list[str], field: str) -> dict[str, pd.Series] | None:
    """Split a multi-instrument `get_history` result into one series per RIC.

    Handles (RIC, field) or (field, RIC) MultiIndex columns and flat
    one-column-per-RIC frames. Returns None when the layout isn't
    recognised, so the caller can fall back to one request per RIC.
    """
    if df is None or df.empty:
        return {}
    out: dict[str, pd.Series] = {}
    if isinstance(df.columns, pd.MultiIndex):
        for level in range(df.columns.nlevels):
            names = set(map(str, df.columns.get_level_values(level)))
            if not names & set(rics):
                continue
            for ric in rics:
                if ric not in names:
                    continue
                sub = df.xs(ric, axis=1, level=level, drop_level=True)
                series = sub[field] if isinstance(sub, pd.DataFrame) and field in sub.columns else (
                    sub.iloc[:, 0] if isinstance(sub, pd.DataFrame) else sub
                )
                series = pd.to_numeric(series, errors="coerce").dropna().sort_index()
                if not series.empty:
                    out[ric] = series
            return out
        return None
    columns = set(map(str, df.columns))
    if not columns & set(rics):
        return None
    for ric in rics:
        if ric in columns:
            series = pd.to_numeric(df[ric], errors="coerce").dropna().sort_index()
            if not series.empty:
                out[ric] = series
    return out


def _history_series(df: pd.DataFrame, preferred: str) -> pd.Series:
    if df is None or df.empty:
        return pd.Series(dtype=float)
    if isinstance(df.columns, pd.MultiIndex):
        matches = [c for c in df.columns if preferred in tuple(map(str, c))]
        series = df[matches[0]] if matches else df.iloc[:, 0]
    else:
        column = preferred if preferred in df.columns else df.columns[0]
        series = df[column]
    return pd.to_numeric(series, errors="coerce").dropna().sort_index()


def _find_column(df: pd.DataFrame, *names: str):
    lowered = {str(c).lower(): c for c in df.columns}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def _value(row: pd.Series, *names: str) -> str:
    for name in names:
        if name in row.index and not pd.isna(row[name]):
            return str(row[name]).strip()
    return ""


def _snapshot_to_payload(snapshot: FundSnapshot) -> dict:
    return {
        "ric": snapshot.ric,
        "geography": snapshot.geography,
        "sector": snapshot.sector,
        "asset_class": snapshot.asset_class,
        "sources": snapshot.sources,
        "warnings": snapshot.warnings,
    }


def _snapshot_from_payload(ticker: str, fetched_at: datetime, payload: dict) -> FundSnapshot:
    return FundSnapshot(
        ticker=ticker,
        ric=payload.get("ric", ""),
        geography={k: float(v) for k, v in payload.get("geography", {}).items()},
        sector={k: float(v) for k, v in payload.get("sector", {}).items()},
        asset_class={k: float(v) for k, v in payload.get("asset_class", {}).items()},
        sources=payload.get("sources", {}),
        fetched_at=fetched_at,
        warnings=list(payload.get("warnings", [])),
    )
