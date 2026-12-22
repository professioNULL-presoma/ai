"""단독·다가구·다중주택의 건물과 부속토지를 한 단위로 비교한다."""

from datetime import date
from fractions import Fraction
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from engine.market.debt import confirmed_debt
from engine.market.ratios import (
    _HUG,
    _REGISTRY,
    _available,
    _compare,
    _deposit_issue,
    _empty_search,
    _guarantee,
    _other_note,
    _pending,
    _reference_ratio,
    HugInputs,
    RatioPolicy,
)
from engine.schema import CheckRequest, ItemId, ItemResult, ItemStatus, RegistryFacts

Amount = Annotated[int, Field(strict=True, ge=0)]


class WholeHouseEvidence(BaseModel):
    """같은 주택의 등기·임대차 자료를 확인한 결과. 금액은 내 보증금을 제외한 원 단위다."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    building_id: str = Field(min_length=1)
    as_of: date | None = None
    owner_confirmed: bool | None = Field(default=None, strict=True)
    prior_deposits: Amount | None = None
    # 신규 반환보증의 추가 근거. 선순위 보증금에 이미 포함한 금액은 다시 더하지 않는다.
    application_date: date | None = None
    junior_priority: Amount | None = None
    vacant_priority: Amount | None = None
    households_confirmed: bool | None = Field(default=None, strict=True)


def _whole_guarantee(
    req: CheckRequest, debt: int, prior: int, evidence: WholeHouseEvidence, hug: HugInputs | None,
) -> ItemResult:
    item = ItemId.GUARANTEE_INSURANCE
    if hug is None or not hug.debt_confirmed or evidence.application_date != req.contract_date:
        return _pending(item, _HUG, "보증 신청일 기준 주택가격과 선순위 담보채권 재확인 필요")
    if evidence.application_date < date(2023, 5, 1):
        return _pending(item, _HUG, "2023년 5월 이전 신규 보증의 적용 기준 확인 필요")
    if not evidence.households_confirmed:
        return _pending(item, _HUG, "타 전세계약체결내역 확인서와 건축물대장의 가구 수 일치 확인 필요")
    junior, vacant = evidence.junior_priority, evidence.vacant_priority
    if not _available(junior, None) or not _available(vacant, None):
        return _pending(item, _HUG, "후순위 임차인과 공실의 최우선변제금 확인 필요")
    # HUG 공제 대상으로 확인된 금액만 더한다. 추가 80% 조건에는 내 보증금이 들어가지 않는다.
    deductions = prior + junior + vacant
    result = _guarantee(req, debt, None, deductions, hug)
    if result.threshold is None:
        return result
    total = debt + deductions
    excess = total * 100 > hug.house_price * 80
    note = (
        f"공제용 선순위 보증금 {deductions:,}원은 다른 임차인 선순위 보증금 {prior:,}원과 "
        f"후순위·공실 최우선변제금 각각 {junior:,}원, {vacant:,}원의 합계. "
        f"담보 포함 {total:,}원은 적용 주택가격의 80% "
        f"{'초과로 별도 확인 필요' if excess else '이내'}. {result.evidence}"
    )
    # 일반 한도 비교가 참이어도 단독·다가구·다중의 추가 요건이 걸리면 점수를 주지 않는다.
    hold = excess and result.passed is True
    return ItemResult(
        id=item, status=ItemStatus.MISSING if hold else result.status,
        passed=None if hold else result.passed, value=result.value, threshold=result.threshold,
        evidence=note, source=result.source,
    )


def calculate_whole_house(
    req: CheckRequest, facts: RegistryFacts, *,
    building_id: str | None, evidence: WholeHouseEvidence | None = None,
    sale_price: int | None = None, sale_source: str | None = None, sale_status: str | None = None,
    sale_no_match: bool = False, sale_months: int = 12,
    public_price: int | None = None, public_source: str | None = None, public_status: str | None = None,
    debt_status: str | None = None, policy: RatioPolicy = RatioPolicy(), hug: HugInputs | None = None,
) -> list[ItemResult]:
    """건물 전체의 집사 합산 비율과 HUG 금액을 비교한다. 호별 전세가율은 비워 둔다."""
    jeonse, senior = ItemId.JEONSE_RATIO, ItemId.SENIOR_DEBT_RATIO
    sale_source, public_source = (sale_source or "").strip(), (public_source or "").strip()
    sale_basis = f"건물 단위 매매 비교 · {sale_source or '출처 미확인'}"
    public_basis = f"건물 전체 합산 비율 · {_REGISTRY} · {public_source or '개별주택가격 출처 미확인'}"
    unit_note = "건물 전체 가격으로는 호별 전세가율 산정 불가"

    debt = confirmed_debt(facts, as_of=req.contract_date)
    other = getattr(req, "other_deposits", None)
    registered = getattr(facts, "tenant_deposit_total", None)
    prior = evidence.prior_deposits if evidence else None
    reason = None
    if not req.deposit or not _available(req.deposit, None):
        reason = "보증금 0원 또는 금액 범위 확인 필요"
    elif not (building_id or "").strip() or (evidence and building_id != evidence.building_id):
        reason = "대장·등기·임대차 자료가 동일한 건물과 부속토지를 가리키는지 확인 필요"
    elif (evidence and evidence.as_of != req.contract_date) or (
        facts.last_transfer_date and facts.last_transfer_date > req.contract_date
    ):
        reason = "계약일 기준 소유권과 임대차 내역 재확인 필요"
    elif (evidence and not evidence.owner_confirmed) or req.user_checks.get("contract_party") is False:
        reason = "건물·대지의 임대인 소유 여부와 계약 상대방 확인 필요"
    elif not _available(debt, debt_status):
        reason = "계약일 기준 건물 전체 채권최고액과 접수일 확인 필요"
    elif prior is None and other is None:
        reason = "다른 임차인의 선순위 보증금 합계 확인 필요"
    elif prior is not None and not _available(prior, None):
        reason = "다른 임차인의 선순위 보증금 범위 확인 필요"
    else:
        reason = _deposit_issue(other, registered, prior)
    if reason:
        return [
            _pending(jeonse, sale_basis, f"{unit_note}. {reason}", sale_status, debt_status),
            _pending(ItemId.GUARANTEE_INSURANCE, _HUG, reason, debt_status),
            _pending(senior, public_basis, reason, public_status, debt_status),
        ]

    # 별도 증빙이 없으면 전체 보증금 입력으로 건물 단위 참고액만 보여 준다.
    if prior is None:
        total = debt + other + req.deposit
        note = _other_note(other, registered)
        unit_note += ". 건물·대지의 소유와 보증금 순위 확인 필요 (점수 제외)"
        sale_basis += " · 다른 임차인 보증금 사용자 확인"
        public_basis += " · 다른 임차인 보증금 사용자 확인"
    else:
        total = debt + prior + req.deposit
        note = f"다른 임차인 선순위 보증금 {prior:,}원"
    amounts = (f"채권최고액 {debt:,}원, {note}, 내 보증금 {req.deposit:,}원, "
               f"건물 전체 합산 {total:,}원")
    has_public = _available(public_price, public_status) and bool(public_price) and bool(public_source)
    if sale_price and sale_source and _available(sale_price, sale_status):
        # 비교 거래는 참고 금액이다. 응답의 전세가율 값과 기준에는 절대 넣지 않는다.
        pct = round(Fraction(total * 10_000, sale_price))
        unit_note += f". {amounts}. 건물 매매 비교가격 {sale_price:,}원 대비 {pct // 100}.{pct % 100:02d}%"
        sale_item = _pending(jeonse, sale_basis, unit_note, sale_status)
    elif (has_public and public_status == ItemStatus.CHECKED
          and _empty_search(sale_no_match, sale_months, sale_price, sale_status)):
        sale_item = _reference_ratio(
            total, f"{unit_note}. {amounts}", months=sale_months, price=public_price, label="개별주택가격",
            source=f"{sale_basis} · {public_basis}", priority="개별주택가격",
        )
    else:
        sale_item = _pending(jeonse, sale_basis, unit_note, sale_status)
    if prior is None:
        if has_public:
            pct = round(Fraction(total * 10_000, public_price))
            amounts += f". 개별주택가격 {public_price:,}원 대비 건물 전체 참고 비율 {pct // 100}.{pct % 100:02d}%"
        reason = "건물·대지의 소유와 다른 임차인 보증금의 선순위 여부 확인 필요"
        return [
            sale_item, _pending(ItemId.GUARANTEE_INSURANCE, _HUG, reason),
            _pending(senior, public_basis, f"{amounts} (점수 제외). {reason}", public_status),
        ]
    if has_public:
        senior_item = _compare(senior, total, public_price, policy.senior_limit,
                               public_basis, f"{amounts}. 개별주택가격 {public_price:,}원")
    else:
        senior_item = _pending(senior, public_basis, f"{amounts}. 개별주택가격과 출처 확인 필요", public_status)
    return [sale_item, _whole_guarantee(req, debt, prior, evidence, hug), senior_item]
