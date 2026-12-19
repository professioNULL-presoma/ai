"""registry·market이 구현되기 전까지 테스트 물건(tests/fixtures)을 돌려주는 임시 코드.

두 모듈의 실제 구현이 들어오면 이 파일은 지운다.
"""

import json
from pathlib import Path

from engine.schema import CheckRequest, ItemId, ItemResult, ItemStatus, RegistryFacts

FIXTURES = Path(__file__).parent.parent / "tests" / "fixtures"


def _fixture_dir(req: CheckRequest) -> Path | None:
    for path in sorted(FIXTURES.glob("*/request.json")):
        if json.loads(path.read_text(encoding="utf-8"))["address"] == req.address:
            return path.parent
    return None


def load_items(req: CheckRequest, filename: str, item_ids: tuple[ItemId, ...]) -> list[ItemResult]:
    """주소가 같은 테스트 물건의 항목. 없는 주소면 가짜 값 대신 전부 missing."""
    if case := _fixture_dir(req):
        items = json.loads((case / filename).read_text(encoding="utf-8"))
        return [ItemResult.model_validate(i) for i in items]
    return [ItemResult(id=i, status=ItemStatus.MISSING) for i in item_ids]


def load_facts(req: CheckRequest) -> RegistryFacts:
    """주소가 같은 테스트 물건의 등기부 사실값. 없는 주소면 빈 값."""
    if case := _fixture_dir(req):
        return RegistryFacts.model_validate_json((case / "registry_facts.json").read_text(encoding="utf-8"))
    return RegistryFacts()
