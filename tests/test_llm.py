"""Claude 호출 래퍼: 설정 검사, 인증 없음, 응답 형식 오류가 500이 아니라 LlmError(→502)가 되는지."""

import pytest
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.services.llm import ClaudeLlm, LlmError


class Out(BaseModel):
    n: int


def test_old_llm_model_env_is_ignored(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "gpt-5.5-2026-04-23")  # OpenAI 때 .env에 남아 있던 값
    monkeypatch.delenv("CLAUDE_MODEL", raising=False)
    assert Settings(_env_file=None).claude_model == "claude-opus-5-5"


def test_non_claude_model_is_rejected_at_startup(monkeypatch):
    monkeypatch.setenv("CLAUDE_MODEL", "gpt-5.5-2026-04-23")
    with pytest.raises(ValidationError, match="claude-"):
        Settings(_env_file=None)


def test_bad_effort_is_rejected(monkeypatch):
    monkeypatch.setenv("LLM_EFFORT", "turbo")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_missing_credentials_is_llm_error(monkeypatch, tmp_path):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # ant 로그인 프로필도 없는 상태
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(LlmError, match="인증 정보"):
        ClaudeLlm("", "claude-opus-5-5", "medium", 0)


class _FakeMessages:
    def __init__(self, exc):
        self.exc = exc

    def parse(self, **kw):
        raise self.exc


def _llm_raising(exc) -> ClaudeLlm:
    llm = ClaudeLlm("test-key", "claude-opus-5-5", "medium", 0)
    llm._client = type("C", (), {"beta": type("B", (), {"messages": _FakeMessages(exc)})()})()
    return llm


def test_schema_mismatch_is_llm_error_without_raw_text():
    try:
        Out.model_validate_json('{"n": "보증금 1억 홍길동"}')
    except ValidationError as e:
        exc = e
    with pytest.raises(LlmError) as info:
        _llm_raising(exc).parse("s", "u", Out, 5)
    assert "응답 형식 오류" in str(info.value) and "홍길동" not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_broken_json_is_llm_error():
    with pytest.raises(LlmError, match="응답 형식 오류"):
        _llm_raising(ValueError("Expecting value")).parse("s", "u", Out, 5)
