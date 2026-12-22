from types import SimpleNamespace

import pytest

from engine.registry.building import run_with_snapshot
from engine.schema import CheckRequest, ItemId

REQ = CheckRequest(address="가상주소", deposit=100, monthly_rent=0, contract_date="2026-12-01")


@pytest.mark.parametrize("status,use,flag,expected,passed", [
    ("missing", "아파트", False, "missing", None),
    ("unreadable", "아파트", False, "unreadable", None),
    ("checked", "아파트", None, "unreadable", None),
    ("checked", "아파트", "N", "unreadable", None),
    ("checked", "오피스텔", False, "unreadable", None),
    ("checked", None, False, "unreadable", None),
    ("checked", "다가구주택", True, "checked", False),
    ("checked", "다세대주택", False, "checked", True),
])
def test_building_status(status, use, flag, expected, passed):
    data = SimpleNamespace(building_status=status, building_use=use, violation=flag, owner="가상소유자")
    items, facts = run_with_snapshot(REQ, data)
    item, = [i for i in items if i.id == ItemId.ILLEGAL_BUILDING]
    assert item.status == expected and item.passed is passed
    if expected == "unreadable":
        assert "원본" in item.evidence
    assert facts.senior_debt_total is None
    assert "가상소유자" not in str((items, facts))
