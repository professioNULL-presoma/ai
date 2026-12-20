"""계약일과 보증금, 선순위 담보채권의 경계값을 검증한다."""
import pytest

from engine.market.ratios import HugInputs, RatioPolicy, calculate
from engine.schema import CheckRequest, RegistryFacts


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


def test_overflowing_sum_is_not_scored():
    req = CheckRequest(address="가상구 테스트로", contract_date="2024-01-01", deposit=10**308, monthly_rent=0)
    facts = RegistryFacts(senior_debt_total=10**308, mortgage_dates=["2024-01-01"])
    _, _, senior = calculate(req, facts, public_price=1, public_source="가상 가격", prior_deposits=0,
                             policy=RatioPolicy(senior_limit="1.26"))
    assert senior.status == "missing" and senior.passed is senior.value is None
