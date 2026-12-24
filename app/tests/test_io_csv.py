"""Tests for the Wealthsimple CSV importer."""
from __future__ import annotations

from io import StringIO

import pandas as pd
import pytest

from portfolio_tracker.io_csv import (
    normalize_ticker,
    read_wealthsimple_csv,
)


# ----- ticker normalization -----

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ZSP", "ZSP.TO"),         # bare TSX symbol → .TO
        ("XAW", "XAW.TO"),
        ("AAPL", "AAPL"),          # US-listed override
        ("MSFT", "MSFT"),
        ("EXAMPLE.UN", "EXAMPLE-UN.TO"),
        ("ZSP.TO", "ZSP.TO"),      # already suffixed
        ("CURRENTFUND", "CURRENTFUND"),
        ("LEGACYFUND", "CURRENTFUND"),
        ("", ""),
    ],
)
def test_normalize_ticker(raw, expected):
    assert normalize_ticker(raw) == expected


@pytest.mark.parametrize(
    "raw,us_listed,expected",
    [
        ("EMP.A", False, "EMP-A.TO"),  # TSX share class → Yahoo dash form
        ("BRK.B", True, "BRK-B"),      # US share class
        ("CIEN", True, "CIEN"),        # US-listed by FX-tagged trade
        ("T", False, "T.TO"),
        ("QSR.TO", True, "QSR.TO"),    # explicit exchange suffix wins
        ("FIH.U", True, "FIH-U.TO"),   # TSX USD-quoted line stays on the TSX
    ],
)
def test_normalize_ticker_us_listed(raw, us_listed, expected):
    assert normalize_ticker(raw, us_listed=us_listed) == expected


def test_fx_rate_trade_marks_symbol_us_listed_per_security():
    header = (
        "effective_date,account_id,account_type,activity_type,activity_sub_type,"
        "description,symbol,name,currency,quantity,unit_price,commission,net_cash_amount"
    )
    csv = "\n".join([
        header,
        "2026-11-24,ACC1,Non-registered,Trade,BUY,"
        "\"T - AT&T Inc.: Bought 0.1 shares, FX Rate: 1.43\",T,AT&T Inc.,CAD,0.1,32.61,0,-3.26",
        "2026-11-24,ACC1,Non-registered,Trade,BUY,"
        "T - Telus Corp.: Bought 0.2 shares,T,Telus Corp.,CAD,0.2,15.52,0,-3.10",
        "2026-11-24,ACC1,Non-registered,Trade,BUY,"
        "NA - National Bank of Canada: Bought 0.06 shares,NA,National Bank of Canada,CAD,0.06,201.05,0,-12.06",
    ])
    df, _ = _read(csv)
    assert list(df["ticker"]) == ["T", "T.TO", "NA.TO"]


# ----- CSV parsing -----

_HEADER = (
    "transaction_date,settlement_date,account_id,account_type,activity_type,"
    "activity_sub_type,direction,symbol,name,currency,quantity,unit_price,"
    "commission,net_cash_amount"
)


def _csv(*rows: str) -> str:
    return "\n".join([_HEADER, *rows])


def _read(csv_text: str):
    df, warnings = read_wealthsimple_csv(StringIO(csv_text))
    return df, warnings


def test_buy_row_maps_to_BUY():
    csv = _csv("2024-01-04,2024-01-04,ACC1,TFSA,Trade,BUY,LONG,ZSP,BMO,CAD,58,68.65,0,-3981.7")
    df, warnings = _read(csv)
    assert len(df) == 1
    row = df.iloc[0]
    assert row["type"] == "BUY"
    assert row["ticker"] == "ZSP.TO"
    assert row["units"] == 58.0
    assert row["price_native"] == 68.65
    assert row["cash_native"] == -3981.7
    assert row["currency"] == "CAD"


def test_sell_row_maps_to_SELL_with_negative_units():
    csv = _csv("2024-06-01,2024-06-03,ACC1,TFSA,Trade,SELL,LONG,ZSP,BMO,CAD,10,70.00,0,700.00")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "SELL"
    assert row["units"] == -10.0  # flipped
    assert row["cash_native"] == 700.0


def test_dividend_row_maps_to_DIV():
    csv = _csv("2024-04-02,,ACC1,TFSA,Dividend,,,ZSP,BMO,CAD,41.36,,,41.36")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "DIV"
    assert row["ticker"] == "ZSP.TO"
    assert row["cash_native"] == 41.36
    assert row["units"] == 0.0  # quantity in dividend rows is per-share rate; not held units


def test_money_movement_eft_positive_is_CONTRIB():
    csv = _csv("2023-08-01,,ACC1,FHSA,MoneyMovement,EFT,,,,CAD,5000,,,5000")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "CONTRIB"
    assert row["cash_native"] == 5000.0
    assert row["external_flow_native"] == 5000.0
    assert row["ticker"] == ""


def test_money_movement_eft_negative_is_WITHDRAW():
    csv = _csv("2024-05-15,,ACC1,TFSA,MoneyMovement,EFT,,,,CAD,-1500,,,-1500")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "WITHDRAW"
    assert row["cash_native"] == -1500.0
    assert row["external_flow_native"] == -1500.0


def test_transfer_tf_is_INTERNAL_not_external():
    csv = _csv(
        "2026-05-06,,ACC1,Non-registered,MoneyMovement,TRANSFER_TF,,,,CAD,-32002.56,,,-32002.56",
        "2026-05-06,,ACC2,Non-registered,MoneyMovement,TRANSFER_TF,,,,CAD,32002.56,,,32002.56",
    )
    df, warnings = _read(csv)
    assert list(df["type"]) == ["INTERNAL", "INTERNAL"]
    assert list(df["cash_native"]) == [-32002.56, 32002.56]
    assert list(df["external_flow_native"]) == [0.0, 0.0]
    assert warnings == []


def test_unmatched_transfer_tf_is_treated_as_external_with_warning():
    # Counterpart account missing from the export: the lone leg is new money.
    csv = _csv("2026-05-06,,ACC2,Non-registered,MoneyMovement,TRANSFER_TF,,,,CAD,32002.56,,,32002.56")
    df, warnings = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "INTERNAL"
    assert row["external_flow_native"] == 32002.56
    assert len(warnings) == 1
    assert "Unmatched internal transfer" in warnings[0]


def test_fee_row_maps_to_FEE():
    csv = _csv("2024-12-31,,ACC1,TFSA,Fee,,,,,CAD,,,,-5.00")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "FEE"
    assert row["cash_native"] == -5.00


def test_interest_maps_to_DIV_internal_credit():
    csv = _csv("2024-08-01,,ACC1,TFSA,Interest,,,,,CAD,,,,12.34")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "DIV"
    assert row["cash_native"] == 12.34


def test_return_of_capital_maps_to_DIV():
    csv = _csv("2024-09-01,,ACC1,TFSA,ReturnOfCapital,,,ZSP,BMO,CAD,,,,10.50")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "DIV"
    assert row["cash_native"] == 10.50


def test_stock_split_subdivision_adds_units_no_cash():
    csv = _csv("2025-08-18,,ACC1,Non-registered,CorporateAction,SUBDIVISION,LONG,ZEQT,BMO,,8,,,")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "BUY"
    assert row["units"] == 8.0
    assert row["is_split"]
    assert row["price_native"] == 0.0
    assert row["cash_native"] == 0.0


def test_stock_dividend_adds_units_no_cash():
    csv = _csv("2024-09-15,,ACC1,TFSA,StockDividend,,,ZSP,BMO,CAD,0.5,,,")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "BUY"
    assert row["units"] == 0.5
    assert not row["is_split"]
    assert row["cash_native"] == 0.0


def test_security_transfer_in_adds_units():
    csv = _csv("2024-06-01,,ACC1,RRSP,SecurityTransfer,,LONG,ZSP,BMO,CAD,100,,,7000")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "BUY"
    assert row["units"] == 100.0
    assert row["cash_native"] == 0.0
    assert row["external_flow_native"] == 7000.0


def test_security_transfer_out_removes_units_and_is_external_withdrawal():
    csv = _csv("2024-06-01,,ACC1,RRSP,SecurityTransfer,,,ZSP,BMO,CAD,-100,,,-7000")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "SELL"
    assert row["units"] == -100.0
    assert row["cash_native"] == 0.0
    assert row["external_flow_native"] == -7000.0


def test_security_transfer_uses_units_times_price_when_value_missing():
    csv = _csv("2024-06-01,,ACC1,RRSP,SecurityTransfer,,LONG,ZSP,BMO,CAD,100,70,,")
    df, _ = _read(csv)

    assert df.iloc[0]["external_flow_native"] == 7000.0


def test_administrative_payment_maps_to_DIV():
    csv = _csv("2024-12-15,,ACC1,TFSA,AdministrativePayment,MANAGEMENT_FEE_REFUND,,,,CAD,,,,3.42")
    df, _ = _read(csv)
    row = df.iloc[0]
    assert row["type"] == "DIV"
    assert row["cash_native"] == 3.42


def test_unknown_activity_type_warns_and_skips():
    csv = _csv("2024-01-01,,ACC1,TFSA,SomeNewType,,,,,CAD,,,,0")
    df, warnings = _read(csv)
    assert len(df) == 0
    assert any("SomeNewType" in w for w in warnings)


def test_trailing_as_of_row_is_dropped():
    csv = _csv(
        "2024-01-04,2024-01-04,ACC1,TFSA,Trade,BUY,LONG,ZSP,BMO,CAD,58,68.65,0,-3981.7",
        "As of 2026-05-28 14:56 GMT-04:00,,,,,,,,,,,,,",
    )
    df, _ = _read(csv)
    assert len(df) == 1


def test_account_column_combines_account_type_and_id():
    csv = _csv("2024-01-04,2024-01-04,ACC123,RRSP,Trade,BUY,LONG,ZSP,BMO,CAD,1,68.65,0,-68.65")
    df, _ = _read(csv)
    assert "RRSP" in df.iloc[0]["account"]
    assert "ACC123" in df.iloc[0]["account"]


def test_us_listed_ticker_not_suffixed():
    csv = _csv("2024-01-04,2024-01-04,ACC1,LIRA,Trade,BUY,LONG,AAPL,Example,CAD,14.36,316.25,0,-4542.82")
    df, _ = _read(csv)
    assert df.iloc[0]["ticker"] == "AAPL"


def test_effective_at_replaces_transaction_date_in_new_export():
    csv = StringIO(
        "effective_at,settlement_date,account_id,account_type,activity_type,"
        "activity_sub_type,description,direction,symbol,name,currency,quantity,"
        "unit_price,commission,net_cash_amount\n"
        "2026-08-24T13:45:00-04:00,,A1,TFSA,Trade,BUY,,LONG,DOL,Dollarama,CAD,2,200,0,-400\n"
    )
    df, warnings = read_wealthsimple_csv(csv)
    assert warnings == []
    assert df.iloc[0]["date"] == pd.Timestamp("2026-08-24")
    assert df.iloc[0]["ticker"] == "DOL.TO"


def test_effective_date_replaces_effective_at_in_2026_09_export():
    csv = StringIO(
        "effective_date,effective_time,settlement_date,account_id,account_type,"
        "activity_type,activity_sub_type,description,direction,symbol,name,"
        "currency,quantity,unit_price,commission,net_cash_amount\n"
        "2026-08-24,13:45:00,,A1,TFSA,Trade,BUY,,LONG,DOL,Dollarama,CAD,2,200,0,-400\n"
    )
    df, warnings = read_wealthsimple_csv(csv)
    assert warnings == []
    assert df.iloc[0]["date"] == pd.Timestamp("2026-08-24")
    assert df.iloc[0]["ticker"] == "DOL.TO"


# ----- merging overlapping exports -----

def _write(path, *rows, header=_HEADER):
    path.write_text("\n".join([header, *rows]), encoding="utf-8")
    return path


def test_merge_adds_only_new_rows_from_an_overlapping_partial_export(tmp_path):
    from portfolio_tracker.io_csv import read_wealthsimple_csvs

    full = _write(
        tmp_path / "a.csv",
        "2024-01-04,2024-01-04,ACC1,TFSA,Trade,BUY,LONG,ZSP,BMO,CAD,1,10,0,-10",
        "2024-01-04,2024-01-04,ACC1,TFSA,Trade,BUY,LONG,ZSP,BMO,CAD,1,10,0,-10",  # genuine repeat
        "2024-02-15,2024-02-15,ACC1,TFSA,Dividend,,,ZSP,BMO,CAD,,,,1.5",
    )
    partial = _write(
        tmp_path / "b.csv",
        "2024-02-15,2024-02-15,ACC1,TFSA,Dividend,,,ZSP,BMO,CAD,,,,1.50",  # same, other formatting
        "2024-03-15,2024-03-15,ACC1,TFSA,Dividend,,,ZSP,BMO,CAD,,,,1.6",
    )
    df, _, new_counts = read_wealthsimple_csvs([full, partial])
    assert new_counts == [3, 1]
    assert list(df["type"]) == ["BUY", "BUY", "DIV", "DIV"]
    assert df["cash_native"].sum() == pytest.approx(-20 + 1.5 + 1.6)


def test_merge_keeps_repeat_count_consistent_across_files(tmp_path):
    from portfolio_tracker.io_csv import read_wealthsimple_csvs

    row = "2024-01-04,2024-01-04,ACC1,TFSA,Trade,BUY,LONG,ZSP,BMO,CAD,1,10,0,-10"
    files = [_write(tmp_path / f"{n}.csv", *[row] * k) for n, k in (("a", 2), ("b", 3), ("c", 3))]
    df, _, new_counts = read_wealthsimple_csvs(files)
    assert new_counts == [2, 1, 0]
    assert len(df) == 3


def test_partial_export_inherits_us_listing_from_earlier_trade(tmp_path):
    from portfolio_tracker.io_csv import read_wealthsimple_csvs

    header = (
        "effective_date,account_id,account_type,activity_type,activity_sub_type,"
        "description,symbol,name,currency,quantity,unit_price,commission,net_cash_amount"
    )
    older = _write(
        tmp_path / "a.csv",
        "2026-11-24,ACC1,Non-registered,Trade,BUY,\"T - AT&T: Bought, FX Rate: 1.43\","
        "T,AT&T Inc.,CAD,0.1,32.61,0,-3.26",
        header=header,
    )
    newer = _write(
        tmp_path / "b.csv",
        "2027-02-01,ACC1,Non-registered,Dividend,,T - AT&T dividend,T,AT&T Inc.,CAD,,,,0.03",
        header=header,
    )
    df, _, _ = read_wealthsimple_csvs([older, newer])
    assert list(df["ticker"]) == ["T", "T"]


def test_merge_accepts_mixed_export_layouts(tmp_path):
    from portfolio_tracker.io_csv import read_wealthsimple_csvs

    old = _write(tmp_path / "a.csv", "2024-01-04,2024-01-04,ACC1,TFSA,Trade,BUY,LONG,ZSP,BMO,CAD,1,10,0,-10")
    new_header = (
        "effective_date,effective_time,account_id,account_name,account_type,activity_type,"
        "activity_sub_type,description,symbol,name,currency,quantity,unit_price,commission,net_cash_amount"
    )
    new = _write(
        tmp_path / "b.csv",
        "2024-01-04,10:00,ACC1,TFSA,TFSA,Trade,BUY,ZSP - BMO,ZSP,BMO,CAD,1,10,0,-10",
        "2024-02-04,10:00,ACC1,TFSA,TFSA,Trade,BUY,ZSP - BMO,ZSP,BMO,CAD,2,11,0,-22",
        header=new_header,
    )
    df, _, new_counts = read_wealthsimple_csvs([old, new])
    assert new_counts == [1, 1]
    assert list(df["units"]) == [1.0, 2.0]
