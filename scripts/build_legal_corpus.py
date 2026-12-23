"""공식 출처에서 조문·판례를 모아 legal/corpus.json을 만든다 (#9).

    python scripts/build_legal_corpus.py            # API 우선, 안 되면 캐시
    python scripts/build_legal_corpus.py --offline  # 캐시만 (API 중단 시 재현)

LAW_OC는 .env에서 읽고 화면·파일에 남기지 않는다. 확인 못 한 자료는 corpus의 log.missing에만 남기고 연결하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from legal import sources  # noqa: E402
from legal.client import LawClient, LawUnavailable  # noqa: E402

OUT = ROOT / "legal" / "corpus.json"
# 참조조문에 주택 임대차 관련 조문이 있어야 넣는다. 본문 검색은 단어만 겹쳐도 걸린다
_CIVIL_LEASE = re.compile(r"민법\s*(?:\(.*?\)\s*)?제(6[1-5]\d)조")


def relevant(p: dict) -> bool:
    refs = p.get("ref_articles") or ""
    if re.search(r"상가건물\s*임대차\s*보호법", refs) and "주택임대차보호법" not in refs:
        return False  # 상가 임대차 규정은 주택에 적용되지 않는다
    if "주택임대차보호법" in refs or "공인중개사법" in refs or "부동산중개업법" in refs:
        return True
    return any(618 <= int(n) <= 654 for n in _CIVIL_LEASE.findall(refs))


def law_url(name: str, article: str) -> str:
    return f"https://www.law.go.kr/법령/{name}/{article}"


def prec_url(prec_id: str) -> str:
    return f"https://www.law.go.kr/LSW/precInfoP.do?precSeq={prec_id}"


def build(client: LawClient, today: date) -> dict:
    docs, laws, missing = [], {}, []
    cutoff = today.strftime("%Y%m%d")
    for name, keys in sources.LAWS.items():
        try:
            law = client.find_law(name)
            arts = client.articles(law["mst"])
        except LawUnavailable as e:
            missing.append(str(e))
            continue
        laws[name] = {"mst": law["mst"], "effective_date": law["effective_date"]}
        for key in keys:
            a = arts.get(key)
            if not a or not a["text"]:
                missing.append(f"{name} {key}: 조문 없음")
            elif (a["effective_date"] or "0") > cutoff:
                missing.append(f"{name} {key}: 시행 전 ({a['effective_date']})")
            else:
                docs.append({"id": f"law:{name}:{key}", "kind": "law", "law_name": name, "article": key,
                             "title": a["title"], "text": a["text"], "effective_date": a["effective_date"],
                             "url": law_url(name, key)})
    seen = set()
    for q in sources.PREC_QUERIES:
        try:
            rows = client.search_precedents(q, display=30)
        except LawUnavailable as e:
            missing.append(str(e))
            continue
        # 민사 사건(사건번호에 '다')만 쓴다. 본문 검색이라 행정·형사 사건이 섞여 나온다
        candidates = [r for r in rows if r["court"] == "대법원" and "다" in (r["case_no"] or "")
                      and r["id"] not in seen][: sources.PREC_CANDIDATES]
        kept = 0
        for r in candidates:
            if kept >= sources.PREC_PER_QUERY:
                break
            try:
                p = client.precedent(r["id"])
            except LawUnavailable as e:
                missing.append(str(e))
                continue
            if not (p["summary"] or p["holdings"]) or not relevant(p):
                continue
            seen.add(r["id"])
            kept += 1
            # p의 id(판례일련번호)가 문서 id를 덮지 않게 뒤에서 정한다
            docs.append({**p, "id": f"prec:{p['case_no']}", "kind": "prec", "query": q, "url": prec_url(r["id"])})
        if not kept:
            missing.append(f"판례 검색 '{q}': 관련 대법원 판례 없음")
    return {"built_on": today.isoformat(), "source": "국가법령정보 공동활용 API", "laws": laws, "docs": docs,
            "log": {"api_calls": client.stats["api"], "cache_hits": client.stats["cache"],
                    "errors": client.stats["errors"], "missing": missing}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="API를 부르지 않고 캐시만 쓴다")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    from dotenv import dotenv_values

    oc = dotenv_values(ROOT / ".env").get("LAW_OC")
    corpus = build(LawClient(oc, offline=args.offline), date.today())
    kinds = [d["kind"] for d in corpus["docs"]]
    if not kinds.count("law") or not kinds.count("prec"):
        # 키·캐시가 없거나 API가 막힌 경우. 빈 결과로 기존 코퍼스를 덮지 않는다
        print(f"조문 {kinds.count('law')}개, 판례 {kinds.count('prec')}개라 {args.out}을 바꾸지 않음 "
              f"(LAW_OC나 legal/.cache 확인, 오류 {len(corpus['log']['errors'])}건)")
        return 1
    args.out.write_text(json.dumps(corpus, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"조문 {kinds.count('law')}개, 판례 {kinds.count('prec')}개 → {args.out}")
    print(f"API {corpus['log']['api_calls']}회, 캐시 {corpus['log']['cache_hits']}회, 오류 {len(corpus['log']['errors'])}건")
    for m in corpus["log"]["missing"]:
        print(f"  확인 못 함: {m}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
