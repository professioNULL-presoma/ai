import logging

from app.prompts import review as prompt
from app.schemas.common import DocumentPage, LlmMeta
from app.schemas.extract import ExtractResponse
from app.schemas.review import RISK_ORDER, Finding, ReviewLlmOutput, ReviewResponse, RiskCounts
from app.services import evidence as ev
from app.services.llm import Llm

logger = logging.getLogger(__name__)


def _contract_for_prompt(contract: ExtractResponse | None) -> dict | None:
    """프롬프트에는 조건 값만 넣는다 (근거·메타는 원문에 이미 있음)."""
    if contract is None:
        return None
    return contract.model_dump(mode="json", exclude={"evidence", "meta", "special_terms"})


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

        # 원문 근거를 하나도 못 찾은 항목은 MISSING이 아니면 근거 없는 지적이라 뺀다
        if f.evidence and not evidence and f.category != "MISSING":
            logger.info("근거를 원문에서 찾지 못해 항목을 뺌: topic=%s", f.topic)
            continue

        question = None if f.risk_level == "GOOD" else (f.question or None)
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
