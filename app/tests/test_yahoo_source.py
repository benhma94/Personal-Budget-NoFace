"""Tests for Yahoo-derived fund allocation snapshots."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from portfolio_tracker.data.yahoo import YahooDataSource


class _YahooLibrary:
    def __init__(self, funds_data):
        self._funds_data = funds_data

    def Ticker(self, _ticker):
        return SimpleNamespace(funds_data=self._funds_data)


def test_fund_snapshot_aggregates_top_holdings_without_retaining_constituents():
    top_holdings = pd.DataFrame(
        {
            "Holding Percent": [0.5, 0.3],
        },
        index=["AAA", "BBB"],
    )
    funds_data = SimpleNamespace(
        top_holdings=top_holdings,
        asset_classes={"stockPosition": 0.8, "bondPosition": 0.2},
    )
    classifications = {
        "AAA": {"quote_type": "EQUITY", "country": "Canada", "sector": "Technology"},
        "BBB": {"quote_type": "BOND", "country": "United States", "sector": "Fixed Income"},
        "FUND": {"country": "Canada", "sector": "Diversified"},
    }

    source = object.__new__(YahooDataSource)
    source._yf = _YahooLibrary(funds_data)
    source.get_classification = classifications.__getitem__

    snapshot = source.get_fund_snapshot("FUND")

    assert snapshot.geography == {
        "Canada": pytest.approx(0.7),
        "United States": pytest.approx(0.3),
    }
    assert snapshot.sector == {
        "Technology": pytest.approx(0.5),
        "Fixed Income": pytest.approx(0.3),
        "Diversified": pytest.approx(0.2),
    }
    assert snapshot.asset_class == {"Equity": pytest.approx(0.7), "Debt": pytest.approx(0.3)}
    assert snapshot.sources == {
        "geography": "yahoo",
        "sector": "yahoo",
        "asset_class": "yahoo",
    }
    assert not hasattr(snapshot, "holdings")


class _DownloadLibrary:
    def __init__(self, frame):
        self.frame = frame
        self.info_calls = []

    def download(self, tickers, **kwargs):
        self.auto_adjust = kwargs["auto_adjust"]
        return self.frame

    def Ticker(self, ticker):
        self.info_calls.append(ticker)
        return SimpleNamespace(info={"currency": "USD", "quoteType": "EQUITY"})


def test_get_prices_omits_empty_tickers_and_prefetches_classifications(tmp_path):
    from datetime import date

    from portfolio_tracker.data.cache import Cache

    index = pd.to_datetime(["2026-01-02", "2026-01-05"])
    frame = pd.concat(
        {
            "AAA": pd.DataFrame({"Close": [1.0, 2.0]}, index=index),
            "BBB": pd.DataFrame({"Close": [3.0, 4.0]}, index=index),
            "ZZZ": pd.DataFrame({"Close": [float("nan")] * 2}, index=index),
        },
        axis=1,
    )
    source = object.__new__(YahooDataSource)
    source.cache = Cache(tmp_path / "cache.sqlite")
    source.classification_ttl_days = 7
    source._yf = _DownloadLibrary(frame)

    df = source.get_prices(["AAA", "BBB", "ZZZ"], date(2026, 1, 2), date(2026, 1, 5))
    assert list(df.columns) == ["AAA", "BBB"]
    assert sorted(source._yf.info_calls) == ["AAA", "BBB"]  # once each, via the prefetch
    assert source.cache.get_classification("AAA", 7, provider="yahoo")["currency"] == "USD"


def test_holding_and_total_return_prices_are_fetched_and_cached_separately(tmp_path):
    from datetime import date

    from portfolio_tracker.data.cache import Cache

    index = pd.to_datetime(["2026-01-02", "2026-01-05"])
    source = object.__new__(YahooDataSource)
    source.cache = Cache(tmp_path / "cache.sqlite")
    source.classification_ttl_days = 7
    source._yf = _DownloadLibrary(None)
    args = (["AAA"], date(2026, 1, 2), date(2026, 1, 5))

    def frame(first):
        return pd.concat({"AAA": pd.DataFrame({"Close": [first, 10.0]}, index=index)}, axis=1)

    source._yf.frame = frame(9.5)
    source.get_total_return_prices(*args)
    assert source._yf.auto_adjust is True
    source._yf.frame = frame(10.0)
    source.get_prices(*args)
    assert source._yf.auto_adjust is False

    source._yf.frame = pd.DataFrame()  # both now come from the cache
    assert source.get_total_return_prices(*args)["AAA"].iloc[0] == 9.5
    assert source.get_prices(*args)["AAA"].iloc[0] == 10.0


class _RangeLibrary:
    """Serves closes from a fixed table and records each requested range."""

    def __init__(self, table):
        self.table = table
        self.requests = []

    def download(self, tickers, start, end, **_kwargs):
        tickers = [tickers] if isinstance(tickers, str) else list(tickers)
        self.requests.append((tuple(tickers), pd.Timestamp(start), pd.Timestamp(end)))
        frames = {}
        for ticker in tickers:
            series = self.table[ticker]
            window = series[(series.index >= pd.Timestamp(start)) & (series.index < pd.Timestamp(end))]
            frames[ticker] = pd.DataFrame({"Close": window})
        return pd.concat(frames, axis=1)

    def Ticker(self, _ticker):
        return SimpleNamespace(info={"currency": "CAD", "quoteType": "ETF"})


def _stale_source(tmp_path, table, cached_until):
    from portfolio_tracker.data.cache import Cache

    source = object.__new__(YahooDataSource)
    source.cache = Cache(tmp_path / "cache.sqlite")
    source.classification_ttl_days = 7
    for ticker, series in table.items():
        source.cache.put_prices(
            ticker, series[series.index <= pd.Timestamp(cached_until)], currency="CAD", provider="yahoo_close"
        )
    source._yf = _RangeLibrary(table)
    return source


def test_stale_cache_fetches_only_the_newest_closes(tmp_path):
    from datetime import date

    days = pd.bdate_range("2025-01-01", "2026-01-30")
    table = {t: pd.Series(range(len(days)), index=days, dtype=float) + i for i, t in enumerate(["AAA", "BBB"])}
    source = _stale_source(tmp_path, table, "2026-01-20")

    df = source.get_prices(["AAA", "BBB"], date(2025, 1, 1), date(2026, 1, 30))

    assert len(source._yf.requests) == 1
    _tickers, first, _end = source._yf.requests[0]
    assert first == pd.Timestamp("2026-01-13")  # 7 days before the last cached close
    assert df["AAA"].tolist() == table["AAA"].tolist()
    assert df["BBB"].index[-1] == pd.Timestamp("2026-01-30")
    # The new closes were cached, so the next run makes no request.
    source.get_prices(["AAA", "BBB"], date(2025, 1, 1), date(2026, 1, 30))
    assert len(source._yf.requests) == 1


def test_rewritten_history_is_refetched_in_full(tmp_path):
    from datetime import date

    days = pd.bdate_range("2025-01-01", "2026-01-30")
    original = pd.Series(100.0, index=days)
    source = _stale_source(tmp_path, {"AAA": original}, "2026-01-20")
    source._yf.table = {"AAA": original / 2}  # a 2-for-1 split rewrote the whole history

    df = source.get_prices(["AAA"], date(2025, 1, 1), date(2026, 1, 30))

    assert len(source._yf.requests) == 2  # the tail, then the full range
    assert source._yf.requests[1][1] == pd.Timestamp("2025-01-01")
    assert df["AAA"].iloc[0] == 50.0
    assert df["AAA"].iloc[-1] == 50.0
