from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from finance_hub import tax_params as tp

ROOT = tp.DEFAULT_ROOT
APP = Path(__file__).resolve().parents[1]
SITE_ROOT = (APP / ".." / ".." / ".." / "benhma94.github.io").resolve()
SITE_PARAMS = SITE_ROOT / "data" / "tax-parameters" / "ca"
SHIPPED_YEARS = (2025, 2026, 2027)


def _doc(name: str) -> dict:
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def _copy_root(tmp_path: Path, years=SHIPPED_YEARS) -> Path:
    for year in years:
        (tmp_path / f"{year}.json").write_bytes((ROOT / f"{year}.json").read_bytes())
    for name in ("index.json", "history.json"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    return tmp_path


@pytest.mark.parametrize("year", SHIPPED_YEARS)
def test_shipped_year_file_validates_and_has_every_v1_key(year):
    doc = _doc(f"{year}.json")
    assert tp.validate_year_document(doc) == []
    assert doc["year"] == year
    assert set(tp.V1_KEYS) <= set(doc["parameters"])


@pytest.mark.parametrize("year", SHIPPED_YEARS)
def test_every_value_names_a_source_defined_in_the_file(year):
    doc = _doc(f"{year}.json")
    for key, entry in doc["parameters"].items():
        assert entry["source"] in doc["sources"], key
    for source_id, source in doc["sources"].items():
        if source["retrieved"] is None:
            assert source.get("note"), source_id


def test_status_is_final_for_2025_and_2026_and_announced_for_2027():
    statuses = {year: _doc(f"{year}.json")["status"] for year in SHIPPED_YEARS}
    assert set(statuses.values()) <= set(tp.STATUSES)
    assert statuses == {2025: "final", 2026: "final", 2027: "announced"}


def test_index_years_match_the_files():
    index = _doc("index.json")
    assert tp.validate_index_document(index) == []
    assert index["years"] == tp.available_years(ROOT) == list(SHIPPED_YEARS)
    assert index["current_year"] == 2026
    assert (ROOT / index["history"]).is_file()


def test_v1_values_match_the_contract_table():
    by_year = {year: tp.load_rules(year).values for year in SHIPPED_YEARS}
    assert [by_year[y]["ca.rrsp.dollar_limit"] for y in SHIPPED_YEARS] == [32490, 33810, 35390]
    assert [by_year[y]["ca.tfsa.annual_limit"] for y in SHIPPED_YEARS] == [7000, 7000, 7500]
    for values in by_year.values():
        assert values["ca.rrsp.earned_income_rate"] == 0.18
        assert values["ca.rrsp.window_days_next_year"] == 60
        assert values["ca.rrsp.excess_cushion"] == 2000
        assert values["ca.fhsa.lifetime_limit"] == 40000
        assert values["ca.fhsa.max_years"] == 15
        assert values["ca.fhsa.max_age"] == 71


@pytest.mark.parametrize("year", SHIPPED_YEARS)
def test_a_year_with_a_file_loads_without_fallback(year):
    rules = tp.load_rules(year)
    assert (rules.year, rules.requested_year, rules.fallback, rules.note) == (year, year, False, None)
    assert rules.updated == "2026-12-25"
    assert {"cra-limits", "cra-fhsa"} <= set(rules.sources)


def test_a_missing_later_year_falls_back_to_the_latest_with_a_note():
    rules = tp.load_rules(2028)
    assert rules.year == 2027
    assert rules.requested_year == 2028
    assert rules.fallback is True
    assert rules.status == "announced"
    assert rules.note == "No 2028 rules yet, so this uses the 2027 rules."
    assert rules.values["ca.tfsa.annual_limit"] == 7500


def test_a_year_before_the_earliest_falls_back_to_the_earliest():
    rules = tp.load_rules(2020)
    assert (rules.year, rules.requested_year, rules.fallback) == (2025, 2020, True)
    assert rules.note == "No 2020 rules here, so this uses the 2025 rules."


def test_a_gap_falls_back_to_the_latest_earlier_year(tmp_path):
    root = _copy_root(tmp_path, years=(2025, 2027))
    rules = tp.load_rules(2026, root)
    assert (rules.year, rules.fallback) == (2025, True)
    assert rules.note == "No 2026 rules yet, so this uses the 2025 rules."


def test_history_has_both_series_for_every_year_2009_to_2027():
    history = tp.load_history()
    assert set(history) == {"ca.tfsa.annual_limit", "ca.rrsp.dollar_limit"}
    for series in history.values():
        assert sorted(series) == list(range(2009, 2028))
        assert all(isinstance(year, int) for year in series)


def test_tfsa_history_sums_to_102000_through_2025():
    tfsa = tp.load_history()["ca.tfsa.annual_limit"]
    assert sum(value for year, value in tfsa.items() if year <= 2025) == 102_000
    assert tfsa[2015] == 10_000
    assert tfsa[2027] == 7_500


def test_history_agrees_with_the_year_files():
    history = tp.load_history()
    for year in SHIPPED_YEARS:
        values = tp.load_rules(year).values
        assert history["ca.tfsa.annual_limit"][year] == values["ca.tfsa.annual_limit"]
        assert history["ca.rrsp.dollar_limit"][year] == values["ca.rrsp.dollar_limit"]


def test_history_document_validates():
    assert tp.validate_history_document(_doc("history.json")) == []


# --- validation catches bad documents ----------------------------------------


def _year_doc() -> dict:
    return copy.deepcopy(_doc("2026.json"))


def test_validation_catches_a_bad_key_pattern():
    doc = _year_doc()
    doc["parameters"]["CA.RRSP.Limit"] = doc["parameters"]["ca.rrsp.dollar_limit"]
    doc["parameters"]["ca.rrsp"] = doc["parameters"]["ca.rrsp.dollar_limit"]
    problems = tp.validate_year_document(doc)
    assert any("CA.RRSP.Limit" in p and "key" in p for p in problems)
    assert any("parameters.ca.rrsp:" in p and "key" in p for p in problems)


def test_validation_catches_a_missing_source():
    doc = _year_doc()
    doc["parameters"]["ca.tfsa.min_age"]["source"] = "nowhere"
    problems = tp.validate_year_document(doc)
    assert any("ca.tfsa.min_age" in p and "nowhere" in p for p in problems)


def test_validation_catches_a_null_retrieved_without_a_note():
    doc = _year_doc()
    doc["sources"]["cra-limits"]["retrieved"] = None
    doc["sources"]["cra-limits"].pop("note", None)
    assert any("cra-limits" in p and "note" in p for p in tp.validate_year_document(doc))


@pytest.mark.parametrize("bad_rate", [1.5, -0.01, "0.18", True])
def test_validation_catches_a_rate_outside_zero_to_one(bad_rate):
    doc = _year_doc()
    doc["parameters"]["ca.rrsp.earned_income_rate"]["value"] = bad_rate
    problems = tp.validate_year_document(doc)
    assert any("ca.rrsp.earned_income_rate" in p and "rate" in p for p in problems)


def test_validation_catches_a_bad_status_and_unit():
    doc = _year_doc()
    doc["status"] = "draft"
    doc["parameters"]["ca.fhsa.max_age"]["unit"] = "percent"
    problems = tp.validate_year_document(doc)
    assert any("status" in p for p in problems)
    assert any("ca.fhsa.max_age" in p and "unit" in p for p in problems)


def test_validation_checks_brackets():
    doc = _year_doc()
    doc["parameters"]["ca.example.brackets"] = {
        "label": "Synthetic brackets", "unit": "brackets", "jurisdiction": "ca",
        "value": [{"from": 0, "rate": 0.1}, {"from": 50000, "rate": 0.2}],
        "source": "cra-limits",
    }
    assert tp.validate_year_document(doc) == []
    doc["parameters"]["ca.example.brackets"]["value"] = [
        {"from": 50000, "rate": 0.2}, {"from": 0, "rate": 1.5},
    ]
    problems = tp.validate_year_document(doc)
    assert any("lowest first" in p for p in problems)
    assert any("rate" in p for p in problems)


@pytest.mark.parametrize("version", [2, 0, "1", None, True])
def test_validation_catches_a_wrong_schema_version(version):
    doc = _year_doc()
    doc["schema_version"] = version
    assert any("schema_version" in p for p in tp.validate_year_document(doc))
    history = copy.deepcopy(_doc("history.json"))
    history["schema_version"] = version
    assert any("schema_version" in p for p in tp.validate_history_document(history))


def test_history_validation_catches_a_bad_year_and_missing_source():
    doc = copy.deepcopy(_doc("history.json"))
    series = doc["series"]["ca.tfsa.annual_limit"]
    series["values"]["09"] = 5000
    doc["series"]["ca.rrsp.dollar_limit"]["source"] = "missing"
    problems = tp.validate_history_document(doc)
    assert any("'09'" in p for p in problems)
    assert any("missing" in p for p in problems)


def test_load_rules_refuses_a_wrong_schema_version(tmp_path):
    root = _copy_root(tmp_path)
    doc = json.loads((root / "2026.json").read_text(encoding="utf-8"))
    doc["schema_version"] = 2
    (root / "2026.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version"):
        tp.load_rules(2026, root)
    # A neighbouring valid year still loads.
    assert tp.load_rules(2025, root).year == 2025


def test_load_rules_refuses_a_file_whose_year_does_not_match(tmp_path):
    root = _copy_root(tmp_path)
    (root / "2026.json").write_bytes((ROOT / "2025.json").read_bytes())
    with pytest.raises(ValueError, match="year 2025"):
        tp.load_rules(2026, root)


def test_load_rules_refuses_invalid_json(tmp_path):
    root = _copy_root(tmp_path)
    (root / "2027.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="2027.json"):
        tp.load_rules(2027, root)


def test_load_rules_with_no_files_raises(tmp_path):
    assert tp.available_years(tmp_path) == []
    with pytest.raises(FileNotFoundError):
        tp.load_rules(2026, tmp_path)


def test_load_history_refuses_an_invalid_document(tmp_path):
    root = _copy_root(tmp_path)
    doc = json.loads((root / "history.json").read_text(encoding="utf-8"))
    doc["schema_version"] = 3
    (root / "history.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version"):
        tp.load_history(root)


# --- the snapshot matches the site -------------------------------------------


@pytest.mark.skipif(not SITE_PARAMS.is_dir(), reason="site checkout (benhma94.github.io) not found")
def test_snapshot_matches_the_site_files():
    site = {p.name: p.read_bytes() for p in SITE_PARAMS.glob("*.json")}
    snapshot = {p.name: p.read_bytes() for p in ROOT.glob("*.json")}
    assert sorted(site) == sorted(snapshot)
    for name, data in site.items():
        assert snapshot[name] == data, f"{name} differs: run app/scripts/sync_tax_params.py"
