import logging
from datetime import date

from app.prompts import extract as prompt
from app.schemas.common import DocumentPage
from app.schemas.extract import (
    DepositInstallment,
    ExtractLlmOutput,
    ExtractMeta,
    ExtractResponse,
    FieldEvidence,
    MaintenanceFeeDetails,
    SpecialTerm,
)
from app.services import evidence as ev
from app.services.llm import Llm

logger = logging.getLogger(__name__)


def _date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _positive(n: int | None) -> int | None:
    return n if n is not None and n >= 0 else None


def extract(pages: list[DocumentPage], llm: Llm, model_name: str, timeout: float) -> ExtractResponse:
    out, model_version = llm.parse(
        prompt.SYSTEM,
        prompt.user_message([(p.page, p.text) for p in pages]),
        ExtractLlmOutput,
        timeout=timeout,
    )

    evidence: list[FieldEvidence] = []
    dropped = 0
    for q in out.evidence:
        found = ev.locate(q.quote, q.page, q.clause_label, pages)
        if found is None:
            dropped += 1
            continue
        evidence.append(FieldEvidence(field=q.field, **found.model_dump()))

    # 특약은 Spring이 원문으로 저장하므로 OCR에서 확인된 문장만 담는다
    special_terms = []
    for t in out.special_terms:
        found = ev.locate(t.text, t.page, t.label, pages)
        if found is None:
            dropped += 1
            continue
        special_terms.append(SpecialTerm(label=t.label, text=found.text, evidence=found))

    if dropped:
        logger.info("원문에서 찾지 못한 근거·특약 %d개를 버림", dropped)

    fee = out.maintenance_fee_details
    rent_day = out.rent_payment_day if out.rent_payment_day and 1 <= out.rent_payment_day <= 31 else None
    return ExtractResponse(
        lease_type=out.lease_type,
        contract_kind=out.contract_kind,
        property_type=out.property_type,
        property_address_masked=out.property_address_masked,
        deposit_amount=_positive(out.deposit_amount),
        deposit_schedule=[
            DepositInstallment(kind=d.kind, amount=_positive(d.amount), due_date=_date(d.due_date))
            for d in out.deposit_schedule
        ],
        monthly_rent_amount=_positive(out.monthly_rent_amount),
        rent_payment_day=rent_day,
        maintenance_fee_amount=_positive(out.maintenance_fee_amount),
        maintenance_fee_details=MaintenanceFeeDetails(**fee.model_dump()) if fee else None,
        contract_signed_date=_date(out.contract_signed_date),
        handover_date=_date(out.handover_date),
        lease_start_date=_date(out.lease_start_date),
        lease_end_date=_date(out.lease_end_date),
        special_terms=special_terms,
        evidence=evidence,
        meta=ExtractMeta(
            model_name=model_name,
            model_version=model_version,
            prompt_version=prompt.PROMPT_VERSION,
            extraction_version=prompt.PROMPT_VERSION,
        ),
    )
