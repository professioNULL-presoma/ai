"""Claude 호출 래퍼. Structured Outputs로 응답을 pydantic 모델에 맞춰 받는다."""

import logging
import time
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LlmError(RuntimeError):
    """LLM 호출 실패 → 502"""


class LlmTimeout(LlmError):
    """제한 시간 초과 → 504"""


class Llm(Protocol):
    def parse(self, system: str, user: str, schema: type[T], timeout: float) -> tuple[T, str]:
        """(파싱된 응답, 실제 응답한 모델 이름)을 돌려준다. timeout초 안에 끝나지 않으면 LlmTimeout."""
        ...


class ClaudeLlm:
    def __init__(self, api_key: str, model: str, effort: str, max_retries: int):
        import anthropic

        self.model = model
        self.effort = effort
        # 키가 비어 있으면 SDK가 환경의 인증 정보(ant auth login 등)를 찾는다
        self._client = anthropic.Anthropic(api_key=api_key or None, max_retries=max_retries)
        c = self._client
        if not (c.api_key or c.auth_token or c.credentials):
            # 그대로 두면 요청 때 SDK가 TypeError를 내서 500이 된다
            raise LlmError("LLM 인증 정보가 없습니다 (ANTHROPIC_API_KEY 또는 ant auth login)")

    def parse(self, system: str, user: str, schema: type[T], timeout: float) -> tuple[T, str]:
        import anthropic

        t = time.perf_counter()
        try:
            res = self._client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema,
                output_config={"effort": self.effort},
                # 안전 분류기가 거절하면 서버가 다른 모델로 한 번 더 시도한다
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                timeout=timeout,
            )
        except anthropic.APITimeoutError as e:
            raise LlmTimeout(f"LLM 응답 시간 초과 ({timeout:.0f}초)") from e
        except anthropic.APIError as e:
            raise LlmError(f"LLM 호출 실패: {type(e).__name__}") from e
        except (ValidationError, ValueError) as e:
            # 응답이 스키마와 다름. 원문(계약서 내용이 섞일 수 있음)은 메시지와 로그에 남기지 않는다
            raise LlmError(f"LLM 응답 형식 오류: {type(e).__name__}") from None
        if res.stop_reason != "end_turn" or res.parsed_output is None:
            raise LlmError(f"LLM 응답을 받지 못했습니다: {res.stop_reason}")
        # 계약서 내용은 로그에 남기지 않고 사용량·시간만 남긴다
        logger.info(
            "LLM %s %s: %.1fs, in=%s out=%s",
            res.model, schema.__name__, time.perf_counter() - t, res.usage.input_tokens, res.usage.output_tokens,
        )
        return res.parsed_output, res.model


_llm: Llm | None = None


def get_llm() -> Llm:
    global _llm
    if _llm is None:
        s = get_settings()
        _llm = ClaudeLlm(s.anthropic_api_key, s.claude_model, s.llm_effort, s.llm_max_retries)
    return _llm
