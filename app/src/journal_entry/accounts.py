"""Account/category names for the journal-entry UI, read from Ledger!A:A.

Reuses the category/account constants budget_dashboard already maintains
rather than defining a second copy of the chart of accounts.
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from budget_dashboard.workbook import (
    ASSET_ACCOUNTS,
    EXPENSE_CATEGORIES,
    INCOME_CATEGORIES,
    LIABILITY_ACCOUNTS,
)

def read_ledger_accounts(workbook_path: str | Path) -> list[str]:
    """Every name in Ledger!A:A, in sheet order. Drives Debit/Credit dropdowns."""
    wb = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        ledger = wb["Ledger"]
        return [
            str(row[0]).strip()
            for row in ledger.iter_rows(min_row=3, max_col=1, values_only=True)
            if row[0] not in (None, "")
        ]
    finally:
        wb.close()


def account_kind(name: str) -> str:
    """Classify a Ledger name as 'asset', 'liability', 'income', 'expense', or 'other'."""
    # Checks the profile lists themselves (not frozen copies) so accounts added
    # at runtime by profile.add_account are classified without a restart.
    if name in ASSET_ACCOUNTS:
        return "asset"
    if name in LIABILITY_ACCOUNTS:
        return "liability"
    if name in INCOME_CATEGORIES:
        return "income"
    if name in EXPENSE_CATEGORIES:
        return "expense"
    return "other"


def is_balance_account(name: str) -> bool:
    """True for accounts a bank CSV could plausibly represent (asset or liability)."""
    return name in ASSET_ACCOUNTS or name in LIABILITY_ACCOUNTS
