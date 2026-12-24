"""/check 통합 확인.

1단계(등기부 없음)와 2단계(등기부 포함)를 HTTP로 호출하고 응답 규칙을 검사한다.

로컬 모드 (기본): 앱을 프로세스 안에서 띄우고 S3 대신 정답셋의 등기부 PDF를 읽는다.
    python scripts/integration_check.py                       # 개발용 피해·정상 각 5건
    python scripts/integration_check.py --limit 0             # 개발용 전체
    python scripts/integration_check.py --require-market      # 마지막 단계에서 점수 대상 시세 항목을 확인한 사례가 없으면 실패

HTTP 모드: 실행 중인 서버에 보낸다. --s3-key를 주면 그 등기부로 2단계도 확인한다.
    python scripts/integration_check.py --base-url http://localhost:8000 \\
        --address "가상시 가상동 1" --deposit 100000000 --contract-date 2026-12-20 [--s3-key KEY]

화면에는 사례 번호만 찍고 주소는 찍지 않는다. 응답 전체는 --out을 줄 때만 저장한다 (eval/private 아래 권장).
종료 코드: 규칙 위반이 있으면 1, 없으면 0.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import market, registry  # noqa: E402
from engine.schema import CheckResponse, ItemId, ItemStatus  # noqa: E402
from engine.scoring import REGISTRY_IDS, SCORED_IDS, assert_no_verdict  # noqa: E402
from eval.run_eval import parse_other_deposits, read_answers  # noqa: E402

DEFAULT_ANSWERS = ROOT / "eval" / "private" / "answers.csv"
LOCAL_PREFIX = "local:"
MARKET_IDS = tuple(market.ITEM_IDS)
SCORED_MARKET_IDS = tuple(i for i in MARKET_IDS if i in SCORED_IDS)
SHORT = {
    ItemId.JEONSE_RATIO: "전세가율", ItemId.GUARANTEE_INSURANCE: "보증보험",
    ItemId.SENIOR_DEBT_RATIO: "선순위", ItemId.PRIORITY_REPAYMENT: "최우선",
}
MARK = {ItemStatus.CHECKED: "O", ItemStatus.MISSING: "-", ItemStatus.UNREADABLE: "?"}


@dataclass
class StageResult:
    status_code: int
    seconds: float
    response: dict | None = None
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 실패는 아니지만 사람이 볼 것


def check_response(body: dict, *, stage: int) -> list[str]:
    """응답 규칙 위반을 문장 목록으로 돌려준다. 비어 있으면 통과."""
    try:
        res = CheckResponse.model_validate(body)
    except Exception as e:  # 형식이 깨졌으면 나머지 검사는 의미가 없다
        return [f"응답 형식 오류: {type(e).__name__}"]
    problems = []
    ids = [i.id for i in res.items]
    if len(ids) != len(set(ids)):
        problems.append("같은 항목이 두 번 나옴")
    missing_ids = set(ItemId) - set(ids)
    if missing_ids:
        problems.append(f"빠진 항목: {', '.join(sorted(i.value for i in missing_ids))}")
    registry_checked = any(i.id in REGISTRY_IDS and i.status is ItemStatus.CHECKED for i in res.items)
    if (res.grade is None) == registry_checked:
        problems.append("등급 null 규칙 위반 (등기부 항목 확인 여부와 등급이 안 맞음)")
    try:
        assert_no_verdict(res.notice)
    except ValueError:
        problems.append("안내 문구에 결론 표현이 있음")
    if stage == 1:
        if registry_checked:
            problems.append("1단계인데 등기부 항목이 확인됨")
        if res.registry_viewed_on is not None:
            problems.append("1단계인데 열람일이 있음")
    else:
        if not registry_checked:
            problems.append("2단계인데 등기부 항목을 하나도 확인 못 함")
    return problems


def check_notes(body: dict, *, stage: int) -> list[str]:
    """실패로 보지 않는 관찰. 열람일은 명세상 못 읽으면 null이라 2단계에서도 실패가 아니다."""
    if stage == 2 and body.get("registry_viewed_on") is None:
        return ["2단계인데 열람일을 못 읽음 (권리 판독은 그대로)"]
    return []


def market_marks(body: dict | None) -> str:
    if not body:
        return ""
    status = {i["id"]: ItemStatus(i["status"]) for i in body.get("items", [])}
    return " ".join(f"{SHORT[i]}{MARK.get(status.get(i.value), '?')}" for i in MARKET_IDS)


def _checked_market_ids(body: dict | None) -> set[str]:
    return {i["id"] for i in (body or {}).get("items", [])
            if i["id"] in MARKET_IDS and i["status"] == ItemStatus.CHECKED}


def market_checked(body: dict | None) -> int:
    return len(_checked_market_ids(body))


def _market_coverage(stage: int, cases: list[set[str]]) -> str:
    """점수 기준을 통과하지 못한 항목도 확인한 항목에 포함한다. 여러 항목이 확인돼도 한 사례다."""
    scored = sum(bool(ids.intersection(SCORED_MARKET_IDS)) for ids in cases)
    counts = ", ".join(f"{SHORT[i]} {sum(i in ids for ids in cases)}" for i in SCORED_MARKET_IDS)
    priority = sum(ItemId.PRIORITY_REPAYMENT in ids for ids in cases)
    return (f"{stage}단계 점수 대상 시세 1개 이상 확인 {scored}/{len(cases)} ({counts})"
            f" · 최우선변제 안내 {priority}/{len(cases)}")


class _MarketSummary(logging.Handler):
    """로컬 모드에서 정해진 서비스와 상태만 센다. 원본 로그는 저장하지 않는다."""

    _event = re.compile(
        r"market api=(juso|get(?:Indvd|Apart)HousingPriceAttr|getBr(?:ExposPubuseArea|Hsprc|Title)Info|"
        r"getRTMSDataSvc(?:AptTradeDev|RHTrade2|OffiTrade|SHTrade)|trade)"
        r"(?: elapsed_ms=[0-9]+)? outcome=(http_[1-5][0-9]{2}|received|no_key|no_result|"
        r"empty_response|network_error|timeout|budget_exhausted|multiple|mismatch|unique|"
        r"invalid_input|invalid_response|no_rows|no_match|no_building_name|no_unique_unit|no_unique_title|"
        r"unsupported_use|unconfirmed_house_type|service_error|ambiguous_names|"
        r"confirmed_zero_trades|unavailable|matched|conflict|outside_cutoff|incomplete_page|"
        r"invalid_target|not_configured|busy|transient_error)"
        r"(?: reason=([0-9]{2}|unknown|lot_mismatch|ineligible_unit|dong_mismatch|ho_mismatch|"
        r"duplicate_unit|ambiguous_dong|unverified_dong|building_mismatch|requested_building_mismatch|"
        r"floor_mismatch|road_mismatch|missing_unit_id|invalid_area|wrong_register|unit_id_mismatch|"
        r"unit_label_mismatch|missing_price_fields|year_mismatch|future_date|ambiguous_price|invalid_price))?"
    )

    def __init__(self):
        super().__init__(logging.INFO)
        self.counts = Counter()

    def emit(self, record):
        match = self._event.fullmatch(record.getMessage())
        if match:
            self.counts[match.groups(default="")] += 1

    def render(self):
        yield "조회 이벤트 (두 단계 합계, 페이지 수신과 판독 결과는 중복 가능)"
        for (api, outcome, reason), count in sorted(self.counts.items()):
            detail = f" reason={reason}" if reason else ""
            yield f"{api} {outcome}{detail} {count}회"


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _post(client, payload: dict, *, stage: int) -> StageResult:
    started = time.monotonic()
    r = client.post("/check", json=payload)
    sec = time.monotonic() - started
    if r.status_code != 200:
        return StageResult(r.status_code, sec, None, [f"HTTP {r.status_code}"])
    body = r.json()
    return StageResult(200, sec, body, check_response(body, stage=stage), check_notes(body, stage=stage))


def _payload(row: dict, *, s3_key: str | None, other_deposits: int | None = None) -> dict:
    p = {
        "address": row["address"],
        "deposit": int(row["deposit"]),
        "monthly_rent": int(row.get("monthly_rent") or 0),
        "contract_date": row["contract_date"],
        "registry_s3_key": s3_key,
        "user_checks": {},
    }
    if other_deposits is not None:
        p["other_deposits"] = other_deposits
    return p


def _pick(rows: list[dict], limit: int) -> list[dict]:
    if limit <= 0:
        return rows
    by_label: dict[str, list[dict]] = {}
    for r in rows:
        by_label.setdefault(r["label"], []).append(r)
    return [r for group in by_label.values() for r in group[:limit]]


def run_local(answers: Path, *, split: str | None, limit: int) -> tuple[list[dict], list[str]]:
    """앱을 프로세스 안에서 띄워 HTTP 경로 전체를 탄다. S3 다운로드만 로컬 PDF로 바꾼다."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.registry import read_document

    rows = read_answers(answers)
    rows = [r for r in rows if not r.get("fixture") and (not split or r.get("split") == split)]
    rows = _pick(rows, limit)
    base = answers.parent
    pdfs = {r["case_id"]: base / r["registry_pdf"] for r in rows if r.get("registry_pdf")}

    def fake_download(key: str):
        path = pdfs.get(key.removeprefix(LOCAL_PREFIX))
        return read_document(path) if path and path.is_file() else {"status": "missing"}

    original = registry._download
    registry._download = fake_download
    capture = _Capture()
    app_log = logging.getLogger("app")
    saved = app_log.level, app_log.propagate
    app_log.addHandler(capture)
    app_log.setLevel(logging.INFO)
    app_log.propagate = False  # 화면에는 표만 찍는다
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    results = []
    try:
        client = TestClient(app)
        for r in rows:
            amount = parse_other_deposits(r.get("other_deposits"))
            s1 = _post(client, _payload(r, s3_key=None, other_deposits=amount), stage=1)
            key = LOCAL_PREFIX + r["case_id"]
            s2 = _post(client, _payload(r, s3_key=key, other_deposits=amount), stage=2)
            results.append({"case_id": r["case_id"], "label": r["label"],
                            "address": r["address"], "stages": [s1, s2]})
    finally:
        registry._download = original
        app_log.removeHandler(capture)
        app_log.level, app_log.propagate = saved

    log_problems = []
    joined = "\n".join(capture.lines)
    for r in results:
        if r["address"] and r["address"] in joined:
            log_problems.append(f"{r['case_id']}: 로그에 주소가 남음")
    return results, log_problems


def run_http(base_url: str, row: dict, s3_key: str | None) -> list[dict]:
    import httpx

    with httpx.Client(base_url=base_url, timeout=120) as client:
        stages = [_post(client, _payload(row, s3_key=None), stage=1)]
        if s3_key:
            stages.append(_post(client, _payload(row, s3_key=s3_key), stage=2))
    return [{"case_id": "HTTP", "label": "", "address": row["address"], "stages": stages}]


def report(results: list[dict], log_problems: list[str], *, require_market: bool,
           summary_only: bool = False) -> tuple[str, int]:
    lines = [f"{'사례':6} {'구분':4} {'1단계':6} {'2단계':6} {'확인/통과/못함':14} {'시세 항목':28} 초"]
    failures = list(log_problems)
    notes = []
    for r in results:
        s = r["stages"]
        grades = []
        for st in s:
            if st.response is None:
                grades.append(f"HTTP{st.status_code}")
            else:
                grades.append(st.response["grade"] or "없음")
        last = s[-1].response
        counts = "{checked}/{passed}/{missing}".format(**last["score"]) if last else "-"
        secs = "+".join(f"{st.seconds:.1f}" for st in s)
        lines.append(f"{r['case_id']:6} {r['label']:4} {grades[0]:6} "
                     f"{(grades[1] if len(grades) > 1 else '-'):6} {counts:14} {market_marks(last):28} {secs}")
        for i, st in enumerate(s, start=1):
            failures += [f"{r['case_id']} {i}단계: {p}" for p in st.problems]
            notes += [f"{r['case_id']} {i}단계: {n}" for n in st.notes]

    if summary_only:
        lines = []  # 사례 번호·구분·개별 판정은 집계본에 싣지 않는다.
    total = len(results)
    if total == 0:  # 정답셋 경로·split·limit 설정이 잘못돼 아무것도 검사 안 한 경우
        failures.append("검사한 사례가 0건 (정답셋 경로나 --split·--limit 확인)")
    with_market = sum(1 for r in results if market_checked(r["stages"][-1].response))
    lines.append("")
    lines.append("시세 항목 표시: O 확인, - 확인 못 함, ? 판독 불가")
    for stage in (1, 2):
        cases = [_checked_market_ids(r["stages"][stage - 1].response) for r in results if len(r["stages"]) >= stage]
        if cases:
            lines.append(_market_coverage(stage, cases))
    lines.append("각 사례의 마지막 단계 기준 (최우선변제 안내 포함)")
    lines.append(f"시세 항목을 하나라도 확인한 사례: {with_market}/{total}")
    scored_last = sum(bool(_checked_market_ids(r["stages"][-1].response) & set(SCORED_MARKET_IDS)) for r in results)
    lines.append(f"마지막 단계 점수 대상 시세 확인: {scored_last}/{total} (--require-market 기준, 안내 제외)")
    if total and with_market == 0:
        msg = "시세 항목이 전부 확인 못 함 (market.run 미연결 또는 조회 실패)"
        if require_market:
            failures.append(msg)
        else:
            lines.append(f"경고: {msg}")
    elif require_market and total and scored_last == 0:
        # 최우선변제 안내는 보증금만으로 나오므로 시세 조회가 됐다는 증거가 아니다
        failures.append("점수 대상 시세 항목(전세가율·보증보험·선순위)을 확인한 사례가 없음")
    if notes:
        lines.append(f"참고 {len(notes)}건 (실패 아님)")
        if not summary_only:
            lines += [f"  - {n}" for n in notes]
    lines.append("")
    if failures:
        lines.append(f"규칙 위반 {len(failures)}건")
        if not summary_only:
            lines += [f"  - {f}" for f in failures]
    else:
        lines.append("규칙 위반 없음")
    return "\n".join(lines), 1 if failures else 0


def _dump(results: list[dict], out: Path) -> None:
    data = [{k: v for k, v in r.items() if k != "stages"}
            | {"stages": [{"status_code": s.status_code, "seconds": round(s.seconds, 2),
                           "problems": s.problems, "response": s.response} for s in r["stages"]]}
            for r in results]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", type=Path, default=DEFAULT_ANSWERS, help="정답셋 CSV (로컬 모드)")
    ap.add_argument("--split", default="개발", help="정답셋 split. 빈 문자열이면 전체")
    ap.add_argument("--limit", type=int, default=5, help="구분(피해·정상)별 사례 수. 0이면 전체")
    ap.add_argument("--market-summary", action="store_true", help="로컬 사례 식별자 없이 시세와 조회 이벤트 집계만 표시")
    ap.add_argument("--require-market", action="store_true", help="마지막 단계에서 점수 대상 시세 항목(최우선변제 안내 제외)을 확인한 사례가 없으면 실패")
    ap.add_argument("--out", type=Path, help="응답 전체를 저장할 JSON 경로 (주소 포함, 커밋 금지)")
    ap.add_argument("--base-url", help="HTTP 모드: 서버 주소")
    ap.add_argument("--address")
    ap.add_argument("--deposit", type=int)
    ap.add_argument("--monthly-rent", type=int, default=0)
    ap.add_argument("--contract-date", type=date.fromisoformat)
    ap.add_argument("--s3-key", help="HTTP 모드: 마스킹 등기부 S3 키 (주면 2단계도 확인)")
    args = ap.parse_args(argv)
    if args.market_summary and (args.base_url or args.out):
        ap.error("--market-summary는 로컬 전용이며 --out과 함께 쓸 수 없습니다")

    if args.base_url:
        if not (args.address and args.deposit is not None and args.contract_date):
            ap.error("HTTP 모드에는 --address, --deposit, --contract-date가 필요합니다")
        row = {"address": args.address, "deposit": args.deposit, "monthly_rent": args.monthly_rent,
               "contract_date": args.contract_date.isoformat()}
        results, log_problems = run_http(args.base_url, row, args.s3_key), []
    else:
        if not args.answers.is_file():
            ap.error(f"정답셋이 없습니다: {args.answers}")
        logger = logging.getLogger("engine.market")
        summary = _MarketSummary()
        saved = logger.level, logger.propagate
        if args.market_summary:
            logger.addHandler(summary)
            logger.setLevel(logging.INFO)
            logger.propagate = False
        try:
            results, log_problems = run_local(args.answers, split=args.split or None, limit=args.limit)
        finally:
            if args.market_summary:
                logger.removeHandler(summary)
                logger.level, logger.propagate = saved

    text, code = report(results, log_problems, require_market=args.require_market,
                        summary_only=args.market_summary)
    print(text)
    if args.market_summary:
        print(*summary.render(), sep="\n")
    if args.out:
        _dump(results, args.out)
        print(f"\n응답 저장: {args.out}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
