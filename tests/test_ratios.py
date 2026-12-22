import pytest
from pydantic import ValidationError

from engine.market.ratios import HugInputs, RatioPolicy, calculate
from engine.schema import CheckRequest, RegistryFacts

HUG = HugInputs(
    house_price=140_000_000, price_source="가상 다세대 공시가격 140%",
    capital_area=False, debt_confirmed=True,
)


def run(deposit=100_000_000, rent=0, debt=0, dates=None, other=None, registered=None, **options):
    req = CheckRequest(address="가상구 테스트로", contract_date="2026-12-20",
                       deposit=deposit, monthly_rent=rent)
    defaults = dict(sale_price=150_000_000, sale_source="가상 실거래", public_price=100_000_000,
                    public_source="가상 공시가격", prior_deposits=0, hug=HUG)
    if dates is None:
        dates = ["2024-01-01"] if debt else []
    facts = RegistryFacts(senior_debt_total=debt, mortgage_dates=dates)
    # 이미 구성된 내부 모델에 잘못된 값을 넣은 경우도 검증한다.
    if other is not None:
        req = req.model_copy(update={"other_deposits": other})
    if registered is not None:
        facts = facts.model_copy(update={"tenant_deposit_total": registered})
    return calculate(req, facts, **(defaults | options))


@pytest.mark.parametrize("debt,dates", [(0, ["2024-01-01"]), (1, []), (None, ["2024-01-01"])])
def test_conflicting_debt_holds_both_amount_comparisons(debt, dates):
    sale, guarantee, senior = run(debt=debt, dates=dates)
    assert sale.passed is True
    for item in guarantee, senior:
        assert item.status == "missing"
        assert item.passed is item.value is item.threshold is None


def test_unknown_thresholds_still_show_numbers_without_scoring():
    items = run(policy=RatioPolicy(jeonse_limit=None, senior_limit=None), hug=None)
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


@pytest.mark.parametrize("delta, passed", [(0, True), (1, False)])
def test_review_thresholds_require_opt_in_and_leave_guarantee_separate(delta, passed):
    options = dict(deposit=90_000_000 + delta, debt=36_000_000, sale_price=100_000_000, hug=None)
    sale, guarantee, senior = run(policy=RatioPolicy.review(), **options)
    assert (sale.threshold, senior.threshold) == (0.90, 1.26)
    assert sale.passed is senior.passed is passed
    assert guarantee.status == "missing" and guarantee.threshold is guarantee.passed is None
    default_sale, _, default_senior = run(**options)
    assert default_sale.threshold == 0.7 and default_sale.passed is False
    assert default_senior == senior


@pytest.mark.parametrize("amount, pct", [(0, "110.00%"), (20_000_000, "130.00%")])
def test_registered_leases_are_a_reference_only_without_proof_of_priority(amount, pct):
    _, limit, senior = run(debt=10_000_000, registered_deposits=amount, prior_deposits=None,
                           policy=RatioPolicy.review())
    assert f"주택임차권 보증금 {amount:,}원" in senior.evidence
    assert f"등기 기준 참고 비율 {pct} (점수 제외)" in senior.evidence
    assert "미등기" in senior.evidence and "주택임차권" in senior.source
    for item in limit, senior:
        assert item.status == "missing" and item.passed is item.threshold is item.value is None


@pytest.mark.parametrize("prior", [0, 20_000_000])
def test_confirmed_prior_total_replaces_registered_amount_in_both_comparisons(prior):
    _, limit, senior = run(debt=10_000_000, registered_deposits=20_000_000, prior_deposits=prior)
    assert limit.threshold == 116_000_000 - prior
    assert senior.value == (110_000_000 + prior) / 100_000_000
    assert "등기 기준" not in senior.evidence


@pytest.mark.parametrize("changes", [
    {"registered_deposits": None}, {"registered_deposits": False}, {"registered_deposits": -1},
    {"debt_status": "unreadable"}, {"debt_status": "missing"}, {"debt": None},
    {"dates": ["2026-12-21"]}, {"public_status": "unreadable"}, {"public_source": " "},
])
def test_no_registered_reference_from_unknown_or_stale_values(changes):
    _, limit, senior = run(**(dict(debt=10_000_000, prior_deposits=None, registered_deposits=20_000_000)
                             | changes))
    assert "등기 기준" not in senior.evidence
    assert limit.passed is senior.passed is senior.threshold is senior.value is None


@pytest.mark.parametrize("other, registered, ratio", [
    (0, 0, 1.1), (20_000_000, None, 1.3),
    (20_000_000, 20_000_000, 1.3), (30_000_000, 20_000_000, 1.4),
])
def test_user_total_counts_once_for_ratio_only(other, registered, ratio):
    _, limit, senior = run(debt=10_000_000, other=other, registered=registered, prior_deposits=None)
    assert senior.status == "checked" and senior.threshold == 1.26
    assert senior.value == ratio and senior.passed is (ratio <= 1.26)
    assert "사용자 입력" in senior.source and "실제 선순위 별도 확인" in senior.evidence
    assert ("등기액 미확인" if registered is None else "별도 가산 없음") in senior.evidence
    assert limit.passed is limit.threshold is None


@pytest.mark.parametrize("delta,passed", [(-1, True), (0, True), (1, False)])
def test_request_defaults_and_one_won_boundaries(delta, passed):
    req = CheckRequest(address="가상동", contract_date="2026-12-20", deposit=70_000_000 + delta,
                       monthly_rent=0, other_deposits=36_000_000)
    facts = RegistryFacts(senior_debt_total=20_000_000, mortgage_dates=["2024-01-01"],
                          tenant_deposit_total=10_000_000)
    sale, limit, senior = calculate(req, facts, sale_price=100_000_000, sale_source="가상 매매",
                                    public_price=100_000_000, public_source="가상 공시가격", hug=HUG)
    assert (sale.threshold, senior.threshold) == (0.70, 1.26)
    assert sale.passed is senior.passed is passed
    assert senior.value == (126_000_000 + delta) / 100_000_000
    assert limit.status == "missing" and limit.threshold is None


@pytest.mark.parametrize("status", ["missing", "unreadable"])
def test_user_total_never_revives_stale_registry_amount(status):
    _, limit, senior = run(debt_status=status, other=0, registered=13_000_000, prior_deposits=None)
    assert limit.status == senior.status == status
    assert senior.value is senior.passed is None
    assert "13,000,000" not in senior.evidence


@pytest.mark.parametrize("other", [0, 9_999_999, -1, False, "10000000"])
def test_conflicting_or_malformed_user_total_never_confirms_a_comparison(other):
    sale, limit, senior = run(registered=10_000_000, prior_deposits=0, other=other)
    assert sale.passed is True
    assert "사용자가 입력한" in senior.evidence
    assert senior.passed is senior.value is limit.passed is limit.threshold is None


@pytest.mark.parametrize("bad", [False, True, "0", 0.5, -1])
def test_other_deposits_requires_won_amount_without_coercion(bad):
    with pytest.raises(ValidationError):
        CheckRequest(address="가상동", contract_date="2026-12-20", deposit=1, monthly_rent=0, other_deposits=bad)


def test_verified_priority_is_not_all_other_deposits():
    _, limit, senior = run(registered=10_000_000, other=30_000_000, prior_deposits=20_000_000)
    assert senior.value == 1.2 and limit.threshold == 106_000_000
    _, limit, senior = run(other=10_000_000, prior_deposits=20_000_000)
    assert "불일치" in senior.evidence and senior.value is limit.threshold is None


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
