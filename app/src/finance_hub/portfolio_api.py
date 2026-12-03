"""Background portfolio-pipeline refresh, payload cache access, and the
Journal tab's portfolio-transactions CSV upload.

The portfolio pipeline (portfolio_tracker.cli.main) is slow and needs LSEG
Workspace running, so the hub never runs it automatically. Instead it reads
the last cached payload written by that pipeline (see
portfolio_tracker/cli.py's `_write_payload_cache`) and exposes a background
Refresh action that reruns the pipeline on a worker thread, capturing its
console output as a status log the Portfolio tab can poll and display.
"""
from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


class PortfolioRefreshJob:
    """Tracks the state of a single in-flight (or most recent) pipeline run."""

    def __init__(self, workbook_path: str | Path, payload_path: str | Path):
        self._workbook_path = Path(workbook_path)
        self._payload_path = Path(payload_path)
        self._lock = threading.Lock()
        self._state = "idle"  # idle | running | error
        self._log: list[str] = []
        self._error: str | None = None

    @property
    def workbook_path(self) -> Path:
        return self._workbook_path

    def status(self) -> dict[str, Any]:
        with self._lock:
            state, log, error = self._state, list(self._log), self._error
        cached = read_cache(self._payload_path)
        return {
            "state": state,
            "log": log,
            "error": error,
            "generated_at": cached["generated_at"] if cached else None,
        }

    def start(self, extra_args: list[str] | None = None) -> None:
        with self._lock:
            if self._state == "running":
                raise RuntimeError("a portfolio refresh is already running")
            self._state = "running"
            self._log = []
            self._error = None
        thread = threading.Thread(target=self._run, args=(extra_args or [],), daemon=True)
        thread.start()

    def _run(self, extra_args: list[str]) -> None:
        from portfolio_tracker.cli import main as portfolio_main  # deferred: heavy import

        buffer = io.StringIO()
        argv = [
            "--workbook", str(self._workbook_path),
            "--payload-out", str(self._payload_path),
            *extra_args,
        ]
        try:
            with contextlib.redirect_stdout(buffer):
                code = portfolio_main(argv)
            with self._lock:
                self._log = buffer.getvalue().splitlines()
                if code == 0:
                    self._state = "idle"
                else:
                    self._state = "error"
                    self._error = f"portfolio-tracker exited with status {code}"
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            with self._lock:
                self._log = buffer.getvalue().splitlines()
                self._state = "error"
                self._error = str(exc)


def detect_portfolio_format(headers: list[str]) -> str | None:
    """Name the broker export these CSV headers belong to, or None.

    Wealthsimple is the only format the pipeline reads today. The date
    columns mirror the three generations read_wealthsimple_csv accepts
    (portfolio_tracker/io_csv.py).
    """
    names = {h.strip() for h in headers}
    if {"activity_type", "net_cash_amount"} <= names and names & {
        "transaction_date", "effective_at", "effective_date",
    }:
        return "wealthsimple"
    return None


def preview_portfolio_import(text: str, data_dir: str | Path | None = None) -> dict[str, Any]:
    """Parse an uploaded portfolio CSV and summarise what the pipeline will see.

    With `data_dir`, also count `new_rows`: activities the exports already
    saved there don't contain (the pipeline merges all of them).
    """
    headers = next(csv.reader(io.StringIO(text)), [])
    fmt = detect_portfolio_format(headers)
    if fmt is None:
        raise ValueError(
            "Unrecognised portfolio file — only Wealthsimple activities exports are supported"
        )
    from portfolio_tracker.io_csv import (  # deferred: heavy import
        count_new_rows,
        export_files,
        read_wealthsimple_csv,
    )

    df, warnings = read_wealthsimple_csv(io.StringIO(text))
    dates = df["date"]
    summary = {
        "format": fmt,
        "rows": len(df),
        "first_date": dates.min().date().isoformat() if len(df) else None,
        "last_date": dates.max().date().isoformat() if len(df) else None,
        "by_type": {str(k): int(v) for k, v in df["type"].value_counts().sort_index().items()},
        "skipped": len(warnings),
        "warnings": warnings[:20],
    }
    if data_dir is not None:
        summary["new_rows"] = count_new_rows(export_files(data_dir), io.StringIO(text))
    return summary


def save_portfolio_import(text: str, data_dir: str | Path, today: date | None = None) -> dict[str, Any]:
    """Validate the upload and save it where the pipeline auto-detects it.

    portfolio_tracker.cli._load_transactions merges every
    activities-export-*.csv next to the workbook, skipping activities an
    earlier file already has, so the upload can be a short recent export.
    Nothing is overwritten: a second upload on the same day is saved as
    activities-export-YYYY-MM-DD-2.csv, and so on.
    """
    data_dir = Path(data_dir)
    summary = preview_portfolio_import(text, data_dir)
    day = (today or date.today()).isoformat()
    target = data_dir / f"activities-export-{day}.csv"
    n = 2
    while target.exists():
        target = data_dir / f"activities-export-{day}-{n}.csv"
        n += 1
    tmp = target.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, target)
    return {**summary, "saved_as": target.name}


def list_price_overrides(workbook_path: str | Path) -> dict[str, Any]:
    """Manual CAD prices from the portfolio workbook's PriceOverrides sheet."""
    from portfolio_tracker.io_excel import read_price_overrides  # deferred: heavy import

    overrides = read_price_overrides(workbook_path) if Path(workbook_path).is_file() else {}
    return {"overrides": [
        {"ticker": t, "price": o["price"], "currency": o["currency"], "note": o["note"], "updated": o["updated"]}
        for t, o in sorted(overrides.items())
    ]}


def save_price_overrides(workbook_path: str | Path, rows: Any) -> dict[str, Any]:
    """Validate edited overrides and write them back to the workbook."""
    from portfolio_tracker.io_excel import write_price_overrides  # deferred: heavy import

    if not isinstance(rows, list):
        raise ValueError("overrides must be a list")
    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each override must be an object")
        ticker = str(row.get("ticker") or "").strip()
        if not ticker:
            raise ValueError("every override needs a ticker")
        if ticker in seen:
            raise ValueError(f"{ticker} is listed more than once")
        seen.add(ticker)
        try:
            price = float(row.get("price"))
        except (TypeError, ValueError):
            raise ValueError(f"{ticker}: price must be a number") from None
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"{ticker}: price must be greater than zero")
        note = row.get("note") or ""
        if not isinstance(note, str):
            raise ValueError(f"{ticker}: note must be text")
        clean.append({"ticker": ticker, "price": price, "note": note.strip()})
    if not Path(workbook_path).is_file():
        raise FileNotFoundError(f"Portfolio workbook not found: {workbook_path}")
    try:
        write_price_overrides(workbook_path, clean)
    except PermissionError:
        raise RuntimeError(
            f"Couldn't write {Path(workbook_path).name} - close it in Excel and try again"
        ) from None
    return list_price_overrides(workbook_path)


def read_cache(payload_path: str | Path) -> dict[str, Any] | None:
    """Read the JSON document `{"generated_at": ..., "payload": {...}}`.

    Returns None if the file doesn't exist yet (no pipeline run so far) or is
    unreadable/corrupt (e.g. truncated by a run that died mid-write).
    """
    path = Path(payload_path)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def stale_days(generated_at: str | None) -> float | None:
    if not generated_at:
        return None
    generated = datetime.fromisoformat(generated_at)
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    return (now - generated).total_seconds() / 86400
