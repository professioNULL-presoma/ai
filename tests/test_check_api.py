import json
import logging
from functools import partial
from pathlib import Path

import pytest

from engine import registry, stub
from engine.check import run_check
from engine.schema import ItemStatus, RegistryFacts

FIXTURES = Path(__file__).parent / "fixtures"


def load(case: str) -> dict:
    return json.loads((FIXTURES / case / "request.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def fixture_market(monkeypatch):
    # 이 파일은 API 규격과 오류 응답을 확인한다. 실제 계산 경로는 test_service_market에서 검증한다.
    monkeypatch.setattr("app.routers.check.run_check", partial(run_check, market_run=stub.fixture_market))


@pytest.fixture
def fixture_registry(monkeypatch):
    """S3 대신 테스트 물건의 등기부 결과를 쓴다."""
    monkeypatch.setattr(
        registry, "run",
        lambda req: (stub.load_items(req, "registry_items.json", registry.ITEM_IDS), stub.load_facts(req)),
    )


def test_check_fixture(client, fixture_registry):
    res = client.post("/check", json=load("02_senior_mortgage"))
    assert res.status_code == 200
    body = res.json()
    assert body["grade"] == "주의"
    assert body["score"] == {"checked": 11, "passed": 9, "missing": 0}
    assert len(body["items"]) == 13
    assert "registry_s3_key" not in body
    assert body["disclaimer"] and body["engine_version"]


def test_unchecked_user_item_is_missing(client, fixture_registry):
    req = load("02_senior_mortgage")
    req["user_checks"] = {"contract_party": True, "tax_arrears": None}
    body = client.post("/check", json=req).json()
    items = {i["id"]: i for i in body["items"]}
    assert items["tax_arrears"]["status"] == "missing" and items["tax_arrears"]["passed"] is None
    assert items["deposit_account"]["status"] == "missing"
    assert body["score"]["missing"] == 3


def test_without_registry_key(client):
    # 등기부가 없으면 오류가 아니라 missing으로 응답한다.
    req = load("02_senior_mortgage")
    req.pop("registry_s3_key")
    req["address"] = "부산광역시 가상구 없는로 1"
    res = client.post("/check", json=req)
    assert res.status_code == 200
    body = res.json()
    items = {i["id"]: i for i in body["items"]}
    assert items["prior_mortgage"]["status"] == ItemStatus.MISSING
    # 1단계: 등기부 없이는 등급 없이 몇 개 중 몇 개 통과만
    assert body["grade"] is None
    assert "등기부를 올리면" in body["notice"]
    assert body["registry_viewed_on"] is None


@pytest.mark.parametrize("patch", [
    {"deposit": -1},
    {"contract_date": "2026-12"},
    {"user_checks": {"unknown": True}},
    {"address": ""},
    {"address": "   "},
])
def test_invalid_input(client, patch):
    req = {**load("02_senior_mortgage"), **patch}
    assert client.post("/check", json=req).status_code == 422


def test_internal_error_hides_detail(client, monkeypatch, caplog):
    secret = "갑구 1번 소유권이전 홍길동"

    def broken(req):
        raise RuntimeError(secret)

    monkeypatch.setattr(registry, "run", broken)
    with caplog.at_level(logging.INFO):
        res = client.post("/check", json=load("02_senior_mortgage"))
    assert res.status_code == 500
    assert secret not in res.text
    assert secret not in caplog.text
    assert "RuntimeError" in caplog.text


def test_log_has_no_address(client, monkeypatch, caplog):
    monkeypatch.setattr(registry, "run", lambda req: ([], RegistryFacts()))
    req = load("02_senior_mortgage")
    with caplog.at_level(logging.INFO):
        assert client.post("/check", json=req).status_code == 200
    assert "check 완료" in caplog.text
    assert req["address"] not in caplog.text
    assert req["registry_s3_key"] not in caplog.text


def test_other_deposits_is_optional_and_not_negative(client, fixture_registry):
    req = load("02_senior_mortgage")
    assert client.post("/check", json={**req, "other_deposits": 30_000_000}).status_code == 200
    assert client.post("/check", json={**req, "other_deposits": None}).status_code == 200
    assert client.post("/check", json={**req, "other_deposits": -1}).status_code == 422


def test_stale_registry_notice(client, monkeypatch):
    from datetime import date

    def viewed(day):
        def run(req):
            items = stub.load_items(req, "registry_items.json", registry.ITEM_IDS)
            facts = stub.load_facts(req).model_copy(update={"viewed_on": day})
            return items, facts
        return run

    req = load("02_senior_mortgage")  # 계약일 2026-12-20
    monkeypatch.setattr(registry, "run", viewed(date(2026, 12, 18)))
    body = client.post("/check", json=req).json()
    assert body["registry_viewed_on"] == "2026-12-18"
    assert "최신 등기부" not in body["notice"]

    monkeypatch.setattr(registry, "run", viewed(date(2026, 10, 1)))
    body = client.post("/check", json=req).json()
    assert "최신 등기부로 다시 확인" in body["notice"]
    assert body["grade"] == "주의"  # 안내만 붙고 등급은 그대로
