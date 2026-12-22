"""ai API 요청·응답의 JSON Schema를 파일로 내보낸다.

backend(Spring)가 DTO를 만들거나 응답을 검증할 때 쓴다. 코드(pydantic 모델)가 기준이라
스키마를 바꾸면 이 스크립트를 다시 돌려 harness/docs/schemas/에 올린다.

사용: python scripts/export_schemas.py [출력 폴더]   (기본: ../harness/docs/schemas)
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.schemas.extract import ExtractRequest, ExtractResponse  # noqa: E402
from app.schemas.ocr import OcrResponse  # noqa: E402
from app.schemas.review import ReviewRequest, ReviewResponse  # noqa: E402
from engine.schema import CheckRequest, CheckResponse  # noqa: E402

MODELS = {
    "ocr.response": OcrResponse,
    "extract.request": ExtractRequest,
    "extract.response": ExtractResponse,
    "review.request": ReviewRequest,
    "review.response": ReviewResponse,
    "check.request": CheckRequest,
    "check.response": CheckResponse,
}


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, model in MODELS.items():
        mode = "validation" if name.endswith("request") else "serialization"
        schema = model.model_json_schema(mode=mode)
        schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": f"{name}.json", **schema}
        path = out / f"{name}.json"
        path.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"저장: {path}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "harness" / "docs" / "schemas")
