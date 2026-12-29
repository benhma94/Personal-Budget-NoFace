"""The shared workbook read behind the Report, Budget-plan, Ledger and
month-close readers: one openpyxl parse per version of the file."""
from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import openpyxl
import pytest

from budget_dashboard import snapshot as snapshot_module
from budget_dashboard.snapshot import SheetSnapshot, invalidate_snapshot, load_snapshot

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "Personal Budget Template.xlsx"


@pytest.fixture
def workbook(tmp_path):
    target = tmp_path / "budget.xlsx"
    shutil.copy2(EXAMPLE, target)
    invalidate_snapshot()
    yield target
    invalidate_snapshot()


@pytest.fixture
def parses(monkeypatch):
    counter = {"n": 0}
    original = openpyxl.load_workbook

    def counting(*args, **kwargs):
        counter["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(snapshot_module, "load_workbook", counting)
    return counter


def test_one_parse_per_version_of_the_file(workbook, parses):
    first = load_snapshot(workbook)
    assert load_snapshot(workbook) is first
    assert parses["n"] == 1
    assert first.sheetnames == ["Journal", "Budget", "Ledger"]

    workbook.write_bytes(workbook.read_bytes() + b"")  # same bytes, new mtime
    invalidate_snapshot(workbook)
    load_snapshot(workbook)
    assert parses["n"] == 2


def test_a_changed_file_is_read_again(workbook, parses):
    from journal_entry.xlsx_append import JournalLine, append_journal_rows

    before = list(load_snapshot(workbook)["Journal"].iter_rows(min_row=3))
    append_journal_rows(
        workbook, [JournalLine(date(2026, 3, 1), "Food", "Credit Card", [9.5], "Snack")],
        backup_dir=workbook.parent / "backups",
    )
    after = list(load_snapshot(workbook)["Journal"].iter_rows(min_row=3))
    assert len(after) == len(before) + 1
    assert after[-1][1:5] == ("Food", "Credit Card", 9.5, "Snack")


def test_sheet_snapshot_slices_and_pads_like_openpyxl():
    sheet = SheetSnapshot([("a", 1, 2), ("b",), ("c", 3, 4)])
    assert list(sheet.iter_rows(min_row=2)) == [("b",), ("c", 3, 4)]
    assert list(sheet.iter_rows(max_col=2)) == [("a", 1), ("b", None), ("c", 3)]
    assert list(sheet.iter_rows(min_row=1, max_row=1, min_col=2, max_col=3)) == [(1, 2)]
    assert list(sheet.iter_rows(min_row=9)) == []
    with pytest.raises(ValueError):
        list(sheet.iter_rows(values_only=False))


def test_journal_post_then_both_views_parses_the_workbook_twice(workbook, monkeypatch):
    """Was four: the account check, the post-write check, the Report payload
    and the Budget-plan source each parsed the file. Now only the post-write
    check and one shared read of the new file do."""
    from finance_hub.budget_api import BudgetPayloadCache
    from finance_hub.budget_plan_api import BudgetPlanSourceCache
    from journal_entry.xlsx_append import JournalLine, append_journal_rows

    report, plan = BudgetPayloadCache(workbook), BudgetPlanSourceCache(workbook)
    report.get()
    plan.get()

    counter = {"n": 0}
    original = openpyxl.load_workbook

    def counting(*args, **kwargs):
        counter["n"] += 1
        return original(*args, **kwargs)

    import journal_entry.xlsx_append as xlsx_append

    monkeypatch.setattr(snapshot_module, "load_workbook", counting)
    monkeypatch.setattr(xlsx_append, "load_workbook", counting)

    append_journal_rows(
        workbook, [JournalLine(date(2026, 3, 2), "Food", "Credit Card", [4.25], "Tea")],
        backup_dir=workbook.parent / "backups",
    )
    report.invalidate()
    plan.invalidate()
    payload = report.get()
    plan.get()

    assert counter["n"] == 2
    assert any(tx["note"] == "Tea" for tx in report.transactions())
    assert payload
