"""/extract (계약 조건 정리) 입출력. 필드 이름은 ERD contract_details 컬럼과 같다."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.common import DocumentPage, Evidence, LlmMeta

LeaseType = Literal["MONTHLY_RENT", "JEONSE", "OTHER"]
ContractKind = Literal["NEW", "RENEWAL", "OTHER"]
PropertyType = Literal["ONE_ROOM", "OFFICETEL", "APARTMENT", "VILLA", "HOUSE", "OTHER"]
InstallmentKind = Literal["CONTRACT", "INTERIM", "BALANCE", "OTHER"]
ExtractField = Literal[
    "lease_type", "contract_kind", "property_type", "property_address_masked",
    "deposit_amount", "deposit_schedule", "monthly_rent_amount", "rent_payment_day",
    "maintenance_fee_amount", "maintenance_fee_details",
    "contract_signed_date", "handover_date", "lease_start_date", "lease_end_date",
]


# ---------- 요청 ----------

class ExtractRequest(BaseModel):
    pages: list[DocumentPage] = Field(min_length=1, description="/ocr 응답의 pages (마스킹된 텍스트)")


# ---------- LLM이 채우는 형식 (Structured Outputs: 기본값 없이 전부 필수, 모르면 null) ----------

class LlmQuote(BaseModel):
    field: ExtractField
    page: int
    clause_label: str | None
    quote: str = Field(description="계약서 문장을 고치지 않고 그대로 인용")


class DepositInstallmentOut(BaseModel):
    kind: InstallmentKind
    amount: int | None = Field(description="원 단위 정수")
    due_date: str | None = Field(description="YYYY-MM-DD")


class MaintenanceFeeDetailsOut(BaseModel):
    included_items: list[str]
    excluded_items: list[str]
    calculation: str | None = Field(description="정액, 사용량 비례 등 산정 방식")
    note: str | None


class SpecialTermOut(BaseModel):
    label: str | None = Field(description="특약 번호. 예: 특약 3항")
    page: int
    text: str = Field(description="특약 문장 그대로")


class ExtractLlmOutput(BaseModel):
    lease_type: LeaseType | None
    contract_kind: ContractKind | None
    property_type: PropertyType | None
    property_address_masked: str | None
    deposit_amount: int | None
    deposit_schedule: list[DepositInstallmentOut]
    monthly_rent_amount: int | None
    rent_payment_day: int | None
    maintenance_fee_amount: int | None
    maintenance_fee_details: MaintenanceFeeDetailsOut | None
    contract_signed_date: str | None
    handover_date: str | None
    lease_start_date: str | None
    lease_end_date: str | None
    special_terms: list[SpecialTermOut]
    evidence: list[LlmQuote]


# ---------- 응답 ----------

class DepositInstallment(BaseModel):
    kind: InstallmentKind
    amount: int | None
    due_date: date | None


class MaintenanceFeeDetails(BaseModel):
    included_items: list[str]
    excluded_items: list[str]
    calculation: str | None
    note: str | None


class SpecialTerm(BaseModel):
    label: str | None
    text: str = Field(description="특약 문장. 원문에서 찾았으면 원문 그대로")
    evidence: Evidence | None = Field(description="원문에서 찾은 특약 문장과 위치. 못 찾으면 null")


class FieldEvidence(Evidence):
    field: ExtractField


class ExtractMeta(LlmMeta):
    extraction_version: int


class ExtractResponse(BaseModel):
    """판독하지 못한 항목은 null. 금액은 원 단위, 날짜는 YYYY-MM-DD."""

    lease_type: LeaseType | None
    contract_kind: ContractKind | None
    property_type: PropertyType | None
    property_address_masked: str | None
    deposit_amount: int | None
    deposit_schedule: list[DepositInstallment]
    monthly_rent_amount: int | None
    rent_payment_day: int | None = Field(ge=1, le=31)
    maintenance_fee_amount: int | None
    maintenance_fee_details: MaintenanceFeeDetails | None
    contract_signed_date: date | None
    handover_date: date | None
    lease_start_date: date | None
    lease_end_date: date | None
    special_terms: list[SpecialTerm]
    evidence: list[FieldEvidence] = Field(description="항목별 원문 근거 (contract_details 근거 JSONB)")
    meta: ExtractMeta
