"""Time NOFACE's slow paths on synthetic data, never on real workbooks.

Builds a large copy of the example budget workbook in a temp folder, then
times what the hub does with it:

- the Report payload and the Budget-plan source, each built cold;
- one Journal post followed by the next Report and Budget-plan views;
- reading one Journal row back (the Journal tab's edit path);
- the Report drill-down queries a figure opens, and whether each one's
  total matches its figure;
- a Portfolio price lookup when the cached closes are some days old.

It also counts full openpyxl workbook parses per step and, for the price
lookup, how many days of history were requested from the provider. The
provider is a stand-in that records requests, so no network is used.

Run from ``app/``::

    uv run python scripts/bench.py                # 5,000 Journal rows
    uv run python scripts/bench.py --rows 20000 --repeat 5 --json
"""
from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import statistics
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator

APP = Path(__file__).resolve().parents[1]
EXAMPLE_BUDGET = APP / "examples" / "Personal Budget Template.xlsx"

# (debit, credit, typical amount, note) drawn from the example Ledger, so
# every synthetic row posts against accounts the workbook already knows.
_ROW_PATTERNS = (
    ("Primary Checking", "Salary", 3000.0, "Pay"),
    ("Rent", "Primary Checking", 1000.0, "Rent"),
    ("Food", "Credit Card", 85.0, "Groceries"),
    ("Utilities", "Credit Card", 60.0, "Hydro"),
    ("Credit Card", "Primary Checking", 145.0, "Card payment"),
    ("Savings Account", "Primary Checking", 300.0, "Savings"),
)


def _ensure_src_on_path() -> None:
    src = str(APP / "src")
    if src not in sys.path:
        sys.path.insert(0, src)


def build_workbook(folder: Path, rows: int) -> Path:
    """Copy the example budget workbook and append ``rows`` Journal rows.

    Rows go in through the hub's own appender, so the file keeps the shape
    Excel saves (shared strings, styles) that the appender expects.
    """
    from journal_entry.xlsx_append import JournalLine, append_journal_rows

    target = folder / "bench-budget.xlsx"
    shutil.copy2(EXAMPLE_BUDGET, target)
    start = date(2015, 1, 1)
    lines = []
    for i in range(rows):
        debit, credit, amount, note = _ROW_PATTERNS[i % len(_ROW_PATTERNS)]
        lines.append(JournalLine(
            start + timedelta(days=i // 3), debit, credit,
            [round(amount * (0.8 + (i % 7) / 15), 2)], note,
        ))
    if lines:
        append_journal_rows(target, lines, backup_dir=folder / "build-backups")
        shutil.rmtree(folder / "build-backups", ignore_errors=True)
    return target


@contextlib.contextmanager
def count_parses() -> Iterator[dict[str, int]]:
    """Count calls to openpyxl.load_workbook made through any loaded module."""
    import openpyxl

    original = openpyxl.load_workbook
    counter = {"parses": 0}

    def counting(*args: Any, **kwargs: Any) -> Any:
        counter["parses"] += 1
        return original(*args, **kwargs)

    patched = []
    for module in list(sys.modules.values()):
        if getattr(module, "load_workbook", None) is original:
            module.load_workbook = counting
            patched.append(module)
    try:
        yield counter
    finally:
        for module in patched:
            module.load_workbook = original


def _time(fn: Callable[[], Any], repeat: int) -> tuple[float, int]:
    """Median seconds over ``repeat`` runs and the parse count of one run."""
    durations, parses = [], 0
    for _ in range(repeat):
        with count_parses() as counter:
            started = time.perf_counter()
            fn()
            durations.append(time.perf_counter() - started)
        parses = counter["parses"]
    return statistics.median(durations), parses


def bench_budget(workbook: Path, repeat: int) -> list[dict[str, Any]]:
    from finance_hub.budget_api import BudgetPayloadCache
    from finance_hub.budget_plan_api import BudgetPlanSourceCache
    from journal_entry import xlsx_read
    from journal_entry.xlsx_append import JournalLine, append_journal_rows

    results = []

    def forget_shared_reads() -> None:
        """Make "cold" mean cold even where readers share one parse."""
        try:
            from budget_dashboard.snapshot import invalidate_snapshot
        except ImportError:
            return
        invalidate_snapshot()

    def report_cold() -> None:
        forget_shared_reads()
        BudgetPayloadCache(workbook).get()

    def plan_cold() -> None:
        forget_shared_reads()
        BudgetPlanSourceCache(workbook).get()

    seconds, parses = _time(report_cold, repeat)
    results.append({"step": "Report payload, cold", "seconds": seconds, "parses": parses})
    seconds, parses = _time(plan_cold, repeat)
    results.append({"step": "Budget-plan source, cold", "seconds": seconds, "parses": parses})

    # A long-lived hub: both caches warm, then a post, then both views again.
    report_cache = BudgetPayloadCache(workbook)
    plan_cache = BudgetPlanSourceCache(workbook)
    report_cache.get()
    plan_cache.get()
    backups = workbook.parent / "backups"

    def post_then_views() -> None:
        append_journal_rows(
            workbook,
            [JournalLine(date(2026, 12, 1), "Food", "Credit Card", [12.34], "Bench post")],
            backup_dir=backups,
        )
        report_cache.invalidate()
        plan_cache.invalidate()
        report_cache.get()
        plan_cache.get()

    seconds, parses = _time(post_then_views, repeat)
    results.append({"step": "Journal post, then Report and Budget views", "seconds": seconds, "parses": parses})
    shutil.rmtree(backups, ignore_errors=True)

    def read_one_row() -> None:
        xlsx_read.read_journal_rows(workbook, 3, 3)

    seconds, parses = _time(read_one_row, repeat)
    results.append({"step": "Read one Journal row", "seconds": seconds, "parses": parses})
    return results


# The figure on the Report card each drill-down kind must add up to.
DRILL_FIELDS = {
    "income": "income",
    "expense": "spending",
    "investment": "investment_income",
    "operating": "surplus",
}


def drill_mismatches(cache) -> list[str]:  # noqa: ANN001 - BudgetPayloadCache
    """Every month and drill-down kind whose rows don't add up to the card."""
    import calendar

    payload = cache.get()
    wrong = []
    for key in payload["periods"]:
        year, month = map(int, key.split("-"))
        end = f"{key}-{calendar.monthrange(year, month)[1]:02d}"
        for kind, field in DRILL_FIELDS.items():
            got = cache.query_transactions(start=f"{key}-01", end=end, kind=kind, limit=1)
            want = payload["monthly"][key][field]
            if abs(got["total_impact"] - want) > 0.005:
                wrong.append(f"{key} {kind}: rows {got['total_impact']:.2f}, card {want:.2f}")
    return wrong


def bench_drilldowns(workbook: Path, repeat: int) -> list[dict[str, Any]]:
    """Time the queries Report's figures open, on a warm payload cache."""
    from finance_hub.budget_api import BudgetPayloadCache

    cache = BudgetPayloadCache(workbook)
    payload = cache.get()
    last = payload["latest_period"]
    year = last[:4]
    cases = (
        ("Drill-down: one month's spending", {"start": f"{last}-01", "end": f"{last}-28", "kind": "expense"}),
        ("Drill-down: year-to-date surplus", {"start": f"{year}-01-01", "end": f"{last}-28", "kind": "operating"}),
        ("Drill-down: one account, all years", {"end": f"{last}-28", "account": "Primary Checking"}),
    )
    results = []
    for step, kwargs in cases:
        seconds, parses = _time(lambda kwargs=kwargs: cache.query_transactions(limit=100, **kwargs), repeat)
        results.append({"step": step, "seconds": seconds, "parses": parses})
    results.append({"step": "Drill-down totals that don't match the card",
                    "seconds": 0.0, "parses": 0, "mismatches": len(drill_mismatches(cache))})
    return results


def _bench_closes(index):  # noqa: ANN001, ANN202
    """The same close for a given day on every call, like a real provider."""
    import pandas as pd

    return pd.Series([10 + (ts.toordinal() % 97) / 10 for ts in index], index=index, dtype=float)


class _RecordingYahoo:
    """Stands in for the yfinance module: records each download's range."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, date, date]] = []

    def download(self, tickers, start, end, **_kwargs):  # noqa: ANN001
        import pandas as pd

        tickers = [tickers] if isinstance(tickers, str) else list(tickers)
        start_d = pd.Timestamp(start).date()
        end_d = pd.Timestamp(end).date()
        for ticker in tickers:
            self.requests.append((ticker, start_d, end_d))
        index = pd.bdate_range(start_d, end_d - timedelta(days=1))
        frames = {(ticker, "Close"): _bench_closes(index) for ticker in tickers}
        return pd.DataFrame(frames)

    def Ticker(self, _ticker):  # noqa: N802 - mirrors yfinance
        class _T:
            info = {"currency": "CAD", "quoteType": "ETF"}
        return _T()


def bench_prices(folder: Path, stale_days: int, tickers: int, years: int) -> dict[str, Any]:
    """Seed the price cache up to ``stale_days`` ago, then ask for today."""
    import pandas as pd

    from portfolio_tracker.data.cache import Cache
    from portfolio_tracker.data.yahoo import YahooDataSource

    cache = Cache(folder / "bench-prices.sqlite")
    end = date(2026, 12, 24)
    start = end - timedelta(days=365 * years)
    names = [f"BENCH{i}.TO" for i in range(tickers)]
    seeded = pd.bdate_range(start, end - timedelta(days=stale_days))
    for name in names:
        cache.put_prices(name, _bench_closes(seeded), currency="CAD", provider="yahoo_close")

    source = YahooDataSource.__new__(YahooDataSource)
    source.cache = cache
    source.classification_ttl_days = 7
    recorder = _RecordingYahoo()
    source._yf = recorder
    source.prefetch_classifications = lambda _tickers, workers=8: None
    source._get_currency = lambda _ticker: "CAD"

    started = time.perf_counter()
    source.get_prices(names, start, end)
    seconds = time.perf_counter() - started
    cache.close()
    days = sum((stop - begin).days for _t, begin, stop in recorder.requests)
    return {
        "step": f"Prices for {tickers} tickers, cache {stale_days} days old",
        "seconds": seconds,
        "provider_requests": len(recorder.requests),
        "days_requested": days,
    }


def run(rows: int, repeat: int, stale_days: int, tickers: int, years: int) -> dict[str, Any]:
    _ensure_src_on_path()
    with tempfile.TemporaryDirectory(prefix="noface-bench-") as tmp:
        folder = Path(tmp)
        started = time.perf_counter()
        workbook = build_workbook(folder, rows)
        built = time.perf_counter() - started
        return {
            "rows": rows,
            "repeat": repeat,
            "workbook_build_seconds": built,
            "budget": bench_budget(workbook, repeat),
            "drilldowns": bench_drilldowns(workbook, repeat),
            "prices": bench_prices(folder, stale_days, tickers, years),
        }


def _print_table(report: dict[str, Any]) -> None:
    print(f"Synthetic Journal rows: {report['rows']:,} (median of {report['repeat']} runs)")
    print(f"{'Step':<46}{'Seconds':>10}{'Parses':>8}")
    for row in report["budget"]:
        print(f"{row['step']:<46}{row['seconds']:>10.3f}{row['parses']:>8}")
    for row in report["drilldowns"]:
        if "mismatches" in row:
            print(f"{row['step']:<46}{row['mismatches']:>18}")
        else:
            print(f"{row['step']:<46}{row['seconds']:>10.4f}{row['parses']:>8}")
    prices = report["prices"]
    print(
        f"{prices['step']}: {prices['seconds']:.3f}s, "
        f"{prices['provider_requests']} provider requests, "
        f"{prices['days_requested']:,} days of history requested"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=5000, help="synthetic Journal rows (default 5000)")
    parser.add_argument("--repeat", type=int, default=3, help="runs per step; the median is shown")
    parser.add_argument("--stale-days", type=int, default=5, help="age of the newest cached close")
    parser.add_argument("--tickers", type=int, default=20, help="tickers in the price lookup")
    parser.add_argument("--years", type=int, default=10, help="years of price history")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args(argv)
    report = run(args.rows, args.repeat, args.stale_days, args.tickers, args.years)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_table(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
