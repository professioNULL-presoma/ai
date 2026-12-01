"""OpenAI 호출 래퍼. Structured Outputs로 응답을 pydantic 모델에 맞춰 받는다."""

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


class OpenAiLlm:
    def __init__(self, api_key: str, model: str, max_retries: int):
        from openai import OpenAI

        if not api_key:
            raise LlmError("OPENAI_API_KEY가 설정되지 않았습니다")
        self.model = model
        self._client = OpenAI(api_key=api_key, max_retries=max_retries)

    def parse(self, system: str, user: str, schema: type[T], timeout: float) -> tuple[T, str]:
        from openai import APITimeoutError

        t = time.perf_counter()
        try:
            res = self._client.chat.completions.parse(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format=schema,
                timeout=timeout,
            )
        except APITimeoutError as e:
            raise LlmTimeout(f"LLM 응답 시간 초과 ({timeout:.0f}초)") from e
        except Exception as e:
            raise LlmError(f"LLM 호출 실패: {type(e).__name__}") from e
        msg = res.choices[0].message
        if msg.refusal or msg.parsed is None:
            raise LlmError(f"LLM이 응답을 거부했습니다: {msg.refusal or res.choices[0].finish_reason}")
        usage = res.usage
        # 계약서 내용은 로그에 남기지 않고 사용량·시간만 남긴다
        logger.info(
            "LLM %s %s: %.1fs, in=%s out=%s",
            res.model, schema.__name__, time.perf_counter() - t,
            usage.prompt_tokens if usage else "?", usage.completion_tokens if usage else "?",
        )
        return msg.parsed, res.model


_llm: Llm | None = None


def get_llm() -> Llm:
    global _llm
    if _llm is None:
        s = get_settings()
        _llm = OpenAiLlm(s.openai_api_key, s.llm_model, s.llm_max_retries)
    return _llm
