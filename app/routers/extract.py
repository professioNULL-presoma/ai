from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.schemas.extract import ExtractRequest, ExtractResponse
from app.services.extract import extract
from app.services.llm import LlmError, LlmTimeout, get_llm

router = APIRouter(tags=["analysis"])


@router.post(
    "/extract",
    response_model=ExtractResponse,
    summary="계약 조건 정리",
    description=(
        "OCR 텍스트에서 보증금, 월세, 관리비, 계약 기간, 특약을 뽑는다. "
        "응답 필드는 ERD contract_details 컬럼과 같다. 판독하지 못한 항목은 null. "
        "`/ocr` 응답의 `pages`를 그대로 넣으면 원문 근거에 위치(bbox)도 붙는다."
    ),
)
def run_extract(req: ExtractRequest) -> ExtractResponse:
    s = get_settings()
    try:
        return extract(req.pages, get_llm(), s.claude_model, s.llm_extract_timeout_sec)
    except LlmTimeout as e:
        raise HTTPException(504, str(e)) from e
    except LlmError as e:
        raise HTTPException(502, str(e)) from e
