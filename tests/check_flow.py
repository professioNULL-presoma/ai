"""가상 PDF와 모의 조회 결과를 팀의 run_check에 연결하는 테스트 도우미."""

from datetime import date

from engine import market, registry
from engine.check import run_check
from engine.market.address import local_unit, resolve
from engine.market.public_data import Snapshot, lookup
from engine.market.ratios import HugInputs, RatioPolicy
from engine.market.whole_house import WholeHouseEvidence
from engine.schema import CheckRequest, CheckResponse, ItemId


def _building(snapshot: Snapshot) -> registry.BuildingFacts | None:
    if snapshot.building_status == "missing":
        return None
    if snapshot.building_status != "checked":
        return registry.BuildingFacts(None, None)
    # 용도가 불명확하거나 위반 표시가 없으면 정상으로 추정하지 않는다.
    residential = True if snapshot.building_use in {"아파트", "다세대주택", "연립주택", "단독주택", "다가구주택"} else None
    return registry.BuildingFacts(snapshot.violation, residential)


def _conflicts(raw_address: str, document: dict) -> bool:
    """외부 조회와 독립적으로 층·호를 대조한다. 지번과 건물의 일치까지 보장하지 않는다."""
    if document.get("status") != "parsed":
        return False
    details = local_unit(raw_address)
    if details is None:
        return True
    floor, unit = details
    title = document.get("title") or {}
    return any(
        requested is not None and (actual is None or requested != str(actual))
        for requested, actual in ((unit, title.get("unit")), (floor, title.get("floor")))
    )


def check_document(
    req: CheckRequest, document: dict, *, resolve_address=resolve, query=lookup,
    as_of: date | None = None, policy: RatioPolicy = RatioPolicy(),
    prior_deposits: int | None = None, hug: HugInputs | None = None,
    whole_evidence: WholeHouseEvidence | None = None,
) -> CheckResponse:
    """가상 문서의 채권 상태와 대장 정보를 유지하며 실제 점수 집계를 검증한다."""
    resolution, snapshot = market.load_snapshot(req, resolve_address=resolve_address, query=query, as_of=as_of)
    if not req.registry_s3_key:
        document = {"status": "missing"}
    elif _conflicts(req.address, document):
        document = {"status": "unreadable"}
    items, facts = registry.evaluate(req, document, building=_building(snapshot), recent_days=None)
    debt_status = next(item.status for item in items if item.id == ItemId.PRIOR_MORTGAGE)

    def market_run(request, facts):
        return market.assess(
            request, facts, resolution, snapshot, policy=policy, prior_deposits=prior_deposits,
            hug=hug, debt_status=debt_status, whole_evidence=whole_evidence,
        ).items

    return run_check(req, registry_run=lambda _: (items, facts), market_run=market_run)
