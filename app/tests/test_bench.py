"""Smoke test for scripts/bench.py, so the benchmark keeps running as the
code under it changes. It uses a tiny synthetic workbook and no network."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "bench.py"
_SPEC = importlib.util.spec_from_file_location("noface_bench", _PATH)
bench = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bench)


def test_bench_runs_on_a_small_synthetic_workbook():
    report = bench.run(rows=30, repeat=1, stale_days=5, tickers=2, years=1)

    steps = {row["step"]: row for row in report["budget"]}
    assert set(steps) == {
        "Report payload, cold",
        "Budget-plan source, cold",
        "Journal post, then Report and Budget views",
        "Read one Journal row",
    }
    assert all(row["seconds"] >= 0 for row in steps.values())
    assert steps["Report payload, cold"]["parses"] >= 1
    drills = {row["step"]: row for row in report["drilldowns"]}
    assert drills["Drill-down totals that don't match the card"]["mismatches"] == 0
    assert all(row["parses"] == 0 for row in drills.values())
    assert report["prices"]["provider_requests"] >= 0
    assert report["prices"]["days_requested"] >= 0


def test_bench_main_prints_a_table(capsys):
    assert bench.main(["--rows", "10", "--repeat", "1", "--tickers", "1", "--years", "1"]) == 0
    assert "Synthetic Journal rows: 10" in capsys.readouterr().out


def test_every_report_drill_down_adds_up_to_its_card(tmp_path):
    """Each month's income, spending, investment and surplus rows tie to the card."""
    bench._ensure_src_on_path()
    from finance_hub.budget_api import BudgetPayloadCache

    workbook = bench.build_workbook(tmp_path, 600)
    cache = BudgetPayloadCache(workbook)
    assert len(cache.get()["periods"]) > 6
    assert bench.drill_mismatches(cache) == []
