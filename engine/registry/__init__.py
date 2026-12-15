"""등기부·건축물대장 확인 (담당: 미니). 지금은 테스트 물건을 돌려주는 stub."""

from engine.schema import CheckRequest, ItemId, ItemResult, RegistryFacts
from engine.stub import load_facts, load_items

ITEM_IDS = (
    ItemId.PRIOR_MORTGAGE,
    ItemId.TITLE_RESTRICTION,
    ItemId.RECENT_TRANSFER,
    ItemId.ILLEGAL_BUILDING,
)


def run(req: CheckRequest) -> tuple[list[ItemResult], RegistryFacts]:
    """항목 결과와 market에 넘길 등기부 사실값. 등기부가 없으면 facts는 빈 값."""
    return load_items(req, "registry_items.json", ITEM_IDS), load_facts(req)
