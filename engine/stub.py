"""공통 형식 테스트와 가상 정답셋에만 쓰는 샘플 로더. 서비스에서는 호출하지 않는다."""

import json
from pathlib import Path

from engine.schema import CheckRequest, ItemId, ItemResult, ItemStatus, RegistryFacts

FIXTURES = Path(__file__).parent.parent / "tests" / "fixtures"


def _fixture_dir(req: CheckRequest) -> Path | None:
    for path in sorted(FIXTURES.glob("*/request.json")):
        sample = json.loads(path.read_text(encoding="utf-8"))
        if sample["address"] == req.address and sample["registry_s3_key"] == req.registry_s3_key:
            return path.parent
    return None


def load_items(req: CheckRequest, filename: str, item_ids: tuple[ItemId, ...]) -> list[ItemResult]:
    """주소와 제출 문서가 모두 일치하는 테스트 물건만 사용한다."""
    if case := _fixture_dir(req):
        items = json.loads((case / filename).read_text(encoding="utf-8"))
        return [ItemResult.model_validate(i) for i in items]
    return [ItemResult(id=i, status=ItemStatus.MISSING) for i in item_ids]


def load_facts(req: CheckRequest) -> RegistryFacts:
    """미제출이거나 샘플과 다른 문서이면 등기 사실을 제공하지 않는다."""
    if not req.registry_s3_key:
        return RegistryFacts()
    if case := _fixture_dir(req):
        return RegistryFacts.model_validate_json((case / "registry_facts.json").read_text(encoding="utf-8"))
    return RegistryFacts()


def fixture_market(req: CheckRequest, facts: RegistryFacts) -> list[ItemResult]:
    """실제 시세 계산과 별도로, 등급·API·평가 도구 자체를 검증할 때만 쓴다."""
    from engine.market import ITEM_IDS

    return load_items(req, "market_items.json", ITEM_IDS)
