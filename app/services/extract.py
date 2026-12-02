"""계약 조건 정리.

LLM이 뽑은 값을 그대로 믿지 않는다. 금액·날짜·지급일은 **같은 항목의 원문 근거에 그 값이 실제로 적혀 있을 때만** 돌려주고,
확인할 수 없으면 null로 돌려준다 (예: 원문 "월세 5만원"인데 추출값 500000 → null).
근거도 값을 뒷받침하는 문장만 남긴다.
"""

import logging
from collections import defaultdict
from collections.abc import Callable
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
from app.services import values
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


AMOUNT_FIELDS = ("deposit_amount", "monthly_rent_amount", "maintenance_fee_amount")
DATE_FIELDS = ("contract_signed_date", "handover_date", "lease_start_date", "lease_end_date")


class _Checker:
    """항목별 원문 근거로 값을 확인하고, 값을 뒷받침한 근거를 모은다."""

    def __init__(self, evidence: list[FieldEvidence]):
        self.evidence = evidence
        self.by_field: dict[str, list[FieldEvidence]] = defaultdict(list)
        for e in evidence:
            self.by_field[e.field].append(e)
        self.used: list[FieldEvidence] = []
        self.rejected = 0

    def check(self, value, fields: tuple[str, ...], read: Callable[[str], set]):
        """fields의 근거 중 value가 적힌 것이 있으면 value, 없으면 None."""
        if value is None:
            return None
        support = [e for f in fields for e in self.by_field[f] if value in read(e.text)]
        if not support:
            self.rejected += 1
            return None
        self.used += [e for e in support if e not in self.used]
        return value

    def result(self) -> list[FieldEvidence]:
        """금액·날짜 근거는 값을 뒷받침한 것만, 나머지 항목 근거는 그대로. 입력 순서 유지."""
        checked = set(AMOUNT_FIELDS + DATE_FIELDS + ("rent_payment_day", "deposit_schedule"))
        return [e for e in self.evidence if e.field not in checked or e in self.used]


def _date_sources(field: str, c: _Checker) -> tuple[str, ...]:
    """"임대차 기간은 인도일로부터 …"처럼 시작일이 인도일이면, 시작일은 인도일 근거로 확인한다."""
    if field == "lease_start_date" and any("인도" in e.text for e in c.by_field["lease_start_date"]):
        return ("lease_start_date", "handover_date")
    return (field,)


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

    # 금액·날짜는 같은 항목의 원문 근거에 그 값이 적혀 있어야 인정
    c = _Checker(evidence)
    amount = {f: c.check(_positive(getattr(out, f)), (f,), values.amounts) for f in AMOUNT_FIELDS}
    dates = {f: c.check(_date(getattr(out, f)), _date_sources(f, c), values.dates) for f in DATE_FIELDS}
    if dates["lease_start_date"] and len(_date_sources("lease_start_date", c)) > 1:
        c.used += [e for e in c.by_field["lease_start_date"] if "인도" in e.text]  # "인도일로부터" 문장도 근거로 남김
    rent_day = out.rent_payment_day if out.rent_payment_day and 1 <= out.rent_payment_day <= 31 else None
    rent_day = c.check(rent_day, ("rent_payment_day", "monthly_rent_amount"), values.days)
    schedule = []
    for d in out.deposit_schedule:
        item = DepositInstallment(
            kind=d.kind,
            amount=c.check(_positive(d.amount), ("deposit_schedule", "deposit_amount"), values.amounts),
            due_date=c.check(_date(d.due_date), ("deposit_schedule",), values.dates),
        )
        if item.amount is not None or item.due_date is not None:
            schedule.append(item)

    if dropped or c.rejected:
        logger.info("원문에서 찾지 못한 근거·특약 %d개, 근거와 맞지 않는 값 %d개를 버림", dropped, c.rejected)

    fee = out.maintenance_fee_details
    return ExtractResponse(
        lease_type=out.lease_type,
        contract_kind=out.contract_kind,
        property_type=out.property_type,
        property_address_masked=out.property_address_masked,
        deposit_amount=amount["deposit_amount"],
        deposit_schedule=schedule,
        monthly_rent_amount=amount["monthly_rent_amount"],
        rent_payment_day=rent_day,
        maintenance_fee_amount=amount["maintenance_fee_amount"],
        maintenance_fee_details=MaintenanceFeeDetails(**fee.model_dump()) if fee else None,
        **dates,
        special_terms=special_terms,
        evidence=c.result(),
        meta=ExtractMeta(
            model_name=model_name,
            model_version=model_version,
            prompt_version=prompt.PROMPT_VERSION,
            extraction_version=prompt.PROMPT_VERSION,
        ),
    )
