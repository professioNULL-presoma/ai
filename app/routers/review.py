from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.schemas.review import ReviewRequest, ReviewResponse
from app.services.llm import LlmError, LlmTimeout, get_llm
from app.services.review import review

router = APIRouter(tags=["analysis"])


@router.post(
    "/review",
    response_model=ReviewResponse,
    summary="확인할 점 찾기",
    description=(
        "계약서를 임차인 입장에서 검토해 꼭 알아야 할 점, 상의할 점, 빠진 내용과 집주인에게 물어볼 질문을 만든다. "
        "형식은 harness/docs/findings.md를 따른다. `contract`에 `/extract` 응답을 넣으면 더 정확해진다. "
        "원문에서 찾지 못한 근거는 버리고, 근거가 하나도 확인되지 않는 지적은 결과에서 뺀다."
    ),
)
def run_review(req: ReviewRequest) -> ReviewResponse:
    s = get_settings()
    try:
        return review(req.pages, req.contract, get_llm(), s.claude_model, s.llm_review_timeout_sec)
    except LlmTimeout as e:
        raise HTTPException(504, str(e)) from e
    except LlmError as e:
        raise HTTPException(502, str(e)) from e
