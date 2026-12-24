import csv
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("run_eval", ROOT / "eval" / "run_eval.py")
run_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_eval)

ANSWERS = ROOT / "eval" / "answers.csv"


def _copy(tmp_path: Path, edit=None) -> Path:
    rows = list(csv.DictReader(ANSWERS.open(encoding="utf-8-sig")))
    if edit:
        edit(rows)
    out = tmp_path / "answers.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return out


def test_fixture_answers_all_agree():
    summary, cases = run_eval.run(ANSWERS)
    m = summary["metrics"]
    assert m["cases"] == 5
    assert m["grade_agreement"] == 1.0
    assert m["damage_recall"] == 1.0
    assert m["normal_false_alarm"] == 0.0
    assert m["item_agreement"] == 1.0
    assert all(c.result == "일치" for c in cases)


def test_same_input_same_result():
    a, ca = run_eval.run(ANSWERS)
    b, cb = run_eval.run(ANSWERS)
    assert a == b
    assert ca == cb


def test_user_checks_are_ignored():
    # 테스트 물건 request.json에는 사용자 체크가 true로 들어 있지만 평가에서는 비운다
    _, cases = run_eval.run(ANSWERS)
    f01 = next(c for c in cases if c.case_id == "F01")
    assert (f01.checked, f01.missing) == (7, 4)


def test_all_pass_scenario_fills_user_checks():
    summary, cases = run_eval.run(ANSWERS, user_checks="all_pass")
    f01 = next(c for c in cases if c.case_id == "F01")
    assert (f01.checked, f01.missing) == (11, 0)
    assert summary["user_checks"] == run_eval.USER_SCENARIOS["all_pass"]
    req = run_eval.build_request({"address": "가상시 가상로 1", "deposit": "1", "contract_date": "2026-01-01"},
                                 "all_pass")
    assert req.user_checks == {k.value: True for k in run_eval.USER_CHECK_IDS}


def test_default_scenario_is_empty_and_unknown_is_rejected():
    summary, _ = run_eval.run(ANSWERS)
    assert summary["user_checks"] == run_eval.USER_SCENARIOS["none"]
    with pytest.raises(ValueError):
        run_eval.run(ANSWERS, user_checks="yes")


def test_report_skips_delta_across_scenarios():
    summary, cases = run_eval.run(ANSWERS)
    other = {**summary, "user_checks": run_eval.USER_SCENARIOS["all_pass"]}
    assert "지난번" in run_eval.report(summary, cases, summary)
    assert "지난번" not in run_eval.report(other, cases, summary)
    # 시나리오 기록이 없는 예전 실행은 비움으로 본다
    old = {k: v for k, v in summary.items() if k != "user_checks"}
    assert "지난번" in run_eval.report(summary, cases, old)
    assert run_eval.report(other, cases, None).splitlines()[1] == "사용자 체크 4개 모두 기준 통과로 가정"


def test_wrong_and_insufficient_are_counted_separately(tmp_path):
    def edit(rows):
        for r in rows:
            if r["case_id"] == "F02":
                r["answer_grade"] = "확인 양호"  # 엔진은 주의 → 오판
                r["prior_mortgage"] = "true"  # 엔진은 false → 항목 오판
            if r["case_id"] == "F05":
                r["answer_grade"] = "주의"  # 엔진은 자료 부족으로 확인 필요 → 근거 부족
                r["prior_mortgage"] = "true"  # 엔진은 missing → 항목 미확인

    summary, cases = run_eval.run(_copy(tmp_path, edit))
    m = summary["metrics"]
    by_id = {c.case_id: c for c in cases}
    assert by_id["F02"].result == "오판"
    assert by_id["F05"].result == "근거 부족"
    assert (m["grade_wrong"], m["grade_insufficient"]) == (1, 1)
    assert by_id["F02"].wrong_items == ["prior_mortgage"]
    assert by_id["F05"].missing_items == ["prior_mortgage"]
    assert (m["item_wrong"], m["item_missing_vs_answer"]) == (1, 1)


def test_recall_with_evidence_excludes_insufficient(tmp_path):
    def edit(rows):
        for r in rows:
            if r["case_id"] == "F05":
                r["label"] = "피해"

    m = run_eval.run(_copy(tmp_path, edit))[0]["metrics"]
    assert m["damage_recall"] == 0.75  # F05는 등기부가 없어 등급 없음 → 놓친 것으로 센다
    assert m["damage_recall_with_evidence"] == 0.75


def test_split_filter():
    summary, cases = run_eval.run(ANSWERS, split="시험")
    assert summary["split"] == "시험"
    assert [c.case_id for c in cases] == ["F04", "F05"]


def test_invalid_answer_grade(tmp_path):
    def edit(rows):
        rows[0]["answer_grade"] = "안전"

    with pytest.raises(ValueError):
        run_eval.run(_copy(tmp_path, edit))


def test_record_and_carry_cause(tmp_path):
    def edit(rows):
        rows[1]["answer_grade"] = "확인 양호"  # F02 오판

    answers = _copy(tmp_path, edit)
    runs = tmp_path / "runs"
    summary, cases = run_eval.run(answers)
    first = run_eval.record(summary, cases, runs)
    assert json.loads((first / "summary.json").read_text(encoding="utf-8"))["metrics"]["grade_wrong"] == 1

    # 사람이 원인을 적는다
    rows = list(csv.DictReader((first / "cases.csv").open(encoding="utf-8-sig")))
    for r in rows:
        if r["case_id"] == "F02":
            r["cause"] = "기준선 오류"
    with (first / "cases.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=run_eval.CASE_FIELDS)
        w.writeheader()
        w.writerows(rows)

    first.rename(runs / "20000101-000000")  # 다음 실행과 이름이 겹치지 않게
    summary, cases = run_eval.run(answers)
    second = run_eval.record(summary, cases, runs)
    carried = {r["case_id"]: r["cause"] for r in csv.DictReader((second / "cases.csv").open(encoding="utf-8-sig"))}
    assert carried["F02"] == "기준선 오류"
    assert json.loads((second / "summary.json").read_text(encoding="utf-8"))["previous"] == "20000101-000000"

    # 다른 시나리오 실행은 원인 메모와 비교 대상을 이어받지 않는다
    second.rename(runs / "20000102-000000")
    summary, cases = run_eval.run(answers, user_checks="all_pass")
    other = run_eval.record(summary, cases, runs)
    carried = {r["case_id"]: r["cause"] for r in csv.DictReader((other / "cases.csv").open(encoding="utf-8-sig"))}
    assert not any(carried.values())
    assert json.loads((other / "summary.json").read_text(encoding="utf-8"))["previous"] is None
    # 같은 시나리오로 돌아오면 마지막 비움 실행을 찾는다
    other.rename(runs / "20000103-000000")
    assert run_eval._previous(runs)[0]["run"] == "20000102-000000"


def test_registry_pdf_missing_file_is_missing(tmp_path):
    answers = tmp_path / "answers.csv"
    answers.write_text(
        "case_id,label,answer_grade,split,address,deposit,monthly_rent,contract_date,registry_pdf\n"
        "P01,정상,확인 양호,개발,가상시 샘플구 예시로 1 101호,50000000,0,2024-01-10,registry/P01.pdf\n",
        encoding="utf-8",
    )
    summary, cases = run_eval.run(answers)
    assert cases[0].engine_grade == "등급 없음"  # 등기부 파일이 없으면 1단계 결과
    assert cases[0].result == "근거 부족"
    assert summary["metrics"]["auto_item_missing_rate"] > 0.5


def test_recall_target_uses_evidence():
    # 전부 근거 부족이면 재현율은 100%여도 목표는 미달로 나와야 한다.
    keys = ["grade_agreement", "damage_recall", "damage_recall_with_evidence", "normal_false_alarm",
            "normal_false_alarm_with_evidence", "item_agreement", "auto_item_missing_rate"]
    m = {k: None for k in keys} | {"cases": 2, "damage_recall": 1.0, "damage_recall_with_evidence": 0.0,
                                   "grade_wrong": 0, "grade_insufficient": 0, "item_wrong": 0,
                                   "item_missing_vs_answer": 0}
    text = run_eval.report({"answers": "a.csv", "split": "개발", "engine_version": "t", "metrics": m}, [], None)
    recall, evidence = [line for line in text.splitlines() if "재현율" in line or "└" in line][:2]
    assert "목표" not in recall
    assert "목표 90.0% 미달" in evidence


@pytest.mark.parametrize("raw,expected", [
    (None, None), ("", None), ("  ", None), ("null", None), ("미정", None), ("미확인", None),
    (0, 0), (" 0 ", 0), ("25000000", 25_000_000),
])
def test_local_request_keeps_confirmed_other_deposits_separate(raw, expected):
    row = dict(address="가상시 예시로 1", deposit="50000000", contract_date="2024-01-10")
    assert run_eval.build_request(row).other_deposits is None
    req = run_eval.build_request(dict(row, other_deposits=raw))
    assert req.other_deposits == expected
    assert req.registry_s3_key is None and req.user_checks == {}


@pytest.mark.parametrize("bad", ["-1", -1, "+1", "10,000", "10원", "1.0", "1e5", "2_500", True, 1.5])
def test_local_request_rejects_invalid_other_deposits(bad):
    row = dict(address="가상시 예시로 1", deposit="50000000", contract_date="2024-01-10",
               other_deposits=bad)
    with pytest.raises(ValueError, match="other_deposits"):
        run_eval.build_request(row)
