"""In-process application façade.

Wires store + csv_import + rules + transfers + aggregate + xlsx_append +
accounts together behind one object. `server.py` is a thin HTTP adapter over
this class; tests exercise `JournalApp` directly without needing a running
server.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import uuid
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from budget_dashboard import profile as profile_mod
from budget_dashboard.workbook import register_account

from . import categorizer
from . import csv_import
from . import rules as rules_mod
from . import transfers as transfers_mod
from . import xlsx_read
from .accounts import account_kind, read_ledger_accounts
from .aggregate import build_posting_lines
from .month_close import build_preview as build_month_close_preview
from .month_close import remove_adjustment as remove_month_close_adjustment
from .month_close import stage_adjustments
from .store import Store
from .xlsx_append import JournalLine, append_journal_rows, append_ledger_account
from .xlsx_append import update_journal_row as _write_updated_row

# Journal rows 1-2 are headers; data starts at row 3 (as budget_dashboard reads it).
_FIRST_JOURNAL_ROW = 3


class RowConflictError(RuntimeError):
    """Raised when a posted row's current values don't match what the
    caller last saw, so the edit is refused rather than silently clobbering
    a concurrent change (e.g. a hand-edit made directly in Excel)."""


class JournalApp:
    def __init__(self, workbook_path: str | Path, store: Store):
        self.workbook_path = Path(workbook_path)
        self.store = store

    @classmethod
    def create(cls, workbook_path: str | Path, db_path: str | Path) -> "JournalApp":
        store = Store(db_path)
        rules_mod.seed_rules(store)
        return cls(workbook_path, store)

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------
    # accounts
    # ------------------------------------------------------------------

    def accounts(self) -> dict[str, Any]:
        names = read_ledger_accounts(self.workbook_path)
        return {"accounts": names, "kinds": {name: account_kind(name) for name in names}}

    def add_account(self, name: Any, kind: Any, opening_balance: Any = 0) -> dict[str, Any]:
        """Add an asset or liability account: a new Ledger row (name + opening
        balance) plus its entry in the local profile, which decides how the
        Report and Budget tabs treat it. The workbook is restored if the
        profile can't be updated, so the two never disagree."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("Account name is required")
        if kind not in ("asset", "liability"):
            raise ValueError("Account type must be asset or liability")
        try:
            balance = float(opening_balance if opening_balance not in (None, "") else 0)
        except (TypeError, ValueError):
            raise ValueError("Opening balance must be a number") from None
        if not math.isfinite(balance):
            raise ValueError("Opening balance must be a number")
        # Check the profile first so a name clash fails before the workbook is touched.
        taken = {
            n.casefold()
            for field in ("income_categories", "expense_categories", "asset_accounts", "liability_accounts")
            for n in profile_mod.PROFILE[field]
        }
        if name.casefold() in taken:
            raise ValueError(f"{name!r} is already an account or category")

        backup_path = append_ledger_account(self.workbook_path, name, balance)
        try:
            profile_mod.add_account(name, kind)
        except Exception:
            shutil.copy2(backup_path, self.workbook_path)
            raise
        register_account(name)
        return self.accounts()

    # ------------------------------------------------------------------
    # import
    # ------------------------------------------------------------------

    def sniff(self, text: str, filename: str | None = None) -> dict[str, Any]:
        """Identify a CSV's layout: headers, signature, remembered mapping
        (if any), and a best-effort date column/format guess for brand-new
        layouts (skipped once a mapping is already known).

        When the exact header signature is unknown, a saved layout that still
        fits (see `_match_changed_layout`) is returned as `known_source` with
        `matched_from` set to its old signature, so the caller can register
        the new signature against it."""
        headers = csv_import.sniff_headers(text)
        signature = csv_import.header_signature(headers) if headers else None
        source = self.store.get_source(signature) if signature else None
        matched_from = None
        if headers and not source:
            source = self._match_changed_layout(headers, csv_import.filename_stem(filename))
            if source:
                matched_from = source["header_signature"]
        guessed_date_col = None
        guessed_date_format = None
        if headers and not source:
            guessed_date_col = csv_import.guess_date_column(headers)
            if guessed_date_col:
                guessed_date_format = csv_import.guess_date_format(text, guessed_date_col)
        return {
            "headers": headers,
            "header_signature": signature,
            "known_source": source,
            "matched_from": matched_from,
            "guessed_date_col": guessed_date_col,
            "guessed_date_format": guessed_date_format,
        }

    # Header overlap (Jaccard) needed to accept a changed layout whose
    # filename family does not match.
    _MIN_HEADER_OVERLAP = 0.6

    def _match_changed_layout(self, headers: list[str], stem: str | None) -> dict[str, Any] | None:
        """A saved layout that still fits `headers` after the bank changed
        its columns, or None if no single layout clearly does.

        A candidate must have every column its mapping uses. Candidates are
        ranked by (filename family matches, header overlap); the winner needs
        a filename match or enough overlap, and must not tie with a candidate
        that would import differently (another account or mapping). Filename
        alone is not enough: e.g. two Simplii accounts both export SIMPLII.csv.
        """
        header_set = set(headers)
        scored = []
        for source in self.store.list_sources():
            if not csv_import.mapping_columns(source["mapping"]) <= header_set:
                continue
            stem_match = bool(stem) and source.get("filename_stem") == stem
            stored = set(source.get("headers") or [])
            overlap = len(stored & header_set) / len(stored | header_set) if stored else 0.0
            if stem_match or overlap >= self._MIN_HEADER_OVERLAP:
                scored.append(((stem_match, overlap), source))
        if not scored:
            return None
        best_score = max(score for score, _ in scored)
        best = [source for score, source in scored if score == best_score]
        effect = {
            (s["default_account"], json.dumps(s["mapping"], sort_keys=True), s["date_format"])
            for s in best
        }
        return best[0] if len(effect) == 1 else None

    def preview_dates(self, text: str, date_col: str, date_format: str, sample_size: int = 5) -> dict[str, Any]:
        """Show how `date_format` parses a few real values from `date_col`,
        so the mapping form can give live feedback instead of failing silently
        at import time."""
        samples = csv_import.sample_column_values(text, date_col, sample_size)
        return {"samples": csv_import.preview_date_parses(samples, date_format)}

    def save_mapping(
        self,
        header_signature: str,
        label: str,
        default_account: str,
        mapping: dict[str, Any],
        date_format: str,
        headers: list[str] | None = None,
        filename: str | None = None,
    ) -> None:
        # Validate the mapping shape early so a bad UI payload fails loudly, not on next import.
        csv_import.ColumnMapping(**mapping)
        self.store.save_source(
            header_signature, label, default_account, mapping, date_format,
            headers=headers, filename_stem=csv_import.filename_stem(filename),
        )

    def import_csv(
        self,
        text: str,
        *,
        header_signature: str | None = None,
        account: str | None = None,
        mapping: dict[str, Any] | None = None,
        date_format: str | None = None,
    ) -> dict[str, Any]:
        """Parse and store new rows from `text`; already-seen rows are skipped."""
        if header_signature:
            source = self.store.get_source(header_signature)
            if source:
                account = account or source["default_account"]
                mapping = mapping or source["mapping"]
                date_format = date_format or source["date_format"]
        if not (account and mapping and date_format):
            raise ValueError("no known column mapping for this file; provide one")

        col_mapping = csv_import.ColumnMapping(**mapping)
        parsed = csv_import.parse_csv(text, account, col_mapping, date_format, known_fingerprints=set())
        known = self.store.known_fingerprints(row.fingerprint for row in parsed)

        now = datetime.now().isoformat(timespec="seconds")
        to_insert = []
        rows_out = []
        for row in parsed:
            duplicate = row.fingerprint in known
            rows_out.append({**asdict(row), "duplicate": duplicate})
            if not duplicate:
                to_insert.append(
                    dict(
                        fingerprint=row.fingerprint, account=row.account, txn_date=row.txn_date,
                        description=row.description, amount=row.amount, category=None, note=None,
                        status="new", transfer_peer=None, batch_id=None, imported_at=now,
                    )
                )
        inserted = self.store.insert_transactions(to_insert)
        self._apply_suggestions([row["fingerprint"] for row in to_insert])
        return {
            "read": len(parsed),
            "new": inserted,
            "duplicate": len(parsed) - inserted,
            "rows": rows_out,
        }

    def _apply_suggestions(self, fingerprints: list[str]) -> None:
        """Guess categories for newly imported rows (and refresh the rest of
        the queue, which may have learned something since)."""
        if fingerprints:
            self.refresh_suggestions()

    def refresh_suggestions(self) -> dict[str, Any]:
        """Re-guess every imported row still awaiting review.

        Status stays 'new': a guess is not a confirmation. Each guess carries
        a confidence and a short reason; the UI shows both, and the review
        queue can accept every guess above a confidence bar in one step
        (`accept_suggestions`). Training reads only this machine's SQLite.
        """
        rows = self.store.list_transactions()
        model = categorizer.Categorizer.train(categorizer.training_rows(rows))
        all_rules = self.store.list_rules()
        updates = []
        guessed = 0
        for tx in rows:
            if tx["status"] != "new" or tx.get("origin", "csv") != "csv":
                continue
            guess = model.predict(
                tx["description"], tx["amount"], tx["account"], tx["txn_date"], all_rules
            )
            if guess is None:
                updates.append(dict(fingerprint=tx["fingerprint"], category=None, note=None,
                                    confidence=None, suggest_source=None, suggest_reason=None))
                continue
            guessed += 1
            updates.append(dict(
                fingerprint=tx["fingerprint"], category=guess.category, note=guess.note,
                confidence=guess.confidence, suggest_source=guess.source,
                suggest_reason=guess.reason,
            ))
        self.store.set_suggestions(updates)
        return {"queued": len(updates), "guessed": guessed, "trained_on": model.size}

    def candidates(self, fingerprint: str, limit: int = 9) -> dict[str, Any]:
        """Categories to pick from for one row in keyboard review, best first
        (see `Categorizer.ranked`). The first is the row's current guess when
        it has one. Training reads only this machine's SQLite."""
        if not 1 <= int(limit) <= 9:
            raise ValueError("limit must be between 1 and 9")
        tx = self.store.get_transaction(fingerprint)
        if tx is None:
            raise ValueError("That transaction is no longer in the journal; reload the Review tab")
        rows = self.store.list_transactions()
        model = categorizer.Categorizer.train(categorizer.training_rows(rows))
        ranked = model.ranked(
            tx["description"], tx["amount"], tx["account"], tx["txn_date"],
            self.store.list_rules(), limit=int(limit),
        )
        return {"fingerprint": fingerprint, "candidates": ranked}

    def accept_suggestions(
        self, min_confidence: float, fingerprints: list[str] | None = None
    ) -> dict[str, Any]:
        """Confirm every guess at or above `min_confidence`, optionally only
        among `fingerprints` (the rows the queue is showing). Each row keeps
        its own guessed category and note. Rows reviewed or re-guessed below
        the bar since the page loaded are left alone."""
        if not 0 < min_confidence <= 1:
            raise ValueError("min_confidence must be between 0 and 1")
        wanted = set(fingerprints) if fingerprints is not None else None
        groups: dict[tuple[str, str], list[str]] = {}
        for tx in self.store.list_transactions(status="new"):
            if wanted is not None and tx["fingerprint"] not in wanted:
                continue
            if not tx["category"] or (tx.get("confidence") or 0) < min_confidence:
                continue
            groups.setdefault((tx["category"], tx["note"] or ""), []).append(tx["fingerprint"])
        accepted = 0
        for (category, note), group in groups.items():
            self._confirm(group, category, note, learn=True)
            accepted += len(group)
        if accepted:
            self.refresh_suggestions()
        return {"accepted": accepted}

    def undo_import(self, fingerprints: list[str]) -> dict[str, Any]:
        """Delete rows from a just-completed import, skipping any that have
        already been reviewed (status changed away from 'new').

        Repeated fingerprints are collapsed first: two identical rows in one
        CSV share a fingerprint, and counting them twice would under-report
        `deleted` and invent a phantom `kept`. `dict.fromkeys` preserves order.
        """
        unique = list(dict.fromkeys(fingerprints))
        deleted = self.store.delete_new_transactions(unique)
        return {"deleted": deleted, "kept": len(unique) - deleted}

    # ------------------------------------------------------------------
    # review
    # ------------------------------------------------------------------

    def list_transactions(
        self, *, status: str | list[str] | None = None, account: str | None = None
    ) -> list[dict[str, Any]]:
        return self.store.list_transactions(status=status, account=account)

    def categorize(
        self, fingerprints: list[str], category: str, note: str, *, learn: bool = True
    ) -> None:
        if not fingerprints:
            return
        self._confirm(fingerprints, category, note, learn=learn)
        # Every confirmation is new training data: re-guess the rest of the queue.
        self.refresh_suggestions()

    def _confirm(self, fingerprints: list[str], category: str, note: str, *, learn: bool) -> None:
        self.store.bulk_update(fingerprints, category=category, note=note, status="categorized")
        if learn:
            seen_patterns: set[str] = set()
            for fingerprint in fingerprints:
                tx = self.store.get_transaction(fingerprint)
                if tx is None:
                    continue
                pattern = rules_mod.merchant_pattern(tx["description"])
                if pattern in seen_patterns:
                    continue
                seen_patterns.add(pattern)
                rules_mod.learn(self.store, pattern, category, note)

    def set_status(self, fingerprints: list[str], status: str) -> None:
        self.store.bulk_update(fingerprints, status=status)
        if status == "new":
            self.refresh_suggestions()

    # ------------------------------------------------------------------
    # rules
    # ------------------------------------------------------------------

    def rules(self) -> list[dict[str, Any]]:
        return self.store.list_rules()

    def add_rule(self, pattern: str, category: str, note: str, match_type: str = "contains") -> None:
        # A rule that can't compile would only fail later, on every match.
        if match_type == "regex":
            try:
                re.compile(pattern.strip())
            except re.error as exc:
                raise ValueError(f"That pattern isn't a valid regex: {exc}") from None
        rules_mod.learn(self.store, pattern, category, note, match_type=match_type)
        self.refresh_suggestions()

    def delete_rule(self, rule_id: int) -> None:
        self.store.delete_rule(rule_id)
        self.refresh_suggestions()

    # ------------------------------------------------------------------
    # transfers
    # ------------------------------------------------------------------

    def suggested_transfers(self) -> list[dict[str, Any]]:
        txs = self.store.list_transactions(status=["new", "categorized"])
        matches = transfers_mod.find_matches(txs)
        return [
            {"outgoing": match.outgoing, "incoming": match.incoming, "amount": match.amount}
            for match in matches
        ]

    def confirm_transfer(self, outgoing_fingerprint: str, incoming_fingerprint: str, note: str) -> None:
        self.store.update_transaction(
            outgoing_fingerprint, status="transfer", transfer_peer=incoming_fingerprint, note=note
        )
        self.store.update_transaction(
            incoming_fingerprint, status="transfer", transfer_peer=outgoing_fingerprint, note=note
        )

    def unlink_transfer(self, fingerprint: str) -> None:
        tx = self.store.get_transaction(fingerprint)
        if not tx or tx["status"] != "transfer":
            return
        peer_fingerprint = tx["transfer_peer"]
        self.store.update_transaction(fingerprint, status="new", transfer_peer=None)
        if peer_fingerprint:
            self.store.update_transaction(peer_fingerprint, status="new", transfer_peer=None)
        self.refresh_suggestions()

    def _confirmed_transfers(self) -> list[dict[str, Any]]:
        rows = self.store.list_transactions(status="transfer")
        by_fingerprint = {row["fingerprint"]: row for row in rows}
        seen: set[str] = set()
        pairs = []
        for row in rows:
            if row["fingerprint"] in seen:
                continue
            peer = by_fingerprint.get(row["transfer_peer"])
            if not peer:
                continue
            seen.add(row["fingerprint"])
            seen.add(peer["fingerprint"])
            outgoing, incoming = (row, peer) if row["amount"] < 0 else (peer, row)
            pairs.append({"outgoing": outgoing, "incoming": incoming, "note": row.get("note") or "Transfer"})
        return pairs

    # ------------------------------------------------------------------
    # month close
    # ------------------------------------------------------------------

    def month_close_preview(
        self,
        month: str,
        portfolio_snapshot: dict[str, Any] | None,
        selection: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return build_month_close_preview(
            self.workbook_path,
            self.store,
            self._confirmed_transfers(),
            month,
            portfolio_snapshot,
            selection,
        )

    def stage_month_close(
        self,
        month: str,
        portfolio_snapshot: dict[str, Any] | None,
        selection: dict[str, Any],
    ) -> dict[str, Any]:
        return stage_adjustments(
            self.workbook_path,
            self.store,
            self._confirmed_transfers(),
            month,
            portfolio_snapshot,
            selection,
        )

    def remove_month_close(
        self, month: str, portfolio_snapshot: dict[str, Any] | None, kind: str
    ) -> dict[str, Any]:
        return remove_month_close_adjustment(
            self.workbook_path,
            self.store,
            self._confirmed_transfers(),
            month,
            portfolio_snapshot,
            kind,
        )

    # ------------------------------------------------------------------
    # post
    # ------------------------------------------------------------------

    def _validate_month_close_posting_date(self, posting_date: date) -> None:
        close_rows = self.store.list_month_close_transactions(
            statuses=["categorized"]
        )
        mismatched = [
            row for row in close_rows if row.get("txn_date") != posting_date.isoformat()
        ]
        if mismatched:
            required = ", ".join(sorted({row["txn_date"] for row in mismatched}))
            raise ValueError(
                f"staged month-close adjustments must be posted on {required}"
            )

    def _build_lines(self, posting_date: date) -> tuple[list, list[dict[str, Any]], list[dict[str, Any]]]:
        self._validate_month_close_posting_date(posting_date)
        categorized = self.store.list_transactions(status="categorized")
        confirmed_transfers = self._confirmed_transfers()
        lines, skipped = build_posting_lines(categorized, confirmed_transfers, posting_date)
        return lines, skipped, confirmed_transfers

    def post_preview(self, posting_date: date) -> dict[str, Any]:
        lines, skipped, _ = self._build_lines(posting_date)
        return {"lines": [_line_summary(line) for line in lines], "skipped": skipped}

    def post(self, posting_date: date) -> dict[str, Any]:
        lines, skipped, confirmed_transfers = self._build_lines(posting_date)
        if not lines:
            raise ValueError("nothing to post")

        result = append_journal_rows(self.workbook_path, lines)

        batch_id = uuid.uuid4().hex[:12]
        now = datetime.now().isoformat(timespec="seconds")
        skipped_fingerprints = {row["fingerprint"] for row in skipped}
        categorized_fingerprints = [
            row["fingerprint"]
            for row in self.store.list_transactions(status="categorized")
            if row["fingerprint"] not in skipped_fingerprints
        ]
        transfer_fingerprints = [
            row["fingerprint"]
            for pair in confirmed_transfers
            for row in (pair["outgoing"], pair["incoming"])
        ]
        self.store.bulk_update(
            categorized_fingerprints + transfer_fingerprints, status="posted", batch_id=batch_id
        )
        self.store.record_batch(
            batch_id, posting_date.isoformat(), now, result.first_row, result.last_row,
            str(result.backup_path), len(lines),
        )
        return {
            "batch_id": batch_id,
            "first_row": result.first_row,
            "last_row": result.last_row,
            "backup_path": str(result.backup_path),
            "line_count": len(lines),
            "skipped": skipped,
        }

    def post_manual(self, lines: list[dict[str, Any]]) -> dict[str, Any]:
        """Write hand-typed Journal lines straight to the workbook, each on
        its own date, bypassing the import queue. Recorded as a batch so the
        rows show under Recent batches and stay editable there."""
        if not lines:
            raise ValueError("add at least one line")
        journal_lines = []
        for number, raw in enumerate(lines, start=1):
            debit = str(raw["debit"] or "").strip()
            credit = str(raw["credit"] or "").strip()
            note = str(raw.get("note") or "").strip()
            try:
                amount = float(raw["amount"])
            except (TypeError, ValueError):
                raise ValueError(f"line {number}: amount must be a number") from None
            if not debit or not credit:
                raise ValueError(f"line {number}: choose both a debit and a credit account")
            if debit == credit:
                raise ValueError(f"line {number}: debit and credit must be different accounts")
            if not math.isfinite(amount) or amount <= 0:
                raise ValueError(f"line {number}: amount must be greater than zero")
            # A blank note reads back as None, which would fail verification.
            if not note:
                raise ValueError(f"line {number}: a note is required")
            journal_lines.append(JournalLine(raw["posting_date"], debit, credit, [amount], note))

        result = append_journal_rows(self.workbook_path, journal_lines)

        batch_id = uuid.uuid4().hex[:12]
        now = datetime.now().isoformat(timespec="seconds")
        posting_date = min(line.posting_date for line in journal_lines)
        self.store.record_batch(
            batch_id, posting_date.isoformat(), now, result.first_row, result.last_row,
            str(result.backup_path), len(journal_lines),
        )
        return {
            "batch_id": batch_id,
            "first_row": result.first_row,
            "last_row": result.last_row,
            "backup_path": str(result.backup_path),
            "line_count": len(journal_lines),
        }

    def batches(self) -> list[dict[str, Any]]:
        return self.store.list_batches()

    def batch_lines(self, batch_id: str) -> list[dict[str, Any]]:
        """Current Journal-sheet contents for one posted batch's row range."""
        batch = self.store.get_batch(batch_id)
        if batch is None:
            raise ValueError(f"unknown batch: {batch_id}")
        return xlsx_read.read_journal_rows(self.workbook_path, batch["first_row"], batch["last_row"])

    def journal_row(self, row_number: int) -> dict[str, Any]:
        """Raw current contents of one Journal data row, for an edit form's
        `expected` values (the Budget payload's rows are normalized)."""
        if row_number < _FIRST_JOURNAL_ROW:
            raise ValueError(f"row {row_number} is a Journal header row")
        rows = xlsx_read.read_journal_rows(self.workbook_path, row_number, row_number)
        if not rows:
            raise ValueError(f"row {row_number} not found in the Journal sheet")
        return rows[0]

    def update_journal_row(
        self, row_number: int, *, posting_date: date, debit: str, credit: str,
        amount: float, note: str, expected: dict[str, Any],
        require_posted: bool = True,
    ) -> dict[str, Any]:
        """Correct one Journal row in place. By default refuses rows this
        app never posted (row_number outside every recorded batch's range);
        `require_posted=False` allows any data row, e.g. one typed directly
        in Excel. Refuses if the row's current values don't match
        `expected` -- e.g. it was hand-edited in Excel since the edit form
        was opened. A zero amount is allowed: it is how a posted row is
        "deleted" without removing it, which would shift every later row
        and break the recorded batch ranges.
        """
        if row_number < _FIRST_JOURNAL_ROW:
            raise ValueError(f"row {row_number} is a Journal header row")
        if require_posted and not any(
            batch["first_row"] <= row_number <= batch["last_row"]
            for batch in self.store.list_batches()
        ):
            raise ValueError(f"row {row_number} was not posted by this app")

        current = xlsx_read.read_journal_rows(self.workbook_path, row_number, row_number)
        if not current:
            raise ValueError(f"row {row_number} not found in the Journal sheet")
        actual = current[0]
        amount_matches = (
            actual["amount"] is not None
            and expected.get("amount") is not None
            and abs(actual["amount"] - expected["amount"]) < 1e-9
        )
        fields_match = (
            amount_matches
            and actual["posting_date"] == expected.get("posting_date")
            and actual["debit"] == expected.get("debit")
            and actual["credit"] == expected.get("credit")
            and actual["note"] == expected.get("note")
        )
        if not fields_match:
            raise RowConflictError(
                "this row has changed since it was loaded — reopen it to see the current values"
            )

        line = JournalLine(posting_date, debit, credit, [amount], note)
        backup_path = _write_updated_row(self.workbook_path, row_number, line)
        return {"row_number": row_number, "backup_path": str(backup_path)}


def _line_summary(line: Any) -> dict[str, Any]:
    return {
        "posting_date": line.posting_date.isoformat(),
        "debit": line.debit,
        "credit": line.credit,
        "components": list(line.components),
        "amount": line.amount,
        "note": line.note,
    }
