"""공공자료 조회와 등기 상태를 13개 체크리스트 항목까지 전달한다."""

from dataclasses import replace
from datetime import date

import pytest

from engine.market.detached_sales import DetachedSales
from engine.schema import CheckResponse, RegistryFacts
from scripts.market_report import build, render
from tests.market_cases import inspect_case
from tests.test_checklist import assemble
from tests.test_house_flow import BUILDING, HOUSE, OFFICE, PROOF, inspect


def test_same_building_price_adjusted_per_square_metre_before_ratio():
    req, reg, facts, report = inspect_case(0, "area_adjustment")
    data = report.snapshot
    # 59.9㎡ × (200만 원/㎡ + 240만 원/㎡) ÷ 2. 해제된 동일면적은 제외한다.
    assert data.trade_count == 2 and data.market_price == 131_780_000
    item = report.items[0]
    assert item.value == pytest.approx(req.deposit / 131_780_000)
    assert all(s in item.source for s in ["3개월", "㎡당", "2건", "2026-12-15"])
    assert "참고 주택가격" not in item.evidence
    assert assemble(req, reg, facts, report.items).score.checked == 10


def test_only_a_completed_search_may_show_a_reference_ratio_and_neither_scores():
    scores = []
    for mode in ("no_sales", "sale_timeout"):
        req, reg, facts, report = inspect_case(0, mode)
        price, guarantee, senior, priority = report.items
        assert report.snapshot.market_no_match is (mode == "no_sales")
        assert report.snapshot.market_price is None and report.snapshot.public_price == 100_000_000
        assert price.status == "missing" and price.value is price.passed is price.threshold is None
        assert guarantee.threshold is None and senior.value == 0.8
        assert priority.passed is None
        if mode == "no_sales":
            assert "57.14%" in price.evidence and "140,000,000원" in price.evidence
            assert "12개월" in price.source and "기준일 2026-01-01" in price.source
        else:
            assert "140%" not in price.evidence and "0건" not in price.source
        result = assemble(req, reg, facts, report.items)
        assert len(result.items) == 13 and CheckResponse.model_validate_json(result.model_dump_json()) == result
        scores.append(result.score)
    assert scores[0] == scores[1] and scores[0].checked == 9


def test_no_sales_after_proven_officetel_match_uses_nts_price_only_for_reference():
    office = replace(OFFICE, market_status="missing", market_price=None, market_date=None,
                     trade_count=0, market_no_match=True, market_months=12)
    price, guarantee, senior, _ = inspect(office, evidence=None, prior_deposits=0)
    assert "기준시가 60,000,000원" in price.evidence and "11.90%" in price.evidence
    assert price.value is price.passed is guarantee.passed is None and senior.value == 0.5
    for conflict in (dict(trade_count=1), dict(market_date=date(2026, 11, 1)),
                     dict(building_status="missing"), dict(building_status="unreadable"),
                     dict(market_status="unreadable"), dict(public_status="missing")):
        item = inspect(replace(office, **conflict), evidence=None, prior_deposits=0)[0]
        assert "140%" not in item.evidence


@pytest.mark.parametrize("months,show", [(0, False), (3, False), (6, False), (12, True), (24, True)])
def test_whole_building_uses_combined_claims_only_after_complete_empty_search(months, show):
    house = replace(HOUSE, sales=DetachedSales(months=months))
    data = replace(BUILDING, whole_house=house)
    price, limit, senior, _ = inspect(data, evidence=PROOF)
    # 합산 6천만 원 ÷ (개별주택가격 8천만 원 × 140%)
    assert ("53.57%" in price.evidence) is show
    if show:
        assert f"{months}개월" in price.evidence
    assert price.value is price.passed is limit.threshold is None and senior.value == 0.75
    assert "140%" not in inspect(data, evidence=None, prior_deposits=0)[0].evidence


@pytest.mark.parametrize("status", ["checked", "missing", "unreadable"])
def test_priority_uses_region_and_registry_even_when_no_trade(status):
    facts = RegistryFacts(senior_debt_total=20_000_000, mortgage_dates=["2021-05-11", "2023-02-21"])
    *_, report = inspect_case(0, "no_sales", override_facts=facts, debt_status=status)
    price, _, _, guide = report.items
    assert "57.14%" in price.evidence
    assert guide.status == status and guide.passed is None and "140%" not in guide.evidence
    if status == "checked":
        assert "부산광역시" in guide.evidence and guide.threshold == 70_000_000
        assert "7,000만 원" in guide.evidence and "8,500만 원" in guide.evidence
    else:
        assert guide.value is guide.threshold is None


def test_report_distinguishes_timeout_from_confirmed_zero():
    rows = {row["scenario"]: row for row in build()}
    assert rows["no_sales"]["market_no_match"] and not rows["sale_timeout"]["market_no_match"]
    assert "비교 거래 0건" in render([rows["no_sales"]])
    assert "비교 거래 미확인" in render([rows["sale_timeout"]])
