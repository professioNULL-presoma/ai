"""#24 PDF 판독부터 13항목 직렬화까지 외부 접속 없이 확인한다."""

from dataclasses import replace
from unittest.mock import Mock

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import storage
from engine import registry
from tests.check_flow import check_document
from engine.schema import CheckRequest, CheckResponse, ItemId, Score
from tests.market_cases import CASES, market_inputs
from tests.registry_demo import BASE, LOAN

REQUEST = CheckRequest.model_validate_json(CASES[1].read_bytes())
CANCELLED = LOAN + "\n2 1번근저당권설정등기말소 2025년2월1일"


def pdf(eul, *, unit="301"):
    with pymupdf.open() as doc:
        page = doc.new_page()
        text = BASE.replace("301호", unit + "호") + "【을구】\n" + eul
        page.insert_text((35, 48), text, fontname="korea", fontsize=12)
        return doc.tobytes()


def post_check(monkeypatch, body, data, **inputs):
    """테스트 전용 라우터. 앱에 경로를 추가하거나 S3로 접속하지 않는다."""
    api = FastAPI()
    download = Mock(return_value=(data, "application/pdf"))
    if data is None:
        download.side_effect = storage.StorageError("가상 조회 실패")
    monkeypatch.setattr(storage, "download_from_s3", download)

    @api.post("/check")
    def check(req: CheckRequest) -> CheckResponse:
        key = (req.registry_s3_key or "").strip()
        document = registry._download(key) if key else {"status": "missing"}
        return check_document(req, document, **inputs)

    with TestClient(api) as client:
        response = client.post("/check", json=body)
    if response.status_code == 200 and body.get("registry_s3_key"):
        download.assert_called_once_with(body["registry_s3_key"])
    else:
        download.assert_not_called()
    return response


def verify_pdf(monkeypatch, data, status, debt, *, submitted=True):
    body = REQUEST.model_dump(mode="json")
    if not submitted:
        body["registry_s3_key"] = None
    inputs = market_inputs(1)
    inputs["query"] = Mock(wraps=inputs["query"])
    response = post_check(monkeypatch, body, data, **inputs)
    assert response.status_code == 200
    inputs["query"].assert_called_once()
    assert all(value not in response.text for value in ["registry_s3_key", "fixtures/", "TESTMASK"])
    result = CheckResponse.model_validate_json(response.content)
    rows = {i.id: i for i in result.items}
    assert len(result.items) == len(rows) == 13
    assert rows["prior_mortgage"].value == debt
    assert rows["recent_transfer"].passed is None
    building = rows["illegal_building"]
    assert building.status == "missing" and building.passed is None
    assert "정부24" in building.evidence
    assert rows["jeonse_ratio"].passed
    for item in ["prior_mortgage", "title_restriction", "guarantee_insurance",
                 "senior_debt_ratio", "priority_repayment"]:
        assert rows[item].status == status
    assert rows["priority_repayment"].passed is None
    if debt is None:
        assert result.score == Score(checked=5, passed=5, missing=6)
        assert all(rows[i].value is None for i in ["guarantee_insurance", "senior_debt_ratio", "priority_repayment"])
    else:
        assert rows["recent_transfer"].status == "missing"
        assert result.score == Score(checked=9, passed=6 if debt else 9, missing=2)
        for item in ["prior_mortgage", "guarantee_insurance", "senior_debt_ratio"]:
            assert rows[item].passed is (debt == 0)
    return result


@pytest.mark.parametrize("eul,status,debt", [
    (LOAN, "checked", 120_000_000), (CANCELLED, "checked", 0), ("기록사항 없음", "checked", 0),
    (LOAN.replace("120", "***"), "unreadable", None),
])
def test_check_document_states(monkeypatch, eul, status, debt):
    verify_pdf(monkeypatch, pdf(eul), status, debt)


@pytest.mark.parametrize("submitted", [True, False])
def test_failed_download_and_absent_key(monkeypatch, submitted):
    verify_pdf(monkeypatch, None, "missing", None, submitted=submitted)


def test_different_unit_cannot_supply_debt(monkeypatch):
    verify_pdf(monkeypatch, pdf(LOAN, unit="302"), "unreadable", None)


@pytest.mark.parametrize("mode", ["timeout", "ambiguous", "no_result"])
@pytest.mark.parametrize("unit,expected", [("301", "checked"), ("302", "unreadable")])
def test_unit_check_survives_lookup_failure(monkeypatch, mode, unit, expected):
    response = post_check(monkeypatch, REQUEST.model_dump(mode="json"), pdf("기록사항 없음", unit=unit),
                          **market_inputs(1, mode))
    result = CheckResponse.model_validate_json(response.content)
    item = next(i for i in result.items if i.id == ItemId.PRIOR_MORTGAGE)
    assert item.status == expected
    assert item.passed is (True if unit == "301" else None)


@pytest.mark.parametrize("request_unit,document_unit", [
    ("301씨", "301"), ("301", "301씨"), ("4층 301", "301"), ("0301", "301"),
])
def test_ambiguous_or_conflicting_title_is_not_zero_debt(monkeypatch, request_unit, document_unit):
    body = REQUEST.model_dump(mode="json")
    body["address"] = body["address"].replace("301호", request_unit + "호")
    response = post_check(monkeypatch, body, pdf("기록사항 없음", unit=document_unit),
                          **market_inputs(1, "timeout"))
    result = CheckResponse.model_validate_json(response.content)
    item = next(i for i in result.items if i.id == ItemId.PRIOR_MORTGAGE)
    assert item.status == "unreadable" and item.passed is None and item.value is None


@pytest.mark.parametrize("day,debt", [("2025-01-31", 120_000_000), ("2025-02-01", 0)])
def test_contract_cutoff_includes_cancellation_day(monkeypatch, day, debt):
    body = {**REQUEST.model_dump(mode="json"), "contract_date": day}
    response = post_check(monkeypatch, body, pdf(CANCELLED), **market_inputs(1, configured=False))
    data = CheckResponse.model_validate_json(response.content)
    assert next(i.value for i in data.items if i.id == ItemId.PRIOR_MORTGAGE) == debt


@pytest.mark.parametrize("building_status,violation,expected,passed", [
    ("checked", True, "checked", False),
    ("checked", False, "checked", True),
    ("checked", None, "missing", None),
    ("unreadable", None, "unreadable", None),
])
def test_building_check_independent_from_registry(building_status, violation, expected, passed):
    req = REQUEST.model_copy(update={"registry_s3_key": None})
    inputs = market_inputs(1)
    query = inputs["query"]
    inputs["query"] = lambda *args: replace(query(*args), building_status=building_status, violation=violation)
    # 제출 키가 사라졌으므로 호출자에게 남아 있던 등기 기록은 무시한다.
    result = check_document(req, {"status": "parsed", "title": {"page": 1}}, **inputs)
    rows = {i.id: i for i in result.items}
    assert rows["illegal_building"].status == expected
    assert rows["illegal_building"].passed is passed
    assert rows["prior_mortgage"].status == "missing"


@pytest.mark.parametrize("change", [
    {"deposit": -1}, {"contract_date": "2026-02-29"}, {"address": ""},
    {"user_checks": {"jeonse_ratio": True}},
])
def test_invalid_request_never_fetches_pdf(monkeypatch, change):
    response = post_check(monkeypatch, {**REQUEST.model_dump(mode="json"), **change}, None)
    assert response.status_code == 422
