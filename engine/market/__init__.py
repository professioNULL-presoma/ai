"""정규화 → 공공자료 → 금액 비교 및 안내. 조회한 자료만 사용한다."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

from engine.market.address import Resolution, resolve
from engine.market.priority import priority_repayment
from engine.market.public_data import Snapshot, lookup
from engine.market.ratios import HugInputs, RatioPolicy, calculate
from engine.market.vworld_apartment import regular_year
from engine.market.whole_house import WholeHouseEvidence, calculate_whole_house
from engine.schema import CheckRequest, ItemId, ItemResult, RegistryFacts

ITEM_IDS = (
    ItemId.JEONSE_RATIO,
    ItemId.GUARANTEE_INSURANCE,
    ItemId.SENIOR_DEBT_RATIO,
    ItemId.PRIORITY_REPAYMENT,
)


@dataclass(frozen=True)
class Report:
    items: list[ItemResult]
    snapshot: Snapshot
    address_reason: str


def inspect_market(
    req: CheckRequest, facts: RegistryFacts, *,
    resolve_address: Callable[[str], Resolution] | None = None,
    query=None, as_of: date | None = None, max_months: int | None = None,
    policy: RatioPolicy = RatioPolicy(), prior_deposits: int | None = None,
    hug: HugInputs | None = None, debt_status: str | None = None,
    whole_evidence: WholeHouseEvidence | None = None,
) -> Report:
    """별도로 확인한 내부 정보만 주입한다. 요청·응답의 외부 규격은 그대로 둔다."""
    resolution, snapshot = load_snapshot(
        req, resolve_address=resolve_address, query=query, as_of=as_of, max_months=max_months,
    )
    return assess(req, facts, resolution, snapshot, policy=policy, prior_deposits=prior_deposits,
                  hug=hug, debt_status=debt_status, whole_evidence=whole_evidence, as_of=as_of)


def price_cutoff(contract_date: date, as_of: date | None = None) -> date | None:
    """조회일 포함 방식이므로 한국의 오늘과 계약 전날 중 이른 날까지만 확인한다."""
    if contract_date == date.min:
        return None
    today = datetime.now(timezone(timedelta(hours=9))).date()
    return min(contract_date - timedelta(days=1), today, as_of or today)


def _dated_prices(data: Snapshot, cutoff: date | None) -> Snapshot:
    """이미 조회한 자료를 주입해도 기준일이 없거나 늦은 금액은 재사용하지 않는다."""
    def invalid(amount, when):
        return amount is not None and (when is None or cutoff is None or when > cutoff)

    if invalid(data.market_price, data.market_date):
        data = replace(data, market_price=None, market_status="missing", market_date=None,
                       market_source="", market_no_match=False, market_months=0, trade_count=0)
    # 1월 기준일이 계약 전이라도 정기 공시 전에는 해당 연도 금액을 재사용할 수 없다.
    if (data.vworld_reason is not None and data.public_price is not None
            and (data.vworld_reason != "matched" or data.public_status != "checked"
                 or data.public_date is None or cutoff is None or data.public_date.year != regular_year(cutoff)
                 or (data.public_date.month, data.public_date.day) != (1, 1))):
        data = replace(data, public_price=None, public_status="missing", public_date=None,
                       public_source="브이월드 공동주택가격 · 정기 공시 근거 미확인",
                       vworld_reason="outside_cutoff" if data.vworld_reason == "matched" else data.vworld_reason)
    if invalid(data.public_price, data.public_date):
        data = replace(data, public_price=None, public_status="missing", public_date=None, public_source="")
    house = data.whole_house
    if house is None:
        return data
    sales, price = house.sales, house.price
    if invalid(sales.price, sales.latest_date):
        sales = replace(sales, price=None, status="missing", latest_date=None, source="", months=0, trade_count=0)
    if invalid(price.amount, price.standard) or (price.updated and invalid(price.amount, price.updated)):
        price = replace(price, amount=None, status="missing", standard=None, updated=None, source="")
    if sales is house.sales and price is house.price:
        return data
    return replace(data, whole_house=replace(house, sales=sales, price=price))


def load_snapshot(
    req: CheckRequest, *, resolve_address: Callable[[str], Resolution] | None = None,
    query=None, as_of: date | None = None, max_months: int | None = None,
) -> tuple[Resolution, Snapshot]:
    """등기와 시세가 한 번 조회한 동일 물건의 대장과 가격 정보를 사용한다."""
    resolution = (resolve_address or resolve)(req.address)
    if resolution.address is None:
        return resolution, Snapshot()
    cutoff = price_cutoff(req.contract_date, as_of)
    if cutoff is None:
        return resolution, Snapshot()
    options = {} if max_months is None else {"max_months": max_months}
    snapshot = (query or lookup)(resolution.address, cutoff, **options)
    return resolution, _dated_prices(snapshot, cutoff)


def assess(
    req: CheckRequest, facts: RegistryFacts, resolution: Resolution, snapshot: Snapshot, *,
    policy: RatioPolicy = RatioPolicy(), prior_deposits: int | None = None,
    hug: HugInputs | None = None, debt_status: str | None = None,
    whole_evidence: WholeHouseEvidence | None = None, local_document: bool = False,
    as_of: date | None = None,
) -> Report:
    addr = resolution.address
    if addr is None:
        evidence = {
            "multiple": "주소 후보가 여러 건입니다. 도로명과 건물번호를 다시 확인하세요.",
            "no_result": "주소 조회 결과가 없습니다. 입력한 주소를 확인하세요.",
            "invalid_input": "도로명과 건물번호 또는 지번, 동·호의 표기를 확인하세요.",
            "mismatch": "입력한 주소와 조회 결과가 일치하지 않습니다.",
            "invalid_response": "주소 조회 결과를 읽지 못했습니다.",
        }.get(resolution.reason, "주소 정보를 조회하지 못했습니다. 잠시 후 다시 확인하세요.")
        items = [ItemResult(id=i, status=resolution.status, evidence=evidence,
                            source="행정안전부 주소 검색") for i in ITEM_IDS]
        return Report(items, Snapshot(), resolution.reason)

    snapshot = _dated_prices(snapshot, price_cutoff(req.contract_date, as_of))
    sale_source = snapshot.market_source
    public_source = snapshot.public_source
    if snapshot.market_date:
        sale_source += f" · 최근 계약일 {snapshot.market_date} · {snapshot.trade_count}건"
    if snapshot.public_date:
        public_source += f" · 기준일 {snapshot.public_date}"
    unreadable = snapshot.building_status == "unreadable"
    # 서류가 제거되면 이전 분석의 합계나 접수일을 재사용하지 않는다.
    if not (req.registry_s3_key or "").strip() and not local_document:
        debt_status = "missing"
    # 일반건축물대장의 가격은 한 호의 전세가율 분모로 사용하지 않는다.
    house = snapshot.whole_house
    if whole_evidence is not None or house is not None or snapshot.building_use in {"단독주택", "다가구주택"}:
        valid = (house is not None and snapshot.building_status == "checked"
                 and snapshot.building_use in {"단독주택", "다가구주택"})
        sales = house.sales if valid else None
        price = house.price if valid else None
        basis = sales.source if sales else ""
        if sales and sales.latest_date:
            basis += f" · 최근 계약일 {sales.latest_date} · {sales.trade_count}건"
        # 전체 기간을 확인한 0건만 참고 비율에 쓴다. 통신 실패는 months=0이다.
        no_match = (sales is not None and sales.months in (12, 24) and sales.trade_count == 0
                    and sales.latest_date is None and sales.status == "missing" and sales.price is None)
        if no_match:
            basis += f" · {sales.months}개월 비교 거래 0건"
        published = price.source if price else ""
        if price and price.standard:
            published += f" · 기준일 {price.standard}"
        items = calculate_whole_house(
            req, facts, building_id=house.building_id if valid else None, evidence=whole_evidence,
            sale_price=sales.price if sales else None, sale_source=basis,
            sale_status=sales.status if sales else snapshot.building_status, sale_no_match=no_match,
            sale_months=sales.months if sales else 0,
            public_price=price.amount if price else None, public_source=published,
            public_status=price.status if price else snapshot.building_status,
            policy=policy, hug=hug, debt_status="unreadable" if unreadable else debt_status,
        )
    else:
        identified = snapshot.building_status == "checked"
        items = calculate(
            req, facts, sale_price=snapshot.market_price if identified else None,
            public_price=snapshot.public_price if identified else None,
            sale_source=sale_source, public_source=public_source,
            sale_status="unreadable" if unreadable else snapshot.market_status,
            public_status="unreadable" if unreadable else snapshot.public_status,
            prior_deposits=prior_deposits, policy=policy, hug=hug, debt_status=debt_status,
            # 등기된 임차권 합계는 전체 선순위 임차보증금과 구분한다.
            registered_deposits=facts.tenant_deposit_total if debt_status in (None, "checked") else None,
            building_use=snapshot.building_use, sale_months=snapshot.market_months,
            vworld_reason=snapshot.vworld_reason,
            sale_no_match=(identified and snapshot.market_no_match and snapshot.trade_count == 0
                           and snapshot.market_date is None),
        )
    items.append(priority_repayment(req, facts, si_nm=addr.si_nm, sgg_nm=addr.sgg_nm,
                                    emd_nm=addr.emd_nm, debt_status=debt_status))
    return Report(items, snapshot, resolution.reason)


def run(req: CheckRequest, facts: RegistryFacts) -> list[ItemResult]:
    """공통 엔진 진입점. 호별·건물 전체 합산은 요청의 other_deposits를 사용하고 미입력 금액은 비워 둔다."""
    return inspect_market(req, facts).items
