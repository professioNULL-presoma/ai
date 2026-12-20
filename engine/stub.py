"""공통 형식 테스트에만 쓰는 샘플 로더. 실행 중인 엔진에서는 호출하지 않는다."""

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
