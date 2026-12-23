"""registry·market·사용자 체크를 모아 CheckResponse를 만든다. /check와 eval이 같이 쓴다."""

from collections.abc import Callable

from engine import market, registry
from engine.config import DEFAULT, ScoringConfig
from engine.market.ratios import RatioPolicy
from engine.registry.building import from_snapshot, run_with_snapshot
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


def _with_refs(item: ItemResult) -> ItemResult:
    """항목마다 정해 둔 조문과 판례를 붙인다 (legal/refs.py). 통과 여부와는 상관없이 같은 근거를 보여준다."""
    laws, precedents = item_refs(item.id)
    return item.model_copy(update={"law_refs": laws, "precedents": item.precedents or precedents})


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
    if market_run is not None:
        reg_items, facts = (registry_run or registry.run)(req)
        mkt_items = market_run(req, facts)
    else:
        resolution, snapshot = market.load_snapshot(req, max_months=max_months)
        if registry_run is not None:
            reg_items, facts = registry_run(req)
        elif local_document is not None:
            reg_items, facts = registry.evaluate(req, local_document, building=from_snapshot(snapshot))
        else:
            reg_items, facts = run_with_snapshot(req, snapshot)
        debt_status = next((item.status for item in reg_items if item.id == ItemId.PRIOR_MORTGAGE),
                           ItemStatus.MISSING)
        mkt_items = market.assess(
            req, facts, resolution, snapshot, debt_status=debt_status, policy=policy,
            local_document=local_document is not None,
        ).items
    items = [_with_refs(i) for i in (*reg_items, *mkt_items, *user_check_items(req.user_checks), BALANCE_DAY)]
    s = score(items)
    g, notice = grade(items, s, cfg)
    viewed = facts.viewed_on
    if viewed and (req.contract_date - viewed).days > STALE_REGISTRY_DAYS:
        notice += (f" 등기부 열람일({viewed})이 계약일보다 {STALE_REGISTRY_DAYS}일 넘게 앞서 있습니다."
                   " 그 뒤에 생긴 등기는 반영되지 않았으니 최신 등기부로 다시 확인해 보세요.")
    return CheckResponse(address=req.address, items=items, score=s, grade=g, notice=notice,
                         registry_viewed_on=viewed)
