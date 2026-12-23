"""특약 검토의 법령 근거 연결 평가 (#11).

가상 특약 문장 하나를 한 쪽짜리 계약서로 만들어 /review를 돌리고, 그 문장을 근거로 한 지적에 붙은 조문이
정답셋(eval/legal_answers.csv)의 허용 조문 안에 있는지 본다. 실제 LLM을 부르므로 비용이 든다.

    python eval/run_legal_eval.py              # 20문장
    python eval/run_legal_eval.py --limit 3    # 앞 3문장만
    python eval/run_legal_eval.py --rescore eval/runs/legal-<시각>   # LLM 없이 지난 실행을 지금 정답셋으로 다시 채점

지표
- 연결률: 근거가 필요한 문장(need_ref=Y) 중 허용 조문이 하나 이상 붙은 비율
- 조문 정확도: 붙은 조문 중 허용 조문 안에 있는 비율 (전체 문장)
- 빈 목록 정답률: 근거가 없어야 하는 문장(need_ref=N)에 허용 밖 조문이 안 붙은 비율
판례는 정답을 정하지 않고 붙은 개수만 센다.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ANSWERS = ROOT / "eval" / "legal_answers.csv"
RUNS = ROOT / "eval" / "runs"
HEADER = "제1조 보증금 금 오백만원정 월세 금 오십만원정은 매월 25일에 지불한다.\n[특약사항]\n1. "


def _clause_refs(body: dict, clause: str) -> tuple[list[str], int]:
    """그 문장을 근거로 한 지적(빠진 내용 제외)에 붙은 조문 id와 판례 수."""
    laws, precs = [], 0
    key = clause.replace(" ", "")[:12]
    for f in body["findings"]:
        if f["category"] == "MISSING":
            continue
        if not any(key in e["text"].replace(" ", "") for e in f["evidence"]):
            continue
        laws += [f"law:{r['law_name']}:{r['article']}" for r in f["law_refs"]]
        precs += len(f.get("precedents", []))
    return list(dict.fromkeys(laws)), precs


def score(rows: list[dict]) -> dict:
    errors = [r for r in rows if r.get("status", 200) != 200]
    rows = [r for r in rows if r.get("status", 200) == 200]  # 호출 실패는 지표에서 빼고 따로 센다
    need = [r for r in rows if r["need_ref"] == "Y"]
    no_need = [r for r in rows if r["need_ref"] == "N"]
    linked = sum(1 for r in need if set(r["got"]) & set(r["acceptable"]))
    total = sum(len(r["got"]) for r in rows)
    correct = sum(1 for r in rows for g in r["got"] if g in r["acceptable"])
    clean = sum(1 for r in no_need if set(r["got"]) <= set(r["acceptable"]))
    return {
        "연결률": round(linked / len(need), 3) if need else None,
        "조문 정확도": round(correct / total, 3) if total else None,
        "빈 목록 정답률": round(clean / len(no_need), 3) if no_need else None,
        "붙은 조문 수": total,
        "붙은 판례 수": sum(r["precedents"] for r in rows),
        "평균 시간(초)": round(sum(r["sec"] for r in rows) / len(rows), 1) if rows else None,
        "호출 실패": len(errors),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--answers", type=Path, default=ANSWERS)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-record", action="store_true")
    ap.add_argument("--rescore", type=Path, help="지난 실행 폴더의 cases.json을 지금 정답셋으로 다시 채점")
    args = ap.parse_args(argv)

    if args.rescore:
        answers = {a["case_id"]: a for a in csv.DictReader(args.answers.open(encoding="utf-8"))}
        rows = json.loads((args.rescore / "cases.json").read_text(encoding="utf-8"))
        for r in rows:  # 정답에 해당하는 두 필드를 모두 지금 정답셋으로 바꾼다
            r["need_ref"] = answers[r["case_id"]]["need_ref"]
            r["acceptable"] = [x for x in answers[r["case_id"]]["acceptable"].split(";") if x]
        print(json.dumps({"rescore": str(args.rescore), "cases": len(rows), **score(rows)}, ensure_ascii=False, indent=1))
        return 0

    from fastapi.testclient import TestClient

    from app.main import app
    from app.prompts.review import PROMPT_VERSION

    logging.disable(logging.INFO)
    client = TestClient(app)
    answers = list(csv.DictReader(args.answers.open(encoding="utf-8")))
    if args.limit:
        answers = answers[: args.limit]
    rows = []
    for a in answers:
        started = time.monotonic()
        res = client.post("/review", json={"pages": [{"page": 1, "text": HEADER + a["clause"]}]})
        sec = time.monotonic() - started
        got, precs = _clause_refs(res.json(), a["clause"]) if res.status_code == 200 else ([], 0)
        acceptable = [x for x in a["acceptable"].split(";") if x]
        ok = "!" if res.status_code != 200 else "O" if (set(got) & set(acceptable) if a["need_ref"] == "Y" else set(got) <= set(acceptable)) else "X"
        rows.append({"case_id": a["case_id"], "need_ref": a["need_ref"], "acceptable": acceptable, "got": got,
                     "precedents": precs, "sec": round(sec, 1), "status": res.status_code})
        print(f"{a['case_id']} {ok} {res.status_code} {sec:5.1f}s {', '.join(got) or '(없음)'}", flush=True)

    summary = {"prompt_version": PROMPT_VERSION, "cases": len(rows), **score(rows)}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if summary["호출 실패"]:
        print(f"경고: 호출 실패 {summary['호출 실패']}건은 지표에서 뺐다. 다시 돌려야 한다")
    if not args.no_record:
        out = RUNS / f"legal-{datetime.now():%Y%m%d-%H%M%S}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "cases.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"기록: {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
