"""계약일과 보증금, 선순위 담보채권의 경계값을 검증한다."""
import pytest

from app.registry import parse_pages
from engine import registry
from engine.market.ratios import HugInputs, RatioPolicy, calculate
from engine.market.whole_house import calculate_whole_house
from engine.schema import CheckRequest, RegistryFacts
from tests.registry_demo import BASE


def check(dates, debt=10_000_000, deposit=10_000_000):
    req = CheckRequest(address="가상구 테스트로", contract_date="2024-01-01",
                       deposit=deposit, monthly_rent=0)
    facts = RegistryFacts(senior_debt_total=debt, mortgage_dates=dates)
    hug = HugInputs(house_price=100_000_000, price_source="가상 시세",
                    capital_area=False, debt_confirmed=True)
    return calculate(req, facts, sale_price=100_000_000, sale_source="가상 거래",
                     public_price=100_000_000, public_source="가상 가격", prior_deposits=0,
                     policy=RatioPolicy(jeonse_limit="0.7", senior_limit="1.26"), hug=hug)


@pytest.mark.parametrize("dates", [["2024-01-02"], ["2023-11-01", "2024-01-02"]])
def test_post_contract_mortgage_cannot_affect_decision(dates):
    sale, limit, senior = check(dates)
    assert sale.passed is True
    assert limit.passed is senior.passed is None


@pytest.mark.parametrize("debt", [59_999_999, 60_000_000, 60_000_001])
def test_proposed_separate_debt_guard(debt):
    _, limit, _ = check(["2024-01-01"], debt=debt)
    if debt > 60_000_000:
        assert limit.status == "missing" and limit.passed is None
        assert limit.value == 10_000_000 and limit.threshold == 90_000_000 - debt
        assert "60%" in limit.evidence and "별도 확인" in limit.evidence
    else:
        assert limit.threshold == 90_000_000 - debt and limit.passed is True


def test_extreme_request_is_not_an_exception():
    sale, _, senior = check(["2024-01-01"], deposit=10**335)
    assert sale.passed is senior.passed is None


@pytest.mark.parametrize("debt, dates", [(0, []), (10_000_000, ["2023-12-31"])])
def test_zero_deposit_never_earns_points(debt, dates):
    for item in check(dates, debt=debt, deposit=0):
        assert item.status == "missing" and item.passed is None
        assert item.value is item.threshold is None
        assert "보증금 0원" in item.evidence


def test_confirmed_zero_debt_is_valid_for_positive_deposit():
    assert all(i.passed is True for i in check([], debt=0))


def test_debt_condition_does_not_override_known_limit_failure():
    _, limit, _ = check(["2024-01-01"], debt=60_000_001, deposit=30_000_000)
    assert limit.status == "checked" and limit.passed is False
    assert limit.threshold == 29_999_999


@pytest.mark.parametrize("other,expected", [
    (None, None), (0, None), (69_999_999, None), (70_000_000, 1.4), (80_000_000, 1.5),
])
def test_partial_lease_amounts_only_check_the_user_total(other, expected):
    req = CheckRequest(address="가상동", contract_date="2026-12-20", deposit=70_000_000,
                       monthly_rent=0, other_deposits=other)
    # 유효한 보증금은 최소 7천만 원이다. 말소한 5천만 원과 계약 뒤의 6천만 원은 제외한다.
    doc = parse_pages([BASE + "\n【을구】\n"
                       "1 주택임차권 2024년3월1일 보증금 금30,000,000원\n"
                       "2 주택임차권 2024년4월1일 보증금 금40,000,000원\n"
                       "3 주택임차권 2024년5월1일\n"
                       "4 주택임차권 2024년6월1일 보증금 금50,000,000원\n"
                       "5 4번주택임차권등기말소 2026년12월20일\n"
                       "6 주택임차권 2026년12월21일 보증금 금60,000,000원"])
    _, facts = registry.evaluate(req, doc)
    assert facts.tenant_deposit_total is None
    assert "_tenant_deposit_subtotal" not in facts.model_dump_json()
    assert "_tenant_deposit_subtotal" not in RegistryFacts.model_json_schema()["properties"]
    price = dict(public_price=100_000_000, public_source="가상 가격", public_status="checked")
    for _, guarantee, senior in (calculate(req, facts, **price),
                                 calculate_whole_house(req, facts, building_id="가상동", **price)):
        assert guarantee.threshold is guarantee.passed is None
        assert senior.value == expected
        if expected is None:
            assert senior.status == "missing" and senior.passed is senior.threshold is None
            assert ("불일치" in senior.evidence) is (other is not None)
            assert "참고 비율" not in senior.evidence
        else:
            assert senior.status == "checked" and senior.passed is False
            assert "등기액 미확인" in senior.evidence


def test_overflowing_sum_is_not_scored():
    req = CheckRequest(address="가상구 테스트로", contract_date="2024-01-01", deposit=10**308, monthly_rent=0)
    facts = RegistryFacts(senior_debt_total=10**308, mortgage_dates=["2024-01-01"])
    _, _, senior = calculate(req, facts, public_price=1, public_source="가상 가격", prior_deposits=0,
                             policy=RatioPolicy(senior_limit="1.26"))
    assert senior.status == "missing" and senior.passed is senior.value is None
