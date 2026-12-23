"""확인할 점 찾기.

LLM 결과를 그대로 내보내지 않는다. 원문에서 확인된 근거가 없는 지적은 빼고(MISSING 제외),
summary는 LLM이 쓴 문장 대신 검증된 계약 조건(/extract 응답)과 최종 findings만으로 서버가 만든다.
그래야 findings에서 빠진 주장(예: 근거 없는 "월세 50만 원")이 요약에 남지 않는다.
"""

import logging
from datetime import date

from app.prompts import review as prompt
from app.schemas.common import DocumentPage, LlmMeta
from app.schemas.extract import ExtractResponse
from app.schemas.review import RISK_ORDER, TOPIC_LABEL, Finding, ReviewLlmOutput, ReviewResponse, RiskCounts
from app.services import evidence as ev
from app.services.llm import Llm
from legal import refs

logger = logging.getLogger(__name__)


def _contract_for_prompt(contract: ExtractResponse | None) -> dict | None:
    """프롬프트에는 조건 값만 넣는다 (근거·메타는 원문에 이미 있음)."""
    if contract is None:
        return None
    return contract.model_dump(mode="json", exclude={"evidence", "meta", "special_terms"})


def _question(question: str, topic: str) -> str:
    """CAUTION·CHECK는 질문이 꼭 있어야 한다. LLM이 비워 두면 주제에 맞는 기본 질문을 넣는다."""
    if question.strip():
        return question.strip()
    logger.info("질문이 비어 있어 기본 질문으로 채움: topic=%s", topic)
    return f"{TOPIC_LABEL.get(topic, '이 조건')} 관련해서 계약 전에 확인하고 싶은 부분이 있는데, 자세히 설명해 주실 수 있나요?"


def _won(n: int) -> str:
    """금액을 읽기 쉽게: 5000000 → 500만 원, 150000000 → 1억 5000만 원, 15000 → 1만 5,000원"""
    eok, rest = divmod(n, 100_000_000)
    man, won = divmod(rest, 10_000)
    parts = [f"{eok}억"] * bool(eok) + [f"{man}만"] * bool(man)
    if won:
        parts.append(f"{won:,}원")
        return " ".join(parts)
    return " ".join(parts) + " 원" if parts else "0원"


def _day(d: date) -> str:
    return f"{d.year}년 {d.month}월 {d.day}일"


def _summary(contract: ExtractResponse | None, findings: list[Finding]) -> str:
    """검증된 값만으로 만든 요약. LLM이 쓴 문장은 넣지 않는다."""
    sentences = []
    if contract:
        terms = []
        if contract.deposit_amount is not None:
            terms.append(f"보증금 {_won(contract.deposit_amount)}")
        if contract.monthly_rent_amount is not None:
            terms.append(f"월세 {_won(contract.monthly_rent_amount)}")
        if contract.maintenance_fee_amount is not None:
            terms.append(f"관리비 {_won(contract.maintenance_fee_amount)}")
        start, end = contract.lease_start_date, contract.lease_end_date
        if start and end:
            terms.append(f"계약 기간 {_day(start)}~{_day(end)}")
        elif end:
            terms.append(f"계약 종료일 {_day(end)}")
        if terms:
            sentences.append(", ".join(terms) + "인 계약이에요.")

    caution = [f for f in findings if f.risk_level == "CAUTION"]
    check = [f for f in findings if f.risk_level == "CHECK"]
    missing = [f for f in findings if f.category == "MISSING"]
    if caution or check:
        counts = [f"주의할 점 {len(caution)}개"] * bool(caution) + [f"확인할 점 {len(check)}개"] * bool(check)
        sentences.append(", ".join(counts) + "를 찾았어요.")
    else:
        sentences.append("특별히 주의하거나 확인할 점은 찾지 못했어요.")
    if caution:
        # 기타(OTHER)의 라벨은 "이 조건"이라 "조건은"과 붙이면 단어가 반복된다.
        # "생활 제한 조건"처럼 라벨이 "조건"으로 끝나도 요약에서만 한 번 뺀다
        topics = list(dict.fromkeys(TOPIC_LABEL[f.topic].removesuffix(" 조건")
                                    for f in caution if f.topic != "OTHER"))
        subject = f"{', '.join(topics)} 조건은" if topics else "주의할 점은"
        sentences.append(f"특히 {subject} 계약 전에 꼭 확인해 보세요.")
    if missing:
        sentences.append(f"계약서에 빠진 내용 {len(missing)}개도 집주인과 정해 두면 좋아요.")
    return " ".join(sentences)


MAX_REFS = 3


def _refs(ids: list[str], allowed: set[str]) -> dict:
    """후보 목록에 있는 id만 조문·판례로 바꾼다. 지어낸 id는 버린다."""
    picked = list(dict.fromkeys(i for i in ids if i in allowed))[:MAX_REFS]
    laws = [r for r in (refs.law_ref(i) for i in picked) if r]
    precedents = [r for r in (refs.precedent_ref(i) for i in picked) if r]
    return {"law_refs": laws, "precedents": precedents}


def review(
    pages: list[DocumentPage], contract: ExtractResponse | None, llm: Llm, model_name: str, timeout: float
) -> ReviewResponse:
    # 참고 자료 후보: 공식 출처 코퍼스에서만 고른다 (legal/refs.py). LLM은 이 중 id만 고른다
    allowed = refs.candidates("\n".join(p.text for p in pages))
    out, model_version = llm.parse(
        prompt.SYSTEM,
        prompt.user_message([(p.page, p.text) for p in pages], _contract_for_prompt(contract),
                            [(i, refs.snippet(i)) for i in allowed]),
        ReviewLlmOutput,
        timeout=timeout,
    )

    findings: list[Finding] = []
    dropped_evidence = 0
    for f in sorted(out.findings, key=lambda f: RISK_ORDER[f.risk_level]):  # 같은 위험도는 LLM 순서 유지
        evidence = []
        for q in f.evidence:
            found = ev.locate(q.quote, q.page, q.clause_label, pages)
            if found is None:
                dropped_evidence += 1
            else:
                evidence.append(found)

        # 원문에서 확인된 근거가 없으면 MISSING(빠진 내용)만 남긴다. LLM이 처음부터 근거를 비운 경우도 포함
        if not evidence and f.category != "MISSING":
            logger.info("원문에서 확인된 근거가 없어 항목을 뺌: topic=%s", f.topic)
            continue

        question = None if f.risk_level == "GOOD" else _question(f.question, f.topic)
        findings.append(Finding(
            id=f"f{len(findings) + 1}",
            category=f.category,
            risk_level=f.risk_level,
            topic=f.topic,
            title=f.title,
            explanation=f.explanation,
            actions=[] if f.risk_level == "GOOD" else f.actions,
            evidence=evidence,
            question=question,
            **_refs(f.ref_ids, set(allowed)),
        ))

    if dropped_refs := sum(len([i for i in f.ref_ids if i not in allowed]) for f in out.findings):
        logger.info("후보에 없는 참고 자료 id %d개를 버림", dropped_refs)
    if dropped_evidence:
        logger.info("원문에서 찾지 못한 근거 %d개를 버림", dropped_evidence)

    counts = {k: 0 for k in RISK_ORDER}
    for f in findings:
        counts[f.risk_level] += 1
    return ReviewResponse(
        summary=_summary(contract, findings),
        counts=RiskCounts(**counts),
        findings=findings,
        meta=LlmMeta(model_name=model_name, model_version=model_version, prompt_version=prompt.PROMPT_VERSION),
    )
