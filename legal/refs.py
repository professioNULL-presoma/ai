"""코퍼스에서 근거 찾기 (#11).

- /check: 항목마다 정해 둔 조문을 붙이고, 그 조문을 참조조문으로 인용한 판례 중 최근 것을 붙인다 (LLM 없음)
- /review: 계약서 글자 2개 단위 TF-IDF로 후보를 고르고, LLM은 후보 id만 고른다. 후보 밖 id는 버린다
corpus.json에 없는 자료는 어떤 경로로도 연결되지 않는다.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

from engine.schema import ItemId
from legal.models import LawRef, PrecedentRef

CORPUS = Path(__file__).parent / "corpus.json"
MAX_ITEM_PRECEDENTS = 2
SNIPPET = 220

_H = "law:주택임대차보호법:"
_D = "law:주택임대차보호법 시행령:"
_M = "law:민법:"

# 조문 제목은 corpus.json(현행 본문)에서 확인했다. 자료가 없는 기준(집사 기준·HUG 기준)은 비워 둔다
ITEM_ARTICLES: dict[ItemId, list[str]] = {
    ItemId.PRIOR_MORTGAGE: [_H + "제3조의2", _M + "제356조"],  # 보증금의 회수(우선변제), 저당권의 내용
    # 권리 제한(가압류·가처분·신탁·경매 등)은 한 조문으로 설명되지 않아 비워 둔다. 3조의3은 임차권등기에만 맞음
    ItemId.TITLE_RESTRICTION: [],
    ItemId.RECENT_TRANSFER: [_H + "제3조"],  # 대항력 등 (양수인의 임대인 지위 승계)
    ItemId.SENIOR_DEBT_RATIO: [_H + "제3조의2"],
    ItemId.PRIORITY_REPAYMENT: [_H + "제8조", _D + "제10조", _D + "제11조"],  # 최우선변제
    ItemId.CONTRACT_PARTY: [_M + "제114조", _M + "제130조"],  # 대리행위의 효력, 무권대리 (위임장을 보는 이유)
    ItemId.TAX_ARREARS: [_H + "제3조의7", "law:국세징수법:제109조", "law:지방세징수법:제6조"],
    ItemId.BALANCE_DAY_REGISTRY: [_H + "제3조"],  # 대항력은 인도와 전입신고 다음 날부터
}

# 항목별 판례: legal/sources.py에서 그 주제로 모은 판례 중 위 조문을 인용한 것을 먼저 고른다
ITEM_PREC_QUERIES: dict[ItemId, str] = {
    ItemId.PRIOR_MORTGAGE: "임차인 우선변제권 확정일자",
    ItemId.RECENT_TRANSFER: "임차주택 양수인 임대인 지위 승계",
    ItemId.SENIOR_DEBT_RATIO: "다가구주택 선순위 임차인 보증금",
    ItemId.PRIORITY_REPAYMENT: "소액임차인 최우선변제",
    ItemId.BALANCE_DAY_REGISTRY: "주택임대차보호법 대항력 주민등록",
}

# /review 후보에 항상 넣는 주제별 기본 조문
TOPIC_ARTICLES: dict[str, list[str]] = {
    "DEPOSIT": [_H + "제3조의2", _M + "제536조"],
    "DEPOSIT_DEDUCTION": [_M + "제398조", _M + "제536조"],
    "MAINTENANCE_FEE": [],  # 관리비를 직접 정한 조문은 코퍼스에 없다 (공동주택관리법은 원룸에 맞지 않음)
    "RENT": [_H + "제7조", _H + "제7조의2", _M + "제640조", _D + "제8조", _D + "제9조"],
    "LEASE_TERM": [_H + "제4조", _H + "제6조", _H + "제6조의2", _H + "제6조의3"],
    "EARLY_TERMINATION": [_M + "제398조", _M + "제565조", _M + "제567조"],  # 565·567은 계약금 포기 특약용
    "RESTORATION": [_M + "제615조", _M + "제654조", _M + "제626조"],
    "REPAIR": [_M + "제623조", _M + "제626조", _M + "제627조"],
    "BROKERAGE_FEE": ["law:공인중개사법:제32조", "law:공인중개사법:제33조"],
    "USE_RESTRICTION": [_M + "제629조", _H + "제10조"],  # 민법 652는 629를 강행규정으로 묶지 않아 뺐다
    "PROPERTY_RIGHTS": [_H + "제3조의2", _H + "제8조", _M + "제356조"],
    "LANDLORD_IDENTITY": [_H + "제3조의7", "law:공인중개사법:제25조"],
    "MOVE_IN_REGISTRATION": [_H + "제3조", _H + "제3조의6"],
    "OTHER": [_H + "제10조"],  # 103·104는 생활 규칙 특약에 붙으면 무효처럼 읽혀 뺐다
}


@lru_cache
def corpus() -> dict[str, dict]:
    data = json.loads(CORPUS.read_text(encoding="utf-8"))
    return {d["id"]: d for d in data["docs"]}


def _known_laws() -> set[str]:
    return {d["law_name"] for d in corpus().values() if d["kind"] == "law"}


def cited_articles(refs: str) -> set[str]:
    """참조조문 문장 → corpus 조문 id. 구법(개정 전)은 조문 번호가 달라질 수 있어 제외한다."""
    known = _known_laws()
    out: set[str] = set()
    law: str | None = None
    text = re.sub(r"\[\d+\]|<[^>]+>", " ", refs)
    text = re.sub(r"\([^)]*\)", " ", text)
    for seg in re.split(r"[,/]", text):
        m = re.search(r"제\d+조", seg)
        if not m:
            continue
        name = re.sub(r"^[\s가-하]\.|^\s*[가-하]\.", " ", seg[: m.start()])
        name = re.sub(r"\s+", " ", re.sub(r"^(?:[가-하]\.)+", "", name.strip())).strip()
        if name:
            law = None if name.startswith("구 ") or name.startswith("구") and name[1:2] == " " else name
            if law not in known:
                law = None
        if law is None:
            continue
        for num, branch in re.findall(r"제(\d+)조(?:의(\d+))?", seg[m.start():]):
            out.add(f"law:{law}:제{num}조" + (f"의{branch}" if branch else ""))
    return out & corpus().keys()


@lru_cache
def _citations() -> dict[str, set[str]]:
    return {i: cited_articles(d.get("ref_articles", "")) for i, d in corpus().items() if d["kind"] == "prec"}


def law_ref(doc_id: str) -> LawRef | None:
    d = corpus().get(doc_id)
    if not d or d["kind"] != "law":
        return None
    return LawRef(law_name=d["law_name"], article=d["article"], title=d["title"], text=d["text"],
                  effective_date=d["effective_date"], url=d["url"])


def precedent_ref(doc_id: str) -> PrecedentRef | None:
    d = corpus().get(doc_id)
    if not d or d["kind"] != "prec":
        return None
    return PrecedentRef(case_no=d["case_no"], court=d["court"], decided_on=d["decided_on"], name=d["name"],
                        summary=d["summary"] or d["holdings"], url=d["url"])


def item_refs(item_id: ItemId) -> tuple[list[LawRef], list[str]]:
    """항목 → (조문, 판례 사건번호). 판례는 항목 주제로 모은 것 중 연결 조문을 인용한 것, 최근 선고 순."""
    articles = set(a for a in ITEM_ARTICLES.get(item_id, []) if a in corpus())
    laws = [r for r in (law_ref(a) for a in ITEM_ARTICLES.get(item_id, [])) if r]
    query = ITEM_PREC_QUERIES.get(item_id)
    hits = [i for i, cited in _citations().items() if query and corpus()[i]["query"] == query and cited & articles]
    hits.sort(key=lambda i: corpus()[i]["decided_on"], reverse=True)
    return laws, [corpus()[i]["case_no"] for i in hits[:MAX_ITEM_PRECEDENTS]]


# ---------- /review 후보 검색 ----------

def _grams(text: str) -> Counter:
    s = re.sub(r"[^가-힣0-9]", "", text)
    return Counter(s[i:i + 2] for i in range(len(s) - 1))


def _doc_text(d: dict) -> str:
    if d["kind"] == "law":
        return f"{d['title']} {d['text']}"
    return f"{d['name']} {d['holdings']} {d['summary']}"


@lru_cache
def _index() -> tuple[dict[str, Counter], dict[str, float]]:
    vecs = {i: _grams(_doc_text(d)) for i, d in corpus().items()}
    df = Counter(g for v in vecs.values() for g in v)
    n = len(vecs)
    idf = {g: math.log((n + 1) / (c + 1)) + 1 for g, c in df.items()}
    return vecs, idf


def _norm(v: Counter, idf: dict[str, float]) -> dict[str, float]:
    w = {g: c * idf.get(g, 0.0) for g, c in v.items()}
    s = math.sqrt(sum(x * x for x in w.values())) or 1.0
    return {g: x / s for g, x in w.items()}


def search(query: str, k: int) -> list[str]:
    vecs, idf = _index()
    q = _norm(_grams(query), idf)
    scores = []
    for i, v in vecs.items():
        d = _norm(v, idf)
        scores.append((sum(q[g] * d.get(g, 0.0) for g in q), i))
    scores.sort(reverse=True)
    return [i for s, i in scores[:k] if s > 0]


def candidates(contract_text: str, k_laws: int = 8, k_precs: int = 8) -> list[str]:
    """주제별 기본 조문 + 계약서 내용과 가까운 조문·판례."""
    base = list(dict.fromkeys(a for ids in TOPIC_ARTICLES.values() for a in ids if a in corpus()))
    found = search(contract_text, k=len(corpus()))
    laws = [i for i in found if corpus()[i]["kind"] == "law" and i not in base][:k_laws]
    precs = [i for i in found if corpus()[i]["kind"] == "prec"][:k_precs]
    return base + laws + precs


def snippet(doc_id: str) -> str:
    d = corpus()[doc_id]
    if d["kind"] == "law":
        head = f"{d['law_name']} {d['article']}({d['title']})"
        body = d["text"]
    else:
        head = f"대법원 {d['decided_on']} {d['case_no']} {d['name']}"
        body = d["summary"] or d["holdings"]
    return f"{head}: {body[:SNIPPET]}"
