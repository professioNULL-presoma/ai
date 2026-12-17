"""Claude 호출 래퍼. Structured Outputs로 응답을 pydantic 모델에 맞춰 받는다."""

import logging
import time
from typing import Protocol, TypeVar

from pydantic import BaseModel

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

        if not api_key:
            raise LlmError("ANTHROPIC_API_KEY가 설정되지 않았습니다")
        self.model = model
        self.effort = effort
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=max_retries)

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
        _llm = ClaudeLlm(s.anthropic_api_key, s.llm_model, s.llm_effort, s.llm_max_retries)
    return _llm
