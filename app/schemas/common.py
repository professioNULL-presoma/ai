"""여러 API가 같이 쓰는 모델. 형식은 harness/docs/findings.md를 따른다."""

from pydantic import BaseModel, Field

from app.schemas.ocr import OcrLine


class DocumentPage(BaseModel):
    """/extract, /review 입력 페이지. /ocr 응답의 pages를 그대로 넘겨도 된다.

    lines·width·height가 있으면 원문 근거에 위치(bbox)를 붙여 준다. 없으면 텍스트만으로 근거를 찾는다.
    """

    page: int = Field(ge=1)
    text: str
    width: int | None = None
    height: int | None = None
    lines: list[OcrLine] = []


class Evidence(BaseModel):
    page: int = Field(description="1부터. 업로드 순서대로 이어 붙인 페이지 번호")
    clause_label: str | None = Field(description="사람이 읽는 위치. 제1조, 특약 3항 등")
    text: str = Field(description="계약서 원문 문장 (OCR 결과에서 찾은 그대로)")
    bbox: list[float] | None = Field(description="[x1, y1, x2, y2], 페이지 크기 대비 0~1. 위치를 모르면 null")


class LlmMeta(BaseModel):
    model_name: str = Field(description="요청한 모델 (설정값)")
    model_version: str = Field(description="실제로 응답한 모델 스냅샷")
    prompt_version: int
