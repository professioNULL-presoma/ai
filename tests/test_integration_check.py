import csv
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.services import storage
from engine import market
from engine.schema import Grade
from tests.market_cases import market_inputs
from tests.registry_demo import LOAN
from tests.test_check_pdf import pdf

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("integration_check", ROOT / "scripts" / "integration_check.py")
ic = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ic  # dataclass가 모듈을 찾을 수 있게
spec.loader.exec_module(ic)

FIXTURES = Path(__file__).parent / "fixtures"


def load(case: str) -> dict:
    return json.loads((FIXTURES / case / "request.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def fixture_market(monkeypatch):
    # /check는 등기부가 없는 1단계에서도 시세를 조회한다.
    inputs = market_inputs(1, configured=False)
    monkeypatch.setattr(market, "resolve", inputs["resolve_address"])
    monkeypatch.setattr(market, "lookup", inputs["query"])


def _stage1(client) -> dict:
    req = load("02_senior_mortgage")
    req.pop("registry_s3_key")
    return client.post("/check", json=req).json()


def test_stage1_response_follows_rules(client):
    assert ic.check_response(_stage1(client), stage=1) == []


def test_stage2_missing_viewed_on_is_note_not_failure(client, monkeypatch):
    # 저장소만 대체하고 열람일 없는 가상 PDF를 실제 판독 경로로 보낸다.
    monkeypatch.setattr(storage, "download_from_s3", lambda key: (pdf(LOAN), "application/pdf"))
    response = client.post("/check", json=load("02_senior_mortgage"))
    assert response.status_code == 200
    body = response.json()
    assert next(i for i in body["items"] if i["id"] == "prior_mortgage")["value"] == 120_000_000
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


def test_priority_only_is_not_scored_market(client, monkeypatch, capsys):
    # 가상 조회 실패와 주소 모호 응답을 조합해 마지막 단계의 안내만 확인되는 경우를 재현한다.
    monkeypatch.setattr(storage, "download_from_s3", lambda key: (pdf(LOAN), "application/pdf"))
    row = load("02_senior_mortgage")

    def stages(mode):
        inputs = market_inputs(1, mode, configured=False)
        monkeypatch.setattr(market, "resolve", inputs["resolve_address"])
        monkeypatch.setattr(market, "lookup", inputs["query"])
        return [ic._post(client, ic._payload(row, s3_key=key), stage=i)
                for i, key in enumerate((None, row["registry_s3_key"]), start=1)]

    priority_only, missing = stages("api_error"), stages("ambiguous")
    results = [{"case_id": f"X{i:03}", "label": "가상", "stages": priority_only if i < 18 else missing}
               for i in range(52)]
    monkeypatch.setattr(ic, "run_local", lambda *args, **kwargs: (results, []))
    code = ic.main(["--answers", __file__, "--limit", "0", "--require-market"])
    text = capsys.readouterr().out
    assert code == 1 and "시세 항목을 하나라도 확인한 사례: 18/52" in text
    assert "점수 대상 시세 항목(전세가율·보증보험·선순위)을 확인한 사례가 없음" in text
    assert "마지막 단계 점수 대상 시세 확인: 0/52 (--require-market 기준, 안내 제외)" in text
    assert "1단계 점수 대상 시세 1개 이상 확인 0/52 (전세가율 0, 보증보험 0, 선순위 0) · 최우선변제 안내 0/52" in text
    assert "2단계 점수 대상 시세 1개 이상 확인 0/52 (전세가율 0, 보증보험 0, 선순위 0) · 최우선변제 안내 18/52" in text


def test_market_coverage_counts_cases_per_stage_not_passes(client):
    body = _stage1(client)
    for item in body["items"]:
        if item["id"] in {"jeonse_ratio", "guarantee_insurance"}:
            item.update(status="checked", passed=False)
        elif item["id"] == "senior_debt_ratio":
            item.update(status="unreadable", passed=None)
    first = ic.StageResult(200, 0.1, body)
    failed = ic.StageResult(502, 0.1, None, ["HTTP 502"])
    text, code = ic.report([{"case_id": "X", "label": "가상", "stages": [first]},
                            {"case_id": "Y", "label": "가상", "stages": [first, failed]}],
                           [], require_market=True)
    assert code == 1 and "Y 2단계: HTTP 502" in text
    assert "시세 항목을 하나라도 확인한 사례: 1/2" in text
    assert "마지막 단계 점수 대상 시세 확인: 1/2" in text
    assert "1단계 점수 대상 시세 1개 이상 확인 2/2 (전세가율 2, 보증보험 2, 선순위 0)" in text
    assert "2단계 점수 대상 시세 1개 이상 확인 0/1" in text


@pytest.mark.parametrize("raw,expected", [("", None), ("미확인", None), ("0", 0), ("5000000", 5000000)])
def test_csv_deposits_reach_check_only_when_known(tmp_path, raw, expected):
    row = load("02_senior_mortgage")
    answers = tmp_path / "input.csv"
    (tmp_path / "registry.pdf").write_bytes(pdf(LOAN))
    with answers.open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["case_id", "label", "split", "registry_pdf", "address", "deposit", "contract_date",
                         "other_deposits"])
        writer.writerow(["X", "가상", "개발", "registry.pdf", row["address"], row["deposit"], "2026-12-18", raw])
    results, problems = ic.run_local(answers, split="개발", limit=0)
    assert not problems
    first, second = [next(i for i in stage.response["items"] if i["id"] == "senior_debt_ratio")
                     for stage in results[0]["stages"]]
    assert first["passed"] is first["value"] is None
    if expected is None:
        assert second["passed"] is second["value"] is None
    else:
        assert second["value"] == pytest.approx((row["deposit"] + 120_000_000 + expected) / 130_000_000)


@pytest.mark.parametrize("header,value", [
    ("other_deposits", "50,000,000"), ("other_deposits,other_deposits", "50000000,0"),
    ("other_deposits,registry_pdf", "50000000"),
])
def test_misaligned_amount_is_rejected_before_either_run(tmp_path, header, value):
    from eval.run_eval import run

    answers = tmp_path / "input.csv"
    answers.write_text(f"case_id,{header}\nX,{value}\n", encoding="utf8")
    with pytest.raises(ValueError, match="정답 CSV"):
        ic.run_local(answers, split=None, limit=0)
    with pytest.raises(ValueError, match="정답 CSV"):
        run(answers)
