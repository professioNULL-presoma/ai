"""국가법령정보 공동활용 API 클라이언트.

- API 응답은 캐시(legal/.cache, 커밋 안 함)에 저장하고, API가 안 되면 캐시로 재현한다
- 캐시도 없으면 LawUnavailable로 확인 실패를 알린다 (지어내지 않는다)
- 호출 수·캐시 사용 수·오류를 stats에 남긴다. 인증키(LAW_OC)는 로그·캐시·예외 문구에 넣지 않는다
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

BASE = "https://www.law.go.kr/DRF/"
CACHE_DIR = Path(__file__).parent / ".cache"
_TAG = re.compile(r"<[^>]+>")


class LawUnavailable(RuntimeError):
    """API와 캐시 모두에서 자료를 얻지 못했다."""


def clean(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", _TAG.sub(" ", text)).strip()


def article_key(number: str, branch: str | None) -> str:
    return f"제{number}조" + (f"의{branch}" if branch else "")


def _article_text(unit: dict) -> str:
    """조문내용·항내용·호내용·목내용을 원문 순서대로 잇는다."""
    parts: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            for key in ("조문내용", "항내용", "호내용", "목내용"):
                v = node.get(key)
                if isinstance(v, list):  # 목내용은 줄 목록으로 오기도 한다
                    parts.extend(clean(x) for x in v if isinstance(x, str))
                elif isinstance(v, str):
                    parts.append(clean(v))
            for key in ("항", "호", "목"):
                if key in node:
                    walk(node[key])
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(unit)
    return " ".join(p for p in parts if p)


class LawClient:
    def __init__(self, oc: str | None, *, cache_dir: Path = CACHE_DIR, http: httpx.Client | None = None,
                 offline: bool = False, min_interval: float = 0.3):
        self._oc = oc or ""
        self._cache = cache_dir
        self._http = http
        self._offline = offline or not self._oc
        self._min_interval = min_interval
        self._last = 0.0
        self.stats = {"api": 0, "cache": 0, "errors": []}

    def _get(self, endpoint: str, params: dict, cache_key: str, root: str, *, prefer_cache: bool = False) -> dict:
        path = self._cache / f"{cache_key}.json"
        if prefer_cache and path.is_file():  # 선고된 판례처럼 바뀌지 않는 자료
            self.stats["cache"] += 1
            return json.loads(path.read_text(encoding="utf-8"))
        for attempt in range(2 if not self._offline else 0):
            try:
                wait = self._min_interval - (time.monotonic() - self._last)
                if wait > 0:  # 공동활용 API 속도 제한을 넘지 않게 간격을 둔다
                    time.sleep(wait)
                if self._http is None:
                    self._http = httpx.Client(timeout=20)
                r = self._http.get(BASE + endpoint, params={"OC": self._oc, "type": "JSON", **params})
                self._last = time.monotonic()
                r.raise_for_status()
                data = r.json()
                if root not in data:
                    raise ValueError("예상한 응답 형식이 아님")
                self._cache.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                self.stats["api"] += 1
                return data
            except (httpx.HTTPError, ValueError) as e:
                # 예외 문구에는 요청 URL(인증키 포함)이 들어갈 수 있어 종류만 남긴다
                log.warning("법령 API 오류: %s %s (시도 %d)", cache_key, type(e).__name__, attempt + 1)
                self.stats["errors"].append(f"{cache_key}: {type(e).__name__}")
                time.sleep(self._min_interval * 4)
        if path.is_file():
            self.stats["cache"] += 1
            return json.loads(path.read_text(encoding="utf-8"))
        raise LawUnavailable(f"{cache_key}: API와 캐시 모두에서 얻지 못함")

    def find_law(self, name: str) -> dict:
        """현행 법령 중 이름이 정확히 같은 것을 찾는다."""
        data = self._get("lawSearch.do", {"target": "law", "query": name, "display": 50},
                         f"law-search-{name}", "LawSearch")
        laws = data["LawSearch"].get("law") or []
        if isinstance(laws, dict):
            laws = [laws]
        for x in laws:
            if x.get("법령명한글") == name and x.get("현행연혁코드") == "현행":
                return {"name": name, "mst": x["법령일련번호"], "law_id": x["법령ID"],
                        "effective_date": x.get("시행일자")}
        raise LawUnavailable(f"{name}: 현행 법령을 찾지 못함")

    def articles(self, mst: str) -> dict[str, dict]:
        """조문 키(예: 제3조의2) → 제목·본문·시행일."""
        data = self._get("lawService.do", {"target": "law", "MST": mst}, f"law-{mst}", "법령")
        units = data["법령"]["조문"]["조문단위"]
        out = {}
        for u in units if isinstance(units, list) else [units]:
            if u.get("조문여부") != "조문":
                continue
            key = article_key(u["조문번호"], u.get("조문가지번호"))
            out[key] = {"title": u.get("조문제목") or "", "text": _article_text(u),
                        "effective_date": u.get("조문시행일자")}
        return out

    def search_precedents(self, query: str, display: int = 20) -> list[dict]:
        """대법원 판례 본문 검색 (search=2 본문, org=400201 대법원)."""
        data = self._get("lawSearch.do", {"target": "prec", "query": query, "display": display,
                                          "search": 2, "org": "400201"},
                         f"prec-search-{query}-d{display}", "PrecSearch")  # 건수를 바꾸면 다른 캐시
        rows = data["PrecSearch"].get("prec") or []
        rows = [rows] if isinstance(rows, dict) else rows
        return [{"id": r["판례일련번호"], "case_no": r.get("사건번호"), "court": r.get("법원명"),
                 "decided_on": r.get("선고일자"), "name": clean(r.get("사건명"))} for r in rows]

    def precedent(self, prec_id: str) -> dict:
        data = self._get("lawService.do", {"target": "prec", "ID": prec_id}, f"prec-{prec_id}", "PrecService",
                         prefer_cache=True)
        p = data["PrecService"]
        # 판례내용(전문)에는 당사자·대리인 이름이 있어 담지 않는다
        return {"id": prec_id, "case_no": p.get("사건번호"), "court": p.get("법원명"),
                "decided_on": p.get("선고일자"), "name": clean(p.get("사건명")),
                "holdings": clean(p.get("판시사항")), "summary": clean(p.get("판결요지")),
                "ref_articles": clean(p.get("참조조문"))}
