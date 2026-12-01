from app.schemas.extract import ExtractLlmOutput
from app.schemas.review import LlmEvidence, LlmFinding, ReviewLlmOutput
from tests.conftest import ANALYSIS_PAGES as PAGES
from tests.test_extract_api import EXTRACT_OUT


def _finding(**kw) -> LlmFinding:
    base = dict(category="MUST_KNOW", risk_level="CHECK", topic="OTHER", title="t", explanation="e",
                actions=["a"], evidence=[], question="q?")
    base.update(kw)
    return LlmFinding(**base)


REVIEW_OUT = ReviewLlmOutput(summary="요약", findings=[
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
    out = ReviewLlmOutput(summary="요약", findings=[
        _finding(category="MUST_KNOW", risk_level="CAUTION", topic="RENT", evidence=[]),  # 처음부터 근거 없음
        _finding(category="MISSING", risk_level="CHECK", topic="REPAIR", evidence=[]),
    ])
    body = llm_client({ReviewLlmOutput: out}).post("/review", json={"pages": PAGES}).json()
    assert [f["topic"] for f in body["findings"]] == ["REPAIR"]
    assert body["counts"] == {"CAUTION": 0, "CHECK": 1, "GOOD": 0}


def test_blank_question_on_caution_or_check_is_filled(llm_client):
    ev = [LlmEvidence(page=2, clause_label="특약 2항", quote="퇴실 시 청소비 15만원은 보증금에서 공제한다")]
    out = ReviewLlmOutput(summary="요약", findings=[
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
