import importlib.util
import json
import sys
from pathlib import Path

import pytest

from engine import registry, stub
from engine.schema import Grade

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("integration_check", ROOT / "scripts" / "integration_check.py")
ic = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ic  # dataclass가 모듈을 찾을 수 있게
spec.loader.exec_module(ic)

FIXTURES = Path(__file__).parent / "fixtures"


def load(case: str) -> dict:
    return json.loads((FIXTURES / case / "request.json").read_text(encoding="utf-8"))


@pytest.fixture
def fixture_registry(monkeypatch):
    monkeypatch.setattr(
        registry, "run",
        lambda req: (stub.load_items(req, "registry_items.json", registry.ITEM_IDS), stub.load_facts(req)),
    )


def _stage1(client) -> dict:
    req = load("02_senior_mortgage")
    req.pop("registry_s3_key")
    return client.post("/check", json=req).json()


def test_stage1_response_follows_rules(client):
    assert ic.check_response(_stage1(client), stage=1) == []


def test_stage2_missing_viewed_on_is_note_not_failure(client, fixture_registry):
    body = client.post("/check", json=load("02_senior_mortgage")).json()
    assert body["registry_viewed_on"] is None  # 테스트 물건에는 열람일이 없다
    assert ic.check_response(body, stage=2) == []
    assert ic.check_notes(body, stage=2) == ["2단계인데 열람일을 못 읽음 (권리 판독은 그대로)"]
    s = ic.StageResult(200, 0.1, body, [], ic.check_notes(body, stage=2))
    text, code = ic.report([{"case_id": "X001", "label": "정상", "address": "가상", "stages": [s]}],
                           [], require_market=False)
    assert code == 0 and "참고 1건" in text


def test_zero_cases_fails():
    text, code = ic.report([], [], require_market=True)
    assert code == 1 and "0건" in text
    _, code = ic.report([], [], require_market=False)
    assert code == 1


def test_grade_null_rule_and_missing_items(client):
    body = _stage1(client)
    body["grade"] = Grade.GOOD.value  # 등기부 항목이 하나도 확인 안 됐는데 등급이 있음
    body["items"] = body["items"][:-1]
    problems = ic.check_response(body, stage=1)
    assert any("등급 null 규칙" in p for p in problems)
    assert any(p.startswith("빠진 항목") for p in problems)


def test_broken_response_is_reported(client):
    assert ic.check_response({"grade": None}, stage=1) == ["응답 형식 오류: ValidationError"]


def test_require_market_fails_when_nothing_checked(client):
    body = _stage1(client)
    for item in body["items"]:
        if item["id"] in {m.value for m in ic.MARKET_IDS}:
            item.update(status="missing", passed=None)
    s = ic.StageResult(200, 0.1, body)
    results = [{"case_id": "X001", "label": "정상", "address": "가상", "stages": [s]}]
    text, code = ic.report(results, [], require_market=False)
    assert code == 0 and "경고: 시세 항목이 전부 확인 못 함" in text
    _, code = ic.report(results, [], require_market=True)
    assert code == 1


def test_report_does_not_print_address(client):
    s = ic.StageResult(200, 0.1, _stage1(client))
    results = [{"case_id": "X001", "label": "정상", "address": "가상시 비밀동 7", "stages": [s]}]
    text, _ = ic.report(results, [], require_market=False)
    assert "비밀동" not in text
