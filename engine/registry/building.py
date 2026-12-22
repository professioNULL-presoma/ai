"""건축HUB 조회 결과를 등기부 검사와 연결한다. 원문과 개인 정보는 전달하지 않는다."""
from typing import Protocol

from engine.registry import BuildingFacts, run
from engine.schema import CheckRequest, ItemId, ItemStatus

HOUSING = frozenset({"단독주택", "다가구주택", "다세대주택", "연립주택", "아파트"})


class BuildingSnapshot(Protocol):
    building_status: str
    building_use: str | None
    violation: bool | None


def from_snapshot(snapshot: BuildingSnapshot | None) -> BuildingFacts | None:
    if snapshot is None or snapshot.building_status == "missing":
        return None
    if snapshot.building_status != "checked":
        return BuildingFacts(None, None)
    # 오피스텔 등 용도만으로 주거 여부를 단정할 수 없는 경우를 보류한다.
    use = snapshot.building_use
    residential = True if isinstance(use, str) and use.strip() in HOUSING else None
    violation = snapshot.violation if type(snapshot.violation) is bool else None
    return BuildingFacts(violation, residential)


def run_with_snapshot(req: CheckRequest, snapshot: BuildingSnapshot | None, *, recent_days=None):
    """market 조회 결과를 재사용한다. 등기부 facts는 기존 형식을 유지한다."""
    building = from_snapshot(snapshot)
    items, facts = run(req, building=building, recent_days=recent_days)
    for item in items:
        if item.id == ItemId.ILLEGAL_BUILDING and item.status == ItemStatus.UNREADABLE:
            item.evidence = "위반 표시 또는 주거 용도 확인 불가. 건축물대장 원본을 확인해 주세요."
    return items, facts
