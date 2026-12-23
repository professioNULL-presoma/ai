from app.schemas.extract import ExtractLlmOutput, LlmQuote
from app.schemas.review import LlmEvidence, LlmFinding, ReviewLlmOutput
from tests.conftest import ANALYSIS_PAGES as PAGES
from tests.test_extract_api import EXTRACT_OUT


def _finding(**kw) -> LlmFinding:
    base = dict(category="MUST_KNOW", risk_level="CHECK", topic="OTHER", title="t", explanation="e",
                actions=["a"], evidence=[], question="q?", ref_ids=[])
    base.update(kw)
    return LlmFinding(**base)


REVIEW_OUT = ReviewLlmOutput(findings=[
    _finding(risk_level="GOOD", topic="RENT", question="필요 없는 질문", actions=["필요 없는 행동"],
             evidence=[LlmEvidence(page=1, clause_label="제1조", quote="매월 25일에 지불한다.")]),
    _finding(risk_level="CAUTION", topic="DEPOSIT_DEDUCTION",
             evidence=[LlmEvidence(page=2, clause_label="특약 2항", quote="퇴실 시 청소비 15만원은 보증금에서 공제한다")]),
    _finding(risk_level="CHECK", topic="OTHER", evidence=[LlmEvidence(page=2, clause_label=None, quote="흡연 시 위약금 100만원")]),
    _finding(risk_level="CHECK", category="MISSING", topic="PROPERTY_RIGHTS", evidence=[]),
])


def test_review_orders_by_risk_and_cleans_up(llm_client):
    res = llm_client({ReviewLlmOutput: REVIEW_OUT}).post("/review", json={"pages": PAGES})
    assert res.status_code == 200, res.text
    body = res.json()
    # 근거를 하나도 못 찾은 지적(흡연 위약금)은 빠지고, MISSING은 근거 없어도 남는다
    assert [f["topic"] for f in body["findings"]] == ["DEPOSIT_DEDUCTION", "PROPERTY_RIGHTS", "RENT"]
    assert [f["id"] for f in body["findings"]] == ["f1", "f2", "f3"]
    assert body["counts"] == {"CAUTION": 1, "CHECK": 1, "GOOD": 1}
    good = body["findings"][2]
    assert good["question"] is None and good["actions"] == []
    assert body["findings"][0]["evidence"][0]["clause_label"] == "특약 2항"
    assert all(f["law_refs"] == [] for f in body["findings"])


def test_review_accepts_extract_result(llm_client):
    client = llm_client({ExtractLlmOutput: EXTRACT_OUT, ReviewLlmOutput: REVIEW_OUT})
    ext = client.post("/extract", json={"pages": PAGES}).json()
    assert client.post("/review", json={"pages": PAGES, "contract": ext}).status_code == 200


def test_review_uses_review_time_limit_and_returns_504_on_timeout(llm_client, monkeypatch):
    from app.services import llm as llm_module

    client = llm_client({ReviewLlmOutput: REVIEW_OUT})
    assert client.post("/review", json={"pages": PAGES}).status_code == 200
    assert llm_module._llm.timeouts == [180]

    class Slow:
        def parse(self, system, user, schema, timeout):
            raise llm_module.LlmTimeout(f"LLM 응답 시간 초과 ({timeout:.0f}초)")

    monkeypatch.setattr(llm_module, "_llm", Slow())
    res = client.post("/review", json={"pages": PAGES})
    assert res.status_code == 504


# ---------- 리뷰 반영: 근거 없는 지적 제외, 주의·확인 질문 보장 ----------

def test_non_missing_finding_with_no_evidence_from_llm_is_dropped(llm_client):
    out = ReviewLlmOutput(findings=[
        _finding(category="MUST_KNOW", risk_level="CAUTION", topic="RENT", evidence=[]),  # 처음부터 근거 없음
        _finding(category="MISSING", risk_level="CHECK", topic="REPAIR", evidence=[]),
    ])
    body = llm_client({ReviewLlmOutput: out}).post("/review", json={"pages": PAGES}).json()
    assert [f["topic"] for f in body["findings"]] == ["REPAIR"]
    assert body["counts"] == {"CAUTION": 0, "CHECK": 1, "GOOD": 0}


def test_blank_question_on_caution_or_check_is_filled(llm_client):
    ev = [LlmEvidence(page=2, clause_label="특약 2항", quote="퇴실 시 청소비 15만원은 보증금에서 공제한다")]
    out = ReviewLlmOutput(findings=[
        _finding(risk_level="CAUTION", topic="DEPOSIT_DEDUCTION", evidence=ev, question="   "),
        _finding(category="MISSING", risk_level="CHECK", topic="MAINTENANCE_FEE", evidence=[], question=""),
    ])
    body = llm_client({ReviewLlmOutput: out}).post("/review", json={"pages": PAGES}).json()
    questions = [f["question"] for f in body["findings"]]
    assert all(q and q.strip() for q in questions)
    assert "보증금 공제" in questions[0] and "관리비" in questions[1]


def test_finding_model_rejects_blank_question_for_caution():
    import pytest
    from pydantic import ValidationError

    from app.schemas.review import Finding

    base = dict(id="f1", category="MUST_KNOW", topic="RENT", title="t", explanation="e",
                actions=[], evidence=[], law_refs=[])
    with pytest.raises(ValidationError):
        Finding(risk_level="CAUTION", question=" ", **base)
    with pytest.raises(ValidationError):
        Finding(risk_level="GOOD", question="질문?", **base)
    assert Finding(risk_level="GOOD", question=None, **base).question is None


# ---------- 리뷰 반영: 요약에는 검증된 조건과 최종 findings만 ----------

def _contract(client, **update) -> dict:
    """가짜 LLM으로 /extract를 돌려 검증된 contract를 얻는다."""
    ext = client.post("/extract", json={"pages": PAGES}).json()
    ext.update(update)
    return ext


def test_claim_dropped_from_findings_does_not_remain_in_summary(llm_client):
    # LLM이 근거 없는 "월세 50만 원"을 지적과 요약 양쪽에 썼다 (원문 월세는 45만원)
    llm_out = ReviewLlmOutput.model_validate({
        "summary": "보증금 500만 원, 월세 50만 원인 계약이에요. 월세가 50만 원으로 높아요.",  # 예전 형식처럼 LLM이 요약을 써도
        "findings": [
            _finding(category="MUST_KNOW", risk_level="CAUTION", topic="RENT", title="월세가 50만 원으로 높아요",
                     evidence=[LlmEvidence(page=1, clause_label="제1조", quote="월세는 금 50만원으로 한다")]),  # 원문에 없음
            _finding(category="MUST_KNOW", risk_level="CAUTION", topic="DEPOSIT_DEDUCTION", title="청소비 15만 원이 빠져요",
                     evidence=[LlmEvidence(page=2, clause_label="특약 2항", quote="퇴실 시 청소비 15만원은 보증금에서 공제한다")]),
        ],
    })
    extract_out = EXTRACT_OUT.model_copy(update={"evidence": EXTRACT_OUT.evidence + [
        LlmQuote(field="monthly_rent_amount", page=1, clause_label="제1조", quote="차임(월세)금 사십오만원정 (W450,000)"),
    ]})
    client = llm_client({ExtractLlmOutput: extract_out, ReviewLlmOutput: llm_out})
    contract = _contract(client)
    assert contract["monthly_rent_amount"] == 450_000

    body = client.post("/review", json={"pages": PAGES, "contract": contract}).json()
    assert [f["topic"] for f in body["findings"]] == ["DEPOSIT_DEDUCTION"]  # 근거 없는 월세 지적은 빠짐
    summary = body["summary"]
    assert "50만" not in summary  # 탈락한 주장이 요약에도 없음
    assert "월세 45만 원" in summary and "보증금 500만 원" in summary  # 검증된 조건만
    assert "주의할 점 1개" in summary and "보증금 공제" in summary  # 최종 findings 기준
    assert "월세 조건" not in summary


def test_summary_skips_conditions_that_could_not_be_verified(llm_client):
    client = llm_client({ExtractLlmOutput: EXTRACT_OUT, ReviewLlmOutput: REVIEW_OUT})
    contract = _contract(client)
    assert contract["monthly_rent_amount"] is None  # /extract에서 근거와 안 맞아 null
    summary = client.post("/review", json={"pages": PAGES, "contract": contract}).json()["summary"]
    assert "월세" not in summary and "보증금 500만 원" in summary


def test_summary_without_contract_uses_only_final_findings(llm_client):
    body = llm_client({ReviewLlmOutput: REVIEW_OUT}).post("/review", json={"pages": PAGES}).json()
    # 최종 findings: 주의 1(보증금 공제), 확인 1(MISSING 등기부), 양호 1. 근거 없는 흡연 위약금은 빠짐
    assert body["summary"] == (
        "주의할 점 1개, 확인할 점 1개를 찾았어요. 특히 보증금 공제 조건은 계약 전에 꼭 확인해 보세요. "
        "계약서에 빠진 내용 1개도 집주인과 정해 두면 좋아요."
    )
    assert "흡연" not in body["summary"]


def test_summary_other_topic_does_not_repeat_word(llm_client):
    only_other = ReviewLlmOutput(findings=[
        _finding(risk_level="CAUTION", topic="OTHER",
                 evidence=[LlmEvidence(page=1, clause_label="제1조", quote="매월 25일에 지불한다.")]),
    ])
    summary = llm_client({ReviewLlmOutput: only_other}).post("/review", json={"pages": PAGES}).json()["summary"]
    assert "이 조건 조건" not in summary
    assert "특히 주의할 점은 계약 전에 꼭 확인해 보세요." in summary

    mixed = ReviewLlmOutput(findings=only_other.findings + [REVIEW_OUT.findings[1]])
    summary = llm_client({ReviewLlmOutput: mixed}).post("/review", json={"pages": PAGES}).json()["summary"]
    assert "특히 보증금 공제 조건은" in summary and "이 조건" not in summary


def test_summary_label_ending_in_condition_does_not_repeat(llm_client):
    use = _finding(risk_level="CAUTION", topic="USE_RESTRICTION",
                   evidence=[LlmEvidence(page=1, clause_label="제1조", quote="매월 25일에 지불한다.")])
    other = _finding(risk_level="CAUTION", topic="OTHER",
                     evidence=[LlmEvidence(page=1, clause_label="제1조", quote="매월 25일에 지불한다.")])
    for findings in ([use], [use, other]):
        out = ReviewLlmOutput(findings=findings)
        summary = llm_client({ReviewLlmOutput: out}).post("/review", json={"pages": PAGES}).json()["summary"]
        assert "조건 조건" not in summary
        assert "특히 생활 제한 조건은" in summary


def test_won_format():
    from app.services.review import _won

    assert _won(5_000_000) == "500만 원"
    assert _won(450_000) == "45만 원"
    assert _won(150_000_000) == "1억 5000만 원"
    assert _won(15_000) == "1만 5,000원"
    assert _won(5_000) == "5,000원"
