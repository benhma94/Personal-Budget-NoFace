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
