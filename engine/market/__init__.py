"""정규화 → 공공자료 → 금액 비교 및 안내. 조회한 자료만 사용한다."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from engine.market.address import Resolution, resolve
from engine.market.priority import priority_repayment
from engine.market.public_data import Snapshot, lookup
from engine.market.ratios import HugInputs, RatioPolicy, calculate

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
) -> Report:
    """별도로 확인한 내부 정보만 주입한다. 요청·응답의 외부 규격은 그대로 둔다."""
    resolution, snapshot = load_snapshot(req, resolve_address=resolve_address, query=query, as_of=as_of)
    return assess(req, facts, resolution, snapshot, policy=policy, prior_deposits=prior_deposits,
                  hug=hug, debt_status=debt_status)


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
    items = calculate(
        req, facts, sale_price=snapshot.market_price, public_price=snapshot.public_price,
        sale_source=sale_source, public_source=public_source,
        sale_status="unreadable" if unreadable else snapshot.market_status,
        public_status="unreadable" if unreadable else snapshot.public_status,
        prior_deposits=prior_deposits, policy=policy, hug=hug, debt_status=debt_status,
    )
    if debt_status in ("unreadable", "missing"):
        items.append(ItemResult(id=ItemId.PRIORITY_REPAYMENT, status=debt_status,
                                evidence="말소되지 않은 담보물권과 접수일 확인 필요", source="등기부 을구"))
    else:
        items.append(priority_repayment(req, facts, si_nm=addr.si_nm, sgg_nm=addr.sgg_nm, emd_nm=addr.emd_nm))
    return Report(items, snapshot, resolution.reason)


def run(req: CheckRequest, facts: RegistryFacts) -> list[ItemResult]:
    """공통 엔진 진입점. 정해지지 않은 기준과 확인하지 않은 금액을 채워 넣지 않는다."""
    return inspect_market(req, facts).items
