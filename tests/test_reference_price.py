"""Postman 팀 제안의 세 분모와 거래 조회 실패를 가상 자료로 구분한다."""

from datetime import date
from fractions import Fraction

import pytest

from engine.market.ratios import HugInputs, RatioPolicy, calculate
from engine.market.whole_house import WholeHouseEvidence, calculate_whole_house
from engine.schema import CheckRequest, ItemResult, RegistryFacts

DAY = date(2026, 12, 21)
REQ = CheckRequest(address="가상시 예시로 12 301호", deposit=120_000_000, monthly_rent=0, contract_date=DAY)
FACTS = RegistryFacts(senior_debt_total=20_000_000, mortgage_dates=[date(2024, 1, 1)])
POLICY = RatioPolicy(jeonse_limit="0.9", senior_limit="1.26")
INPUTS = dict(sale_status="missing", sale_no_match=True, sale_source="모의 비교 매매",
              public_price=100_000_000, public_source="모의 고시자료", public_status="checked", policy=POLICY)


def unit(*, req=REQ, facts=FACTS, **changes):
    options = dict(INPUTS, building_use="다세대주택", prior_deposits=0)
    return calculate(req, facts, **(options | changes))


def test_proposal_uses_three_different_bases_without_claiming_eligibility():
    hug = HugInputs(house_price=140_000_000, price_source="별도 확인한 가상 심사 가격",
                    capital_area=False, debt_confirmed=True)
    price, guarantee, senior = unit(hug=hug)
    assert "140,000,000원" in price.evidence and "85.71%" in price.evidence
    assert price.value is price.threshold is price.passed is None and price.status == "missing"
    assert guarantee.threshold == 106_000_000 and guarantee.passed is False
    assert "14,000,000원 초과" in guarantee.evidence
    assert senior.value == 1.4 and senior.passed is False
    assert "공시가격 100,000,000원" in senior.evidence
    for item in (price, guarantee, senior):
        assert ItemResult.model_validate_json(item.model_dump_json()) == item


@pytest.mark.parametrize("use,label,priority", [
    ("아파트", "공시가격", "한국부동산원"), ("오피스텔", "기준시가", "하위평균가"),
    ("다세대주택", "공시가격", "공동주택가격"), ("연립주택", "공시가격", "공동주택가격"),
])
def test_price_guide_never_becomes_a_market_price_or_approved_guarantee(use, label, priority):
    price, guarantee, senior = unit(building_use=use)
    assert "비교 매매 0건" in price.evidence and "점수 제외" in price.evidence
    assert f"{label} 100,000,000원 × 140%" in price.evidence and priority in price.evidence
    assert all(token in price.source for token in ("모의 비교 매매", "모의 고시자료", "khug.or.kr"))
    assert price.value is price.passed is guarantee.threshold is guarantee.passed is None
    assert f"{label} 100,000,000원" in senior.evidence and senior.value == 1.4


@pytest.mark.parametrize("changes", [
    {"sale_no_match": False}, {"sale_no_match": 1}, {"sale_status": "unreadable"},
    {"sale_status": None}, {"sale_status": "checked"}, {"sale_price": 500_000_000},
    {"public_status": "missing"}, {"public_status": "unreadable"}, {"public_status": None},
    {"public_source": " "}, {"public_price": None}, {"public_price": 0}, {"public_price": True},
    {"public_price": -1}, {"public_price": 10**325}, {"building_use": None},
    {"building_use": "다가구주택"}, {"building_use": "단독주택"}, {"building_use": "업무시설"},
])
def test_no_substitution_for_error_ambiguity_stale_price_or_unverified_data(changes):
    price, *_ = unit(**changes)
    assert "140%" not in price.evidence
    assert price.passed is price.value is price.threshold is None


def test_unreadable_alternative_is_not_confused_with_no_result():
    assert unit(public_status="unreadable")[0].status == "unreadable"
    assert unit(public_status="missing")[0].status == "missing"


@pytest.mark.parametrize("months", [0, 3, 6, 12, 24, 36, 24.0, True, None])
def test_reference_requires_completed_search_and_labels_actual_window(months):
    evidence = WholeHouseEvidence(building_id="sample", as_of=DAY, owner_confirmed=True,
                                  prior_deposits=35_000_000)
    whole = calculate_whole_house(REQ, FACTS, building_id="sample", evidence=evidence,
                                  sale_months=months, **INPUTS)[0]
    complete = type(months) is int and months in (12, 24)
    for result in (unit(sale_months=months)[0], whole):
        assert ("140%" in result.evidence) is complete
        assert ("비교 매매 0건" in result.evidence) is complete
        if complete:
            assert f"{months}개월간 비교 매매 0건" in result.evidence
        assert result.passed is result.value is result.threshold is None
    missing = unit(sale_months=months, public_price=None)[0]
    assert ("비교 매매 0건" in missing.evidence) is complete
    assert "140%" not in missing.evidence


@pytest.mark.parametrize("months", [12, 24])
@pytest.mark.parametrize("status", ["missing", "unreadable"])
def test_whole_house_completed_empty_search_preserves_public_price_failure(months, status):
    req = REQ.model_copy(update={"other_deposits": 0})
    options = dict(INPUTS, building_id="가상동", sale_months=months, public_status=status)
    price, _, senior = calculate_whole_house(req, FACTS, **options)
    assert price.status == senior.status == status
    assert f"{months}개월간 비교 매매 0건" in price.evidence
    assert "개별주택가격" in price.evidence and "140%" not in price.evidence
    assert price.value is price.threshold is price.passed is None
    # 매매 조회 자체가 실패했을 때는 대체 가격을 사용하지 않는다.
    options["sale_no_match"] = False
    failed = calculate_whole_house(req, FACTS, **options)[0]
    assert failed.status == "missing" and "0건" not in failed.evidence


def test_actual_sale_wins_and_does_not_use_adjusted_public_price():
    price, guarantee, senior = unit(sale_no_match=False, sale_price=150_000_000, sale_status="checked")
    assert price.value == 0.8 and price.passed is True
    assert "140%" not in price.evidence and "모의 고시자료" not in price.source
    assert guarantee.threshold is None and senior.value == 1.4


def test_no_implicit_debt_and_no_intermediate_truncation():
    req = REQ.model_copy(update={"deposit": 5, "monthly_rent": 350_000})
    price, limit, senior = unit(req=req, facts=RegistryFacts(), prior_deposits=None,
                                public_price=3, policy=RatioPolicy())
    assert "4.2원" in price.evidence and "119.05%" in price.evidence and "월세 제외" in price.evidence
    assert all(i.passed is i.value is None for i in (price, limit, senior))
    assert "140%" not in unit(req=req.model_copy(update={"deposit": 0}))[0].evidence


def test_whole_house_reference_uses_all_verified_amounts_and_never_one_room():
    evidence = WholeHouseEvidence(building_id="sample", as_of=DAY, owner_confirmed=True,
                                  prior_deposits=35_000_000)
    options = dict(INPUTS, building_id="sample", evidence=evidence)
    price, limit, senior = calculate_whole_house(REQ, FACTS, **options)
    assert "개별주택가격" in price.evidence and "호별 전세가율 산정 불가" in price.evidence
    assert "건물 전체 합산 175,000,000원" in price.evidence and "125.00%" in price.evidence
    assert price.value is price.passed is limit.threshold is None
    assert senior.value == float(Fraction(175, 100))
    for change in [{"evidence": None}, {"building_id": "other"}, {"sale_no_match": False},
                   {"sale_status": "unreadable"}, {"public_status": "missing"}, {"debt_status": "missing"}]:
        price, *_ = calculate_whole_house(REQ, FACTS, **(options | change))
        assert "140%" not in price.evidence and price.value is price.passed is None
