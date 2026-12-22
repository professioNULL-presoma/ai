import logging
import time

from fastapi import APIRouter, HTTPException

from engine.check import run_check
from engine.schema import CheckRequest, CheckResponse

router = APIRouter(tags=["check"])
log = logging.getLogger(__name__)


@router.post(
    "/check",
    response_model=CheckResponse,
    summary="보증금 확인",
    description=(
        "등기부·시세·사용자 체크를 모아 항목별 기준 통과 여부와 근거, 점수, 등급을 돌려준다. "
        "형식은 harness/docs/check.md를 따른다. 자료를 못 가져온 항목은 오류가 아니라 `missing`으로 응답한다. "
        "`registry_s3_key`는 backend가 소유권을 확인한 마스킹 PDF 키만 넣는다."
    ),
)
def check(req: CheckRequest) -> CheckResponse:
    started = time.monotonic()
    try:
        res = run_check(req)
    except Exception as e:
        # 예외 메시지에 등기부 원문이나 주소가 섞일 수 있어 종류만 남긴다.
        log.error("check 실패: %s", type(e).__name__)
        raise HTTPException(500, "확인을 완료하지 못했습니다.") from None
    log.info(
        "check 완료: %.1fs grade=%s checked=%d passed=%d missing=%d",
        time.monotonic() - started, res.grade.value if res.grade else "없음", res.score.checked, res.score.passed, res.score.missing,
    )
    return res
