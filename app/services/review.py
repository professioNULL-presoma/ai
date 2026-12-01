import logging

from app.prompts import review as prompt
from app.schemas.common import DocumentPage, LlmMeta
from app.schemas.extract import ExtractResponse
from app.schemas.review import RISK_ORDER, TOPIC_LABEL, Finding, ReviewLlmOutput, ReviewResponse, RiskCounts
from app.services import evidence as ev
from app.services.llm import Llm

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


def review(
    pages: list[DocumentPage], contract: ExtractResponse | None, llm: Llm, model_name: str, timeout: float
) -> ReviewResponse:
    out, model_version = llm.parse(
        prompt.SYSTEM,
        prompt.user_message([(p.page, p.text) for p in pages], _contract_for_prompt(contract)),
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
            law_refs=[],
        ))

    if dropped_evidence:
        logger.info("원문에서 찾지 못한 근거 %d개를 버림", dropped_evidence)

    counts = {k: 0 for k in RISK_ORDER}
    for f in findings:
        counts[f.risk_level] += 1
    return ReviewResponse(
        summary=out.summary,
        counts=RiskCounts(**counts),
        findings=findings,
        meta=LlmMeta(model_name=model_name, model_version=model_version, prompt_version=prompt.PROMPT_VERSION),
    )
