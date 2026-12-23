from functools import lru_cache

from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "local"
    log_level: str = "INFO"

    # 도로명주소 검색 (Juso)
    juso_confm_key: SecretStr = SecretStr("")

    # OCR
    # 모델 이름을 직접 지정할 때 PaddleOCR의 lang 옵션은 무시되므로 인식 모델도 꼭 한국어로 지정
    ocr_det_model: str = "PP-OCRv5_mobile_det"
    ocr_rec_model: str = "korean_PP-OCRv5_mobile_rec"
    ocr_det_max_side: int = 1280  # 검출 입력 긴 변 상한. 너무 크면 macOS arm64에서 Paddle이 멈춤
    ocr_preload: bool = False  # true면 서버 시작 때 모델을 미리 올림
    pdf_dpi: int = 200
    ocr_min_confidence: float = 0.6  # 페이지 평균 신뢰도가 이보다 낮으면 다시 찍기 요청
    ocr_min_lines: int = 3  # 읽은 줄이 이보다 적으면 다시 찍기 요청
    max_upload_mb: int = 20
    max_pages: int = 20

    # LLM (Claude)
    anthropic_api_key: str = ""
    # OpenAI 때 쓰던 LLM_MODEL과 이름을 나눴다. 예전 .env에 GPT 모델명이 남아 있어도 읽지 않는다
    claude_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"  # 높을수록 느리고 비쌈
    # 재시도는 backend(Spring)가 맡는다. ai까지 재시도하면 시도 횟수가 곱으로 늘어남
    llm_max_retries: int = 0
    # 단계별 LLM 호출 제한 시간. 가상 계약서 2쪽 실측(조건 정리 17초, 검토 55초)의 약 3~5배
    llm_extract_timeout_sec: int = 90
    llm_review_timeout_sec: int = 180

    @field_validator("claude_model")
    @classmethod
    def _claude_only(cls, v: str) -> str:
        # 잘못된 모델명은 요청 때가 아니라 서버 시작 때 막는다
        if not v.startswith("claude-"):
            raise ValueError(f"CLAUDE_MODEL은 claude- 로 시작해야 합니다: {v}")
        return v

    # 공공데이터포털 (건축HUB·실거래가)
    data_go_kr_service_key: SecretStr = SecretStr("")
    market_max_months: int = 12  # 매매 비교 상한. 개발용 평가에서 24개월과 비교한다.

    # S3
    aws_region: str = "ap-northeast-2"
    s3_bucket: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
