"""The local categorizer: history votes, rules, the word model, and the
confidence that drives the review queue's bulk accept."""
from __future__ import annotations

import json
from datetime import date

import pytest

from journal_entry import categorizer as cz
from journal_entry.app import JournalApp
from journal_entry.store import Store

from .journal_fixture import build_fixture_workbook

TODAY = date(2026, 12, 20)


def _row(description, amount, category, *, account="Primary Checking", txn_date="2026-11-10",
         note="", status="categorized", origin="csv"):
    return dict(description=description, amount=amount, category=category, account=account,
                txn_date=txn_date, note=note, status=status, origin=origin)


def test_merchant_key_ignores_store_numbers_and_order_references():
    assert cz.merchant_key("EXAMPLE MARKET #1042") == cz.merchant_key("Example Market #2210")
    assert cz.merchant_key("ONLINE STORE*AB12") == cz.merchant_key("ONLINE STORE*ZZ99") == "online store"


def test_consistent_history_gives_high_confidence():
    rows = [_row("EXAMPLE MARKET #1042", -60 - i, "Food") for i in range(6)]
    model = cz.Categorizer.train(rows, today=TODAY)
    guess = model.predict("EXAMPLE MARKET #3003", -71.0, "Primary Checking", "2026-12-04")
    assert guess.category == "Food"
    assert guess.source == "history"
    assert guess.confidence >= cz.HIGH_CONFIDENCE
    assert "6 of 6" in guess.reason


def test_one_past_row_is_never_high_confidence():
    model = cz.Categorizer.train([_row("CORNER CAFE", -6.25, "Food")], today=TODAY)
    guess = model.predict("CORNER CAFE", -5.75, "Primary Checking", "2026-12-04")
    assert guess.category == "Food"
    assert guess.confidence < cz.MEDIUM_CONFIDENCE


def test_amount_splits_one_merchant_between_categories():
    rows = [
        _row("ONLINE STORE*AB12", -24.99, "Shopping"),
        _row("ONLINE STORE*CD34", -31.50, "Shopping"),
        _row("ONLINE STORE*EF56", -640.00, "Other"),
    ]
    model = cz.Categorizer.train(rows, today=TODAY)
    small = model.predict("ONLINE STORE*GH78", -28.40, "Primary Checking", "2026-12-06")
    large = model.predict("ONLINE STORE*JK90", -590.00, "Primary Checking", "2026-12-09")
    assert small.category == "Shopping"
    assert large.category == "Other"


def test_refund_does_not_borrow_purchase_votes_blindly():
    rows = [_row("EXAMPLE SHOP", -40, "Shopping") for _ in range(3)]
    rows += [_row("EXAMPLE SHOP", 40, "Other Income") for _ in range(3)]
    model = cz.Categorizer.train(rows, today=TODAY)
    assert model.predict("EXAMPLE SHOP", 40, "Primary Checking", "2026-12-01").category == "Other Income"
    assert model.predict("EXAMPLE SHOP", -40, "Primary Checking", "2026-12-01").category == "Shopping"


def test_recent_choices_outweigh_old_ones():
    rows = [_row("STREAMFLIX", -16.99, "Entertainment", txn_date="2024-01-12") for _ in range(3)]
    rows += [_row("STREAMFLIX", -16.99, "Recurring Fees", txn_date="2026-11-12") for _ in range(2)]
    model = cz.Categorizer.train(rows, today=TODAY)
    assert model.predict("STREAMFLIX", -16.99, "Primary Checking", "2026-12-12").category == "Recurring Fees"


def test_rule_used_when_history_is_thin_and_model_for_unseen_merchants():
    rules = [dict(id=1, pattern="city hydro", match_type="contains", category="Utilities", note="Hydro")]
    model = cz.Categorizer.train(
        [_row("EXAMPLE MARKET #1", -50, "Food"), _row("FRESH MARKET 9", -40, "Food"),
         _row("METRO TRANSIT", -3.35, "Transit"), _row("METRO TRANSIT", -3.35, "Transit")],
        today=TODAY,
    )
    hydro = model.predict("CITY HYDRO BILL", -60, "Primary Checking", "2026-12-15", rules)
    assert (hydro.category, hydro.note, hydro.source) == ("Utilities", "Hydro", "rule")
    assert hydro.confidence == pytest.approx(0.75)

    unseen = model.predict("HILLTOP MARKET 12", -45, "Primary Checking", "2026-12-15", rules)
    assert unseen.category == "Food" and unseen.source == "model"
    assert unseen.confidence < cz.HIGH_CONFIDENCE
    assert '"market"' in unseen.reason

    assert model.predict("HARBOUR BISTRO", -38, "Primary Checking", "2026-12-14", rules) is None


def test_training_rows_skips_unreviewed_and_month_close():
    rows = [
        _row("A", -1, "Food"), _row("B", -1, "Food", status="posted"),
        _row("C", -1, "Food", status="new"), _row("D", -1, None),
        _row("E", -1, "Food", origin="month_close"),
    ]
    assert [r["description"] for r in cz.training_rows(rows)] == ["A", "B"]


def test_store_migration_adds_suggestion_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE transactions (fingerprint TEXT PRIMARY KEY, account TEXT NOT NULL,
        txn_date TEXT NOT NULL, description TEXT NOT NULL, amount REAL NOT NULL, category TEXT,
        note TEXT, status TEXT NOT NULL DEFAULT 'new', transfer_peer TEXT, batch_id TEXT,
        imported_at TEXT NOT NULL)""")
    conn.commit()
    conn.close()
    with Store(path) as store:
        cols = {r["name"] for r in store._conn.execute("PRAGMA table_info(transactions)")}
    assert {"confidence", "suggest_source", "suggest_reason"} <= cols


# --------------------------------------------------------------- app level --

_ACCOUNTS = ["Primary Checking", "Food", "Transit", "Shopping", "Other", "Recurring Fees"]
_MAPPING = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}


@pytest.fixture
def app(tmp_path):
    workbook_path = tmp_path / "Personal Budget.xlsx"
    build_fixture_workbook(workbook_path, _ACCOUNTS)
    instance = JournalApp.create(workbook_path, tmp_path / "journal_entry.sqlite")
    yield instance
    instance.close()


def _import(app, rows):
    text = "Date,Description,Amount\n" + "\n".join(f"{d},{t},{a}" for d, t, a in rows) + "\n"
    return app.import_csv(text, account="Primary Checking", mapping=_MAPPING, date_format="%Y-%m-%d")


def _by_desc(app):
    return {t["description"]: t for t in app.list_transactions(status="new")}


def test_queue_learns_as_rows_are_confirmed_and_bulk_accept_respects_the_bar(app):
    history = _import(app, [(f"2026-11-{d:02d}", "EXAMPLE MARKET #1042", -50 - d) for d in range(1, 6)]
                      + [("2026-11-07", "METRO TRANSIT 552", -3.35)])
    market = [r["fingerprint"] for r in history["rows"] if "MARKET" in r["description"]]
    transit = [r["fingerprint"] for r in history["rows"] if "TRANSIT" in r["description"]]
    app.categorize(market, "Food", "Groceries")
    app.categorize(transit, "Transit", "")

    _import(app, [("2026-12-04", "EXAMPLE MARKET #2210", -58.0), ("2026-12-05", "METRO TRANSIT 552", -3.35),
                  ("2026-12-06", "HARBOUR BISTRO", -38.0)])
    queue = _by_desc(app)
    market_row = queue["EXAMPLE MARKET #2210"]
    assert (market_row["category"], market_row["note"]) == ("Food", "Groceries")
    assert market_row["confidence"] >= cz.HIGH_CONFIDENCE
    assert market_row["suggest_source"] == "history"
    assert queue["METRO TRANSIT 552"]["confidence"] < cz.HIGH_CONFIDENCE
    assert queue["HARBOUR BISTRO"]["category"] is None

    result = app.accept_suggestions(cz.HIGH_CONFIDENCE)
    assert result == {"accepted": 1}
    remaining = _by_desc(app)
    assert set(remaining) == {"METRO TRANSIT 552", "HARBOUR BISTRO"}

    # Lowering the bar takes the transit guess; the unguessed row stays.
    assert app.accept_suggestions(0.5) == {"accepted": 1}
    assert set(_by_desc(app)) == {"HARBOUR BISTRO"}


def test_accept_suggestions_limited_to_given_rows(app):
    rows = _import(app, [(f"2026-11-{d:02d}", "EXAMPLE MARKET", -50) for d in range(1, 6)])
    app.categorize([r["fingerprint"] for r in rows["rows"]], "Food", "")
    fresh = _import(app, [("2026-12-01", "EXAMPLE MARKET", -50), ("2026-12-02", "EXAMPLE MARKET", -51)])
    first = fresh["rows"][0]["fingerprint"]
    assert app.accept_suggestions(0.5, [first]) == {"accepted": 1}
    assert len(app.list_transactions(status="new")) == 1


def test_accept_suggestions_rejects_bad_bar(app):
    with pytest.raises(ValueError):
        app.accept_suggestions(0)


def test_confirming_one_row_reguesses_the_rest(app):
    _import(app, [("2026-12-01", "HARBOUR BISTRO", -38.0), ("2026-12-08", "HARBOUR BISTRO", -41.0)])
    assert all(t["category"] is None for t in app.list_transactions(status="new"))
    first = app.list_transactions(status="new")[0]["fingerprint"]
    app.categorize([first], "Food", "")
    other = app.list_transactions(status="new")[0]
    assert other["category"] == "Food"
    assert other["suggest_source"] in ("history", "rule")


# ------------------------------------------------- ranked picks (keyboard) --

def test_ranked_starts_with_the_guess_then_other_past_categories():
    rows = ([_row("ONLINE STORE*AB12", -24.99 - i, "Shopping") for i in range(4)]
            + [_row("ONLINE STORE*EF56", -640.00, "Other"),
               _row("CORNER CAFE", -6.25, "Food"), _row("CORNER CAFE", -7.10, "Food"),
               _row("METRO TRANSIT", -3.35, "Transit")])
    model = cz.Categorizer.train(rows, today=TODAY)
    ranked = model.ranked("ONLINE STORE*GH78", -28.40, "Primary Checking", "2026-12-06")
    guess = model.predict("ONLINE STORE*GH78", -28.40, "Primary Checking", "2026-12-06")
    assert ranked[0] == {"category": guess.category, "source": guess.source,
                         "confidence": guess.confidence}
    assert [r["category"] for r in ranked[:2]] == ["Shopping", "Other"]
    assert ranked[1]["source"] == "history" and ranked[1]["confidence"] is None
    # Every category the owner has used is offered once, none twice.
    names = [r["category"] for r in ranked]
    assert sorted(names) == ["Food", "Other", "Shopping", "Transit"]


def test_ranked_never_offers_more_than_the_limit():
    rows = [_row(f"MERCHANT {chr(65 + i)}{chr(65 + i)}", -10.0 - i, f"Cat {i}") for i in range(12)]
    model = cz.Categorizer.train(rows, today=TODAY)
    ranked = model.ranked("NEW PLACE", -5.0, "Primary Checking", "2026-12-01", limit=9)
    assert len(ranked) == 9
    assert len({r["category"] for r in ranked}) == 9
    assert all(r["source"] == "common" for r in ranked)


def test_ranked_is_empty_before_anything_is_reviewed():
    model = cz.Categorizer.train([], today=TODAY)
    assert model.ranked("ANYTHING", -5.0, "Primary Checking", "2026-12-01") == []


def test_ranked_puts_a_matching_rule_ahead_of_the_common_categories():
    rows = [_row("METRO TRANSIT", -3.35, "Transit") for _ in range(3)] + [_row("CORNER CAFE", -6.0, "Food")]
    rules = [{"id": 1, "pattern": "HARBOUR BISTRO", "match_type": "contains", "category": "Food", "note": ""}]
    model = cz.Categorizer.train(rows, today=TODAY)
    ranked = model.ranked("HARBOUR BISTRO", -38.0, "Primary Checking", "2026-12-06", rules)
    assert ranked[0]["category"] == "Food"
    assert ranked[0]["confidence"] is not None
    assert [r["category"] for r in ranked] == ["Food", "Transit"]


def test_app_candidates_rank_one_row_and_check_the_limit(app):
    rows = _import(app, [(f"2026-11-{d:02d}", "EXAMPLE MARKET #1042", -50 - d) for d in range(1, 5)]
                   + [("2026-11-07", "METRO TRANSIT 552", -3.35)])
    app.categorize([r["fingerprint"] for r in rows["rows"] if "MARKET" in r["description"]], "Food", "")
    app.categorize([r["fingerprint"] for r in rows["rows"] if "TRANSIT" in r["description"]], "Transit", "")
    fresh = _import(app, [("2026-12-04", "EXAMPLE MARKET #2210", -58.0)])
    fp = fresh["rows"][0]["fingerprint"]
    result = app.candidates(fp)
    assert result["fingerprint"] == fp
    assert [c["category"] for c in result["candidates"]] == ["Food", "Transit"]
    assert result["candidates"][0]["confidence"] == app.store.get_transaction(fp)["confidence"]
    assert len(app.candidates(fp, limit=1)["candidates"]) == 1
    with pytest.raises(ValueError):
        app.candidates(fp, limit=10)
    with pytest.raises(ValueError, match="no longer in the journal"):
        app.candidates("no-such-row")
