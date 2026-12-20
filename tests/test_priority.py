from datetime import date

import pytest

from engine.market.priority import priority_repayment
from engine.schema import INFO_ITEM_IDS, CheckRequest, RegistryFacts


def _item(
    *dates, total=1_000_000, deposit=80_000_000,
    si="부산광역시", sgg="가상구", emd="가상동",
):
    req = CheckRequest(
        address="가상구 테스트로 101", deposit=deposit, monthly_rent=300_000, contract_date="2026-12-20",
    )
    facts = RegistryFacts(senior_debt_total=total, mortgage_dates=list(dates))
    item = priority_repayment(req, facts, si_nm=si, sgg_nm=sgg, emd_nm=emd)
    assert item.id == "priority_repayment" and item.id in INFO_ITEM_IDS
    assert item.model_dump(mode="json")["passed"] is None
    assert "제10조·제11조" in item.source and "부칙" in item.source
    return item


@pytest.mark.parametrize("received, threshold, cap", [
    ("2014-01-01", 60_000_000, "2,000"),
    ("2018-09-18", 60_000_000, "2,000"),
    ("2021-05-10", 60_000_000, "2,000"),
    ("2021-05-11", 70_000_000, "2,300"),
    ("2023-02-20", 70_000_000, "2,300"),
    ("2023-02-21", 85_000_000, "2,800"),
])
def test_busan_transitions(received, threshold, cap):
    item = _item(received)
    assert item.status == "checked" and item.threshold == threshold
    assert f"상한은 {cap}만 원" in item.evidence
    assert received in item.evidence and "종전 기준" in item.evidence


def test_first_active_receipt_is_a_reference_not_a_single_rule_for_all_creditors():
    item = _item("2024-03-02", "2022-01-10", "2023-08-01")
    assert item.threshold == 70_000_000
    assert "2022-01-10" in item.evidence and "권리별" in item.evidence


@pytest.mark.parametrize("amount", [84_999_999, 85_000_000, 85_000_001])
def test_confirmed_zero_mortgage_shows_table_only(amount):
    item = _item(total=0, deposit=amount)
    assert item.status == "checked" and item.value == amount and item.threshold == 85_000_000
    assert "0원" in item.evidence and "참고표" in item.evidence
    assert "주택 인도·주민등록" in item.evidence and "주택가액의 절반" in item.evidence
    assert "통과" not in item.evidence and "최초 접수일" not in item.evidence


@pytest.mark.parametrize("si, sgg, emd, threshold", [
    ("서울특별시", "가상구", "", 165_000_000),
    ("세종특별자치시", "", "가상동", 145_000_000),
    ("경기도", "수원시 가상구", "", 145_000_000),
    ("경기도", "남양주시", "호평동", 145_000_000),
    ("경기도", "남양주시", "화도읍", 75_000_000),
    ("경기도", "광주시", "", 85_000_000),
    ("경기도", "평택시", "", 85_000_000),
    ("경기도", "여주시", "", 75_000_000),
    ("부산광역시", "기장군", "", 75_000_000),
    ("인천광역시", "강화군", "", 75_000_000),
    ("제주특별자치도", "가상시", "", 75_000_000),
])
def test_regional_clauses(si, sgg, emd, threshold):
    item = _item("2024-01-01", si=si, sgg=sgg, emd=emd)
    assert item.status == "checked" and item.threshold == threshold
    assert si in item.evidence


@pytest.mark.parametrize("si, sgg, before, after, threshold_before, threshold_after", [
    ("세종특별자치시", "", "2016-03-30", "2016-03-31", 45_000_000, 60_000_000),
    ("세종특별자치시", "", "2018-09-17", "2018-09-18", 60_000_000, 100_000_000),
    ("경기도", "화성시", "2018-09-17", "2018-09-18", 50_000_000, 100_000_000),
    ("경기도", "파주시", "2018-09-17", "2018-09-18", 50_000_000, 60_000_000),
    ("경기도", "용인시 가상구", "2018-09-17", "2018-09-18", 60_000_000, 100_000_000),
    ("경기도", "김포시", "2021-05-10", "2021-05-11", 60_000_000, 130_000_000),
    ("경기도", "이천시", "2021-05-10", "2021-05-11", 50_000_000, 70_000_000),
])
def test_regional_changes(si, sgg, before, after, threshold_before, threshold_after):
    assert _item(before, si=si, sgg=sgg).threshold == threshold_before
    assert _item(after, si=si, sgg=sgg).threshold == threshold_after


@pytest.mark.parametrize("total, dates", [
    (None, []), (None, ["2024-01-01"]), (1, []), (0, ["2024-01-01"]),
    (1, ["2013-12-31"]), (1, [date.max]), (1, ["2020-01-01", date.max]),
])
def test_unknown_or_conflicting_mortgages_do_not_use_the_contract_date(total, dates):
    item = _item(*dates, total=total)
    assert item.status == "missing" and item.value is item.threshold is None
    assert "확인 필요" in item.evidence and "8,500" not in item.evidence


@pytest.mark.parametrize("si, sgg", [
    ("부산광역시", ""), ("경기도", "시흥시"), ("경기도", "남양주시"), ("경기도", "가상시"),
    ("인천광역시", "연수구"), ("", ""), ("가상광역시", "가상구"),
])
def test_unresolved_region_does_not_default_to_lowest_threshold(si, sgg):
    item = _item(total=0, si=si, sgg=sgg)
    assert item.status == "missing" and item.threshold is None
    assert "확인 필요" in item.evidence
