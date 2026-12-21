"""정규화 → 공공자료 → 금액 비교 및 안내. 조회한 자료만 사용한다."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from engine.market.address import Resolution, resolve
from engine.market.priority import priority_repayment
from engine.market.public_data import Snapshot, lookup
from engine.market.ratios import HugInputs, RatioPolicy, calculate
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
    resolve_address: Callable[[str], Resolution] = resolve,
    query=lookup, as_of: date | None = None,
    policy: RatioPolicy = RatioPolicy(), prior_deposits: int | None = None,
    hug: HugInputs | None = None, debt_status: str | None = None,
    whole_evidence: WholeHouseEvidence | None = None,
) -> Report:
    """별도로 확인한 내부 정보만 주입한다. 요청·응답의 외부 규격은 그대로 둔다."""
    resolution, snapshot = load_snapshot(req, resolve_address=resolve_address, query=query, as_of=as_of)
    return assess(req, facts, resolution, snapshot, policy=policy, prior_deposits=prior_deposits,
                  hug=hug, debt_status=debt_status, whole_evidence=whole_evidence)


def load_snapshot(
    req: CheckRequest, *, resolve_address: Callable[[str], Resolution] = resolve,
    query=lookup, as_of: date | None = None,
) -> tuple[Resolution, Snapshot]:
    """등기와 시세가 한 번 조회한 동일 물건의 대장과 가격 정보를 사용한다."""
    resolution = resolve_address(req.address)
    if resolution.address is None:
        return resolution, Snapshot()
    today = datetime.now(timezone(timedelta(hours=9))).date()
    return resolution, query(resolution.address, min(req.contract_date, as_of or today))


def assess(
    req: CheckRequest, facts: RegistryFacts, resolution: Resolution, snapshot: Snapshot, *,
    policy: RatioPolicy = RatioPolicy(), prior_deposits: int | None = None,
    hug: HugInputs | None = None, debt_status: str | None = None,
    whole_evidence: WholeHouseEvidence | None = None,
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

    sale_source = snapshot.market_source
    public_source = snapshot.public_source
    if snapshot.market_date:
        sale_source += f" · 최근 계약일 {snapshot.market_date} · {snapshot.trade_count}건"
    if snapshot.public_date:
        public_source += f" · 기준일 {snapshot.public_date}"
    unreadable = snapshot.building_status == "unreadable"
    # 서류가 제거되면 이전 분석의 합계나 접수일을 재사용하지 않는다.
    if not req.registry_s3_key:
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
        no_match = (sales is not None and sales.months == 12 and sales.trade_count == 0
                    and sales.latest_date is None and sales.status == "missing" and sales.price is None)
        if no_match:
            basis += " · 12개월 비교 거래 0건"
        published = price.source if price else ""
        if price and price.standard:
            published += f" · 기준일 {price.standard}"
        items = calculate_whole_house(
            req, facts, building_id=house.building_id if valid else None, evidence=whole_evidence,
            sale_price=sales.price if sales else None, sale_source=basis,
            sale_status=sales.status if sales else snapshot.building_status, sale_no_match=no_match,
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
            building_use=snapshot.building_use,
            sale_no_match=(identified and snapshot.market_no_match and snapshot.trade_count == 0
                           and snapshot.market_date is None),
        )
    items.append(priority_repayment(req, facts, si_nm=addr.si_nm, sgg_nm=addr.sgg_nm,
                                    emd_nm=addr.emd_nm, debt_status=debt_status))
    return Report(items, snapshot, resolution.reason)


def run(req: CheckRequest, facts: RegistryFacts) -> list[ItemResult]:
    """공통 엔진 진입점. 정해지지 않은 기준과 확인하지 않은 금액을 채워 넣지 않는다."""
    return inspect_market(req, facts).items
