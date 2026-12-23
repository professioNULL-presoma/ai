import pytest

from app.schemas.review import LlmEvidence, LlmFinding, ReviewLlmOutput
from engine.market.address import Resolution
from engine.schema import ItemId
from legal import refs
from tests.conftest import ANALYSIS_PAGES as PAGES


@pytest.mark.parametrize("text, expected", [
    ("[1] 주택임대차보호법 제3조 제1항, 제3조의2 제2항 / [2] 민법 제105조, 채무자 회생 및 파산에 관한 법률 제145조",
     {"law:주택임대차보호법:제3조", "law:주택임대차보호법:제3조의2", "law:민법:제105조"}),
    ("[1]민법 제618조 / [2]구 주택임대차보호법(1999. 1. 21. 법률 제5641호로 개정되기 전의 것) 제4조",
     {"law:민법:제618조"}),  # 구법은 조문 번호가 다를 수 있어 뺀다
    ("가.나.민법 제643조 / 가. 제652조 / 다. 민법 제618조", {"law:민법:제618조", "law:민법:제652조"}),
])
def test_cited_articles(text, expected):
    # 민법 제643조는 코퍼스에 없어 연결되지 않는다
    assert refs.cited_articles(text) == expected


def test_every_mapped_article_is_in_corpus():
    mapped = [a for ids in [*refs.ITEM_ARTICLES.values(), *refs.TOPIC_ARTICLES.values()] for a in ids]
    assert [a for a in mapped if a not in refs.corpus()] == []
    assert set(refs.TOPIC_ARTICLES) == set(__import__("app.schemas.review", fromlist=["TOPIC_LABEL"]).TOPIC_LABEL)


def test_item_refs():
    laws, precs = refs.item_refs(ItemId.PRIORITY_REPAYMENT)
    assert [(r.law_name, r.article) for r in laws] == [
        ("주택임대차보호법", "제8조"), ("주택임대차보호법 시행령", "제10조"), ("주택임대차보호법 시행령", "제11조")]
    assert all(r.text and r.url.startswith("https://www.law.go.kr/") for r in laws)
    assert 0 < len(precs) <= refs.MAX_ITEM_PRECEDENTS
    for case_no in precs:  # 고른 판례는 연결 조문을 실제로 인용한다
        cited = refs.cited_articles(refs.corpus()[f"prec:{case_no}"]["ref_articles"])
        assert cited & set(refs.ITEM_ARTICLES[ItemId.PRIORITY_REPAYMENT])
    assert refs.item_refs(ItemId.JEONSE_RATIO) == ([], [])  # 집사 기준이라 연결할 법령이 없다


def test_check_response_has_refs(client, monkeypatch):
    from tests.test_check_api import load

    monkeypatch.setattr("engine.market.resolve", lambda _: Resolution("missing", "no_result"))
    req = load("02_senior_mortgage")
    req.pop("registry_s3_key")
    items = {i["id"]: i for i in client.post("/check", json=req).json()["items"]}
    assert [r["article"] for r in items["priority_repayment"]["law_refs"]] == ["제8조", "제10조", "제11조"]
    assert items["jeonse_ratio"]["law_refs"] == [] and items["jeonse_ratio"]["precedents"] == []
    assert items["prior_mortgage"]["precedents"]  # 등기부가 없어 확인 못 해도 관련 근거는 보여준다


def test_candidates_include_topic_base_and_search():
    c = refs.candidates("퇴실 시 청소비 15만원은 보증금에서 공제한다 원상복구")
    assert len(c) == len(set(c))
    assert "law:민법:제398조" in c and "law:민법:제654조" in c
    assert any(i.startswith("prec:") for i in c)
    assert refs.snippet("law:민법:제398조").startswith("민법 제398조(배상액의 예정): ")


def test_review_keeps_only_allowed_ref_ids(llm_client, monkeypatch):
    seen = {}
    from tests import conftest

    original = conftest.FakeLlm.parse

    def parse(self, system, user, schema, timeout):
        seen["user"] = user
        return original(self, system, user, schema, timeout)

    monkeypatch.setattr(conftest.FakeLlm, "parse", parse)
    out = ReviewLlmOutput(findings=[LlmFinding(
        category="MUST_KNOW", risk_level="CAUTION", topic="DEPOSIT_DEDUCTION", title="t", explanation="e",
        actions=["a"], question="q?",
        evidence=[LlmEvidence(page=2, clause_label="특약 2항", quote="퇴실 시 청소비 15만원은 보증금에서 공제한다")],
        ref_ids=["law:민법:제398조", "law:가짜법:제1조", "prec:2099다1", "law:민법:제398조"],
    )])
    body = llm_client({ReviewLlmOutput: out}).post("/review", json={"pages": PAGES}).json()
    f = body["findings"][0]
    assert [(r["law_name"], r["article"]) for r in f["law_refs"]] == [("민법", "제398조")]
    assert f["precedents"] == []
    assert "[law:민법:제398조] 민법 제398조(배상액의 예정)" in seen["user"]
    assert "참고 자료 목록" in seen["user"]


def test_legal_eval_score_and_answers():
    import csv
    import importlib.util
    import sys
    from pathlib import Path

    root = Path(__file__).parent.parent
    spec = importlib.util.spec_from_file_location("run_legal_eval", root / "eval" / "run_legal_eval.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)

    rows = [
        {"need_ref": "Y", "acceptable": ["a"], "got": ["a", "b"], "precedents": 1, "sec": 2.0},
        {"need_ref": "Y", "acceptable": ["a"], "got": [], "precedents": 0, "sec": 4.0},
        {"need_ref": "N", "acceptable": [], "got": [], "precedents": 0, "sec": 3.0},
        {"need_ref": "Y", "acceptable": ["a"], "got": [], "precedents": 0, "sec": 0.1, "status": 502},
    ]
    s = m.score(rows)
    assert s["연결률"] == 0.5 and s["조문 정확도"] == 0.5 and s["빈 목록 정답률"] == 1.0
    assert s["호출 실패"] == 1 and s["평균 시간(초)"] == 3.0
    body = {"findings": [
        {"category": "MUST_KNOW", "evidence": [{"text": "1. 반려 동물은 키울 수 없다."}],
         "law_refs": [{"law_name": "민법", "article": "제629조"}], "precedents": []},
        {"category": "MISSING", "evidence": [], "law_refs": [{"law_name": "민법", "article": "제623조"}]},
    ]}
    assert m._clause_refs(body, "반려동물은 키울 수 없다.") == (["law:민법:제629조"], 0)

    # 정답셋의 허용 조문은 모두 코퍼스에 있어야 한다
    for a in csv.DictReader((root / "eval" / "legal_answers.csv").open(encoding="utf-8")):
        assert all(x in refs.corpus() for x in a["acceptable"].split(";") if x), a["case_id"]


def test_legal_eval_rescore_uses_current_need_ref(tmp_path, capsys):
    import importlib.util
    import json
    import sys
    from pathlib import Path

    root = Path(__file__).parent.parent
    spec = importlib.util.spec_from_file_location("run_legal_eval", root / "eval" / "run_legal_eval.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)

    run = tmp_path / "run"
    run.mkdir()
    # 지난 실행에서는 근거가 필요한 문장(Y)이었고 아무것도 안 붙었다
    run.joinpath("cases.json").write_text(json.dumps([
        {"case_id": "X1", "need_ref": "Y", "acceptable": ["law:민법:제629조"], "got": [], "precedents": 0, "sec": 1.0},
    ]), encoding="utf-8")
    answers = tmp_path / "answers.csv"
    answers.write_text("case_id,clause,need_ref,acceptable,note\nX1,가상,N,,근거 없음\n", encoding="utf-8")
    assert m.main(["--rescore", str(run), "--answers", str(answers)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["빈 목록 정답률"] == 1.0  # 지금 정답셋은 N이므로 빈 목록이 정답
