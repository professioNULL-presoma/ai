import json
from pathlib import Path

import pytest
from tests.registry_demo import sample
from pydantic import ValidationError

from engine import market, registry, stub
from engine.schema import (
    DISCLAIMER, CheckRequest, CheckResponse, ItemResult, RegistryFacts, Score, assert_no_verdict,
)

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.parent.name for p in FIXTURES.glob("*/request.json"))


def _request(case: str) -> CheckRequest:
    return CheckRequest.model_validate_json((FIXTURES / case / "request.json").read_text(encoding="utf-8"))


# ---------- passed와 status ----------

@pytest.mark.parametrize("status, passed, ok", [
    ("checked", True, True), ("checked", False, True), ("checked", None, False),
    ("missing", None, True), ("missing", True, False), ("missing", False, False),
    ("unreadable", None, True), ("unreadable", True, False), ("unreadable", False, False),
])
def test_passed_is_set_only_when_checked(status, passed, ok):
    data = {"id": "jeonse_ratio", "status": status, "passed": passed}
    if ok:
        assert ItemResult(**data).passed is passed
    else:
        with pytest.raises(ValidationError):
            ItemResult(**data)


@pytest.mark.parametrize("item_id", ["priority_repayment", "balance_day_registry"])
def test_info_item_has_null_passed_even_when_checked(item_id):
    assert ItemResult(id=item_id, status="checked", evidence="잔금일에 등기부를 다시 확인하세요").passed is None
    with pytest.raises(ValidationError):
        ItemResult(id=item_id, status="checked", passed=True)


def test_unknown_item_id_is_rejected():
    with pytest.raises(ValidationError):
        ItemResult(id="jeonse_rate", status="missing")


# ---------- 결론 표현 금지 ----------

@pytest.mark.parametrize("text", [
    "안전한 집입니다", "위험합니다", "위험해요", "전세사기로 보입니다", "사기다",
    "보증금을 돌려받을 수 있습니다", "보증금을 돌려받을 수 없습니다", "보증금을 돌려 받을수 없음",
    "보증금을 못 돌려받는다", "보증금을 돌려받지 못합니다", "반환이 보장됩니다", "확실합니다",
])
def test_verdict_is_rejected(text):
    with pytest.raises(ValueError):
        assert_no_verdict(text)
    with pytest.raises(ValidationError):
        ItemResult(id="jeonse_ratio", status="checked", passed=True, evidence=text)


@pytest.mark.parametrize("text", [
    "을구 1번 근저당 채권최고액 1억 2천만 원, 2024-03-02 접수",
    "HUG 전세보증금반환보증 가입 요건",
    "공사기간 2024-01-02부터 2024-06-30까지", "검사기관 한국부동산원",
])
def test_facts_are_accepted(text):
    assert assert_no_verdict(text) == text


# ---------- 요청·응답 ----------

def test_negative_amount_is_rejected():
    with pytest.raises(ValidationError):
        CheckRequest(address="가상로 1", deposit=-1, monthly_rent=0, contract_date="2026-12-20")


def test_unknown_user_check_is_rejected():
    with pytest.raises(ValidationError):
        CheckRequest(address="가상로 1", deposit=1, monthly_rent=0, contract_date="2026-12-20",
                     user_checks={"jeonse_ratio": True})


def test_registry_facts_reject_extra_fields():  # 임대인 이름 등은 market으로 넘기지 않는다
    with pytest.raises(ValidationError):
        RegistryFacts(owner_name="홍길동")


def test_score_passed_cannot_exceed_checked():
    with pytest.raises(ValidationError):
        Score(checked=1, passed=2, missing=0)


def test_response_json_and_notice_check():
    data = {"address": "가상로 1", "items": [{"id": "jeonse_ratio", "status": "checked", "passed": False, "value": 0.8}],
            "score": {"checked": 1, "passed": 0, "missing": 0}, "grade": "확인 필요", "notice": "전문가와 상담하시길 권합니다."}
    body = json.loads(CheckResponse(**data).model_dump_json())
    assert body["grade"] == "확인 필요" and body["items"][0]["id"] == "jeonse_ratio"
    assert body["disclaimer"] == DISCLAIMER and body["engine_version"] == "0.2.0"
    with pytest.raises(ValidationError):
        CheckResponse(**{**data, "notice": "안전한 집입니다."})


# ---------- stub과 테스트 물건 ----------

def _run(req: CheckRequest) -> tuple[list[ItemResult], RegistryFacts]:
    items, facts = sample(req)  # 실행 순서: registry → market(facts)
    return items + stub.load_items(req, "market_items.json", market.ITEM_IDS), facts


@pytest.mark.parametrize("case, failed, missing, debt", [
    ("01_all_pass", set(), set(), 0),
    ("02_senior_mortgage", {"senior_debt_ratio", "prior_mortgage"}, set(), 120_000_000),
    ("03_trust", {"title_restriction"}, set(), 0),
    ("04_jeonse_ratio_over", {"jeonse_ratio"}, set(), 0),
    ("05_no_registry", set(), {"senior_debt_ratio", "prior_mortgage", "title_restriction", "recent_transfer"}, None),
])
def test_stub_returns_fixture_items(case, failed, missing, debt):
    items, facts = _run(_request(case))
    assert {i.id for i in items} == {*registry.ITEM_IDS, *market.ITEM_IDS} and len(items) == 8
    assert {i.id for i in items if i.passed is False} == failed
    assert {i.id for i in items if i.status == "missing"} == missing
    assert facts.senior_debt_total == debt


def test_five_fixtures_with_unique_fake_addresses():
    addresses = {_request(c).address for c in CASES}
    assert len(CASES) == len(addresses) == 5
    assert all("가상구 테스트로" in a for a in addresses)  # 공개 레포: 실제 주소 금지


def test_stub_returns_missing_for_unknown_address():
    req = _request("01_all_pass").model_copy(update={"address": "등록되지 않은 주소"})
    items, facts = _run(req)
    assert len(items) == 8 and all(i.status == "missing" and i.passed is None for i in items)
    assert facts == RegistryFacts()


def test_fixture_user_checks_are_valid():
    for case in CASES:
        assert set(_request(case).user_checks) == {"contract_party", "deposit_account", "tax_arrears", "landlord_hug_list"}
