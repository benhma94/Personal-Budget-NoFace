"""Canadian personal income tax for retirement planning (single filer).

Vectorized over numpy arrays so the Monte Carlo can tax 10,000 paths at once.
Figures are the 2026 tax-year values (federal indexation 2.0%). The retirement
model works in today's dollars and assumes brackets and credits keep pace with
inflation, so these figures are used unchanged in every forecast year.

Scope: ordinary income (CPP, OAS, RRIF withdrawals, taxable capital gains),
the basic personal, age and pension income credits, the OAS recovery tax, and
for Ontario the surtax, low-income tax reduction and Health Premium. Not
modelled: dividends and their credits, pension splitting, GIS, provincial
low-income reductions outside Ontario, and Quebec's own credit system (Quebec
gets its brackets, basic amount and the 16.5% federal abatement only).

Update TAX_YEAR and the tables each January from the CRA indexation page and
each province's TD1 form.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

TAX_YEAR = 2026
CAPITAL_GAINS_INCLUSION = 0.5
TFSA_ANNUAL_LIMIT = 7_000.0
OAS_RECOVERY_THRESHOLD = 95_323.0
OAS_RECOVERY_RATE = 0.15
AGE_AMOUNT_REDUCTION_RATE = 0.15
PENSION_CREDIT_MIN_AGE = 65
AGE_AMOUNT_MIN_AGE = 65
INF = float("inf")


@dataclass(frozen=True)
class Jurisdiction:
    code: str
    name: str
    brackets: tuple[tuple[float, float], ...]  # (upper bound, rate), ascending
    basic_personal_amount: float
    age_amount: float | None = None
    age_amount_threshold: float | None = None
    pension_amount: float | None = None
    # Federal and Yukon basic amount phases down between these incomes.
    bpa_phase_out: tuple[float, float, float] | None = None  # (start, end, minimum)
    federal_abatement: float = 0.0
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def credit_rate(self) -> float:
        return self.brackets[0][1]

    @property
    def senior_credits_modelled(self) -> bool:
        return self.age_amount is not None and self.pension_amount is not None


FEDERAL = Jurisdiction(
    code="CA",
    name="Federal",
    brackets=((58_523, 0.14), (117_045, 0.205), (181_440, 0.26), (258_482, 0.29), (INF, 0.33)),
    basic_personal_amount=16_452,
    age_amount=9_208,
    age_amount_threshold=46_432,
    pension_amount=2_000,
    bpa_phase_out=(181_440, 258_482, 14_829),
)

_SENIOR_NOTE = "Provincial age and pension credits are not modelled yet, so tax may run slightly high after 65."

PROVINCES: dict[str, Jurisdiction] = {
    "ON": Jurisdiction(
        "ON", "Ontario",
        ((53_891, 0.0505), (107_785, 0.0915), (150_000, 0.1116), (220_000, 0.1216), (INF, 0.1316)),
        basic_personal_amount=12_989,
        age_amount=6_342, age_amount_threshold=47_210, pension_amount=1_796,
    ),
    "BC": Jurisdiction(
        "BC", "British Columbia",
        ((50_363, 0.056), (100_728, 0.077), (115_648, 0.105), (140_430, 0.1229),
         (190_405, 0.147), (265_545, 0.168), (INF, 0.205)),
        basic_personal_amount=13_216, notes=(_SENIOR_NOTE,),
    ),
    "AB": Jurisdiction(
        "AB", "Alberta",
        ((61_200, 0.08), (154_259, 0.10), (185_111, 0.12), (246_813, 0.13), (370_220, 0.14), (INF, 0.15)),
        basic_personal_amount=22_769, notes=(_SENIOR_NOTE,),
    ),
    "SK": Jurisdiction(
        "SK", "Saskatchewan",
        ((54_532, 0.105), (155_805, 0.125), (INF, 0.145)),
        basic_personal_amount=20_381, notes=(_SENIOR_NOTE,),
    ),
    "MB": Jurisdiction(
        "MB", "Manitoba",
        ((47_000, 0.108), (100_000, 0.1275), (INF, 0.174)),
        basic_personal_amount=15_780, notes=(_SENIOR_NOTE,),
    ),
    "QC": Jurisdiction(
        "QC", "Quebec",
        ((54_345, 0.14), (108_680, 0.19), (132_245, 0.24), (INF, 0.2575)),
        basic_personal_amount=18_952, federal_abatement=0.165,
        notes=("Quebec's own credits and contributions are not modelled; treat the result as a rough estimate.",),
    ),
    "NB": Jurisdiction(
        "NB", "New Brunswick",
        ((52_333, 0.094), (104_666, 0.14), (193_861, 0.16), (INF, 0.195)),
        basic_personal_amount=13_664, notes=(_SENIOR_NOTE,),
    ),
    "NS": Jurisdiction(
        "NS", "Nova Scotia",
        ((30_995, 0.0879), (61_991, 0.1495), (97_417, 0.1667), (157_124, 0.175), (INF, 0.21)),
        basic_personal_amount=11_932, notes=(_SENIOR_NOTE,),
    ),
    "PE": Jurisdiction(
        "PE", "Prince Edward Island",
        ((33_928, 0.095), (65_820, 0.1347), (106_890, 0.166), (142_520, 0.1762), (200_000, 0.19), (INF, 0.20)),
        basic_personal_amount=15_000, notes=(_SENIOR_NOTE,),
    ),
    "NL": Jurisdiction(
        "NL", "Newfoundland and Labrador",
        ((44_678, 0.087), (89_354, 0.145), (159_528, 0.158), (223_340, 0.178), (285_319, 0.198),
         (570_638, 0.208), (1_141_275, 0.213), (INF, 0.218)),
        basic_personal_amount=13_094, notes=(_SENIOR_NOTE,),
    ),
    "YT": Jurisdiction(
        "YT", "Yukon",
        ((58_523, 0.064), (117_045, 0.09), (181_440, 0.109), (500_000, 0.128), (INF, 0.15)),
        basic_personal_amount=16_452, bpa_phase_out=(181_440, 258_482, 14_829), notes=(_SENIOR_NOTE,),
    ),
    "NT": Jurisdiction(
        "NT", "Northwest Territories",
        ((53_003, 0.059), (106_009, 0.086), (172_346, 0.122), (INF, 0.1405)),
        basic_personal_amount=18_198, notes=(_SENIOR_NOTE,),
    ),
    "NU": Jurisdiction(
        "NU", "Nunavut",
        ((55_801, 0.04), (111_602, 0.07), (181_439, 0.09), (INF, 0.115)),
        basic_personal_amount=19_659, notes=(_SENIOR_NOTE,),
    ),
}
DEFAULT_PROVINCE = "ON"

# Ontario-only pieces (2026).
ON_SURTAX = ((5_818.0, 0.20), (7_446.0, 0.36))
ON_TAX_REDUCTION_BASIC = 300.0
# Health Premium: (income floor, premium at floor, rate above floor, premium cap)
ON_HEALTH_PREMIUM = (
    (20_000.0, 0.0, 0.06, 300.0),
    (36_000.0, 300.0, 0.06, 450.0),
    (48_000.0, 450.0, 0.25, 600.0),
    (72_000.0, 600.0, 0.25, 750.0),
    (200_000.0, 750.0, 0.25, 900.0),
)

# RRIF minimum withdrawal factors by age on January 1 (age 71+); below 71 the
# factor is 1 / (90 - age).
RRIF_FACTORS = {
    71: 0.0528, 72: 0.0540, 73: 0.0553, 74: 0.0567, 75: 0.0582, 76: 0.0598,
    77: 0.0617, 78: 0.0636, 79: 0.0658, 80: 0.0682, 81: 0.0708, 82: 0.0738,
    83: 0.0771, 84: 0.0808, 85: 0.0851, 86: 0.0899, 87: 0.0955, 88: 0.1021,
    89: 0.1099, 90: 0.1192, 91: 0.1306, 92: 0.1449, 93: 0.1634, 94: 0.1879,
}
RRIF_MINIMUM_START_AGE = 71  # converted by the end of the year you turn 71


def province(code: str | None) -> Jurisdiction:
    key = (code or DEFAULT_PROVINCE).strip().upper()
    if key not in PROVINCES:
        raise ValueError(f"province must be one of {', '.join(PROVINCES)}")
    return PROVINCES[key]


def province_options() -> list[dict[str, Any]]:
    return [
        {
            "code": item.code,
            "name": item.name,
            "senior_credits_modelled": item.senior_credits_modelled,
            "notes": list(item.notes),
        }
        for item in PROVINCES.values()
    ]


def rrif_minimum_factor(age: int) -> float:
    """Minimum fraction of the January 1 RRIF balance that must come out."""
    if age < RRIF_MINIMUM_START_AGE:
        return 0.0
    return RRIF_FACTORS.get(age, 0.20)


def _bracket_tax(income: np.ndarray, brackets: tuple[tuple[float, float], ...]) -> np.ndarray:
    tax = np.zeros_like(income)
    lower = 0.0
    for upper, rate in brackets:
        tax += np.clip(income - lower, 0.0, upper - lower) * rate
        lower = upper
    return tax


def _credit_base(
    juris: Jurisdiction,
    income: np.ndarray,
    age: np.ndarray,
    pension_income: np.ndarray,
) -> np.ndarray:
    bpa = np.full_like(income, juris.basic_personal_amount)
    if juris.bpa_phase_out is not None:
        start, end, minimum = juris.bpa_phase_out
        share = np.clip((income - start) / (end - start), 0.0, 1.0)
        bpa = juris.basic_personal_amount - share * (juris.basic_personal_amount - minimum)
    base = bpa
    senior = age >= AGE_AMOUNT_MIN_AGE
    if juris.age_amount is not None and juris.age_amount_threshold is not None:
        age_amount = np.maximum(
            0.0,
            juris.age_amount
            - AGE_AMOUNT_REDUCTION_RATE * np.maximum(income - juris.age_amount_threshold, 0.0),
        )
        base = base + np.where(senior, age_amount, 0.0)
    if juris.pension_amount is not None:
        pension_ok = age >= PENSION_CREDIT_MIN_AGE
        base = base + np.where(pension_ok, np.minimum(pension_income, juris.pension_amount), 0.0)
    return base


def _ontario_extras(basic_tax: np.ndarray, income: np.ndarray) -> np.ndarray:
    surtax = np.zeros_like(basic_tax)
    for threshold, rate in ON_SURTAX:
        surtax += rate * np.maximum(basic_tax - threshold, 0.0)
    after_surtax = basic_tax + surtax
    reduction = np.maximum(2 * ON_TAX_REDUCTION_BASIC - after_surtax, 0.0)
    reduction = np.minimum(reduction, after_surtax)
    premium = np.zeros_like(income)
    for floor, start, rate, cap in ON_HEALTH_PREMIUM:
        band = np.minimum(start + rate * (income - floor), cap)
        premium = np.where(income > floor, band, premium)
    return after_surtax - reduction + premium


def income_tax(
    taxable_income: Any,
    *,
    province_code: str = DEFAULT_PROVINCE,
    age: Any = 0,
    pension_income: Any = 0.0,
    oas_income: Any = 0.0,
) -> dict[str, np.ndarray]:
    """Annual tax for a single filer. All inputs broadcast as numpy arrays.

    ``pension_income`` is income eligible for the pension credit (RRIF
    withdrawals at 65+). ``oas_income`` sets the cap on the OAS recovery tax.
    """
    juris = province(province_code)
    income = np.maximum(np.asarray(taxable_income, dtype=float), 0.0)
    age_arr = np.broadcast_to(np.asarray(age, dtype=float), income.shape)
    pension = np.broadcast_to(np.asarray(pension_income, dtype=float), income.shape)
    oas = np.broadcast_to(np.asarray(oas_income, dtype=float), income.shape)

    federal = _bracket_tax(income, FEDERAL.brackets)
    federal -= FEDERAL.credit_rate * _credit_base(FEDERAL, income, age_arr, pension)
    federal = np.maximum(federal, 0.0)
    federal *= 1 - juris.federal_abatement

    provincial = _bracket_tax(income, juris.brackets)
    provincial -= juris.credit_rate * _credit_base(juris, income, age_arr, pension)
    provincial = np.maximum(provincial, 0.0)
    if juris.code == "ON":
        provincial = _ontario_extras(provincial, income)

    clawback = np.minimum(
        OAS_RECOVERY_RATE * np.maximum(income - OAS_RECOVERY_THRESHOLD, 0.0), oas
    )
    total = federal + provincial + clawback
    return {
        "federal": federal,
        "provincial": provincial,
        "oas_clawback": clawback,
        "total": total,
    }


def total_tax(
    taxable_income: Any,
    *,
    province_code: str = DEFAULT_PROVINCE,
    age: Any = 0,
    pension_income: Any = 0.0,
    oas_income: Any = 0.0,
) -> np.ndarray:
    return income_tax(
        taxable_income,
        province_code=province_code,
        age=age,
        pension_income=pension_income,
        oas_income=oas_income,
    )["total"]


def marginal_rate(
    taxable_income: Any,
    *,
    province_code: str = DEFAULT_PROVINCE,
    age: Any = 0,
    pension_income: Any = 0.0,
    oas_income: Any = 0.0,
    step: float = 100.0,
) -> np.ndarray:
    """Tax on the next dollar of fully taxable (RRIF-type) income."""
    income = np.asarray(taxable_income, dtype=float)
    pension = np.asarray(pension_income, dtype=float)
    kwargs = dict(province_code=province_code, age=age, oas_income=oas_income)
    low = total_tax(income, pension_income=pension, **kwargs)
    high = total_tax(income + step, pension_income=pension + step, **kwargs)
    return (high - low) / step
