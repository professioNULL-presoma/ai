"""/review (확인할 점 찾기) 입출력. 형식은 harness/docs/findings.md와 같다."""

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.common import DocumentPage, Evidence, LlmMeta
from app.schemas.extract import ExtractResponse

Category = Literal["MUST_KNOW", "DISCUSS", "MISSING"]
RiskLevel = Literal["CAUTION", "CHECK", "GOOD"]
Topic = Literal[
    "DEPOSIT", "DEPOSIT_DEDUCTION", "RENT", "MAINTENANCE_FEE", "LEASE_TERM", "EARLY_TERMINATION",
    "RESTORATION", "REPAIR", "BROKERAGE_FEE", "USE_RESTRICTION", "PROPERTY_RIGHTS",
    "LANDLORD_IDENTITY", "MOVE_IN_REGISTRATION", "OTHER",
]
RISK_ORDER: dict[str, int] = {"CAUTION": 0, "CHECK": 1, "GOOD": 2}


# ---------- 요청 ----------

class ReviewRequest(BaseModel):
    pages: list[DocumentPage] = Field(min_length=1, description="/ocr 응답의 pages (마스킹된 텍스트)")
    contract: ExtractResponse | None = Field(
        default=None, description="/extract 응답. 있으면 정리된 조건을 참고해 더 정확히 검토한다"
    )


# ---------- LLM이 채우는 형식 ----------

class LlmEvidence(BaseModel):
    page: int
    clause_label: str | None
    quote: str = Field(description="계약서 문장을 고치지 않고 그대로 인용")


class LlmFinding(BaseModel):
    category: Category
    risk_level: RiskLevel
    topic: Topic
    title: str
    explanation: str
    actions: list[str]
    evidence: list[LlmEvidence]
    question: str | None


class ReviewLlmOutput(BaseModel):
    summary: str
    findings: list[LlmFinding]


# ---------- 응답 ----------

class LawRef(BaseModel):
    law_name: str
    article: str
    text: str
    effective_date: str | None


class Finding(BaseModel):
    id: str = Field(description="응답 안에서만 고유 (f1, f2 …)")
    category: Category
    risk_level: RiskLevel
    topic: Topic
    title: str
    explanation: str
    actions: list[str]
    evidence: list[Evidence]
    question: str | None = Field(description="집주인에게 물어볼 질문. GOOD은 null")
    law_refs: list[LawRef] = Field(description="법령 근거. RAG 붙기 전까지는 []")


class RiskCounts(BaseModel):
    CAUTION: int
    CHECK: int
    GOOD: int


class ReviewResponse(BaseModel):
    summary: str
    counts: RiskCounts
    findings: list[Finding] = Field(description="위험도 순(CAUTION → CHECK → GOOD)")
    meta: LlmMeta
