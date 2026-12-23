"""엔진 공통 입출력 형식. registry·market·scoring·/check가 모두 이 형식을 쓴다.

출력에는 확인한 사실만 담는다. "안전하다", "보증금을 못 돌려받는다" 같은 결론은 쓰지 않는다
(대법원 2007도1039: 등기 확인은 사실행위, 권리 우열 분석은 법률사무).
"""

import re
from datetime import date
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from engine import ENGINE_VERSION
from legal.models import LawRef

DISCLAIMER = (
    "이 결과는 국토교통부, 주택도시보증공사(HUG) 등 공공기관 자료와 대법원 판례를 바탕으로 만든 확인 기준을 "
    "통과했는지 보여 주는 참고 정보입니다. 법률 자문이나 보증금 반환을 보장하지 않습니다. "
    "계약 전 구체적인 판단은 대한법률구조공단(132), 전세피해지원센터 등 공공 상담기관이나 법률 전문가와 상담하세요."
)

# 결론으로 읽히는 표현. 띄어쓰기가 달라도 잡는다
_VERDICT = re.compile(
    r"안전|보장|확실"
    r"|위험(?:합|해|하)"
    r"|사기(?![간관준록])"  # "공사기간", "검사기관", "회사기준", "조사기록"은 제외
    r"|돌려\s*받을\s*수\s*[있없]"
    r"|돌려\s*받지\s*못|못\s*돌려\s*받"
)


def assert_no_verdict(text: str) -> str:
    """결론 표현이 있으면 ValueError. 없으면 text를 그대로 돌려준다."""
    if found := _VERDICT.search(text):
        raise ValueError(f"결론으로 읽히는 표현은 쓸 수 없습니다: '{found.group()}'")
    return text


class ItemId(StrEnum):
    # engine/market
    JEONSE_RATIO = "jeonse_ratio"  # 전세가율
    GUARANTEE_INSURANCE = "guarantee_insurance"  # 전세보증보험 가입 가능
    SENIOR_DEBT_RATIO = "senior_debt_ratio"  # 선순위 채권 비율
    PRIORITY_REPAYMENT = "priority_repayment"  # 최우선변제 안내 (점수 제외)
    # engine/registry
    PRIOR_MORTGAGE = "prior_mortgage"  # 앞선 담보
    TITLE_RESTRICTION = "title_restriction"  # 권리 제한 등기
    RECENT_TRANSFER = "recent_transfer"  # 최근 소유권 이전
    ILLEGAL_BUILDING = "illegal_building"  # 위반건축물
    # 사용자 직접 체크 (user_checks)
    CONTRACT_PARTY = "contract_party"  # 계약 상대방 일치
    DEPOSIT_ACCOUNT = "deposit_account"  # 입금 계좌 명의
    TAX_ARREARS = "tax_arrears"  # 세금 체납
    LANDLORD_HUG_LIST = "landlord_hug_list"  # 임대인 보증사고 이력 (HUG 공식 페이지에서 직접 조회)
    # 안내
    BALANCE_DAY_REGISTRY = "balance_day_registry"  # 잔금 전 등기 변동 (점수 제외)


# 사용자가 직접 확인하고 체크하는 항목. 임대인 이름은 서버로 보내지 않는다
USER_CHECK_IDS = frozenset({
    ItemId.CONTRACT_PARTY, ItemId.DEPOSIT_ACCOUNT, ItemId.TAX_ARREARS, ItemId.LANDLORD_HUG_LIST,
})
# 안내 항목. checked여도 passed는 null이고 점수에서 빠진다
INFO_ITEM_IDS = frozenset({ItemId.BALANCE_DAY_REGISTRY, ItemId.PRIORITY_REPAYMENT})


class ItemStatus(StrEnum):
    CHECKED = "checked"  # 확인함
    MISSING = "missing"  # 자료가 없어 확인 못 함
    UNREADABLE = "unreadable"  # 자료는 있으나 읽지 못함


class Grade(StrEnum):
    GOOD = "확인 양호"
    CAUTION = "주의"
    NEEDS_CHECK = "확인 필요"


class CheckRequest(BaseModel):
    address: str = Field(min_length=1, description="도로명 또는 지번 + 동·호")
    deposit: int = Field(ge=0, description="보증금(원)")
    monthly_rent: int = Field(ge=0, description="월세(원). 전세면 0")
    contract_date: date = Field(description="계약일")
    registry_s3_key: str | None = Field(default=None, description="마스킹한 등기부 PDF의 S3 키")
    other_deposits: int | None = Field(
        default=None, ge=0, strict=True,
        description="사용자가 확인한 다른 임차인 보증금 합계(원). 다가구처럼 등기부에 안 나오는 경우에 쓴다. 모르면 null",
    )
    user_checks: dict[str, bool | None] = Field(
        default_factory=dict,
        description="사용자 직접 체크. 키: contract_party, deposit_account, tax_arrears, landlord_hug_list",
    )

    @field_validator("address")
    @classmethod
    def _address_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("주소가 비어 있습니다")
        return v.strip()

    @field_validator("user_checks")
    @classmethod
    def _known_user_checks(cls, v: dict[str, bool | None]) -> dict[str, bool | None]:
        if unknown := set(v) - USER_CHECK_IDS:
            raise ValueError(f"사용자 체크 항목이 아닙니다: {sorted(unknown)}")
        return v


class RegistryFacts(BaseModel):
    """registry가 market에 넘기는 등기부 사실값. 이름 등 개인정보는 넣지 않는다."""

    model_config = ConfigDict(extra="forbid")

    senior_debt_total: int | None = Field(
        default=None, ge=0, description="말소되지 않은 근저당 채권최고액 합계(원). 등기부가 없거나 못 읽으면 null"
    )
    tenant_deposit_total: int | None = Field(
        default=None, ge=0, description="계약일 기준 유효한 주택임차권 보증금 합계(원). 없으면 0, 미확인이면 null"
    )
    # 일부 금액이 빠진 경우 사용자 합계의 모순을 확인할 때만 쓴다. JSON과 스키마에는 포함하지 않는다.
    _tenant_deposit_subtotal: int = PrivateAttr(default=0)
    mortgage_dates: list[date] = Field(default_factory=list, description="말소되지 않은 근저당 접수일")
    last_transfer_date: date | None = Field(default=None, description="마지막 소유권 이전 접수일")
    viewed_on: date | None = Field(default=None, description="등기부 열람일. 못 읽으면 null")


class ItemResult(BaseModel):
    id: ItemId
    status: ItemStatus
    passed: bool | None = Field(default=None, description="checked면 true·false, 아니면 null. 안내 항목은 항상 null")
    value: int | float | None = Field(default=None, description="확인한 값 (비율, 금액 등)")
    threshold: int | float | None = Field(default=None, description="비교한 기준값")
    evidence: str | None = Field(default=None, description="확인한 사실 문장. 결론 표현 금지")
    source: str | None = Field(default=None, description="기준의 출처")
    law_refs: list[LawRef] = Field(default_factory=list, description="관련 법령 조문 (공식 출처에서 확인한 것만)")
    precedents: list[str] = Field(default_factory=list, description="관련 대법원 판례 사건번호. 참고 정보")

    @field_validator("evidence")
    @classmethod
    def _facts_only(cls, v: str | None) -> str | None:
        return v if v is None else assert_no_verdict(v)

    @model_validator(mode="after")
    def _passed_only_when_checked(self) -> Self:
        if self.id in INFO_ITEM_IDS:
            if self.passed is not None:
                raise ValueError(f"{self.id}는 안내 항목이라 passed가 null이어야 합니다")
        elif (self.status is ItemStatus.CHECKED) != (self.passed is not None):
            raise ValueError("passed는 status가 checked일 때만 true·false이고, 아니면 null이어야 합니다")
        return self


class Score(BaseModel):
    checked: int = Field(ge=0, description="확인한 항목 수")
    passed: int = Field(ge=0, description="확인한 항목 중 통과한 수")
    missing: int = Field(ge=0, description="확인하지 못한 항목 수 (missing + unreadable)")

    @model_validator(mode="after")
    def _passed_within_checked(self) -> Self:
        if self.passed > self.checked:
            raise ValueError("passed는 checked보다 클 수 없습니다")
        return self


class CheckResponse(BaseModel):
    address: str
    items: list[ItemResult]
    score: Score
    grade: Grade | None = Field(
        description="확인 양호·주의·확인 필요. 등기부 항목을 하나도 확인하지 못하면(미제출·판독 실패) null"
    )
    notice: str
    registry_viewed_on: date | None = Field(default=None, description="결과에 쓴 등기부의 열람일")
    disclaimer: str = DISCLAIMER
    engine_version: str = ENGINE_VERSION

    @field_validator("notice")
    @classmethod
    def _notice_without_verdict(cls, v: str) -> str:
        return assert_no_verdict(v)
