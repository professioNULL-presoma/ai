from app.schemas.extract import (
    DepositInstallmentOut, ExtractLlmOutput, LlmQuote, MaintenanceFeeDetailsOut, SpecialTermOut,
)
from app.services import llm as llm_module
from tests.conftest import ANALYSIS_PAGES as PAGES

EXTRACT_OUT = ExtractLlmOutput(
    lease_type="MONTHLY_RENT", contract_kind=None, property_type="ONE_ROOM", property_address_masked=None,
    deposit_amount=5_000_000,
    deposit_schedule=[DepositInstallmentOut(kind="BALANCE", amount=5_000_000, due_date="2027-13-40")],
    monthly_rent_amount=450_000, rent_payment_day=25, maintenance_fee_amount=None,
    maintenance_fee_details=MaintenanceFeeDetailsOut(included_items=[], excluded_items=[], calculation=None, note="별도 협의"),
    contract_signed_date="2026-12-01", handover_date=None, lease_start_date="2027-01-01", lease_end_date="2028-12-31",
    special_terms=[SpecialTermOut(label="특약 2항", page=2, text="퇴실 시 청소비 15만원은 보증금에서 공제한다.")],
    evidence=[
        LlmQuote(field="deposit_amount", page=1, clause_label="제1조", quote="보증금 금 오백만원정(W5,000,000)"),
        LlmQuote(field="monthly_rent_amount", page=1, clause_label="제1조", quote="월세는 45만원으로 한다"),  # 원문에 없음
        LlmQuote(field="rent_payment_day", page=1, clause_label="제1조", quote="매월 25일에 지불한다"),
    ],
)


def test_extract_drops_unverified_evidence_and_invalid_dates(llm_client):
    res = llm_client({ExtractLlmOutput: EXTRACT_OUT}).post("/extract", json={"pages": PAGES})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["deposit_amount"] == 5_000_000 and body["rent_payment_day"] == 25
    assert body["monthly_rent_amount"] is None  # 근거가 원문에 없으니 값도 확인 불가
    assert body["lease_start_date"] is None  # 근거 없는 날짜
    assert body["deposit_schedule"] == [{"kind": "BALANCE", "amount": 5_000_000, "due_date": None}]  # 2027-13-40은 날짜가 아님
    assert [e["field"] for e in body["evidence"]] == ["deposit_amount", "rent_payment_day"]  # 지어낸 근거는 버림
    assert body["special_terms"][0]["text"] == "2.퇴실 시 청소비 15만원은 보증금에서 공제한다"  # 원문 그대로
    assert body["meta"]["model_version"] == "fake-model-2026" and body["meta"]["extraction_version"] >= 1


def test_llm_error_returns_502(llm_client, monkeypatch):
    client = llm_client({})

    class Broken:
        def parse(self, *a, **kw):
            raise llm_module.LlmError("LLM 호출 실패: RateLimitError")

    monkeypatch.setattr(llm_module, "_llm", Broken())
    res = client.post("/extract", json={"pages": PAGES})
    assert res.status_code == 502 and "RateLimitError" in res.json()["detail"]


def test_llm_timeout_returns_504_and_uses_extract_limit(llm_client, monkeypatch):
    client = llm_client({})
    seen = []

    class Slow:
        def parse(self, system, user, schema, timeout):
            seen.append(timeout)
            raise llm_module.LlmTimeout(f"LLM 응답 시간 초과 ({timeout:.0f}초)")

    monkeypatch.setattr(llm_module, "_llm", Slow())
    res = client.post("/extract", json={"pages": PAGES})
    assert res.status_code == 504 and "시간 초과" in res.json()["detail"]
    assert seen == [90]


def test_empty_pages_rejected(llm_client):
    assert llm_client({}).post("/extract", json={"pages": []}).status_code == 422


def test_special_terms_only_keep_sentences_found_in_ocr(llm_client):
    out = EXTRACT_OUT.model_copy(update={"special_terms": [
        SpecialTermOut(label="특약 2항", page=2, text="퇴실 시 청소비 15만원은 보증금에서 공제한다."),
        SpecialTermOut(label="특약 9항", page=2, text="임대인은 퇴실 당일 보증금 전액을 즉시 반환한다."),  # 원문에 없음
    ]})
    body = llm_client({ExtractLlmOutput: out}).post("/extract", json={"pages": PAGES}).json()
    assert [t["label"] for t in body["special_terms"]] == ["특약 2항"]
    assert all(t["evidence"] is not None for t in body["special_terms"])


# ---------- 리뷰 반영: 금액·날짜는 같은 항목의 근거와 값이 맞아야 함 ----------

RENT_PAGES = [{"page": 1, "text": "제1조 월세는 금 5만원으로 한다.\n제2조 계약기간은 2027년 1월 12일부터 2028년 1월 11일까지로 한다."}]


def _out(**update) -> ExtractLlmOutput:
    base = EXTRACT_OUT.model_copy(update={
        "deposit_amount": None, "deposit_schedule": [], "rent_payment_day": None, "special_terms": [],
        "monthly_rent_amount": None, "contract_signed_date": None, "lease_start_date": None, "lease_end_date": None,
        "evidence": [],
    })
    return base.model_copy(update=update)


RENT_QUOTE = LlmQuote(field="monthly_rent_amount", page=1, clause_label="제1조", quote="월세는 금 5만원으로 한다.")
TERM_QUOTE = LlmQuote(field="lease_start_date", page=1, clause_label="제2조", quote="계약기간은 2027년 1월 12일부터")


def test_amount_not_written_in_its_evidence_becomes_null(llm_client):
    out = _out(monthly_rent_amount=500_000, evidence=[RENT_QUOTE])  # 원문은 5만원, 추출값 50만원
    body = llm_client({ExtractLlmOutput: out}).post("/extract", json={"pages": RENT_PAGES}).json()
    assert body["monthly_rent_amount"] is None
    assert body["evidence"] == []  # 값을 뒷받침하지 못한 근거도 남기지 않음


def test_amount_without_verified_evidence_becomes_null(llm_client):
    fake = LlmQuote(field="monthly_rent_amount", page=1, clause_label="제1조", quote="월세는 금 50만원으로 한다.")
    body = llm_client({ExtractLlmOutput: _out(monthly_rent_amount=500_000, evidence=[fake])}).post(
        "/extract", json={"pages": RENT_PAGES}).json()
    assert body["monthly_rent_amount"] is None and body["evidence"] == []


def test_amount_with_other_field_evidence_is_not_enough(llm_client):
    # 같은 금액이 적힌 문장이라도 다른 항목(보증금)의 근거로는 월세를 확인하지 않는다
    quote = LlmQuote(field="deposit_amount", page=1, clause_label="제1조", quote="월세는 금 5만원으로 한다.")
    body = llm_client({ExtractLlmOutput: _out(monthly_rent_amount=50_000, evidence=[quote])}).post(
        "/extract", json={"pages": RENT_PAGES}).json()
    assert body["monthly_rent_amount"] is None


def test_amount_and_date_matching_evidence_are_kept(llm_client):
    out = _out(monthly_rent_amount=50_000, lease_start_date="2027-01-12", evidence=[RENT_QUOTE, TERM_QUOTE])
    body = llm_client({ExtractLlmOutput: out}).post("/extract", json={"pages": RENT_PAGES}).json()
    assert body["monthly_rent_amount"] == 50_000 and body["lease_start_date"] == "2027-01-12"
    assert [e["field"] for e in body["evidence"]] == ["monthly_rent_amount", "lease_start_date"]


def test_date_not_written_in_its_evidence_becomes_null(llm_client):
    out = _out(lease_start_date="2027-11-02", evidence=[TERM_QUOTE])  # 원문은 2027년 1월 12일
    body = llm_client({ExtractLlmOutput: out}).post("/extract", json={"pages": RENT_PAGES}).json()
    assert body["lease_start_date"] is None and body["evidence"] == []


def test_deposit_installment_is_checked_and_dropped_when_nothing_matches(llm_client):
    pages = [{"page": 1, "text": "계약금 금 오십만원정은 계약 시 지불하고, 잔금 금 사백오십만원정은 2027. 1. 12.에 지불한다."}]
    quote = LlmQuote(field="deposit_schedule", page=1, clause_label="제1조",
                     quote="계약금 금 오십만원정은 계약 시 지불하고, 잔금 금 사백오십만원정은 2027. 1. 12.에 지불한다.")
    out = _out(deposit_schedule=[
        DepositInstallmentOut(kind="CONTRACT", amount=500_000, due_date=None),
        DepositInstallmentOut(kind="BALANCE", amount=4_500_000, due_date="2027-01-12"),
        DepositInstallmentOut(kind="INTERIM", amount=3_000_000, due_date="2027-01-05"),  # 원문에 없음
    ], evidence=[quote])
    body = llm_client({ExtractLlmOutput: out}).post("/extract", json={"pages": pages}).json()
    assert body["deposit_schedule"] == [
        {"kind": "CONTRACT", "amount": 500_000, "due_date": None},
        {"kind": "BALANCE", "amount": 4_500_000, "due_date": "2027-01-12"},
    ]


def test_lease_start_written_as_handover_day_is_checked_with_handover_evidence(llm_client):
    pages = [{"page": 1, "text": "임대인은 2027년 1월 1일까지 임차 목적물을 인도하며,\n임대차 기간은 인도일로부터 2028년 12월 31일까지로 한다."}]
    out = _out(handover_date="2027-01-01", lease_start_date="2027-01-01", evidence=[
        LlmQuote(field="handover_date", page=1, clause_label="제2조", quote="임대인은 2027년 1월 1일까지 임차 목적물을 인도하며,"),
        LlmQuote(field="lease_start_date", page=1, clause_label="제2조", quote="임대차 기간은 인도일로부터"),
    ])
    body = llm_client({ExtractLlmOutput: out}).post("/extract", json={"pages": pages}).json()
    assert body["lease_start_date"] == "2027-01-01"
    assert {e["field"] for e in body["evidence"]} == {"handover_date", "lease_start_date"}

    # 인도일과 다른 시작일은 확인 불가
    wrong = out.model_copy(update={"lease_start_date": "2027-02-01"})
    assert llm_client({ExtractLlmOutput: wrong}).post("/extract", json={"pages": pages}).json()["lease_start_date"] is None
