import pymupdf as fitz
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas.ocr import OcrLine
from app.services import ocr as ocr_service


class FakeEngine:
    """PaddleOCR 없이 라우터 동작을 확인하기 위한 가짜 엔진."""

    def recognize(self, image: np.ndarray) -> list[OcrLine]:
        return [
            OcrLine(text="둘째 줄", confidence=0.95, bbox=[10, 60, 100, 80]),
            OcrLine(text="첫째 줄", confidence=0.99, bbox=[10, 10, 100, 30]),
            OcrLine(text="셋째 줄", confidence=0.90, bbox=[10, 110, 100, 130]),
        ]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(ocr_service, "_engine", FakeEngine())
    return TestClient(app)


@pytest.fixture
def pdf_bytes() -> bytes:
    doc = fitz.open()
    for _ in range(2):
        doc.new_page(width=200, height=300).insert_text((20, 40), "test")
    return doc.tobytes()


@pytest.fixture
def png_bytes() -> bytes:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 50, 40), False)
    pix.clear_with(255)
    return pix.tobytes("png")


# ---------- /extract, /review: 가짜 LLM ----------

ANALYSIS_PAGES = [
    {"page": 1, "text": "제1조 보증금 금 오백만원정(W5,000,000)\n차임(월세)금 사십오만원정 (W450,000)은 매월 25일에 지불한다."},
    {"page": 2, "text": "[특약사항]\n2.퇴실 시 청소비 15만원은 보증금에서 공제한다\n5.반려동물은 키울 수 없다."},
]


class FakeLlm:
    """스키마 타입별로 미리 정한 응답을 돌려준다."""

    def __init__(self, responses: dict):
        self.responses = responses
        self.timeouts: list[float] = []

    def parse(self, system, user, schema, timeout):
        assert "[페이지 1]" in user  # 페이지 번호가 붙어 들어가는지
        self.timeouts.append(timeout)
        return self.responses[schema], "fake-model-2026"


@pytest.fixture
def llm_client(monkeypatch):
    """llm_client({스키마: 응답}) → 가짜 LLM을 쓰는 TestClient"""
    from app.services import llm as llm_module

    def make(responses: dict) -> TestClient:
        monkeypatch.setattr(llm_module, "_llm", FakeLlm(responses))
        return TestClient(app)

    return make
