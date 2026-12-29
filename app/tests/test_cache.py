"""Tests for the SQLite-backed price/FX/classification cache."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import pandas as pd
import pytest

from portfolio_tracker.data.cache import Cache


@pytest.fixture
def cache(tmp_path):
    return Cache(tmp_path / "test_cache.sqlite")


def test_round_trip_prices(cache):
    s = pd.Series(
        [10.0, 11.0, 12.0],
        index=pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
    )
    cache.put_prices("AAPL", s, currency="USD")

    got = cache.get_prices("AAPL", date(2024, 1, 2), date(2024, 1, 4))
    assert got is not None
    assert len(got) == 3
    assert got.iloc[0] == 10.0


def test_get_prices_returns_none_when_missing(cache):
    assert cache.get_prices("MISSING", date(2024, 1, 1), date(2024, 1, 5)) is None


def test_get_prices_returns_none_when_range_not_covered(cache):
    s = pd.Series([10.0, 11.0], index=pd.to_datetime(["2024-01-02", "2024-01-03"]))
    cache.put_prices("AAPL", s, currency="USD")

    # Cache has Jan 2-3, but we ask for Jan 4
    got = cache.get_prices("AAPL", date(2024, 1, 4), date(2024, 1, 5))
    assert got is None


def test_trailing_gap_is_checked_separately_from_leading_gap(cache):
    # Last close Fri 2024-01-12; the 7-day leading gap from Jan 1 is tolerated.
    s = pd.Series([10.0, 11.0], index=pd.to_datetime(["2024-01-08", "2024-01-12"]))
    cache.put_prices("ABC", s, currency="CAD")

    def get(end):
        return cache.get_prices(
            "ABC", date(2024, 1, 1), end, max_edge_gap_days=7, max_trailing_gap_days=3
        )

    assert get(date(2024, 1, 15)) is not None  # Monday run: 3-day gap is fine
    assert get(date(2024, 1, 16)) is None  # 4-day gap: refetch
    # Without a trailing limit the 7-day edge tolerance still applies.
    assert cache.get_prices("ABC", date(2024, 1, 1), date(2024, 1, 19), max_edge_gap_days=7) is not None


def test_fx_trailing_gap_triggers_refetch(cache):
    s = pd.Series([1.35, 1.36], index=pd.to_datetime(["2024-01-08", "2024-01-12"]))
    cache.put_fx("USD/CAD", s)

    assert cache.get_fx(
        "USD/CAD", date(2024, 1, 8), date(2024, 1, 19), max_edge_gap_days=7, max_trailing_gap_days=3
    ) is None


def test_round_trip_fx(cache):
    s = pd.Series(
        [1.35, 1.36],
        index=pd.to_datetime(["2024-01-02", "2024-01-03"]),
    )
    cache.put_fx("USDCAD", s)

    got = cache.get_fx("USDCAD", date(2024, 1, 2), date(2024, 1, 3))
    assert got is not None
    assert got.iloc[0] == 1.35


def test_round_trip_classification_within_ttl(cache):
    payload = {"quote_type": "EQUITY", "country": "United States"}
    cache.put_classification("AAPL", payload)

    got = cache.get_classification("AAPL", max_age_days=7)
    assert got == payload


def test_classification_expires_past_ttl(cache):
    payload = {"quote_type": "EQUITY"}
    # Manually backdate by writing through internal path
    cache.put_classification("AAPL", payload, fetched_at=datetime.now() - timedelta(days=30))

    assert cache.get_classification("AAPL", max_age_days=7) is None


def test_provider_caches_are_isolated(cache):
    idx = pd.date_range("2024-01-01", "2024-01-03", freq="D")
    cache.put_prices("ABC", pd.Series(1.0, index=idx), "CAD", provider="lseg")
    cache.put_prices("ABC", pd.Series(2.0, index=idx), "CAD", provider="yahoo")
    lseg = cache.get_prices("ABC", date(2024, 1, 1), date(2024, 1, 3), provider="lseg")
    yahoo = cache.get_prices("ABC", date(2024, 1, 1), date(2024, 1, 3), provider="yahoo")
    assert lseg.iloc[0] == 1.0
    assert yahoo.iloc[0] == 2.0


def test_new_cache_omits_legacy_tables(cache):
    tables = {
        row[0]
        for row in cache._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert tables == {"prices_v2", "fx_v2", "classifications_v2", "fund_snapshots", "provider_misses"}


def test_provider_miss_round_trip_and_expiry(cache):
    assert not cache.is_miss("lseg", "price", "AAPL", max_age_days=7)
    cache.put_miss("lseg", "price", "AAPL")
    assert cache.is_miss("lseg", "price", "AAPL", max_age_days=7)
    assert not cache.is_miss("lseg", "metadata", "AAPL", max_age_days=7)
    cache.put_miss("lseg", "price", "OLD", recorded_at=datetime.now() - timedelta(days=8))
    assert not cache.is_miss("lseg", "price", "OLD", max_age_days=7)


# ----- tail-only refresh -----

def _closes(days, values):
    return pd.Series(values, index=pd.to_datetime(days), dtype=float)


def test_merge_tail_joins_matching_history():
    from portfolio_tracker.data.cache import merge_tail

    head = _closes(["2026-01-02", "2026-01-05", "2026-01-06"], [10.0, 11.0, 12.0])
    tail = _closes(["2026-01-05", "2026-01-06", "2026-01-07"], [11.0, 12.0, 13.0])
    merged = merge_tail(head, tail)
    assert merged.tolist() == [10.0, 11.0, 12.0, 13.0]
    assert merged.index.is_monotonic_increasing


def test_merge_tail_refuses_rewritten_history():
    from portfolio_tracker.data.cache import merge_tail

    head = _closes(["2026-01-05", "2026-01-06"], [100.0, 102.0])
    split = _closes(["2026-01-05", "2026-01-06", "2026-01-07"], [50.0, 51.0, 52.0])  # 2-for-1 split
    assert merge_tail(head, split) is None


def test_merge_tail_refuses_a_tail_with_no_shared_day_or_no_data():
    from portfolio_tracker.data.cache import merge_tail

    head = _closes(["2026-01-05"], [10.0])
    assert merge_tail(head, _closes(["2026-01-07"], [11.0])) is None
    assert merge_tail(head, pd.Series(dtype=float)) is None


def test_merge_tail_allows_rounding_noise():
    from portfolio_tracker.data.cache import merge_tail

    head = _closes(["2026-01-05"], [10.0])
    tail = _closes(["2026-01-05", "2026-01-06"], [10.0001, 10.5])
    assert merge_tail(head, tail).tolist() == [10.0001, 10.5]  # the fresh close wins


def test_price_head_returns_a_stale_series_that_starts_on_time(tmp_path):
    from datetime import date

    from portfolio_tracker.data.cache import Cache, tail_start

    cache = Cache(tmp_path / "c.sqlite")
    cache.put_prices("AAA", _closes(["2026-01-02", "2026-01-05"], [1.0, 2.0]), currency="CAD")
    start, end = date(2026, 1, 1), date(2026, 1, 30)
    assert cache.get_prices("AAA", start, end, max_edge_gap_days=7, max_trailing_gap_days=3) is None
    head = cache.get_price_head("AAA", start, end, max_edge_gap_days=7)
    assert head.tolist() == [1.0, 2.0]
    assert tail_start(head, start) == date(2026, 1, 1)  # never before the requested start
    assert cache.get_price_head("AAA", date(2025, 12, 1), end, max_edge_gap_days=7) is None
    assert cache.get_price_head("ZZZ", start, end) is None
