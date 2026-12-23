"""응답에 싣는 근거 형식. /check 항목과 /review 지적이 같이 쓴다."""

from pydantic import BaseModel, Field


class LawRef(BaseModel):
    law_name: str
    article: str = Field(description="조문 번호 (예: 제3조의2)")
    title: str = Field(default="", description="조문 제목")
    text: str = Field(description="조문 본문 (공식 출처 그대로)")
    effective_date: str | None = Field(description="조문 시행일 YYYYMMDD")
    url: str | None = Field(default=None, description="국가법령정보센터 조문 링크")


class PrecedentRef(BaseModel):
    case_no: str = Field(description="사건번호")
    court: str
    decided_on: str = Field(description="선고일 YYYYMMDD")
    name: str = Field(description="사건명")
    summary: str = Field(description="판결요지(없으면 판시사항). 참고 정보로만 표시")
    url: str
