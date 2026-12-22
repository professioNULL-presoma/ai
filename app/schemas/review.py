"""/review (확인할 점 찾기) 입출력. 형식은 harness/docs/findings.md와 같다."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import DocumentPage, Evidence, LlmMeta
from app.schemas.extract import ExtractResponse
from legal.models import LawRef, PrecedentRef

Category = Literal["MUST_KNOW", "DISCUSS", "MISSING"]
RiskLevel = Literal["CAUTION", "CHECK", "GOOD"]
Topic = Literal[
    "DEPOSIT", "DEPOSIT_DEDUCTION", "RENT", "MAINTENANCE_FEE", "LEASE_TERM", "EARLY_TERMINATION",
    "RESTORATION", "REPAIR", "BROKERAGE_FEE", "USE_RESTRICTION", "PROPERTY_RIGHTS",
    "LANDLORD_IDENTITY", "MOVE_IN_REGISTRATION", "OTHER",
]
RISK_ORDER: dict[str, int] = {"CAUTION": 0, "CHECK": 1, "GOOD": 2}

# LLM이 질문을 비워 둔 CAUTION·CHECK 항목에 넣을 기본 질문용 주제 이름
TOPIC_LABEL: dict[str, str] = {
    "DEPOSIT": "보증금", "DEPOSIT_DEDUCTION": "보증금 공제", "RENT": "월세", "MAINTENANCE_FEE": "관리비",
    "LEASE_TERM": "계약 기간", "EARLY_TERMINATION": "중도 퇴실", "RESTORATION": "원상복구", "REPAIR": "수리",
    "BROKERAGE_FEE": "중개수수료", "USE_RESTRICTION": "생활 제한 조건", "PROPERTY_RIGHTS": "등기부 권리관계",
    "LANDLORD_IDENTITY": "임대인 확인", "MOVE_IN_REGISTRATION": "전입신고·확정일자", "OTHER": "이 조건",
}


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
    question: str = Field(description="CAUTION·CHECK는 집주인에게 물어볼 질문 한 문장, GOOD은 빈 문자열")
    ref_ids: list[str] = Field(description="참고 자료 목록에서 이 지적과 직접 관련된 자료 id 0~3개. 분명하지 않으면 빈 목록")


class ReviewLlmOutput(BaseModel):
    findings: list[LlmFinding]  # summary는 서버가 검증된 조건과 최종 findings로 만든다


# ---------- 응답 ----------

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
    law_refs: list[LawRef] = Field(description="관련 법령 조문. 서버가 공식 출처 자료에서 확인한 것만 (없으면 [])")
    precedents: list[PrecedentRef] = Field(default_factory=list, description="관련 대법원 판례. 참고 정보로만 표시")

    @model_validator(mode="after")
    def _question_rule(self) -> "Finding":
        """Spring이 contract_questions에 저장할 수 있게, CAUTION·CHECK는 질문이 반드시 있어야 한다."""
        if self.risk_level == "GOOD":
            if self.question is not None:
                raise ValueError("GOOD 항목은 question이 null이어야 합니다")
        elif not (self.question and self.question.strip()):
            raise ValueError(f"{self.risk_level} 항목은 question이 비어 있으면 안 됩니다")
        return self


class RiskCounts(BaseModel):
    CAUTION: int
    CHECK: int
    GOOD: int


class ReviewResponse(BaseModel):
    summary: str = Field(description="검증된 계약 조건(contract)과 최종 findings로만 서버가 만든 요약")
    counts: RiskCounts
    findings: list[Finding] = Field(description="위험도 순(CAUTION → CHECK → GOOD)")
    meta: LlmMeta
