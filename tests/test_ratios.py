import pytest
from pydantic import ValidationError

from engine.market.ratios import HugInputs, RatioPolicy, calculate
from engine.schema import CheckRequest, RegistryFacts

# 모두 합성 자료. 두 비율의 경계값은 비교 로직을 검증하기 위한 테스트 설정이다.
POLICY = RatioPolicy(jeonse_limit="0.7", senior_limit="1.26")
HUG = HugInputs(
    house_price=140_000_000, price_source="가상 다세대 공시가격 140%",
    capital_area=False, debt_confirmed=True,
)


def run(deposit=100_000_000, rent=0, debt=0, dates=None, **options):
    req = CheckRequest(address="가상구 테스트로", contract_date="2026-12-20",
                       deposit=deposit, monthly_rent=rent)
    defaults = dict(sale_price=150_000_000, sale_source="가상 실거래", public_price=100_000_000,
                    public_source="가상 공시가격", prior_deposits=0, policy=POLICY, hug=HUG)
    if dates is None:
        dates = ["2024-01-01"] if debt else []
    facts = RegistryFacts(senior_debt_total=debt, mortgage_dates=dates)
    return calculate(req, facts, **(defaults | options))


@pytest.mark.parametrize("debt,dates", [(0, ["2024-01-01"]), (1, []), (None, ["2024-01-01"])])
def test_conflicting_debt_holds_both_amount_comparisons(debt, dates):
    sale, guarantee, senior = run(debt=debt, dates=dates)
    assert sale.passed is True
    for item in guarantee, senior:
        assert item.status == "missing"
        assert item.passed is item.value is item.threshold is None


def test_unknown_thresholds_still_show_numbers_without_scoring():
    items = run(policy=RatioPolicy(), hug=None)
    assert [i.id for i in items] == ["jeonse_ratio", "guarantee_insurance", "senior_debt_ratio"]
    assert [i.value for i in items] == [2 / 3, None, 1]
    assert all(i.status == "missing" and i.passed is None and i.threshold is None for i in items)
    assert all(i.source and i.evidence for i in items)


@pytest.mark.parametrize("delta, expected", [(0, True), (1, False)])
def test_exact_comparisons_before_display_rounding(delta, expected):
    sale, guarantee, senior = run(deposit=105_000_000 + delta, debt=16_000_000,
                                  prior_deposits=5_000_000)
    assert sale.threshold == 0.7 and senior.threshold == 1.26
    assert guarantee.threshold == 105_000_000
    assert all(i.passed is expected for i in (sale, guarantee, senior))
    assert "가상 실거래" in sale.source and "가상 공시가격" in senior.source


def test_passes_price_only_but_exceeds_remaining_limit():
    _, guarantee, senior = run(debt=30_000_000)
    assert guarantee.value < 126_000_000  # 단순히 공시가격의 126%와 비교한 경우
    assert guarantee.threshold == 96_000_000 and guarantee.passed is False
    assert "차감 전" in guarantee.evidence and "khug.or.kr" in guarantee.source
    assert senior.value == 1.3 and senior.passed is False


@pytest.mark.parametrize("options", [
    {"debt": None}, {"prior_deposits": None}, {"prior_deposits": -1},
    {"prior_deposits": False}, {"debt_status": "missing"},
])
def test_unknown_claims_are_not_zero(options):
    sale, guarantee, senior = run(**options)
    assert sale.passed is True
    assert all(i.status == "missing" and i.passed is None for i in (guarantee, senior))
    assert all(i.passed for i in run(debt=0, prior_deposits=0))


def test_debt_unreadable_overrides_stale_sum():
    sale, guarantee, senior = run(debt_status="unreadable")
    assert sale.status == "checked"
    assert all(i.status == "unreadable" and i.passed is None for i in (guarantee, senior))


@pytest.mark.parametrize("options", [{"sale_price": 0}, {"sale_source": " "}, {"sale_price": None}])
def test_incomplete_prices_do_not_affect_independent_items(options):
    sale, guarantee, senior = run(public_status="unreadable", **options)
    assert sale.status == "missing" and sale.value is None
    assert senior.status == "unreadable" and senior.passed is None
    assert guarantee.status == "checked"  # 적용 주택가격은 별도 입력


def test_unverified_mortgage_priority_blocks_guarantee_comparison_only():
    _, guarantee, senior = run(debt=1, hug=HUG.model_copy(update={"debt_confirmed": False}))
    assert guarantee.status == "missing" and guarantee.threshold is None
    assert senior.status == "checked"


@pytest.mark.parametrize("capital, expected", [(False, False), (True, True)])
def test_regional_ceiling_and_rent_conversion(capital, expected):
    hug = HugInputs(house_price=900_000_000, price_source="가상 시세", capital_area=capital,
                    debt_confirmed=True, rent_conversion_rate="0.065")
    sale, guarantee, _ = run(deposit=400_000_000, rent=650_000, hug=hug)
    assert "월세 제외" in sale.evidence
    assert guarantee.threshold == (580_000_000 if capital else 380_000_000)
    assert guarantee.passed is expected


def test_monthly_rent_does_not_reduce_house_price_limit_twice():
    hug = HugInputs(**HUG.model_dump(exclude={"rent_conversion_rate"}), rent_conversion_rate="0.065")
    assert run(rent=650_000, hug=hug)[1].threshold == 126_000_000
    assert run(rent=650_000)[1].status == "missing"


def test_no_negative_limit_or_zero_deposit_approval():
    guarantee = run(debt=200_000_000)[1]
    assert guarantee.threshold == 0 and guarantee.passed is False
    assert run(deposit=0)[1].passed is None


def test_incomplete_policy_or_inconsistent_hug_input_rejected():
    with pytest.raises(ValidationError):
        RatioPolicy(jeonse_limit=0)
    with pytest.raises(ValidationError):
        HugInputs(house_price=1, capital_area=False, price_source=" ")
