"""SQLite-backed, provider-isolated market-data cache."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd


# A Friday close still covers a Monday run; anything older is refetched so a
# week-old cache cannot freeze holdings at stale prices.
MAX_TRAILING_GAP_DAYS = 3

# When a cached series only lacks its newest closes, the provider is asked
# for this many days before the last cached close as well as the missing
# days. Those overlapping closes must match the cache, which catches a split
# or dividend adjustment that rewrote the provider's history.
TAIL_OVERLAP_DAYS = 7

# Overlapping closes may differ by this relative amount (rounding noise)
# and still count as the same history.
TAIL_MATCH_TOLERANCE = 5e-4


_SCHEMA = """
CREATE TABLE IF NOT EXISTS prices_v2 (
    provider TEXT NOT NULL,
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    close REAL NOT NULL,
    currency TEXT NOT NULL,
    PRIMARY KEY (provider, ticker, date)
);
CREATE TABLE IF NOT EXISTS fx_v2 (
    provider TEXT NOT NULL,
    pair TEXT NOT NULL,
    date TEXT NOT NULL,
    rate REAL NOT NULL,
    PRIMARY KEY (provider, pair, date)
);
CREATE TABLE IF NOT EXISTS classifications_v2 (
    provider TEXT NOT NULL,
    ticker TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (provider, ticker)
);
CREATE TABLE IF NOT EXISTS provider_misses (
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (provider, kind, key)
);
CREATE TABLE IF NOT EXISTS fund_snapshots (
    provider TEXT NOT NULL,
    ticker TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (provider, ticker)
);
"""


class Cache:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ----- prices -----

    def put_prices(self, ticker: str, series: pd.Series, currency: str, provider: str = "default") -> None:
        rows = [
            (provider, ticker, ts.date().isoformat(), float(v), currency)
            for ts, v in series.items()
        ]
        self._conn.executemany(
            "INSERT OR REPLACE INTO prices_v2 (provider, ticker, date, close, currency) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        self._conn.commit()

    def get_prices(
        self, ticker: str, start: date, end: date, provider: str = "default", max_edge_gap_days: int = 0,
        max_trailing_gap_days: int | None = None,
    ) -> pd.Series | None:
        """Return cached prices if FULL [start, end] range is covered, else None.

        ``max_trailing_gap_days`` (default: ``max_edge_gap_days``) bounds how old the
        last cached close may be relative to ``end``; keep it short so a recent run
        does not stop newer closes from being fetched.
        """
        cur = self._conn.execute(
            "SELECT date, close FROM prices_v2 WHERE provider = ? AND ticker = ? AND date BETWEEN ? AND ? ORDER BY date",
            (provider, ticker, start.isoformat(), end.isoformat()),
        )
        rows = cur.fetchall()
        if not rows:
            return None
        first = date.fromisoformat(rows[0][0])
        last = date.fromisoformat(rows[-1][0])
        trailing = max_edge_gap_days if max_trailing_gap_days is None else max_trailing_gap_days
        if (first - start).days > max_edge_gap_days or (end - last).days > trailing:
            return None
        idx = pd.to_datetime([r[0] for r in rows])
        return pd.Series([r[1] for r in rows], index=idx)

    def get_price_head(
        self, ticker: str, start: date, end: date, provider: str = "default", max_edge_gap_days: int = 0,
    ) -> pd.Series | None:
        """Cached closes that start near ``start`` but may stop short of ``end``.

        For a cache whose only gap is its newest days: the caller fetches the
        tail from ``tail_start(head)`` and joins it with ``merge_tail``. None
        when nothing is cached or the cache starts too late.
        """
        cur = self._conn.execute(
            "SELECT date, close FROM prices_v2 WHERE provider = ? AND ticker = ? AND date BETWEEN ? AND ? ORDER BY date",
            (provider, ticker, start.isoformat(), end.isoformat()),
        )
        rows = cur.fetchall()
        if not rows:
            return None
        if (date.fromisoformat(rows[0][0]) - start).days > max_edge_gap_days:
            return None
        idx = pd.to_datetime([r[0] for r in rows])
        return pd.Series([r[1] for r in rows], index=idx)

    # ----- fx -----

    def put_fx(self, pair: str, series: pd.Series, provider: str = "default") -> None:
        rows = [(provider, pair, ts.date().isoformat(), float(v)) for ts, v in series.items()]
        self._conn.executemany(
            "INSERT OR REPLACE INTO fx_v2 (provider, pair, date, rate) VALUES (?, ?, ?, ?)",
            rows,
        )
        self._conn.commit()

    def get_fx(
        self, pair: str, start: date, end: date, provider: str = "default", max_edge_gap_days: int = 0,
        max_trailing_gap_days: int | None = None,
    ) -> pd.Series | None:
        cur = self._conn.execute(
            "SELECT date, rate FROM fx_v2 WHERE provider = ? AND pair = ? AND date BETWEEN ? AND ? ORDER BY date",
            (provider, pair, start.isoformat(), end.isoformat()),
        )
        rows = cur.fetchall()
        if not rows:
            return None
        first = date.fromisoformat(rows[0][0])
        last = date.fromisoformat(rows[-1][0])
        trailing = max_edge_gap_days if max_trailing_gap_days is None else max_trailing_gap_days
        if (first - start).days > max_edge_gap_days or (end - last).days > trailing:
            return None
        idx = pd.to_datetime([r[0] for r in rows])
        return pd.Series([r[1] for r in rows], index=idx)

    # ----- classifications -----

    def put_classification(
        self,
        ticker: str,
        payload: dict,
        fetched_at: datetime | None = None,
        provider: str = "default",
    ) -> None:
        ts = (fetched_at or datetime.now()).isoformat()
        self._conn.execute(
            "INSERT OR REPLACE INTO classifications_v2 (provider, ticker, fetched_at, payload_json) VALUES (?, ?, ?, ?)",
            (provider, ticker, ts, json.dumps(payload)),
        )
        self._conn.commit()

    def get_classification(self, ticker: str, max_age_days: int, provider: str = "default") -> dict | None:
        cur = self._conn.execute(
            "SELECT fetched_at, payload_json FROM classifications_v2 WHERE provider = ? AND ticker = ?",
            (provider, ticker),
        )
        row = cur.fetchone()
        if not row:
            return None
        fetched_at = datetime.fromisoformat(row[0])
        if datetime.now() - fetched_at > timedelta(days=max_age_days):
            return None
        return json.loads(row[1])

    # ----- provider misses -----

    def put_miss(self, provider: str, kind: str, key: str, recorded_at: datetime | None = None) -> None:
        """Remember that `provider` has no `kind` data for `key` (e.g. an unknown RIC)."""
        self._conn.execute(
            "INSERT OR REPLACE INTO provider_misses (provider, kind, key, recorded_at) VALUES (?, ?, ?, ?)",
            (provider, kind, key, (recorded_at or datetime.now()).isoformat()),
        )
        self._conn.commit()

    def is_miss(self, provider: str, kind: str, key: str, max_age_days: int) -> bool:
        row = self._conn.execute(
            "SELECT recorded_at FROM provider_misses WHERE provider = ? AND kind = ? AND key = ?",
            (provider, kind, key),
        ).fetchone()
        if not row:
            return False
        return datetime.now() - datetime.fromisoformat(row[0]) <= timedelta(days=max_age_days)

    # ----- fund snapshots -----

    def put_fund_snapshot(self, ticker: str, payload: dict, fetched_at: datetime, provider: str = "lseg") -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO fund_snapshots (provider, ticker, fetched_at, payload_json) VALUES (?, ?, ?, ?)",
            (provider, ticker, fetched_at.isoformat(), json.dumps(payload)),
        )
        self._conn.commit()

    def get_fund_snapshot(
        self, ticker: str, max_age_days: int | None = None, provider: str = "lseg"
    ) -> tuple[datetime, dict] | None:
        row = self._conn.execute(
            "SELECT fetched_at, payload_json FROM fund_snapshots WHERE provider = ? AND ticker = ?",
            (provider, ticker),
        ).fetchone()
        if not row:
            return None
        fetched_at = datetime.fromisoformat(row[0])
        if max_age_days is not None and datetime.now() - fetched_at > timedelta(days=max_age_days):
            return None
        return fetched_at, json.loads(row[1])


def tail_start(head: pd.Series, start: date) -> date:
    """First day to request so the new closes overlap the cached ones."""
    return max(start, head.index[-1].date() - timedelta(days=TAIL_OVERLAP_DAYS))


def merge_tail(head: pd.Series, tail: pd.Series, tolerance: float = TAIL_MATCH_TOLERANCE) -> pd.Series | None:
    """Join cached closes with newly fetched ones, or None to refetch in full.

    The fetched tail must share at least one day with the cache, and every
    shared day must agree within ``tolerance``. A mismatch means the provider
    rewrote its history (a split, or a dividend in an adjusted series), so the
    cached head can no longer be trusted.
    """
    tail = tail.dropna()
    if tail.empty:
        return None
    shared = head.index.intersection(tail.index)
    if shared.empty:
        return None
    cached = head.loc[shared].astype(float)
    fresh = tail.loc[shared].astype(float)
    scale = cached.abs().where(cached.abs() > 0, 1.0)
    if ((cached - fresh).abs() / scale).max() > tolerance:
        return None
    merged = pd.concat([head.loc[head.index < tail.index.min()], tail])
    return merged[~merged.index.duplicated(keep="last")].sort_index()
