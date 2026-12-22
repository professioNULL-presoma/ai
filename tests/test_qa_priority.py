"""계약일보다 늦게 접수된 담보를 단독 또는 혼합으로 주입해 확인한다."""
import pytest

from engine.market.priority import priority_repayment
from engine.schema import CheckRequest, RegistryFacts


@pytest.mark.parametrize("dates,expected", [
    (["2024-01-01"], "checked"),
    (["2024-01-02"], "missing"),
    (["2021-01-01", "2024-01-02"], "missing"),
])
def test_only_active_dates_as_of_contract(dates, expected):
    req = CheckRequest(address="가상구 테스트로", contract_date="2024-01-01",
                       deposit=10_000_000, monthly_rent=0)
    facts = RegistryFacts(senior_debt_total=10_000_000, mortgage_dates=dates)
    result = priority_repayment(req, facts, si_nm="부산광역시", sgg_nm="가상구", emd_nm="가상동")
    assert result.status == expected and result.passed is None
    if expected == "missing":
        assert result.threshold is result.value is None
        assert "계약일" in result.evidence


@pytest.mark.parametrize("received,expected", [
    ("2026-12-19", "checked"), ("2026-12-22", "checked"), ("2026-12-23", "missing"),
])
def test_receipt_must_be_within_reviewed_legal_range(received, expected):
    req = CheckRequest(address="가상구 테스트로", contract_date="2026-12-23",
                       deposit=10_000_000, monthly_rent=0)
    facts = RegistryFacts(senior_debt_total=10_000_000, mortgage_dates=[received])
    result = priority_repayment(req, facts, si_nm="부산광역시", sgg_nm="가상구", emd_nm="가상동")
    assert result.status == expected and result.passed is None
    if expected == "missing":
        assert "법령표 범위" in result.evidence
        assert result.threshold is result.value is None
