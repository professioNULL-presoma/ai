"""시세·공시가격·보증 기준 확인 (담당: 감야). 지금은 테스트 물건을 돌려주는 stub."""

from engine.schema import CheckRequest, ItemId, ItemResult, RegistryFacts
from engine.stub import load_items

ITEM_IDS = (
    ItemId.JEONSE_RATIO,
    ItemId.GUARANTEE_INSURANCE,
    ItemId.SENIOR_DEBT_RATIO,
    ItemId.PRIORITY_REPAYMENT,
)


def run(req: CheckRequest, facts: RegistryFacts) -> list[ItemResult]:
    """facts.senior_debt_total이 null이면 senior_debt_ratio는 missing으로 낸다."""
    return load_items(req, "market_items.json", ITEM_IDS)
