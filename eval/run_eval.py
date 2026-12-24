"""정답셋에 엔진을 돌려 등급·항목 일치율과 미확인 비율을 잰다.

정답 파일(csv) 한 줄이 매물 하나다.
    case_id, label(피해/정상/불확실), answer_grade, answer_source, split
    입력: fixture(tests/fixtures 폴더 이름) 또는 address·deposit·monthly_rent·contract_date·registry_pdf
    다른 임차인 보증금 합계: other_deposits(원), 미확인은 빈칸. 0은 확인한 0원
    항목 정답: 항목 id 칸에 true/false. 모르면 빈칸

사용자 체크 4개는 기본으로 비운다. 평가에는 사용자가 없고, HUG 임대인 사고 이력은
피해 라벨 기준과 겹쳐 정답을 미리 알려 주는 셈이 되기 때문이다. --user-checks all_pass에서만
4개 모두 기준 통과로 가정한다.

사용:
    python eval/run_eval.py                                   # 가상 정답셋 (eval/answers.csv)
    python eval/run_eval.py --answers eval/private/answers.csv --split 개발
    python eval/run_eval.py --no-record                       # 기록 없이 보기만

결과는 정답 파일 옆 runs/<시각>/ 에 summary.json, cases.csv로 남는다.
불일치 매물의 cause 칸은 사람이 채우고, 다음 실행에서 같은 매물이 또 어긋나면 그대로 이어받는다.
"""

import argparse
import csv
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.registry import read_document  # noqa: E402
from engine import ENGINE_VERSION, market, registry, stub  # noqa: E402
from engine.check import run_check  # noqa: E402
from engine.config import DEFAULT, ScoringConfig  # noqa: E402
from engine.market.ratios import RatioPolicy  # noqa: E402
from engine.schema import (  # noqa: E402
    USER_CHECK_IDS,
    CheckRequest,
    CheckResponse,
    Grade,
    ItemResult,
    ItemStatus,
)
from engine.scoring import SCORED_IDS  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
AUTO_IDS = sorted(SCORED_IDS - USER_CHECK_IDS)  # 엔진이 자료로 확인하는 7개
FLAGGED = {Grade.CAUTION, Grade.NEEDS_CHECK}
NO_GRADE = "등급 없음"  # 등기부를 읽지 못한 1단계 결과. 피해 재현율에선 놓친 것으로, 오경보율에선 경보로 센다
# 재현율 목표는 근거 부족(확인 범위가 좁아 확인 필요)을 뺀 값으로 본다. 전부 근거 부족이면 그냥 재현율은 100%가 되기 때문이다.
TARGETS = {"grade_agreement": 0.80, "damage_recall_with_evidence": 0.90}
# 사용자 체크 시나리오. 기본은 비움. all_pass는 4개 모두 기준 통과(true)로 답했다고 가정한다.
# 피해 사례에도 유리한 가정이라 피해 재현율은 사용자 체크가 아무것도 잡지 못했을 때의 값으로 읽는다.
USER_SCENARIOS = {"none": "평가에서 비움", "all_pass": "4개 모두 기준 통과로 가정"}
CASE_FIELDS = ["case_id", "label", "split", "answer_grade", "engine_grade", "result",
               "checked", "passed", "missing", "wrong_items", "missing_items", "cause"]


@dataclass
class CaseResult:
    case_id: str
    label: str
    split: str
    answer_grade: str  # 확인 양호·주의·확인 필요 또는 등급 없음
    engine_grade: str
    result: str  # 일치 / 오판 / 근거 부족 / 정답 없음
    checked: int
    passed: int
    missing: int
    wrong_items: list[str] = field(default_factory=list)
    missing_items: list[str] = field(default_factory=list)
    cause: str = ""
    answered_items: list[str] = field(default_factory=list, repr=False)


def _bool(text: str) -> bool | None:
    text = (text or "").strip().lower()
    if text in ("true", "1", "o"):
        return True
    if text in ("false", "0", "x"):
        return False
    if text:
        raise ValueError(f"항목 정답은 true/false/빈칸만 쓸 수 있습니다: {text}")
    return None


def read_answers(answers: Path) -> list[dict[str, str]]:
    # 중복 열은 앞의 금액을 덮어쓰고, 따옴표 없는 천 단위 쉼표는 금액을 여러 열로 나눈다.
    with answers.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields) or any(not k or k != k.strip() for k in fields):
            raise ValueError("정답 CSV에 중복되거나 잘못된 열 이름이 있습니다.")
        rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError("정답 CSV의 열 개수가 맞지 않습니다. 금액은 쉼표 없이 입력해 주세요.")
    return sorted(rows, key=lambda r: r["case_id"])


def parse_other_deposits(raw: str | int | None) -> int | None:
    if raw is None or (isinstance(raw, str) and raw.strip().lower() in {"", "null", "미정", "미확인"}):
        return None
    if type(raw) is int and raw >= 0:
        return raw
    if isinstance(raw, str):
        digits = raw.strip()
        if digits.isascii() and digits.isdecimal():
            return int(digits)
    raise ValueError("other_deposits는 원 단위의 0 이상 정수로 입력하거나 비워 주세요.")


def build_request(row: dict, user_checks: str = "none") -> CheckRequest:
    if row.get("fixture"):
        data = json.loads((FIXTURES / row["fixture"] / "request.json").read_text(encoding="utf-8"))
    else:
        data = {
            "address": row["address"],
            "deposit": int(row["deposit"]),
            "monthly_rent": int(row.get("monthly_rent") or 0),
            "contract_date": date.fromisoformat(row["contract_date"]),
        }
    if user_checks not in USER_SCENARIOS:
        raise ValueError(f"사용자 체크 시나리오가 아닙니다: {user_checks}")
    data["user_checks"] = {k.value: True for k in USER_CHECK_IDS} if user_checks == "all_pass" else {}
    if "other_deposits" in row:
        data["other_deposits"] = parse_other_deposits(row["other_deposits"])
    return CheckRequest.model_validate(data)


def _check_case(req: CheckRequest, row: dict, base: Path, cfg: ScoringConfig,
                max_months: int | None, policy: RatioPolicy) -> CheckResponse:
    if row.get("fixture"):
        # 공개된 가상 정답셋은 등급·집계 회귀용이다. 가상 주소를 외부에 보내지 않는다.
        return run_check(
            req, registry_run=lambda r: (stub.load_items(r, "registry_items.json", registry.ITEM_IDS),
                                          stub.load_facts(r)),
            market_run=stub.fixture_market, cfg=cfg,
        )
    pdf = row.get("registry_pdf")
    document = read_document(base / pdf) if pdf and (base / pdf).is_file() else {"status": "missing"}
    if max_months is None:
        # 로컬 등기만 평가할 때는 외부 조회와 가상 정답 대체를 모두 막는다.
        return run_check(
            req, registry_run=lambda r: registry.evaluate(r, document),
            market_run=lambda *_: [ItemResult(id=i, status=ItemStatus.MISSING) for i in market.ITEM_IDS],
            cfg=cfg,
        )
    return run_check(req, local_document=document, max_months=max_months, policy=policy, cfg=cfg)


def is_insufficient(res: CheckResponse, cfg: ScoringConfig) -> bool:
    """강제 규칙이 아니라 확인 범위가 좁아서 확인 필요가 된 경우."""
    forced = any(i.id in cfg.force_ids and i.status is ItemStatus.CHECKED and i.passed is False
                 for i in res.items) and cfg.force_rule
    if res.grade is None:  # 등기부를 읽지 못해 등급 자체가 없음
        return True
    return res.grade is Grade.NEEDS_CHECK and not forced and (
        res.score.checked == 0 or res.score.checked < len(SCORED_IDS) * cfg.min_coverage)


def _grade_label(res: CheckResponse) -> str:
    return res.grade.value if res.grade else NO_GRADE


def evaluate_case(
    row: dict, base: Path, cfg: ScoringConfig, *,
    max_months: int | None = None, policy: RatioPolicy = RatioPolicy(), user_checks: str = "none",
) -> tuple[CaseResult, CheckResponse]:
    req = build_request(row, user_checks)
    res = _check_case(req, row, base, cfg, max_months, policy)
    items = {i.id: i for i in res.items}
    wrong, missing, answered = [], [], []
    for item_id in AUTO_IDS:
        expected = _bool(row.get(item_id, ""))
        if expected is None:
            continue
        answered.append(item_id.value)
        got = items.get(item_id)
        if got is None or got.status is not ItemStatus.CHECKED:
            missing.append(item_id.value)
        elif got.passed is not expected:
            wrong.append(item_id.value)
    answer = row.get("answer_grade", "").strip()
    if answer and answer not in {g.value for g in Grade} | {NO_GRADE}:
        raise ValueError(f"{row['case_id']}: 정답 등급이 아닙니다: {answer}")
    if not answer:
        result = "정답 없음"
    elif answer == _grade_label(res):
        result = "일치"
    elif is_insufficient(res, cfg):
        result = "근거 부족"
    else:
        result = "오판"
    return CaseResult(row["case_id"], row.get("label", ""), row.get("split", ""), answer, _grade_label(res),
                      result, res.score.checked, res.score.passed, res.score.missing, wrong, missing,
                      answered_items=answered), res


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def metrics(cases: list[CaseResult], responses: list[CheckResponse], cfg: ScoringConfig) -> dict:
    graded = [c for c in cases if c.result != "정답 없음"]
    damage = [(c, r) for c, r in zip(cases, responses) if c.label == "피해"]
    normal = [(c, r) for c, r in zip(cases, responses) if c.label == "정상"]
    flagged = [(c, r) for c, r in damage if r.grade in FLAGGED]
    alarms = [(c, r) for c, r in normal if r.grade is not Grade.GOOD]

    item_total = item_ok = item_missing = item_wrong = 0
    per_item = {}
    rows = list(zip(cases, responses))
    for item_id in AUTO_IDS:
        statuses = [next((i.status for i in r.items if i.id == item_id), ItemStatus.MISSING) for _, r in rows]
        wrong = sum(item_id.value in c.wrong_items for c, _ in rows)
        miss = sum(item_id.value in c.missing_items for c, _ in rows)
        answered = sum(item_id.value in c.answered_items for c, _ in rows)
        item_total += answered
        item_wrong += wrong
        item_missing += miss
        item_ok += answered - wrong - miss
        per_item[item_id.value] = {
            "missing_rate": _rate(sum(s is not ItemStatus.CHECKED for s in statuses), len(statuses)),
            "agreement": _rate(answered - wrong - miss, answered - miss),
            "wrong": wrong,
            "missing_vs_answer": miss,
        }

    return {
        "cases": len(cases),
        "grade_agreement": _rate(sum(c.result == "일치" for c in graded), len(graded)),
        "grade_wrong": sum(c.result == "오판" for c in graded),
        "grade_insufficient": sum(c.result == "근거 부족" for c in graded),
        "damage_recall": _rate(len(flagged), len(damage)),
        "damage_recall_with_evidence": _rate(sum(not is_insufficient(r, cfg) for _, r in flagged), len(damage)),
        "normal_false_alarm": _rate(len(alarms), len(normal)),
        "normal_false_alarm_with_evidence": _rate(sum(not is_insufficient(r, cfg) for _, r in alarms), len(normal)),
        "item_agreement": _rate(item_ok, item_ok + item_wrong),
        "item_wrong": item_wrong,
        "item_missing_vs_answer": item_missing,
        "auto_item_missing_rate": _rate(
            sum(next((i.status for i in r.items if i.id == k), ItemStatus.MISSING) is not ItemStatus.CHECKED
                for _, r in rows for k in AUTO_IDS), len(rows) * len(AUTO_IDS)),
        "per_item": per_item,
    }


def _git_commit() -> str:
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "engine", "eval/run_eval.py"],
                                        cwd=ROOT, text=True).strip()
        return commit + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _scenario(summary: dict | None) -> str:
    # 시나리오 기록이 없는 예전 실행은 비움으로 본다.
    return (summary or {}).get("user_checks", USER_SCENARIOS["none"])


def _previous(runs: Path, scenario: str = USER_SCENARIOS["none"]) -> tuple[dict | None, dict[str, str]]:
    """같은 사용자 체크 시나리오의 마지막 실행만 비교하고 원인 메모를 이어받는다."""
    done = sorted(p for p in runs.glob("*/summary.json")) if runs.is_dir() else []
    for last in reversed(done):
        summary = json.loads(last.read_text(encoding="utf-8")) | {"run": last.parent.name}
        if _scenario(summary) == scenario:
            break
    else:
        return None, {}
    causes = {}
    cases_csv = last.parent / "cases.csv"
    if cases_csv.is_file():
        for r in csv.DictReader(cases_csv.open(encoding="utf-8-sig")):
            if r.get("cause"):
                causes[r["case_id"]] = r["cause"]
    return summary, causes


def run(answers: Path, *, split: str | None = None, cfg: ScoringConfig = DEFAULT,
        max_months: int | None = None, review_ratios: bool = False,
        user_checks: str = "none") -> tuple[dict, list[CaseResult]]:
    """max_months에 12 또는 24를 전달하면 가상 예시를 제외한 주소를 외부 API에 조회한다."""
    if max_months is not None and (type(max_months) is not int or max_months not in (12, 24)):
        raise ValueError("비교 기간은 12개월 또는 24개월입니다.")
    if review_ratios and max_months is None:
        raise ValueError("시세 조회를 선택한 경우에만 검토 기준을 적용합니다.")
    if user_checks not in USER_SCENARIOS:
        raise ValueError(f"사용자 체크 시나리오가 아닙니다: {user_checks}")
    policy = RatioPolicy.review() if review_ratios else RatioPolicy()
    rows = read_answers(answers)
    if split:
        rows = [r for r in rows if r.get("split") == split]
    pairs = [evaluate_case(r, answers.parent, cfg, max_months=max_months, policy=policy, user_checks=user_checks)
             for r in rows]
    cases = [c for c, _ in pairs]
    summary = {
        "metrics": metrics(cases, [r for _, r in pairs], cfg),
        "answers": str(answers.relative_to(ROOT) if answers.is_relative_to(ROOT) else answers.name),
        "answers_sha256": hashlib.sha256(answers.read_bytes()).hexdigest(),
        "split": split or "전체",
        "engine_version": ENGINE_VERSION,
        "config": {k: sorted(v) if isinstance(v, frozenset) else v for k, v in asdict(cfg).items()},
        "user_checks": USER_SCENARIOS[user_checks],
        "market": {
            "max_months": max_months, "policy": policy.model_dump(mode="json"),
            "fixture_count": sum(bool(r.get("fixture")) for r in rows),
        },
    }
    return summary, cases


def record(summary: dict, cases: list[CaseResult], runs: Path) -> Path:
    prev, causes = _previous(runs, _scenario(summary))
    for c in cases:
        if c.result in ("오판", "근거 부족") and c.case_id in causes:
            c.cause = causes[c.case_id]
    out = runs / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=False)
    summary = {**summary, "git_commit": _git_commit(), "previous": prev and prev.get("run")}
    summary["run"] = out.name
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (out / "cases.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CASE_FIELDS)
        w.writeheader()
        for c in cases:
            d = asdict(c)
            d.pop("answered_items")
            d["wrong_items"] = " ".join(c.wrong_items)
            d["missing_items"] = " ".join(c.missing_items)
            w.writerow(d)
    return out


def _fmt(v) -> str:
    return "-" if v is None else f"{v:.1%}" if isinstance(v, float) else str(v)


def report(summary: dict, cases: list[CaseResult], prev: dict | None) -> str:
    m = summary["metrics"]
    pm = (prev or {}).get("metrics", {})
    lines = [f"정답셋 {summary['answers']} · {summary['split']} · {m['cases']}건 · 엔진 {summary['engine_version']}",
             f"사용자 체크 {_scenario(summary)}"]
    # 시나리오가 다른 실행끼리는 증감을 비교하지 않는다. 예전 기록은 비움으로 본다.
    if _scenario(prev) != _scenario(summary):
        pm = {}
    for key, label in [
        ("grade_agreement", "등급 일치율"), ("damage_recall", "피해 재현율 (주의 이상)"),
        ("damage_recall_with_evidence", "  └ 근거 부족 제외"), ("normal_false_alarm", "정상 오경보율"),
        ("normal_false_alarm_with_evidence", "  └ 근거 부족 제외"), ("item_agreement", "항목 일치율"),
        ("auto_item_missing_rate", "자동 확인 7개 미확인 비율"),
    ]:
        line = f"{label:<22} {_fmt(m[key]):>7}"
        if key in TARGETS and m[key] is not None:
            line += "  목표 " + _fmt(TARGETS[key]) + (" 달성" if m[key] >= TARGETS[key] else " 미달")
        if isinstance(m[key], float) and isinstance(pm.get(key), float):
            line += f"  (지난번 {m[key] - pm[key]:+.1%})"
        lines.append(line)
    lines.append(f"등급 오판 {m['grade_wrong']}건 · 근거 부족 {m['grade_insufficient']}건 · "
                 f"항목 오판 {m['item_wrong']}개 · 항목 미확인 {m['item_missing_vs_answer']}개")
    bad = [c for c in cases if c.result in ("오판", "근거 부족")]
    if bad:
        lines.append("")
        lines.append("불일치 매물")
        for c in bad:
            lines.append(f"  {c.case_id} [{c.result}] 정답 {c.answer_grade} / 엔진 {c.engine_grade}"
                         + (f" · 틀린 항목 {' '.join(c.wrong_items)}" if c.wrong_items else "")
                         + (f" · 원인 {c.cause}" if c.cause else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--answers", type=Path, default=ROOT / "eval" / "answers.csv")
    p.add_argument("--split", choices=["개발", "시험"])
    p.add_argument("--no-record", action="store_true")
    p.add_argument("--live-market", action="store_true", help="외부 조회가 허가된 표본만 주소·시세 API에 전송")
    p.add_argument("--market-months", type=int, choices=[12, 24], help="비교 매매 조회 상한 (기본 12개월)")
    p.add_argument("--user-checks", choices=list(USER_SCENARIOS), default="none",
                   help="사용자 체크 4개: none 비움(기본), all_pass 모두 기준 통과로 가정")
    p.add_argument("--review-ratios", action="store_true", help="기본 70%% 대신 이전 검토안 90%%와 비교 (합산 비율 126%% 유지)")
    a = p.parse_args(argv)
    answers = a.answers.resolve()
    if not a.live_market and (a.market_months is not None or a.review_ratios):
        p.error("--market-months, --review-ratios는 --live-market과 함께 사용하세요.")
    months = (a.market_months or 12) if a.live_market else None
    summary, cases = run(answers, split=a.split, max_months=months, review_ratios=a.review_ratios,
                         user_checks=a.user_checks)
    runs = answers.parent / "runs"
    prev, _ = _previous(runs, _scenario(summary))
    if not a.no_record:
        out = record(summary, cases, runs)
        print(f"기록: {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    print(report(summary, cases, prev))
    return 0


if __name__ == "__main__":
    sys.exit(main())
