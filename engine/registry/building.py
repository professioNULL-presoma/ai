"""건축HUB 조회 결과를 등기부 검사와 연결한다. 원문과 개인 정보는 전달하지 않는다."""
from typing import Protocol

from engine.registry import BuildingFacts, run
from engine.schema import CheckRequest

HOUSING = frozenset({"단독주택", "다가구주택", "다세대주택", "연립주택", "아파트"})


class BuildingSnapshot(Protocol):
    building_status: str
    building_use: str | None
    violation: bool | None


def from_snapshot(snapshot: BuildingSnapshot | None) -> BuildingFacts | None:
    if snapshot is None or snapshot.building_status == "missing":
        return None
    if snapshot.building_status != "checked":
        return BuildingFacts(None, None, unreadable=True)
    # 원문을 전달하지 않고 허용된 용도만 근거에 남긴다.
    use = snapshot.building_use
    use = "".join(use.split()) if isinstance(use, str) else ""
    return BuildingFacts(
        snapshot.violation if type(snapshot.violation) is bool else None,
        True if use in HOUSING else None,
        officetel=use in {"오피스텔", "업무시설(오피스텔)"},
        unreadable=snapshot.violation is not None and type(snapshot.violation) is not bool,
    )


def run_with_snapshot(req: CheckRequest, snapshot: BuildingSnapshot | None, *, recent_days=None):
    """market 조회 결과를 재사용한다. 등기부 facts는 기존 형식을 유지한다."""
    building = from_snapshot(snapshot)
    return run(req, building=building, recent_days=recent_days)
