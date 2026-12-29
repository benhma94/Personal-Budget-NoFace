from __future__ import annotations

import json
from datetime import date

import pytest
from openpyxl import load_workbook

from journal_entry.app import JournalApp
from journal_entry.csv_import import CsvFormatError

from .journal_fixture import build_fixture_workbook

_ACCOUNTS = [
    "Cash", "Rewards Card", "Brokerage Cash", "Secondary Checking", "Credit Card",
    "Food", "Transit", "Salary", "Recurring Fees",
]

_CSV = """Date,Description,Amount
2026-08-01,EXAMPLE MARKET #1042,-41.20
2026-08-02,EXAMPLE MARKET #1042,-18.75
2026-08-03,EXAMPLE SERVICE,-28.25
"""


@pytest.fixture
def app(tmp_path):
    workbook_path = tmp_path / "Personal Budget.xlsx"
    build_fixture_workbook(workbook_path, _ACCOUNTS)
    (tmp_path / "merchant_seed_rules.json").write_text(
        json.dumps([["EXAMPLE SERVICE", "Recurring Fees", "Software"]]), encoding="utf-8"
    )
    instance = JournalApp.create(workbook_path, tmp_path / "journal_entry.sqlite")
    yield instance
    instance.close()


def test_accounts_reflects_ledger(app):
    result = app.accounts()
    assert "Rewards Card" in result["accounts"]
    assert result["kinds"]["Food"] == "expense"
    assert result["kinds"]["Rewards Card"] == "liability"


def test_sniff_reports_headers_and_no_known_mapping_first_time(app):
    result = app.sniff(_CSV)
    assert result["headers"] == ["Date", "Description", "Amount"]
    assert result["known_source"] is None


def test_sniff_guesses_date_column_and_format_for_new_layout(app):
    csv_text = "Transaction Date,Description,Amount\n08/25/2026,EXAMPLE MARKET,-41.20\n08/26/2026,CORNER STORE,-18.75\n"
    result = app.sniff(csv_text)
    assert result["guessed_date_col"] == "Transaction Date"
    assert result["guessed_date_format"] == "%m/%d/%Y"


def test_preview_dates_reports_matches_and_mismatches(app):
    csv_text = "Date,Description,Amount\n08/25/2026,EXAMPLE MARKET,-41.20\nnot-a-date,CORNER STORE,-18.75\n"
    result = app.preview_dates(csv_text, "Date", "%m/%d/%Y")
    assert result["samples"] == [
        {"raw": "08/25/2026", "parsed": "2026-08-25"},
        {"raw": "not-a-date", "parsed": None},
    ]


def test_preview_dates_empty_when_column_unset(app):
    result = app.preview_dates(_CSV, "Nope", "%Y-%m-%d")
    assert result["samples"] == []


def test_sniff_omits_guess_when_source_is_known(app):
    sniffed = app.sniff(_CSV)
    app.save_mapping(
        sniffed["header_signature"], "Rewards Card export", "Rewards Card",
        {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}, "%Y-%m-%d",
    )
    result = app.sniff(_CSV)
    assert result["known_source"] is not None
    assert result["guessed_date_col"] is None
    assert result["guessed_date_format"] is None


def test_import_without_mapping_raises(app):
    with pytest.raises(ValueError):
        app.import_csv(_CSV)


def test_save_mapping_then_import_reuses_it(app):
    sniffed = app.sniff(_CSV)
    app.save_mapping(
        sniffed["header_signature"], "Rewards Card export", "Rewards Card",
        {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}, "%Y-%m-%d",
    )
    result = app.import_csv(_CSV, header_signature=sniffed["header_signature"])
    assert result["read"] == 3
    assert result["new"] == 3
    assert result["duplicate"] == 0


def test_reimporting_same_file_is_all_duplicates(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    result = app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    assert result["new"] == 0
    assert result["duplicate"] == 3


def test_seed_rule_pre_fills_suggestion_without_confirming(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    service_row = next(t for t in app.list_transactions() if "EXAMPLE SERVICE" in t["description"])
    assert service_row["category"] == "Recurring Fees"
    assert service_row["status"] == "new"  # suggested, not confirmed


def test_categorize_confirms_and_learns_a_new_rule(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    example_market = [t for t in app.list_transactions() if "EXAMPLE MARKET" in t["description"]]
    fingerprints = [t["fingerprint"] for t in example_market]

    app.categorize(fingerprints, "Food", "Groceries")

    categorized = app.list_transactions(status="categorized")
    assert len(categorized) == 2
    assert all(t["category"] == "Food" for t in categorized)

    rule_patterns = {r["pattern"] for r in app.rules()}
    assert "EXAMPLE MARKET" in rule_patterns


def test_post_writes_journal_rows_and_marks_posted(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fingerprints = [t["fingerprint"] for t in app.list_transactions()]
    app.categorize(fingerprints, "Food", "August groceries and subscriptions")

    preview = app.post_preview(date(2026, 8, 30))
    assert len(preview["lines"]) == 1
    assert preview["lines"][0]["amount"] == pytest.approx(88.20)

    result = app.post(date(2026, 8, 30))
    assert result["line_count"] == 1

    wb = load_workbook(app.workbook_path, read_only=True, data_only=True)
    row = list(wb["Journal"].iter_rows(min_row=result["first_row"], max_row=result["first_row"],
                                        max_col=5, values_only=True))[0]
    wb.close()
    assert row[1:3] == ("Food", "Rewards Card")
    assert row[3] == pytest.approx(88.20)

    posted = app.list_transactions(status="posted")
    assert len(posted) == 3


def test_post_with_nothing_categorized_raises(app):
    with pytest.raises(ValueError):
        app.post(date(2026, 8, 30))


def test_transfer_workflow_confirm_post_unlink(app):
    out_csv = "Date,Description,Amount\n2026-08-12,PAYMENT,-631.11\n"
    in_csv = "Date,Description,Amount\n2026-08-12,PAYMENT RECEIVED,631.11\n"
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(out_csv, account="Brokerage Cash", mapping=mapping, date_format="%Y-%m-%d")
    app.import_csv(in_csv, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")

    suggestions = app.suggested_transfers()
    assert len(suggestions) == 1
    outgoing_fp = suggestions[0]["outgoing"]["fingerprint"]
    incoming_fp = suggestions[0]["incoming"]["fingerprint"]

    app.confirm_transfer(outgoing_fp, incoming_fp, "Pay Bill")
    # Confirmed transfers are excluded from the normal review queue.
    assert app.list_transactions(status=["new", "categorized"]) == []

    preview = app.post_preview(date(2026, 8, 30))
    assert len(preview["lines"]) == 1
    assert preview["lines"][0]["debit"] == "Rewards Card"
    assert preview["lines"][0]["credit"] == "Brokerage Cash"

    app.unlink_transfer(outgoing_fp)
    assert len(app.list_transactions(status=["new", "categorized"])) == 2
    assert app.post_preview(date(2026, 8, 30))["lines"] == []


def test_import_bad_mapping_raises_csv_format_error(app):
    with pytest.raises(CsvFormatError):
        app.import_csv(
            _CSV, account="Rewards Card",
            mapping={"date_col": "Nope", "desc_col": "Description", "amount_col": "Amount"},
            date_format="%Y-%m-%d",
        )


def test_add_and_delete_rule(app):
    app.add_rule("COSTCO", "Shopping", "Costco run")
    assert any(r["pattern"] == "COSTCO" for r in app.rules())
    rule_id = next(r["id"] for r in app.rules() if r["pattern"] == "COSTCO")
    app.delete_rule(rule_id)
    assert not any(r["pattern"] == "COSTCO" for r in app.rules())


def test_add_rule_refuses_a_regex_that_does_not_compile(app):
    with pytest.raises(ValueError, match="valid regex"):
        app.add_rule("COSTCO (WHOLESALE", "Shopping", "", match_type="regex")
    assert not any(r["pattern"].startswith("COSTCO (") for r in app.rules())
    app.add_rule(r"(?i)costco\s+(?P<store>\d+)", "Shopping", "", match_type="regex")
    assert any(r["match_type"] == "regex" for r in app.rules())


def test_undo_import_deletes_new_rows_and_skips_reviewed(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    result = app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fingerprints = [row["fingerprint"] for row in result["rows"] if not row["duplicate"]]

    example_market_aug1 = next(
        t["fingerprint"] for t in app.list_transactions()
        if t["description"] == "EXAMPLE MARKET #1042" and t["txn_date"] == "2026-08-01"
    )
    app.categorize([example_market_aug1], "Food", "Groceries")

    undo_result = app.undo_import(fingerprints)

    assert undo_result == {"deleted": 2, "kept": 1}
    remaining = {t["fingerprint"] for t in app.list_transactions(status=["new", "categorized"])}
    assert remaining == {example_market_aug1}


def test_undo_import_dedupes_repeated_fingerprints(app):
    # Two identical rows in one CSV share a fingerprint; counting them twice
    # would report a phantom "already reviewed" row that was in fact deleted.
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fp = app.list_transactions()[0]["fingerprint"]

    result = app.undo_import([fp, fp, fp])

    assert result == {"deleted": 1, "kept": 0}
    assert app.store.get_transaction(fp) is None


def test_batch_lines_reads_current_workbook_contents(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fingerprints = [t["fingerprint"] for t in app.list_transactions()]
    app.categorize(fingerprints, "Food", "August groceries and subscriptions")
    result = app.post(date(2026, 8, 30))

    lines = app.batch_lines(result["batch_id"])

    assert len(lines) == 1
    assert lines[0]["row_number"] == result["first_row"]
    assert lines[0]["debit"] == "Food"
    assert lines[0]["credit"] == "Rewards Card"
    assert lines[0]["amount"] == pytest.approx(88.20)


def test_batch_lines_unknown_batch_raises(app):
    with pytest.raises(ValueError):
        app.batch_lines("nope")


def test_update_journal_row_corrects_a_posted_row(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fingerprints = [t["fingerprint"] for t in app.list_transactions()]
    app.categorize(fingerprints, "Food", "August groceries and subscriptions")
    result = app.post(date(2026, 8, 30))
    original = app.batch_lines(result["batch_id"])[0]

    outcome = app.update_journal_row(
        original["row_number"], posting_date=date(2026, 8, 31), debit="Food",
        credit="Rewards Card", amount=100.0, note="Corrected", expected=original,
    )

    assert outcome["row_number"] == original["row_number"]
    updated = app.batch_lines(result["batch_id"])[0]
    assert updated["posting_date"] == "2026-08-31"
    assert updated["amount"] == 100.0
    assert updated["note"] == "Corrected"


def test_update_journal_row_outside_any_batch_raises(app):
    with pytest.raises(ValueError):
        app.update_journal_row(
            3, posting_date=date(2026, 8, 31), debit="Food", credit="Cash",
            amount=10.0, note="x", expected={
                "posting_date": "2026-08-30", "debit": "Food", "credit": "Cash",
                "amount": 10.0, "note": "x",
            },
        )


def _append_unposted_row(app):
    """A row written straight to the Journal (as if typed in Excel), outside
    every batch this app recorded."""
    from journal_entry.xlsx_append import JournalLine, append_journal_rows

    append_journal_rows(app.workbook_path, [
        JournalLine(date(2026, 8, 5), "Food", "Cash", [12.5], "Hand entered"),
    ])
    return app.journal_row(3)


def test_journal_row_returns_raw_values(app):
    row = _append_unposted_row(app)

    assert row == {
        "row_number": 3, "posting_date": "2026-08-05", "debit": "Food",
        "credit": "Cash", "amount": 12.5, "note": "Hand entered", "is_formula": False,
    }


@pytest.mark.parametrize("row_number", [1, 2, 99])
def test_journal_row_rejects_header_and_missing_rows(app, row_number):
    with pytest.raises(ValueError):
        app.journal_row(row_number)


def test_update_journal_row_any_row_edits_an_unposted_row(app):
    original = _append_unposted_row(app)

    app.update_journal_row(
        3, posting_date=date(2026, 8, 6), debit="Transit", credit="Cash",
        amount=15.0, note="Fixed", expected=original, require_posted=False,
    )

    updated = app.journal_row(3)
    assert updated["posting_date"] == "2026-08-06"
    assert updated["debit"] == "Transit"
    assert updated["amount"] == 15.0
    assert updated["note"] == "Fixed"


def test_update_journal_row_unposted_row_still_refused_by_default(app):
    original = _append_unposted_row(app)

    with pytest.raises(ValueError, match="not posted by this app"):
        app.update_journal_row(
            3, posting_date=date(2026, 8, 6), debit="Food", credit="Cash",
            amount=15.0, note="Fixed", expected=original,
        )


def test_update_journal_row_any_row_never_touches_header_rows(app):
    with pytest.raises(ValueError, match="header"):
        app.update_journal_row(
            2, posting_date=date(2026, 8, 6), debit="Food", credit="Cash",
            amount=15.0, note="x", expected={}, require_posted=False,
        )


def test_update_journal_row_zero_amount_writes_zero(app):
    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fingerprints = [t["fingerprint"] for t in app.list_transactions()]
    app.categorize(fingerprints, "Food", "note")
    result = app.post(date(2026, 8, 30))
    original = app.batch_lines(result["batch_id"])[0]

    app.update_journal_row(
        original["row_number"], posting_date=date(2026, 8, 30), debit="Food",
        credit="Rewards Card", amount=0.0, note="[deleted] note", expected=original,
    )

    updated = app.batch_lines(result["batch_id"])[0]
    assert updated["amount"] == 0.0
    assert updated["note"] == "[deleted] note"


def test_update_journal_row_stale_expected_raises_conflict_without_writing(app):
    from journal_entry.app import RowConflictError

    mapping = {"date_col": "Date", "desc_col": "Description", "amount_col": "Amount"}
    app.import_csv(_CSV, account="Rewards Card", mapping=mapping, date_format="%Y-%m-%d")
    fingerprints = [t["fingerprint"] for t in app.list_transactions()]
    app.categorize(fingerprints, "Food", "August groceries and subscriptions")
    result = app.post(date(2026, 8, 30))
    original = app.batch_lines(result["batch_id"])[0]
    stale_expected = {**original, "amount": original["amount"] + 1}

    with pytest.raises(RowConflictError):
        app.update_journal_row(
            original["row_number"], posting_date=date(2026, 8, 31), debit="Food",
            credit="Rewards Card", amount=100.0, note="Corrected", expected=stale_expected,
        )

    unchanged = app.batch_lines(result["batch_id"])[0]
    assert unchanged["amount"] == original["amount"]


def _manual_line(**overrides):
    line = {
        "posting_date": date(2026, 8, 5), "debit": "Food", "credit": "Cash",
        "amount": 12.5, "note": "Farmers market",
    }
    line.update(overrides)
    return line


def test_post_manual_writes_lines_with_their_own_dates_and_records_a_batch(app):
    result = app.post_manual([
        _manual_line(),
        _manual_line(posting_date=date(2026, 8, 3), debit="Cash", credit="Salary",
                     amount=900.0, note="Cash pay"),
    ])

    assert result["line_count"] == 2
    assert result["last_row"] == result["first_row"] + 1
    lines = app.batch_lines(result["batch_id"])
    assert [(l["posting_date"], l["debit"], l["credit"], l["amount"], l["note"]) for l in lines] == [
        ("2026-08-05", "Food", "Cash", 12.5, "Farmers market"),
        ("2026-08-03", "Cash", "Salary", 900.0, "Cash pay"),
    ]
    batch = next(b for b in app.batches() if b["batch_id"] == result["batch_id"])
    assert batch["posting_date"] == "2026-08-03"
    assert batch["line_count"] == 2


@pytest.mark.parametrize("lines", [
    [],
    [_manual_line(credit="Food")],
    [_manual_line(amount=0)],
    [_manual_line(amount=-5)],
    [_manual_line(amount="abc")],
    [_manual_line(note="  ")],
    [_manual_line(debit="")],
    [_manual_line(debit="Not An Account")],
])
def test_post_manual_rejects_invalid_lines_without_writing(app, lines):
    before = app.workbook_path.read_bytes()
    with pytest.raises(ValueError):
        app.post_manual(lines)
    assert app.batches() == []
    assert app.workbook_path.read_bytes() == before


def test_post_manual_row_is_editable_as_a_posted_row(app):
    result = app.post_manual([_manual_line()])
    original = app.batch_lines(result["batch_id"])[0]

    app.update_journal_row(
        original["row_number"], posting_date=date(2026, 8, 6), debit="Food",
        credit="Cash", amount=15.0, note="Corrected", expected=original,
    )

    assert app.batch_lines(result["batch_id"])[0]["amount"] == 15.0


# Wealthsimple-style headers: the bank added account_name/tags to the credit
# card export, which changes the header signature.
_CC_OLD = "transaction_date,transaction_type,status,merchant,amount,currency,notes,category\n2026-11-01,Purchase,Posted,EXAMPLE MARKET,-10.00,CAD,,\n"
_CC_NEW = "transaction_date,account_name,transaction_type,status,merchant,amount,currency,notes,category,tags\n2026-11-20,Card,Purchase,Posted,EXAMPLE CAFE,-4.50,CAD,,,\n"
_CHQ = "transaction_date,transaction_time,account_name,transaction_type,status,payee,amount,currency,notes,tags\n2026-11-02,10:00,Chq,Deposit,Posted,,100.00,CAD,,\n"
_CC_MAPPING = {"date_col": "transaction_date", "desc_col": "merchant", "amount_col": "amount", "sign": 1}
_CHQ_MAPPING = {"date_col": "transaction_date", "desc_col": "transaction_type", "amount_col": "amount", "sign": 1}


def _save(app, text, filename, account, mapping, *, with_headers=True):
    sniffed = app.sniff(text, filename)
    app.save_mapping(
        sniffed["header_signature"], filename, account, mapping, "%Y-%m-%d",
        headers=sniffed["headers"] if with_headers else None,
        filename=filename if with_headers else None,
    )
    return sniffed["header_signature"]


def test_sniff_recognises_layout_after_columns_added(app):
    old_sig = _save(app, _CC_OLD, "credit-card-activities-2026-11-01.csv", "Credit Card", _CC_MAPPING)
    _save(app, _CHQ, "chequing-activities-2026-11-02.csv", "Secondary Checking", _CHQ_MAPPING)

    result = app.sniff(_CC_NEW, "credit-card-activities-2026-11-22.csv")

    assert result["header_signature"] != old_sig
    assert result["matched_from"] == old_sig
    # The chequing mapping's columns are all in the new credit header too;
    # the filename family is what picks the credit card layout.
    assert result["known_source"]["default_account"] == "Credit Card"
    assert result["guessed_date_col"] is None


def test_changed_layout_matches_by_header_overlap_without_filename(app):
    old_sig = _save(app, _CC_OLD, "credit-card-activities-2026-11-01.csv", "Credit Card", _CC_MAPPING)
    _save(app, _CHQ, "chequing-activities-2026-11-02.csv", "Secondary Checking", _CHQ_MAPPING)

    result = app.sniff(_CC_NEW, "renamed.csv")

    assert result["matched_from"] == old_sig
    assert result["known_source"]["default_account"] == "Credit Card"


def test_changed_layout_uses_label_stem_for_legacy_sources(app):
    # Sources saved before headers/filename were recorded: only the label.
    old_sig = _save(app, _CC_OLD, "credit-card-activities-2026-08-30.csv", "Credit Card", _CC_MAPPING, with_headers=False)
    app.store._conn.execute("UPDATE sources SET filename_stem = NULL, headers = NULL")
    app.store._migrate_source_matching()

    result = app.sniff(_CC_NEW, "credit-card-activities-2026-11-22.csv")

    assert result["matched_from"] == old_sig


def test_changed_layout_ambiguous_tie_is_not_matched(app):
    # Two accounts exported under the same filename with the same columns.
    simplii = "Date,Transaction Details,Funds Out,Funds In,Balance\n11/01/2026,X,1.00,,\n"
    split = {"date_col": "Date", "desc_col": "Transaction Details", "out_col": "Funds Out", "in_col": "Funds In"}
    app.save_mapping("sig-a", "SIMPLII.csv", "Credit Card", split, "%m/%d/%Y", filename="SIMPLII.csv")
    app.save_mapping("sig-b", "SIMPLII (1).csv", "Cash", split, "%m/%d/%Y", filename="SIMPLII (1).csv")

    result = app.sniff(simplii, "SIMPLII.csv")

    assert result["known_source"] is None
    assert result["matched_from"] is None


def test_changed_layout_equivalent_duplicates_still_match(app):
    _save(app, _CHQ, "chequing-activities-2026-11-02.csv", "Secondary Checking", _CHQ_MAPPING)
    app.save_mapping("older-sig", "chequing-activities-2026-11-06.csv", "Secondary Checking", _CHQ_MAPPING,
                     "%Y-%m-%d", filename="chequing-activities-2026-11-06.csv")

    result = app.sniff(_CHQ.replace(",tags", ",tags,extra"), "chequing-activities-2026-11-22.csv")

    assert result["known_source"]["default_account"] == "Secondary Checking"


def test_changed_layout_missing_mapped_column_is_not_matched(app):
    _save(app, _CC_OLD, "credit-card-activities-2026-11-01.csv", "Credit Card", _CC_MAPPING)

    result = app.sniff(_CC_NEW.replace("merchant", "payee"), "credit-card-activities-2026-11-22.csv")

    assert result["known_source"] is None


def test_registering_matched_layout_makes_next_sniff_exact(app):
    _save(app, _CC_OLD, "credit-card-activities-2026-11-01.csv", "Credit Card", _CC_MAPPING)
    first = app.sniff(_CC_NEW, "credit-card-activities-2026-11-22.csv")
    src = first["known_source"]
    app.save_mapping(first["header_signature"], src["label"], src["default_account"], src["mapping"],
                     src["date_format"], headers=first["headers"], filename="credit-card-activities-2026-11-22.csv")

    again = app.sniff(_CC_NEW, "credit-card-activities-2026-11-23.csv")
    assert again["matched_from"] is None
    assert again["known_source"]["header_signature"] == first["header_signature"]
    assert app.import_csv(_CC_NEW, header_signature=first["header_signature"])["new"] == 1


def test_store_migrates_old_sources_table(tmp_path):
    import sqlite3

    from journal_entry.store import Store

    db = tmp_path / "old.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE sources (header_signature TEXT PRIMARY KEY, label TEXT NOT NULL,"
                 " default_account TEXT NOT NULL, mapping TEXT NOT NULL, date_format TEXT NOT NULL)")
    conn.execute("INSERT INTO sources VALUES ('s1', 'chequing-activities-2026-11-06.csv', 'Cash', ?, '%Y-%m-%d')",
                 (json.dumps(_CHQ_MAPPING),))
    conn.commit()
    conn.close()

    with Store(db) as store:
        source = store.get_source("s1")
    assert source["filename_stem"] == "chequing-activities"
    assert source["headers"] is None
