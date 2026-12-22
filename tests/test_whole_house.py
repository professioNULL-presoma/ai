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
        deposit=10_000_000, monthly=0, checks=None, other=None, registered=None, **options):
    req = CheckRequest(address="가상구 예시길 1 301호", contract_date=day, deposit=deposit,
                       monthly_rent=monthly, user_checks=checks or {})
    if dates is None:
        dates = [day] if debt else []
    facts = RegistryFacts(senior_debt_total=debt, mortgage_dates=dates, last_transfer_date=transfer)
    defaults = dict(building_id="가상동A", evidence=WholeHouseEvidence(**(BASE | (updates or {}))),
                    public_price=80_000_000, public_source="가상 개별주택가격",
                    sale_price=200_000_000, sale_source="가상 건물 매매", hug=HUG,
                    policy=RatioPolicy(jeonse_limit="0.5", senior_limit="1"))
    if other is not None:
        req = req.model_copy(update={"other_deposits": other})
    if registered is not None:
        facts = facts.model_copy(update={"tenant_deposit_total": registered})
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


@pytest.mark.parametrize("other, registered, sale_pct, public_ratio", [
    (0, 0, "30.00%", 0.75),
    (20_000_000, 10_000_000, "40.00%", 1.0),
    (20_000_000, None, "40.00%", 1.0),
])
def test_user_total_scores_building_only(other, registered, sale_pct, public_ratio):
    sale, limit, senior = run(evidence=None, other=other, registered=registered)
    assert "호별 전세가율 산정 불가" in sale.evidence and sale_pct in sale.evidence
    assert senior.value == public_ratio and senior.threshold == 1 and senior.passed is True
    assert "사용자 입력" in senior.source and "실제 선순위 별도 확인" in senior.evidence
    assert "선순위" in limit.evidence
    for item in (sale, limit):
        assert item.status == "missing" and item.value is item.passed is item.threshold is None


@pytest.mark.parametrize("other,passed", [
    (None, None), (0, True), (70_799_999, True), (70_800_000, True), (70_800_001, False),
])
def test_other_deposits_from_request_and_default_limit(other, passed):
    req = CheckRequest(address="가상 다가구", contract_date=DAY, deposit=10_000_000, monthly_rent=0,
                       other_deposits=other)
    facts = RegistryFacts(senior_debt_total=20_000_000, mortgage_dates=[DAY], tenant_deposit_total=0)
    _, limit, senior = calculate_whole_house(req, facts, building_id="가상동A", public_price=80_000_000,
                                             public_source="가상 개별주택가격", hug=HUG)
    assert limit.status == "missing" and limit.threshold is None
    assert senior.passed is passed
    if other is None:
        assert senior.status == "missing" and senior.value is senior.threshold is None
    else:
        assert senior.status == "checked" and senior.threshold == 1.26
        assert senior.value == (30_000_000 + other) / 80_000_000


def test_partial_proof_with_no_confirmed_priority_uses_input_only_for_ratio():
    _, limit, senior = run(updates={"prior_deposits": None}, other=20_000_000)
    assert senior.passed is True and senior.value == 1
    assert limit.status == "missing" and limit.threshold is None


@pytest.mark.parametrize("changes", [
    {"building_id": None}, {"transfer": "2026-12-21"}, {"checks": {"contract_party": False}},
    {"debt_status": "unreadable"}, {"debt": None}, {"dates": ["2026-12-21"]},
    {"registered": 20_000_001}, {"other": 0, "registered": 1},
])
def test_other_deposits_never_resolve_uncertain_building_debt_or_amounts(changes):
    options = dict(evidence=None, other=20_000_000)
    for item in run(**(options | changes)):
        assert "%" not in item.evidence and item.value is item.passed is None


def test_whole_user_total_does_not_override_proof_of_priority_or_hug_deductions():
    sale, limit, senior = run(other=30_000_000, registered=20_000_000)
    assert "40.00%" in sale.evidence and limit.threshold == 10_000_000 and senior.value == 1
    assert all("불일치" in item.evidence for item in run(other=19_999_999))


def test_unreadable_registry_overrides_cached_values():
    for item in run(debt_status="unreadable"):
        assert item.status == "unreadable" and item.value is item.passed is None


def test_explicit_zero_and_no_policy():
    sale, limit, senior = run(debt=0, policy=RatioPolicy(senior_limit=None),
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
