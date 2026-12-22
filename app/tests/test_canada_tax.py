from __future__ import annotations

import numpy as np
import pytest

from finance_hub import canada_tax as ct


def _tax(income, **kwargs):
    return float(ct.total_tax(np.array([income], dtype=float), **kwargs)[0])


def test_ontario_100k_under_65_matches_hand_calculation():
    federal = 58_523 * 0.14 + (100_000 - 58_523) * 0.205 - 16_452 * 0.14
    ontario_basic = 53_891 * 0.0505 + (100_000 - 53_891) * 0.0915 - 12_989 * 0.0505
    surtax = 0.20 * (ontario_basic - 5_818)
    health_premium = 750.0
    expected = federal + ontario_basic + surtax + health_premium

    assert _tax(100_000, province_code="ON", age=50) == pytest.approx(expected, abs=0.01)


def test_income_below_credits_pays_no_tax():
    assert _tax(12_000, province_code="ON", age=50) == pytest.approx(0.0)


def test_age_and_pension_credits_lower_tax_at_65():
    young = _tax(40_000, province_code="ON", age=64, pension_income=20_000)
    senior = _tax(40_000, province_code="ON", age=65, pension_income=20_000)
    expected_saving = (9_208 + 2_000) * 0.14 + (6_342 + 1_796) * 0.0505
    assert young - senior == pytest.approx(expected_saving, abs=0.01)


def test_oas_clawback_is_15_percent_above_threshold_and_capped_at_oas():
    detail = ct.income_tax(np.array([120_000.0, 300_000.0]), oas_income=9_000, age=70)
    assert detail["oas_clawback"][0] == pytest.approx(0.15 * (120_000 - 95_323))
    assert detail["oas_clawback"][1] == pytest.approx(9_000)


def test_province_changes_the_result_and_unknown_province_is_rejected():
    assert _tax(80_000, province_code="AB", age=50) != _tax(80_000, province_code="ON", age=50)
    assert _tax(80_000, province_code="qc", age=50) > 0
    with pytest.raises(ValueError, match="province must be one of"):
        ct.province("XX")


def test_quebec_gets_the_federal_abatement():
    on = ct.income_tax(np.array([80_000.0]), province_code="ON", age=50)["federal"][0]
    qc = ct.income_tax(np.array([80_000.0]), province_code="QC", age=50)["federal"][0]
    assert qc == pytest.approx(on * (1 - 0.165))


def test_every_province_has_ascending_brackets_and_an_option():
    codes = {item["code"] for item in ct.province_options()}
    assert codes == set(ct.PROVINCES)
    assert len(codes) == 13
    for juris in (ct.FEDERAL, *ct.PROVINCES.values()):
        uppers = [upper for upper, _ in juris.brackets]
        assert uppers == sorted(uppers) and uppers[-1] == float("inf")


def test_rrif_minimum_factors():
    assert ct.rrif_minimum_factor(65) == 0.0
    assert ct.rrif_minimum_factor(71) == pytest.approx(0.0528)
    assert ct.rrif_minimum_factor(80) == pytest.approx(0.0682)
    assert ct.rrif_minimum_factor(99) == pytest.approx(0.20)


def test_marginal_rate_in_second_federal_and_ontario_bracket():
    rate = float(ct.marginal_rate(np.array([90_000.0]), province_code="ON", age=50)[0])
    assert rate == pytest.approx(0.205 + 0.0915, abs=1e-6)
