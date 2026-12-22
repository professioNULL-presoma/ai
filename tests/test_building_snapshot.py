from types import SimpleNamespace

import pytest

from engine.registry.building import run_with_snapshot
from engine.schema import CheckRequest, ItemId

REQ = CheckRequest(address="가상주소", deposit=100, monthly_rent=0, contract_date="2026-12-01")


@pytest.mark.parametrize("status,use,flag,expected,passed", [
    ("missing", "아파트", False, "missing", None),
    ("unreadable", "아파트", False, "unreadable", None),
    ("checked", "아파트", None, "missing", None),
    ("checked", "아파트", "N", "unreadable", None),
    ("checked", "오피스텔", False, "checked", True),
    ("checked", "업무시설 (오피스텔)", None, "missing", None),
    ("checked", "오피스텔", True, "checked", False),
    ("checked", None, False, "missing", None),
    ("checked", "미상", False, "missing", None),
    ("checked", "근린생활시설", False, "checked", False),
    ("checked", "제1종 근린생활시설", True, "checked", False),
    ("checked", "제2종근린생활시설(사무소)", None, "checked", False),
    ("checked", "업무시설", False, "checked", False),
    ("checked", "업무시설(오피스텔)", False, "checked", True),
    ("checked", "공동주택", False, "checked", True),
    ("checked", "다가구주택", True, "checked", False),
    ("checked", "다세대주택", False, "checked", True),
])
def test_building_status(status, use, flag, expected, passed):
    data = SimpleNamespace(building_status=status, building_use=use, violation=flag, owner="가상소유자")
    items, facts = run_with_snapshot(REQ, data)
    item, = [i for i in items if i.id == ItemId.ILLEGAL_BUILDING]
    assert item.status == expected and item.passed is passed
    if use and "오피스텔" in use:
        assert "업무시설(오피스텔)" in item.evidence
    if use and "근린생활시설" in use:
        assert "주택 외" in item.evidence
        if flag is None:
            assert "위반건축물 표시 미확인" in item.evidence
    if expected == "missing":
        assert "정부24" in item.evidence and "변동사항" in item.evidence
    if expected == "unreadable":
        assert "원본" in item.evidence
    assert facts.senior_debt_total is None
    assert "가상소유자" not in str((items, facts))
