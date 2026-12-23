"""저장된 정답을 읽지 않고 별도 합성 입력으로 5건을 실행한다."""
import json
from pathlib import Path
from unittest.mock import patch

from app.registry import parse_pages
from engine import registry
from engine.schema import CheckRequest

ROOT = Path(__file__).parent / "fixtures"
BASE = """【표제부】 (전유부분의 건물의 표시)
1 2019년5월14일 제3층 제301호
【갑구】
1 소유권보존 2018년1월1일
2 소유권이전 2019년5월14일
"""
LOAN = "1 근저당권설정 2024년3월2일 채권최고액 금120,000,000원"
SECTIONS = {
    "01_all_pass": ("", "기록사항 없음"),
    "02_senior_mortgage": ("", LOAN),
    "03_trust": ("3 신탁 2025년6월10일", "기록사항 없음"),
    "04_jeonse_ratio_over": ("", "기록사항 없음"),
    "05_no_registry": ("", ""),
}


def sample(req):
    case = next((k for k in SECTIONS
                 if json.loads((ROOT / k / "request.json").read_bytes())["address"] == req.address), None)
    if case is None:
        return registry.run(req.model_copy(update={"registry_s3_key": None}))
    gap, eul = SECTIONS[case]

    def load(key):
        assert key == f"fixtures/{case}.pdf"
        return parse_pages([BASE + gap + "\n【을구】\n" + eul])

    with patch.object(registry, "_download", side_effect=load):
        # 테스트 전용 기간. 운영 기준은 팀 합의 후 설정한다.
        return registry.run(req, recent_days=90, building=registry.BuildingFacts(False, True))


if __name__ == "__main__":
    output = {}
    for case in SECTIONS:
        request = CheckRequest.model_validate_json((ROOT / case / "request.json").read_bytes())
        items, facts = sample(request)
        output[case] = {"items": [i.model_dump(mode="json") for i in items],
                        "facts": facts.model_dump(mode="json")}
    print(json.dumps(output, ensure_ascii=False, indent=2))
