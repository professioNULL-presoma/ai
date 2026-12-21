"""가상 다가구 한 동의 가격·권리·신청일 자료로 비교 경계를 확인한다."""

from datetime import date

import pytest
from pydantic import ValidationError

from engine.market.ratios import HugInputs, RatioPolicy
from engine.market.whole_house import WholeHouseEvidence, calculate_whole_house
from engine.schema import CheckRequest, RegistryFacts

DAY = date(2026, 12, 20)
HUG = HugInputs(house_price=100_000_000, price_source="가상 적용 주택가격",
                capital_area=False, debt_confirmed=True)
BASE = dict(building_id="가상동A", as_of=DAY, prior_deposits=20_000_000, owner_confirmed=True,
            application_date=DAY, households_confirmed=True, junior_priority=7_000_000,
            vacant_priority=3_000_000)


def run(*, updates=None, debt=50_000_000, dates=None, transfer=None, day=DAY,
        deposit=10_000_000, monthly=0, checks=None, **options):
    req = CheckRequest(address="가상구 예시길 1 301호", contract_date=day, deposit=deposit,
                       monthly_rent=monthly, user_checks=checks or {})
    if dates is None:
        dates = [day] if debt else []
    facts = RegistryFacts(senior_debt_total=debt, mortgage_dates=dates, last_transfer_date=transfer)
    defaults = dict(building_id="가상동A", evidence=WholeHouseEvidence(**(BASE | (updates or {}))),
                    public_price=80_000_000, public_source="가상 개별주택가격",
                    sale_price=200_000_000, sale_source="가상 건물 매매", hug=HUG,
                    policy=RatioPolicy(jeonse_limit="0.5", senior_limit="1"))
    return calculate_whole_house(req, facts, **(defaults | options))


@pytest.mark.parametrize("delta, expected", [(0, True), (1, False)])
def test_distinct_prices_and_no_unit_score(delta, expected):
    sale, limit, senior = run(deposit=10_000_000 + delta)
    assert [i.id for i in (sale, limit, senior)] == [
        "jeonse_ratio", "guarantee_insurance", "senior_debt_ratio",
    ]
    assert sale.status == "missing" and sale.value is sale.passed is sale.threshold is None
    assert "호별" in sale.evidence and "40.00%" in sale.evidence and "가상 건물 매매" in sale.source
    assert senior.value == (80_000_000 + delta) / 80_000_000 and senior.threshold == 1
    assert "가상 개별주택가격" in senior.source and "건물 전체 합산" in senior.evidence
    assert limit.value == 10_000_000 + delta and limit.threshold == 10_000_000
    assert "80% 이내" in limit.evidence and "가상 적용 주택가격" in limit.source
    assert senior.passed is limit.passed is expected


@pytest.mark.parametrize("options", [
    {"building_id": None}, {"building_id": "가상동B"}, {"evidence": None},
    {"updates": {"as_of": None}}, {"updates": {"as_of": "2026-12-19"}},
    {"transfer": "2026-12-21"}, {"checks": {"contract_party": False}},
    {"updates": {"owner_confirmed": False}}, {"updates": {"owner_confirmed": None}},
    {"updates": {"prior_deposits": None}},
    {"debt": None}, {"debt_status": "missing"}, {"dates": []},
    {"debt": 0, "dates": [DAY]}, {"dates": ["2026-12-21"]}, {"deposit": 0},
    {"deposit": 10**320},
])
def test_missing_mismatched_or_stale_material_never_generates_a_ratio(options):
    for item in run(**options):
        assert item.status == "missing" and item.value is item.threshold is item.passed is None
        assert item.source and item.evidence and "%" not in item.evidence


def test_unreadable_registry_overrides_cached_values():
    for item in run(debt_status="unreadable"):
        assert item.status == "unreadable" and item.value is item.passed is None


def test_explicit_zero_and_no_policy():
    sale, limit, senior = run(debt=0, policy=RatioPolicy(),
                              updates=dict(prior_deposits=0, junior_priority=0, vacant_priority=0))
    assert "5.00%" in sale.evidence
    assert limit.threshold == 90_000_000 and limit.passed is True
    assert senior.status == "missing" and senior.passed is None and senior.value == 0.125


@pytest.mark.parametrize("options", [
    {"hug": None}, {"hug": HUG.model_copy(update={"debt_confirmed": False})},
    {"monthly": 1}, {"updates": {"junior_priority": None}}, {"updates": {"vacant_priority": None}},
    {"updates": {"households_confirmed": False}}, {"updates": {"application_date": None}},
    {"updates": {"application_date": "2026-12-21"}},
    {"day": "2023-04-30", "updates": {"application_date": "2023-04-30", "as_of": "2023-04-30"}},
])
def test_hug_specific_unknowns_do_not_erase_the_other_two_sources(options):
    sale, limit, senior = run(**options)
    assert limit.status == "missing" and limit.passed is limit.value is limit.threshold is None
    assert "40.00%" in sale.evidence and senior.passed is True


def test_hug_additional_limit_exceeded_by_one_won():
    _, limit, senior = run(updates=dict(vacant_priority=3_000_001), deposit=9_999_999)
    assert "80% 초과" in limit.evidence and limit.value == limit.threshold == 9_999_999
    assert limit.status == "missing" and limit.passed is None and senior.passed is True
    assert run(updates=dict(vacant_priority=3_000_001))[1].passed is False


def test_monthly_rent_adjusts_only_regional_limit():
    hug = HugInputs(house_price=900_000_000, price_source="가상 적용가", capital_area=False,
                    rent_conversion_rate="0.065", debt_confirmed=True)
    sale, limit, senior = run(hug=hug, monthly=650_000)
    assert limit.threshold == 380_000_000 and limit.passed is True
    assert "40.00%" in sale.evidence and senior.value == 1


@pytest.mark.parametrize("debt, expected", [(60_000_000, True), (60_000_001, None)])
def test_existing_mortgage_guard_applies_to_whole_house(debt, expected):
    _, limit, _ = run(debt=debt, updates=dict(prior_deposits=0))
    assert limit.passed is expected


def test_failed_price_lookup_does_not_change_the_other_bases():
    sale, limit, senior = run(public_status="unreadable", sale_status="missing")
    assert "%" not in sale.evidence and sale.value is None
    assert senior.status == "unreadable" and senior.value is None
    assert limit.passed is True
    sale, _, senior = run(public_source="  ", sale_source="")
    assert "%" not in sale.evidence and senior.value is None


@pytest.mark.parametrize("updates", [
    {"prior_deposits": False}, {"junior_priority": -1}, {"vacant_priority": "0"},
    {"building_id": " "}, {"owner_confirmed": 1}, {"unexpected": "가상"},
])
def test_inconsistent_inputs_rejected(updates):
    with pytest.raises(ValidationError):
        WholeHouseEvidence(**(BASE | updates))
