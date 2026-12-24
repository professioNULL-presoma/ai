"""registry·market·사용자 체크를 모아 CheckResponse를 만든다. /check와 eval이 같이 쓴다."""

import os
from collections.abc import Callable

from engine import market, registry
from engine.config import DEFAULT, ScoringConfig
from engine.market.address import registry_unit_issue
from engine.market.ratios import RatioPolicy
from engine.registry.building import from_snapshot
from engine.schema import CheckRequest, CheckResponse, ItemId, ItemResult, ItemStatus, RegistryFacts
from engine.scoring import grade, score, user_check_items
from legal.refs import item_refs

RegistryRun = Callable[[CheckRequest], tuple[list[ItemResult], RegistryFacts]]
MarketRun = Callable[[CheckRequest, RegistryFacts], list[ItemResult]]

BALANCE_DAY = ItemResult(
    id=ItemId.BALANCE_DAY_REGISTRY,
    status=ItemStatus.CHECKED,
    evidence="잔금일 전에 등기부를 다시 열람해 계약일 이후 새로 생긴 등기가 있는지 확인해 보세요.",
    source="등기사항전부증명서",
)
# 계약일보다 이만큼 먼저 뗀 등기부면 최신 등기부로 다시 확인하라고 안내한다.
STALE_REGISTRY_DAYS = 30
REGISTRY_DEPENDENT = {
    ItemId.PRIOR_MORTGAGE, ItemId.TITLE_RESTRICTION, ItemId.RECENT_TRANSFER,
    ItemId.GUARANTEE_INSURANCE, ItemId.SENIOR_DEBT_RATIO, ItemId.PRIORITY_REPAYMENT,
}


def _with_refs(item: ItemResult) -> ItemResult:
    """항목마다 정해 둔 조문과 판례를 붙인다 (legal/refs.py). 통과 여부와는 상관없이 같은 근거를 보여준다."""
    laws, precedents = item_refs(item.id)
    return item.model_copy(update={"law_refs": laws, "precedents": item.precedents or precedents})


def registry_for_address(
    req: CheckRequest, snapshot: market.Snapshot, document: dict | None,
) -> tuple[list[ItemResult], RegistryFacts, str | None]:
    """서비스의 마스킹 사본과 로컬 평가 문서에 같은 대조 기준을 적용한다."""
    recent_days = None
    if document is None:
        key = (req.registry_s3_key or "").strip()
        document = registry._download(key) if key else {"status": "missing"}
        days = os.getenv("REGISTRY_RECENT_TRANSFER_DAYS", "").strip()
        recent_days = int(days) if days else None
    issue = registry_unit_issue(req.address, document)
    # 다른 호실의 채권·임차권·접수일·열람일을 제외하되 별도로 조회한 건축물 정보는 유지한다.
    if issue:
        document = {"status": "unreadable"}
    items, facts = registry.evaluate(req, document, building=from_snapshot(snapshot), recent_days=recent_days)
    return items, facts, issue


def run_check(
    req: CheckRequest,
    *,
    registry_run: RegistryRun | None = None,
    market_run: MarketRun | None = None,
    cfg: ScoringConfig = DEFAULT,
    local_document: dict | None = None,
    policy: RatioPolicy = RatioPolicy(),
    max_months: int | None = None,
) -> CheckResponse:
    """서비스는 대장을 한 번 조회한다. 평가는 로컬 문서, 고정 예시는 함수 두 개를 주입한다."""
    if local_document is not None and (registry_run or market_run or req.registry_s3_key):
        raise ValueError("로컬 등기 자료와 다른 입력 경로를 함께 사용할 수 없습니다.")
    issue = None
    if market_run is not None:
        reg_items, facts = (registry_run or registry.run)(req)
        mkt_items = market_run(req, facts)
    else:
        resolution, snapshot = market.load_snapshot(req, max_months=max_months)
        if registry_run is not None:
            reg_items, facts = registry_run(req)
        else:
            reg_items, facts, issue = registry_for_address(req, snapshot, local_document)
        debt_status = next((item.status for item in reg_items if item.id == ItemId.PRIOR_MORTGAGE),
                           ItemStatus.MISSING)
        mkt_items = market.assess(
            req, facts, resolution, snapshot, debt_status=debt_status, policy=policy,
            local_document=local_document is not None,
        ).items
    return build_response(req, reg_items, mkt_items, facts, issue, cfg)


def build_response(
    req: CheckRequest, reg_items: list[ItemResult], mkt_items: list[ItemResult],
    facts: RegistryFacts, issue: str | None, cfg: ScoringConfig = DEFAULT,
) -> CheckResponse:
    """등기 대조 결과를 근거·안내에 반영한 뒤 점수와 등급을 계산한다."""
    combined = [*reg_items, *mkt_items, *user_check_items(req.user_checks), BALANCE_DAY]
    if issue:
        combined = [
            ItemResult(id=i.id, status=ItemStatus.UNREADABLE, source="등기사항전부증명서",
                       evidence=f"확인 필요. {issue}") if i.id in REGISTRY_DEPENDENT else i
            for i in combined
        ]
    items = [_with_refs(i) for i in combined]
    s = score(items)
    g, notice = grade(items, s, cfg)
    if issue:
        notice = (f"{issue} 등기부가 필요한 항목은 점수에서 제외했습니다. "
                  f"점수 대상 {s.checked + s.missing}개 중 {s.checked}개를 확인했고 {s.passed}개가 기준을 통과했습니다. "
                  "입력 주소와 등기부의 소재지, 동·층·호를 확인한 뒤 다시 시도해 주세요.")
    elif g is not None:
        notice += " 층·호만으로는 같은 건물인지 확인할 수 없습니다. 등기부의 소재지와 동은 직접 대조해 주세요."
    viewed = facts.viewed_on
    if viewed and (req.contract_date - viewed).days > STALE_REGISTRY_DAYS:
        notice += (f" 등기부 열람일({viewed})이 계약일보다 {STALE_REGISTRY_DAYS}일 넘게 앞서 있습니다."
                   " 그 뒤에 생긴 등기는 반영되지 않았으니 최신 등기부로 다시 확인해 보세요.")
    return CheckResponse(address=req.address, items=items, score=s, grade=g, notice=notice,
                         registry_viewed_on=viewed)
