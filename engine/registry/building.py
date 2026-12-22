"""건축HUB 조회 결과를 등기부 검사와 연결한다. 원문과 개인 정보는 전달하지 않는다."""
from typing import Protocol

from engine.registry import BuildingFacts, run
from engine.schema import CheckRequest

NON_HOUSING = frozenset({
    "주택외", "근린생활시설", "제1종근린생활시설", "제2종근린생활시설", "1종근린생활시설", "2종근린생활시설",
    "업무시설", "판매시설", "숙박시설", "창고시설", "공장", "교육연구시설", "의료시설", "운동시설",
    "위락시설", "문화및집회시설", "종교시설", "자동차관련시설", "노유자시설", "수련시설", "운수시설",
})
HOUSING = frozenset({"공동주택", "다중주택", "단독주택", "다가구주택", "다세대주택", "연립주택", "아파트"})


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
    # 알 수 없는 용도를 비주택으로 단정하지 않는다.
    category = use.partition("(")[0]
    officetel = use in {"오피스텔", "업무시설(오피스텔)"}
    residential = None
    if category in HOUSING:
        residential = True
    elif not officetel and category in NON_HOUSING:
        residential = False
    return BuildingFacts(
        snapshot.violation if type(snapshot.violation) is bool else None,
        residential,
        officetel=officetel,
        unreadable=snapshot.violation is not None and type(snapshot.violation) is not bool,
    )


def run_with_snapshot(req: CheckRequest, snapshot: BuildingSnapshot | None, *, recent_days=None):
    """market 조회 결과를 재사용한다. 등기부 facts는 기존 형식을 유지한다."""
    building = from_snapshot(snapshot)
    return run(req, building=building, recent_days=recent_days)
