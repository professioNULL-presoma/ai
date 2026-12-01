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
    ],
)


def test_extract_drops_unverified_evidence_and_invalid_dates(llm_client):
    res = llm_client({ExtractLlmOutput: EXTRACT_OUT}).post("/extract", json={"pages": PAGES})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["deposit_amount"] == 5_000_000 and body["rent_payment_day"] == 25
    assert body["lease_start_date"] == "2027-01-01"
    assert body["deposit_schedule"][0]["due_date"] is None  # 2027-13-40은 날짜가 아님
    assert [e["field"] for e in body["evidence"]] == ["deposit_amount"]  # 지어낸 근거는 버림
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
