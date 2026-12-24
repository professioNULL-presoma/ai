"""등기·가격 자료에서 금액과 비율을 계산한다. 외부 API 호출과 점수 합산은 하지 않는다."""

from decimal import Decimal
from fractions import Fraction
from math import floor, isfinite
from sys import float_info
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from engine.market.debt import confirmed_debt
from engine.schema import CheckRequest, ItemId, ItemResult, ItemStatus, RegistryFacts

_HUG = "HUG 전세보증금반환보증 금액 요건 https://www.khug.or.kr/hug/web/ig/dr/igdr000001.jsp?tabMenu=Y"
_JEONSE = "한국부동산원 가격비율(전세가격/매매가격)"
_REGISTRY = "등기부 을구 근저당 채권최고액 합계"


class RatioPolicy(BaseModel):
    """집사 비교 상한. 항목별로 None을 지정하면 수치만 제공한다."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    jeonse_limit: Decimal | None = Field(default=Decimal("0.70"), gt=0)
    senior_limit: Decimal | None = Field(default=Decimal("1.26"), gt=0)

    @classmethod
    def review(cls) -> "RatioPolicy":
        """기존 90% 제안과 비교하는 평가 전용 설정. 서비스 기본값은 70%다."""
        return cls(jeonse_limit=Decimal("0.90"))


class HugInputs(BaseModel):
    """신규 반환보증의 가격 적용순위와 선순위 공제 범위를 별도로 확인한 경우에만 전달."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    house_price: int = Field(strict=True, gt=0)
    price_source: str = Field(min_length=1)
    capital_area: bool = Field(strict=True)
    # 등기부의 합계가 이번 금액 계산에 쓸 선순위 담보채권과 일치하는지 확인해야 한다.
    debt_confirmed: bool = Field(default=False, strict=True)
    rent_conversion_rate: Decimal | None = Field(default=None, gt=0, le=1)


def _pending(item_id: ItemId, source: str, reason: str, *statuses: str | None,
             value: float | None = None) -> ItemResult:
    status = ItemStatus.UNREADABLE if ItemStatus.UNREADABLE in statuses else ItemStatus.MISSING
    return ItemResult(id=item_id, status=status, source=source, evidence=reason, value=value)


def _available(amount: int | None, status: str | None) -> bool:
    # 조회 오류가 있으면 이전 실행에 남아 있던 금액도 사용하지 않는다.
    return type(amount) is int and 0 <= amount <= float_info.max and status in (None, ItemStatus.CHECKED)


def _deposit_issue(other: int | None, registered: int | None, prior: int | None,
                   *, subtotal: int) -> str | None:
    """다른 임차인 전체 합계에는 등기액과 선순위 금액이 겹칠 수 있다."""
    if other is None:
        return None
    if not _available(other, None):
        return "사용자가 입력한 다른 임차인 보증금 합계 확인 필요"
    if other < subtotal:
        return "다른 임차인 보증금 불일치. 입력한 합계가 등기에서 확인한 금액보다 작습니다. 입력액을 확인해 주세요."
    for amount, label in ((registered, "등기된 주택임차권"), (prior, "확인된 선순위")):
        if amount is not None and (not _available(amount, None) or other < amount):
            return f"사용자가 입력한 다른 임차인 보증금 합계와 {label} 보증금이 불일치해 재확인 필요"
    return None


def _other_note(other: int, registered: int | None) -> str:
    note = "등기액 미확인" if registered is None else f"등기액 {registered:,}원 별도 가산 없음"
    return f"사용자 입력 다른 임차인 보증금 합계 {other:,}원({note}, 실제 선순위 별도 확인)"


def _compare(item_id: ItemId, numerator: int, denominator: int, limit: Decimal | None,
             source: str, evidence: str) -> ItemResult:
    ratio = Fraction(numerator, denominator)
    try:
        value = float(ratio)
    except OverflowError:
        return _pending(item_id, source, "표시 범위를 넘는 금액 확인 필요")
    if limit is None:
        return _pending(item_id, source, f"{evidence}. 비교 기준 미설정", value=value)
    threshold = float(limit)
    if not isfinite(threshold) or threshold <= 0:
        return _pending(item_id, source, "비교 기준 범위 확인 필요")
    return ItemResult(
        id=item_id, status=ItemStatus.CHECKED, value=value, threshold=threshold,
        passed=ratio <= limit, evidence=evidence, source=f"{source} · 집사 비교 설정",
    )


def _reference_ratio(
    amount: int, description: str, *, months: int, price: int, label: str, source: str, priority: str,
) -> ItemResult:
    """140%는 참고 금액에만 적용한다. 호별 전세가율 값과 비교 기준을 비워 둔다."""
    # 원 단위 가격 × 7/5를 정확히 표시하고 비율을 구한 뒤에만 소수점 둘째 자리로 반올림한다.
    won, tenths = divmod(price * 14, 10)
    reference = f"{won:,}" + (f".{tenths}" if tenths else "")
    percent = round(Fraction(amount * 10_000 * 5, price * 7))
    return _pending(
        ItemId.JEONSE_RATIO, f"집사 참고 비율 · {source} · {_HUG}",
        f"{months}개월간 비교 매매 0건. {label} {price:,}원 × 140% = 참고 주택가격 {reference}원. "
        f"{description}의 참고 비율 {percent // 100}.{percent % 100:02d}% (점수 제외). "
        f"보증 심사 시 {priority} 적용 순위와 감정평가서 우선 적용 여부를 확인하세요.",
    )


def _empty_search(no_match: bool, months: int, price: int | None, status: str | None) -> bool:
    # 중간 구간의 0건이나 통신 실패에는 참고 주택가격을 쓰지 않는다.
    return (no_match is True and type(months) is int and months in (12, 24)
            and price is None and status == ItemStatus.MISSING)


_UNIT_PRIORITY = {
    "아파트": "KB·한국부동산원 시세",
    "오피스텔": "KB시세 하위평균가",
    "연립주택": "공동주택가격",
    "다세대주택": "공동주택가격",
}


def _guarantee(req: CheckRequest, debt: int | None, debt_status: str | None,
               prior: int | None, hug: HugInputs | None) -> ItemResult:
    item = ItemId.GUARANTEE_INSURANCE
    if hug is None or not _available(hug.house_price, None):
        return _pending(item, _HUG, "신규 보증의 적용 주택가격과 지역 확인 필요", debt_status)
    source = f"{_HUG} · {hug.price_source} · {_REGISTRY}"
    # 공시가격에 일괄 배수를 적용하지 않는다. 주택가격은 신청일·유형별 적용순위로 결정한다.
    before_debt = hug.house_price * 90 // 100
    price = f"HUG 적용 주택가격 {hug.house_price:,}원, 차감 전 90% {before_debt:,}원"
    if debt is None or prior is None or not hug.debt_confirmed:
        return _pending(item, source, f"{price}. 선순위 담보채권과 타 임차인 보증금 확인 필요", debt_status)

    remaining = before_debt - debt - prior
    regional_cap = 700_000_000 if hug.capital_area else 500_000_000
    evidence = (
        f"{price}, 선순위 담보채권 {debt:,}원, 선순위 보증금 {prior:,}원, "
        f"차감 후 {remaining:,}원, 지역 상한 {regional_cap:,}원"
    )
    if req.monthly_rent:
        if not _available(req.monthly_rent, None) or hug.rent_conversion_rate is None:
            return _pending(item, source, f"{evidence}. 보증 신청 시 적용 전월세전환율 확인 필요")
        # 전환금액은 지역 상한에만 반영한다. 원 미만을 버리기 전에 상한에서 차감한다.
        rent = Fraction(req.monthly_rent * 12) / Fraction(hug.rent_conversion_rate)
        regional_cap = floor(regional_cap - rent)
        evidence += f", 월세 {req.monthly_rent:,}원, 연 전환율 {hug.rent_conversion_rate * 100}%"
    limit = max(0, min(remaining, regional_cap))
    if req.deposit <= limit and debt * 100 > hug.house_price * 60:
        return ItemResult(
            id=item, status=ItemStatus.MISSING, value=req.deposit, threshold=limit,
            source=source, evidence=(
                f"{evidence}. 보증금 {req.deposit:,}원은 한도 {limit:,}원 이내이나 "
                "선순위 담보채권이 적용 주택가격의 60%를 초과해 별도 확인 필요"
            ),
        )
    difference = req.deposit - limit
    comparison = f"{difference:,}원 초과" if difference > 0 else "이내"
    return ItemResult(
        id=item, status=ItemStatus.CHECKED, value=req.deposit, threshold=limit,
        passed=req.deposit <= limit, source=source,
        evidence=f"{evidence}. 보증금 {req.deposit:,}원은 한도 {limit:,}원 {comparison}. 기타 심사 요건은 별도 확인",
    )


def calculate(
    req: CheckRequest, facts: RegistryFacts, *,
    sale_price: int | None = None, sale_source: str | None = None, sale_status: str | None = None,
    public_price: int | None = None, public_source: str | None = None, public_status: str | None = None,
    prior_deposits: int | None = None, debt_status: str | None = None,
    policy: RatioPolicy = RatioPolicy(), hug: HugInputs | None = None,
    public_label: Literal["공시가격", "기준시가"] = "공시가격",
    building_use: str | None = None, sale_no_match: bool = False, sale_months: int = 12,
    registered_deposits: int | None = None,
    vworld_reason: str | None = None,
) -> list[ItemResult]:
    """prior_deposits는 별도로 확인한 선순위 합계다. 미확인 시 합산 비율에만 사용자 입력을 적용한다."""
    jeonse, senior = ItemId.JEONSE_RATIO, ItemId.SENIOR_DEBT_RATIO
    sale_source = (sale_source or "").strip()
    public_source = (public_source or "").strip()
    if building_use in _UNIT_PRIORITY:
        public_label = "기준시가" if building_use == "오피스텔" else "공시가격"
    sale_basis = f"{_JEONSE} · {sale_source or '매매 시세 출처 미확인'}"
    public_basis = f"집사 합산 비율 · {_REGISTRY} · {public_source or public_label + ' 출처 미확인'}"
    if not req.deposit or not _available(req.deposit, None):
        reason = "보증금 0원으로 금액 비교 대상이 없음" if not req.deposit else "표시 범위를 넘는 보증금 확인 필요"
        return [
            _pending(jeonse, sale_basis, reason, sale_status),
            _pending(ItemId.GUARANTEE_INSURANCE, _HUG, reason, debt_status),
            _pending(senior, public_basis, reason, public_status, debt_status),
        ]
    empty = _empty_search(sale_no_match, sale_months, sale_price, sale_status)
    has_public = _available(public_price, public_status) and bool(public_price) and bool(public_source)
    if _available(sale_price, sale_status) and sale_price and sale_source:
        note = " (월세 제외, 보증금만 반영)" if req.monthly_rent else ""
        sale_item = _compare(
            jeonse, req.deposit, sale_price, policy.jeonse_limit, sale_basis,
            f"보증금 {req.deposit:,}원{note}, 매매 시세 {sale_price:,}원",
        )
    elif empty and vworld_reason is not None:
        sale_item = _pending(jeonse, sale_basis, f"{sale_months}개월간 비교 매매 0건. 매매 시세 확인 필요")
    elif empty and building_use in _UNIT_PRIORITY and has_public and public_status == ItemStatus.CHECKED:
        note = " (월세 제외)" if req.monthly_rent else ""
        sale_item = _reference_ratio(
            req.deposit, f"내 보증금 {req.deposit:,}원{note}", months=sale_months, price=public_price,
            label=public_label,
            source=f"{sale_source} · {public_source}" if sale_source else public_source,
            priority=_UNIT_PRIORITY[building_use],
        )
    elif empty:
        sale_item = _pending(jeonse, sale_basis,
                             f"{sale_months}개월간 비교 매매 0건. 주택 유형과 {public_label} 확인 필요", public_status)
    else:
        sale_item = _pending(jeonse, sale_basis, "매매 시세와 출처 확인 필요", sale_status)

    debt = confirmed_debt(facts, as_of=req.contract_date)
    if not _available(debt, debt_status):
        debt = None
    # 보증 심사에는 별도로 확인한 선순위 금액만 쓴다. 전체 합계를 다시 더하지 않는다.
    confirmed_prior = prior_deposits if _available(prior_deposits, None) else None
    if debt is None:
        registered_deposits = None
    elif registered_deposits is None:
        registered_deposits = facts.tenant_deposit_total
    issue = None
    if debt is not None:
        issue = _deposit_issue(req.other_deposits, registered_deposits, prior_deposits,
                               subtotal=facts._tenant_deposit_subtotal)
    if issue:
        return [
            sale_item, _pending(ItemId.GUARANTEE_INSURANCE, _HUG, issue, debt_status),
            _pending(senior, public_basis, issue, public_status, debt_status),
        ]
    if prior_deposits is None:
        prior_deposits = req.other_deposits
    has_prior = _available(prior_deposits, None)
    if (prior_deposits is None and _available(registered_deposits, debt_status)
            and debt is not None and has_public):
        total = debt + registered_deposits + req.deposit
        pct = round(Fraction(total * 10_000, public_price))
        senior_item = _pending(
            senior, f"{public_basis} · 등기부 을구 주택임차권",
            f"채권최고액 {debt:,}원, 주택임차권 보증금 {registered_deposits:,}원, 내 보증금 {req.deposit:,}원. "
            f"{public_label} {public_price:,}원 대비 등기 기준 참고 비율 {pct // 100}.{pct % 100:02d}% "
            "(점수 제외). 임차권의 순위와 미등기 임차인의 보증금 확인 필요",
        )
    else:
        if not has_prior:
            prior_note = "선순위 보증금 미확인"
        elif confirmed_prior is None:
            prior_note = _other_note(prior_deposits, registered_deposits)
            public_basis += " · 다른 임차인 보증금 사용자 입력"
        else:
            prior_note = f"선순위 보증금 {confirmed_prior:,}원"
        debt_note = "채권최고액 미확인" if debt is None else f"채권최고액 {debt:,}원"
        if debt is None or not has_prior or not has_public:
            senior_item = _pending(
                senior, public_basis, f"{debt_note}, {prior_note}. 합산하려면 두 금액과 {public_label} 근거 필요",
                public_status, debt_status,
            )
        else:
            senior_item = _compare(
                senior, debt + prior_deposits + req.deposit, public_price, policy.senior_limit, public_basis,
                f"{debt_note}, {prior_note}, 내 보증금 {req.deposit:,}원, {public_label} {public_price:,}원",
            )
    if hug is None and vworld_reason is not None:
        note = f"공시가격 {public_price:,}원은 참고 자료입니다." if has_public else "공시가격 미확인."
        guarantee = _pending(
            ItemId.GUARANTEE_INSURANCE, f"{_HUG} · {public_source}",
            f"{note} 보증 심사에 적용할 주택가격과 가격 적용 순위, 선순위 공제액 확인 필요",
            public_status, debt_status,
        )
    else:
        guarantee = _guarantee(req, debt, debt_status, confirmed_prior, hug)
    return [sale_item, guarantee, senior_item]
