"""정식 앱의 /check에서 외부 자료만 가상 응답으로 바꿔 호실 대조를 검증한다."""

from unittest.mock import Mock

import pymupdf
import pytest

from app.services import storage
from engine import market, registry
from engine.market.address import registry_unit_issue
from engine.schema import CheckResponse
from tests.market_cases import market_inputs
from tests.registry_demo import BASE as HEADER, LOAN
from tests.test_check_pdf import pdf
from tests.test_service_market import REQ

DEPENDENT = {"prior_mortgage", "title_restriction", "recent_transfer",
             "guarantee_insurance", "senior_debt_ratio", "priority_repayment"}
BASE = "부산광역시 가상구 테스트로 101"


def check(client, monkeypatch, document, *, detail="301호", mode="normal", other=0):
    inputs = market_inputs(0, mode, configured=False)
    monkeypatch.setattr(market, "resolve", inputs["resolve_address"])
    # 호수 없는 건물 조회는 호별 전유부 표본을 적용하지 않는다.
    monkeypatch.setattr(market, "lookup", inputs["query"] if detail else lambda *_: market.Snapshot())
    download = Mock(return_value=(document, "application/pdf"))
    monkeypatch.setattr(storage, "download_from_s3", download)
    body = dict(REQ.model_dump(mode="json"), address=f"{BASE} {detail}".strip(), deposit=100_000_000,
                monthly_rent=0, other_deposits=other, user_checks={"landlord_hug_list": True})
    response = client.post("/check", json=body)
    assert response.status_code == 200
    download.assert_called_once_with(REQ.registry_s3_key)
    assert REQ.registry_s3_key not in response.text
    result = CheckResponse.model_validate_json(response.content)
    assert len(result.items) == 13
    return result, {i.id: i for i in result.items}


def assert_held(result, items):
    assert result.grade is None and result.registry_viewed_on is None
    assert "확인" in result.notice and "등기부" in result.notice
    for key in DEPENDENT:
        item = items[key]
        assert item.status == "unreadable"
        assert item.value is item.threshold is item.passed is None
        assert item.evidence and "확인" in item.evidence
    assert items["landlord_hug_list"].passed is True
    assert items["balance_day_registry"].passed is None


@pytest.mark.parametrize("loan,amount,ratio,passed", [
    ("기록사항 없음", 0, 1.0, 5), (LOAN, 120_000_000, 2.2, 3),
])
def test_only_the_requested_unit_can_supply_debt(client, monkeypatch, loan, amount, ratio, passed):
    good, expected = check(client, monkeypatch, pdf(loan))
    assert expected["prior_mortgage"].value == amount
    assert expected["senior_debt_ratio"].value == ratio
    assert (good.score.passed, good.score.checked) == (passed, 5)

    wrong, items = check(client, monkeypatch, pdf(loan, unit="302"))
    assert_held(wrong, items)
    assert "호수" in wrong.notice and "다릅니다" in wrong.notice
    assert (wrong.score.passed, wrong.score.checked, wrong.score.missing) == (2, 2, 9)
    assert all(items[k] == expected[k] for k in items.keys() - DEPENDENT)
    assert "120,000,000" not in wrong.model_dump_json()


@pytest.mark.parametrize("detail", [
    "4층 301호", "0301호", "301호 302호", "301", "", "제3층 [가상동 301]",
    "샘플빌 301단지 [가상동 301-1 외 2필지]", "제101동 제102동 제301호",
    "지하 제3층 제301호", "3층 301 1호", "B- 301호", "301호 [제302호]",
    "제101동 제4층 제301호 [가상동 101 외 1필지]", "301호 [가상동 101] 302호",
    "샘플빌 101 301호", "A101 301호", "샘플빌 B1 301호", "제○○○호 301호",
    "301호 [제302호 가상동 101]", "301호 [제4층 가상동 101]", "(지하) 301호",
    "101동 301호 [제102동 가상동 101]", "(가동) 나동 301호",
])
def test_inconsistent_or_unclear_address(client, monkeypatch, detail):
    result, items = check(client, monkeypatch, pdf(LOAN), detail=detail)
    assert_held(result, items)


@pytest.mark.parametrize("detail", [
    "101동 301호", "제101동 제3층 제301호", "A동 3층301호", "가동 301호",
    "샘플빌 2단지 제101동 제3층 제301호 [가상동 101-1 외 2필지]",
    "샘플빌(가상동) 제3층 제301호 [가상구 가상동 101-1]", "제3층제301호 [외 2필지]",
    "샘플빌101 제301호 (가상동, 샘플빌101)",
])
def test_masked_title_does_not_require_dong_or_address_search(client, monkeypatch, detail):
    result, items = check(client, monkeypatch, pdf(LOAN), detail=detail, mode="timeout")
    assert items["prior_mortgage"].value == 120_000_000
    assert items["prior_mortgage"].passed is False
    assert result.grade is not None and "동은 직접 대조" in result.notice
    assert items["senior_debt_ratio"].passed is None
    wrong, items = check(client, monkeypatch, pdf(LOAN, unit="302"), detail=detail, mode="timeout")
    assert_held(wrong, items)
    assert "호수가 다릅니다" in wrong.notice


@pytest.mark.parametrize("mode", ["no_result", "ambiguous", "timeout"])
def test_unit_check_is_independent_of_public_lookup(client, monkeypatch, mode):
    good, items = check(client, monkeypatch, pdf(LOAN), detail="제3층 제301호", mode=mode)
    assert items["prior_mortgage"].value == 120_000_000
    assert good.grade is not None
    wrong, items = check(client, monkeypatch, pdf(LOAN, unit="302"), mode=mode)
    assert_held(wrong, items)
    assert wrong.score.checked == 1


@pytest.mark.parametrize("other,expected", [(None, None), (0, 1.0), (40_000_000, 1.4)])
def test_exact_unit_keeps_zero_and_unknown_separate(client, monkeypatch, other, expected):
    result, items = check(client, monkeypatch, pdf("기록사항 없음"),
                          detail="제301호 [가상동 101]", other=other)
    assert items["prior_mortgage"].value == 0
    assert items["senior_debt_ratio"].value == expected
    assert result.grade is not None


def test_leading_zero_is_not_removed_to_match_a_different_public_record(client, monkeypatch):
    _, items = check(client, monkeypatch, pdf(LOAN, unit="0301"), detail="0301호")
    assert items["prior_mortgage"].value == 120_000_000
    assert items["senior_debt_ratio"].passed is None


@pytest.mark.parametrize("unit,loan", [
    ("제0층 제301호", LOAN), ("", LOAN), ("제3층 제302호", LOAN.replace("120", "***")),
])
def test_unverified_document_does_not_supply_a_view_date(client, monkeypatch, unit, loan):
    text = "열람일 2026년1월1일\n" + HEADER.replace("제3층 제301호", unit) + "【을구】\n" + loan
    with pymupdf.open() as doc:
        doc.new_page().insert_text((35, 48), text, fontname="korea", fontsize=12)
        result, items = check(client, monkeypatch, doc.tobytes())
    assert_held(result, items)
    assert "2026-01-01" not in result.notice and "30일" not in result.notice
    assert items["jeonse_ratio"].passed is True


def test_missing_upload_does_not_become_a_unit_error(client, monkeypatch):
    monkeypatch.setattr(registry, "_download", lambda _: {"status": "missing"})
    monkeypatch.setattr(market, "resolve", market_inputs(0, "timeout")["resolve_address"])
    result = client.post("/check", json=REQ.model_dump(mode="json")).json()
    assert all(i["status"] == "missing" for i in result["items"] if i["id"] in DEPENDENT)
    assert result["grade"] is None and "호수" not in result["notice"]


def test_compare_dong_only_when_structured_in_title():
    # 현재 마스킹 PDF에서는 동이 빠진다. 동이 제공된 자료와도 호수만으로 일치시키지 않는다.
    doc = {"status": "parsed", "title": {"page": 1, "dong": "101", "floor": 3, "unit": "301"}}
    assert registry_unit_issue(BASE + " 제101동 제3층 제301호", doc) is None
    assert registry_unit_issue(BASE + " 102동 301호", doc)
    assert registry_unit_issue(BASE + " 301호", doc)
    assert registry_unit_issue("샘플빌 제102동 제3층 제301호 [가상동 1 외 2필지]", doc)
    assert registry_unit_issue("샘플빌 제101동 제3층 제301호 [가상동 1 외 2필지]", doc) is None
    assert registry_unit_issue("제101동 제3층 제301호", doc)
    assert registry_unit_issue("제101동 제3층 제301호 [가상동 1]", doc) is None


def test_transfer_window_applies_only_to_the_matching_pdf(client, monkeypatch):
    monkeypatch.setenv("REGISTRY_RECENT_TRANSFER_DAYS", "90")
    good, items = check(client, monkeypatch, pdf(LOAN))
    assert items["recent_transfer"].threshold == 90 and good.score.checked == 6
    assert "소재지" in good.notice
    bad, items = check(client, monkeypatch, pdf(LOAN, unit="302"))
    assert_held(bad, items)
    assert bad.score.checked == 2
