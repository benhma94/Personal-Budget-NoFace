from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from portfolio_tracker.data.base import FundSnapshot
from portfolio_tracker.data.lseg import IdentifierMap, LSEGDataSource, ProviderChain


class _Session:
    def open(self):
        return None

    def close(self):
        return None


class _Definition:
    def __init__(self, app_key=None):
        self.app_key = app_key

    def get_session(self):
        return _Session()


class FakeLD:
    def __init__(self):
        self.history_calls = []
        self.data_calls = []
        self.session = SimpleNamespace(
            desktop=SimpleNamespace(Definition=_Definition),
            set_default=lambda _session: None,
        )

    def get_history(self, **kwargs):
        self.history_calls.append(kwargs)
        index = pd.date_range("2026-01-02", periods=2, freq="D")
        field = kwargs["fields"][0]
        return pd.DataFrame({field: [10.0, 11.0]}, index=index)

    def get_data(self, universe, fields, parameters=None):
        self.data_calls.append((universe, fields, parameters))
        if "TR.CommonName" in fields:
            return pd.DataFrame([{
                "Instrument": universe,
                "Company Common Name": "Mapped Fund",
                "Asset Category Description": "Equity ETF",
                "Country of Headquarters": "Canada",
                "TRBC Industry Group Name": "Financials",
                "Currency": "USD",
                "Fund Type": "Equity",
            }])
        if "TR.FundCountryAllocation" in fields:
            return pd.DataFrame({
                "Instrument": [universe, universe],
                "Country Allocation % of TNA": [60.0, 20.0],
                "Allocation Name": ["CANADA", "UNITED STATES"],
            })
        if "TR.FundIndustrySectorAllocation" in fields:
            return pd.DataFrame({
                "Instrument": [universe],
                "Industry Allocation % of TNA": [100.0],
                "Allocation Name": ["TECHNOLOGY"],
            })
        if "TR.FundAssetAllocation" in fields:
            return pd.DataFrame({
                "Instrument": [universe, universe],
                "Asset Allocation % of TNA": [100.01, -0.01],
                "Allocation Name": ["EQUITY", "CASH"],
            })
        return pd.DataFrame()


@pytest.fixture
def lseg(monkeypatch):
    monkeypatch.setenv("LSEG_APP_KEY", "test-key")
    fake_ld = FakeLD()
    source = LSEGDataSource(
        identifiers=IdentifierMap({"GLDM": {"lseg_ric": "GLDM.P", "yahoo_ticker": "GLDM"}}),
        ld_module=fake_ld,
    )
    return source, fake_ld


def test_identifier_map_defaults_and_overrides():
    identifiers = IdentifierMap({"GLDM": {"lseg_ric": "GLDM.P", "yahoo_ticker": "GLDM"}})
    assert identifiers.lseg("GLDM") == "GLDM.P"
    assert identifiers.lseg("VBAL.TO") == "VBAL.TO"


def test_price_request_uses_ric_and_non_dividend_adjustments(lseg):
    source, fake_ld = lseg
    df = source.get_prices(["GLDM"], date(2026, 1, 1), date(2026, 1, 5))
    assert list(df.columns) == ["GLDM"]
    call = fake_ld.history_calls[0]
    assert call["universe"] == "GLDM.P"
    assert call["fields"] == ["TRDPRC_1"]
    assert call["adjustments"] == [
        "exchangeCorrection", "manualCorrection", "CCH", "CRE", "RPO", "RTS",
    ]


def test_lipper_snapshot_fetches_allocations_without_constituents(lseg):
    source, fake_ld = lseg
    snapshot = source.get_fund_snapshot("GLDM")
    assert snapshot.geography == {
        "Canada": pytest.approx(0.6),
        "United States": pytest.approx(0.2),
        "Unknown": pytest.approx(0.2),
    }
    assert snapshot.asset_class == {"Equity": pytest.approx(1.0)}
    assert snapshot.sources["geography"] == "lseg"
    assert not any("TR.FundHoldingName" in fields for _, fields, _ in fake_ld.data_calls)


class _Primary:
    def get_prices(self, *_args):
        raise PermissionError("not entitled")

    def get_classification(self, _ticker):
        raise KeyError("missing")

    def get_fund_snapshot(self, ticker):
        return FundSnapshot(ticker=ticker, geography={"Canada": 1.0}, sources={"geography": "lseg"})

    def close(self):
        return None


class _Fallback:
    def get_prices(self, tickers, start, end):
        return pd.DataFrame({tickers[0]: [5.0]}, index=[pd.Timestamp(start)])

    def get_classification(self, _ticker):
        return {"quote_type": "ETF", "currency": "USD"}

    def get_fund_snapshot(self, ticker):
        return FundSnapshot(
            ticker=ticker,
            geography={"United States": 1.0},
            sector={"Technology": 1.0},
            asset_class={"Equity": 1.0},
            fetched_at=datetime(2026, 1, 1),
        )


def test_provider_chain_falls_back_per_operation_and_dimension():
    chain = ProviderChain(_Primary(), _Fallback(), IdentifierMap())
    prices = chain.get_prices(["ABC"], date(2026, 1, 1), date(2026, 1, 1))
    assert prices.iloc[0, 0] == 5.0
    assert chain.provenance["price:ABC"] == "yahoo"

    snapshot = chain.get_fund_snapshot("ABC")
    assert snapshot.geography == {"Canada": 1.0}
    assert snapshot.sector == {"Technology": 1.0}
    assert snapshot.sources["geography"] == "lseg"
    assert snapshot.sources["sector"] == "yahoo"
    assert chain.provenance["fund_geography:ABC"] == "lseg"
    assert chain.provenance["fund_sector:ABC"] == "yahoo"


class _NotFoundLD(FakeLD):
    def __init__(self, error="The universe is not found"):
        super().__init__()
        self.error = error

    def get_history(self, **kwargs):
        self.history_calls.append(kwargs)
        raise RuntimeError(self.error)

    def get_data(self, universe, fields, parameters=None):
        self.data_calls.append((universe, fields, parameters))
        raise RuntimeError("Unable to resolve and collect data for 1 requested identifiers")


def _source_with_cache(tmp_path, monkeypatch, fake_ld, mappings=None):
    from portfolio_tracker.data.cache import Cache

    monkeypatch.setenv("LSEG_APP_KEY", "test-key")
    cache = Cache(tmp_path / "cache.sqlite")
    return LSEGDataSource(identifiers=IdentifierMap(mappings), cache=cache, ld_module=fake_ld), cache


def test_permanent_lseg_miss_is_remembered_by_ric(tmp_path, monkeypatch):
    fake_ld = _NotFoundLD()
    source, cache = _source_with_cache(tmp_path, monkeypatch, fake_ld)
    for _ in range(2):  # a miss is left out of the result, not raised
        assert source.get_prices(["AAPL"], date(2026, 1, 1), date(2026, 1, 5)).empty
    assert len(fake_ld.history_calls) == 1
    for _ in range(2):
        with pytest.raises(Exception):
            source.get_classification("AAPL")
    assert len(fake_ld.data_calls) == 1  # "unable to resolve" is permanent: no retry, then cached

    # A new InstrumentMap RIC bypasses the old miss.
    mapped, _ = _source_with_cache(
        tmp_path, monkeypatch, fake_ld, {"AAPL": {"lseg_ric": "AAPL.O", "yahoo_ticker": "AAPL"}}
    )
    assert mapped.get_prices(["AAPL"], date(2026, 1, 1), date(2026, 1, 5)).empty
    assert fake_ld.history_calls[-1]["universe"] == "AAPL.O"


def test_transient_lseg_error_is_not_remembered(tmp_path, monkeypatch):
    fake_ld = _NotFoundLD(error="connection reset")
    source, cache = _source_with_cache(tmp_path, monkeypatch, fake_ld)
    assert source.get_prices(["AAPL"], date(2026, 1, 1), date(2026, 1, 5)).empty
    assert len(fake_ld.history_calls) == 2  # retried once
    assert not cache.is_miss("lseg", "price", "AAPL", max_age_days=7)


class _BatchFallback:
    def __init__(self, available):
        self.available = available
        self.calls = []

    def get_prices(self, tickers, start, end):
        self.calls.append(list(tickers))
        return pd.DataFrame(
            {t: [5.0] for t in tickers if t in self.available}, index=[pd.Timestamp(start)]
        )


def test_provider_chain_batches_yahoo_fallback_and_reports_missing():
    from portfolio_tracker.data.lseg import MissingPrices

    fallback = _BatchFallback({"AAA", "BBB"})
    chain = ProviderChain(_Primary(), fallback, IdentifierMap())
    with pytest.raises(MissingPrices) as info:
        chain.get_prices(["AAA", "BBB", "ZZZ"], date(2026, 1, 1), date(2026, 1, 1))
    assert fallback.calls == [["AAA", "BBB", "ZZZ"]]
    assert info.value.missing == ["ZZZ"]
    assert list(info.value.found.columns) == ["AAA", "BBB"]
    assert chain.provenance["price:AAA"] == "yahoo"


class _BatchLD(FakeLD):
    """Multi-instrument responses: `layout` is "multi" (RIC, field) or "flat"."""

    def __init__(self, known, layout="multi", fail_batches=False):
        super().__init__()
        self.known = set(known)
        self.layout = layout
        self.fail_batches = fail_batches

    def get_history(self, **kwargs):
        self.history_calls.append(kwargs)
        universe = kwargs["universe"]
        rics = [universe] if isinstance(universe, str) else list(universe)
        if self.fail_batches and len(rics) > 1:
            raise RuntimeError("gateway timeout")
        index = pd.date_range("2026-01-02", periods=2, freq="D")
        found = [r for r in rics if r in self.known]
        if not found:
            raise RuntimeError("The universe is not found")
        if len(rics) == 1:
            return pd.DataFrame({"TRDPRC_1": [10.0, 11.0]}, index=index)
        if self.layout == "flat":
            return pd.DataFrame({r: [10.0, 11.0] for r in found}, index=index)
        columns = pd.MultiIndex.from_tuples([(r, "TRDPRC_1") for r in found])
        return pd.DataFrame([[10.0] * len(found), [11.0] * len(found)], index=index, columns=columns)

    def get_data(self, universe, fields, parameters=None):
        self.data_calls.append((universe, fields, parameters))
        rics = [universe] if isinstance(universe, str) else list(universe)
        return pd.DataFrame([
            {"Instrument": r, "Company Common Name": r, "Asset Category Description": "Ordinary Share",
             "Currency": "CAD"}
            for r in rics if r in self.known
        ])


@pytest.mark.parametrize("layout", ["multi", "flat"])
def test_prices_are_fetched_in_chunks_and_split_per_ric(tmp_path, monkeypatch, layout):
    tickers = [f"T{i}.TO" for i in range(120)]
    fake_ld = _BatchLD(known=tickers[:-1], layout=layout)  # the last one is unknown to LSEG
    source, cache = _source_with_cache(tmp_path, monkeypatch, fake_ld)
    df = source.get_prices(tickers, date(2026, 1, 1), date(2026, 1, 5))
    assert len(fake_ld.history_calls) == 3  # 50 + 50 + 20
    assert list(df.columns) == tickers[:-1]
    assert df["T0.TO"].tolist() == [10.0, 11.0]
    assert cache.is_miss("lseg", "price", tickers[-1], max_age_days=7)
    assert len(fake_ld.data_calls) == 3  # currency metadata, also batched
    assert cache.get_classification("T5.TO", 7, provider="lseg")["currency"] == "CAD"

    # Second run: everything served from cache or skipped as a known miss.
    calls = len(fake_ld.history_calls)
    source.get_prices(tickers, date(2026, 1, 1), date(2026, 1, 5))
    assert len(fake_ld.history_calls) == calls


def test_failed_chunk_falls_back_to_one_request_per_ric(tmp_path, monkeypatch):
    tickers = ["A.TO", "B.TO", "C.TO"]
    fake_ld = _BatchLD(known=["A.TO", "B.TO"], fail_batches=True)
    source, cache = _source_with_cache(tmp_path, monkeypatch, fake_ld)
    df = source.get_prices(tickers, date(2026, 1, 1), date(2026, 1, 5))
    assert list(df.columns) == ["A.TO", "B.TO"]
    assert [c["universe"] for c in fake_ld.history_calls[-3:]] == tickers
    assert cache.is_miss("lseg", "price", "C.TO", max_age_days=7)


def test_chain_makes_one_primary_call_and_uses_the_pricing_providers_currency():
    class _Primary:
        def __init__(self):
            self.calls = []

        def get_prices(self, tickers, start, end):
            self.calls.append(list(tickers))
            return pd.DataFrame({"AAA.TO": [1.0]}, index=[pd.Timestamp(start)])

        def get_classification(self, ticker):
            return {"currency": "COP" if ticker == "NVDA" else "CAD"}

        def close(self):
            return None

    class _Yahoo(_BatchFallback):
        def get_classification(self, ticker):
            return {"currency": "USD"}

    primary = _Primary()
    chain = ProviderChain(primary, _Yahoo({"NVDA"}), IdentifierMap())
    df = chain.get_prices(["AAA.TO", "NVDA"], date(2026, 1, 1), date(2026, 1, 1))
    assert primary.calls == [["AAA.TO", "NVDA"]]
    assert list(df.columns) == ["AAA.TO", "NVDA"]
    assert chain.price_currency("NVDA") == "USD"  # not LSEG's COP listing
    assert chain.price_currency("AAA.TO") == "CAD"


def test_benchmark_prices_use_the_fallbacks_total_return_series():
    from portfolio_tracker.cli import _fetch_blend_prices

    class Fallback(_Fallback):
        def get_total_return_prices(self, tickers, start, end):
            return pd.DataFrame({tickers[0]: [4.0]}, index=[pd.Timestamp(start)])

        def get_classification(self, _ticker):
            return {"quote_type": "ETF", "currency": "CAD"}

    chain = ProviderChain(_Primary(), Fallback(), IdentifierMap())
    day = date(2026, 1, 1)
    # _Primary has no total-return method, so routing falls through to the fallback.
    assert _fetch_blend_prices([("XIC.TO", 1.0)], chain, day, day)["XIC.TO"].iloc[0] == 4.0
    assert chain.get_prices(["XIC.TO"], day, day).iloc[0, 0] == 5.0


class _TableLD(FakeLD):
    """Single-RIC histories served from a table; records each request."""

    def __init__(self, table):
        super().__init__()
        self.table = table

    def get_history(self, **kwargs):
        self.history_calls.append(kwargs)
        universe = kwargs["universe"]
        rics = [universe] if isinstance(universe, str) else list(universe)
        start, end = pd.Timestamp(kwargs["start"]), pd.Timestamp(kwargs["end"])
        windows = {r: self.table[r][(self.table[r].index >= start) & (self.table[r].index <= end)] for r in rics}
        if len(rics) == 1:
            return pd.DataFrame({"TRDPRC_1": windows[rics[0]]})
        columns = pd.MultiIndex.from_tuples([(r, "TRDPRC_1") for r in rics])
        frame = pd.concat([windows[r] for r in rics], axis=1)
        frame.columns = columns
        return frame

    def get_data(self, universe, fields, parameters=None):
        self.data_calls.append((universe, fields, parameters))
        rics = [universe] if isinstance(universe, str) else list(universe)
        return pd.DataFrame([
            {"Instrument": r, "Company Common Name": r, "Asset Category Description": "Ordinary Share",
             "Currency": "CAD"}
            for r in rics
        ])


@pytest.mark.parametrize("rewritten", [False, True])
def test_stale_lseg_cache_fetches_only_the_newest_closes(tmp_path, monkeypatch, rewritten):
    days = pd.bdate_range("2025-01-01", "2026-01-30")
    table = {r: pd.Series(range(len(days)), index=days, dtype=float) + 10 for r in ["A.TO", "B.TO"]}
    fake_ld = _TableLD(table)
    source, cache = _source_with_cache(tmp_path, monkeypatch, fake_ld)
    for ric, series in table.items():
        cache.put_prices(ric, series[series.index <= "2026-01-20"], "CAD", provider="lseg")
    if rewritten:
        fake_ld.table = {r: s / 2 for r, s in table.items()}

    df = source.get_prices(["A.TO", "B.TO"], date(2025, 1, 1), date(2026, 1, 30))

    starts = [pd.Timestamp(c["start"]) for c in fake_ld.history_calls]
    assert starts[0] == pd.Timestamp("2026-01-13")  # the tail, for both RICs in one request
    if rewritten:
        assert starts[1:] == [pd.Timestamp("2025-01-01")]  # then the full range
        assert df["A.TO"].iloc[0] == 5.0
    else:
        assert len(starts) == 1
        assert df["A.TO"].tolist() == table["A.TO"].tolist()


class _BatchFundLD(FakeLD):
    """Allocation rows for each listed RIC that is a fund; nothing for the rest."""

    def __init__(self, funds):
        super().__init__()
        self.funds = funds

    def get_data(self, universe, fields, parameters=None):
        self.data_calls.append((universe, fields, parameters))
        rics = [r for r in ([universe] if isinstance(universe, str) else universe) if r in self.funds]
        name = {"TR.FundCountryAllocation": "CANADA", "TR.FundIndustrySectorAllocation": "ENERGY",
                "TR.FundAssetAllocation": "EQUITY"}[fields[0]]
        return pd.DataFrame({
            "Instrument": rics, "Allocation % of TNA": [100.0] * len(rics),
            "Allocation Name": [name] * len(rics),
        })


def _fund_source(tmp_path, monkeypatch, ld, **kwargs):
    from portfolio_tracker.data.cache import Cache

    monkeypatch.setenv("LSEG_APP_KEY", "test-key")
    return LSEGDataSource(
        identifiers=IdentifierMap(), cache=Cache(tmp_path / "c.sqlite"), ld_module=ld, **kwargs,
    )


def test_fund_snapshots_are_prefetched_in_one_request_per_allocation(tmp_path, monkeypatch):
    ld = _BatchFundLD({"AAA.TO", "BBB.TO"})
    source = _fund_source(tmp_path, monkeypatch, ld)
    source.prefetch_fund_snapshots(["AAA.TO", "BBB.TO", "STOCK.TO"])
    assert len(ld.data_calls) == 3
    snapshot = source.get_fund_snapshot("BBB.TO")
    assert snapshot.geography == {"Canada": 1.0}
    assert snapshot.asset_class == {"Equity": 1.0}
    assert snapshot.sources == {"geography": "lseg", "sector": "lseg", "asset_class": "lseg"}
    with pytest.raises(KeyError, match="cached miss"):
        source.get_fund_snapshot("STOCK.TO")
    source.prefetch_fund_snapshots(["AAA.TO", "BBB.TO", "STOCK.TO"])
    assert len(ld.data_calls) == 3  # served from the cache, misses included


def test_fund_snapshot_is_reused_for_the_classification_ttl(tmp_path, monkeypatch):
    from datetime import timedelta

    ld = _BatchFundLD({"AAA.TO"})
    source = _fund_source(tmp_path, monkeypatch, ld, classification_ttl_days=7)
    source.prefetch_fund_snapshots(["AAA.TO", "BBB.TO"])
    payload = source.cache.get_fund_snapshot("AAA.TO")[1]

    source.cache.put_fund_snapshot("AAA.TO", payload, datetime.now() - timedelta(days=6))
    source.get_fund_snapshot("AAA.TO")
    assert len(ld.data_calls) == 3

    source.cache.put_fund_snapshot("AAA.TO", payload, datetime.now() - timedelta(days=8))
    source.get_fund_snapshot("AAA.TO")
    assert len(ld.data_calls) == 6  # stale: one request per allocation again
