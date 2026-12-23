import importlib.util
import json
import logging
import sys
from pathlib import Path

import httpx
import pytest

from legal.client import LawClient, LawUnavailable, _article_text, article_key

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("build_legal_corpus", ROOT / "scripts" / "build_legal_corpus.py")
build = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = build
spec.loader.exec_module(build)

SECRET = "SECRET-OC-123"
LAW_SEARCH = {"LawSearch": {"law": [
    {"법령명한글": "주택임대차보호법 시행령", "현행연혁코드": "현행", "법령일련번호": "2", "법령ID": "b", "시행일자": "20260701"},
    {"법령명한글": "주택임대차보호법", "현행연혁코드": "현행", "법령일련번호": "1", "법령ID": "a", "시행일자": "20260102"},
]}}
LAW_BODY = {"법령": {"조문": {"조문단위": [
    {"조문여부": "전문", "조문번호": "1", "조문내용": "제1장 총칙"},
    {"조문여부": "조문", "조문번호": "8", "조문제목": "보증금 중 일정액의 보호", "조문시행일자": "20260102",
     "조문내용": "제8조(보증금 중 일정액의 보호)",
     "항": [{"항내용": "① 임차인은 우선하여 변제받을 권리가 있다.",
             "호": [{"호내용": "1. 첫째", "목": [{"목내용": ["가. 하나", "나. 둘"]}]}]}]},
    {"조문여부": "조문", "조문번호": "3", "조문가지번호": "2", "조문제목": "보증금의 회수",
     "조문시행일자": "20260102", "조문내용": "제3조의2(보증금의 회수) 본문"},
]}}}


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params):
        self.calls.append((url, params))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return httpx.Response(200, json=r, request=httpx.Request("GET", url))


def client(tmp_path, responses, **kw):
    return LawClient(SECRET, cache_dir=tmp_path, http=FakeHttp(responses), min_interval=0, **kw)


def test_article_key_and_text():
    assert article_key("3", "2") == "제3조의2" and article_key("8", None) == "제8조"
    unit = LAW_BODY["법령"]["조문"]["조문단위"][1]
    assert _article_text(unit) == "제8조(보증금 중 일정액의 보호) ① 임차인은 우선하여 변제받을 권리가 있다. 1. 첫째 가. 하나 나. 둘"


def test_find_law_exact_name_and_articles(tmp_path):
    c = client(tmp_path, [LAW_SEARCH, LAW_BODY])
    law = c.find_law("주택임대차보호법")
    assert law == {"name": "주택임대차보호법", "mst": "1", "law_id": "a", "effective_date": "20260102"}
    arts = c.articles("1")
    assert set(arts) == {"제8조", "제3조의2"}  # 장 제목(전문)은 빼고
    assert c.stats["api"] == 2


def test_api_error_falls_back_to_cache_without_leaking_key(tmp_path, caplog):
    client(tmp_path, [LAW_SEARCH]).find_law("주택임대차보호법")  # 캐시 생성
    err = httpx.ConnectError(f"https://www.law.go.kr/DRF/lawSearch.do?OC={SECRET}")
    c = client(tmp_path, [err, err])
    with caplog.at_level(logging.WARNING):
        assert c.find_law("주택임대차보호법")["mst"] == "1"
    assert c.stats["cache"] == 1 and len(c.stats["errors"]) == 2
    assert SECRET not in caplog.text and SECRET not in json.dumps(c.stats)
    assert all(SECRET not in p.read_text(encoding="utf-8") for p in tmp_path.iterdir())


def test_no_api_no_cache_is_unavailable(tmp_path):
    c = client(tmp_path, [httpx.ReadTimeout("t"), httpx.ReadTimeout("t")])
    with pytest.raises(LawUnavailable) as e:
        c.find_law("주택임대차보호법")
    assert SECRET not in str(e.value)


def test_offline_uses_cache_only(tmp_path):
    client(tmp_path, [LAW_SEARCH]).find_law("주택임대차보호법")
    http = FakeHttp([])
    c = LawClient(SECRET, cache_dir=tmp_path, http=http, offline=True)
    assert c.find_law("주택임대차보호법")["mst"] == "1"
    assert http.calls == []


def test_unexpected_body_is_error(tmp_path):
    c = client(tmp_path, [{"result": "인증 실패"}, {"result": "인증 실패"}])
    with pytest.raises(LawUnavailable):
        c.find_law("주택임대차보호법")


def test_precedent_drops_full_text(tmp_path):
    body = {"PrecService": {"사건번호": "2099다1", "법원명": "대법원", "선고일자": "20990101", "사건명": "보증금",
                            "판시사항": "[1] 요지<br/>둘", "판결요지": "요약", "참조조문": "주택임대차보호법 제3조",
                            "판례내용": "【원고】 홍길동 (소송대리인 변호사 김가상)"}}
    p = client(tmp_path, [body]).precedent("9")
    assert p["holdings"] == "[1] 요지 둘" and "판례내용" not in p and "홍길동" not in json.dumps(p, ensure_ascii=False)


@pytest.mark.parametrize("refs, ok", [
    ("주택임대차보호법 제3조 제1항", True),
    ("민법 제618조, 제741조", True),
    ("민법 제758조 제1항", False),
    ("상가건물 임대차보호법 제10조", False),
    ("상가건물 임대차보호법 제1조, 주택임대차보호법 제6조", True),
    ("공인중개사법 제25조", True),
])
def test_precedent_relevance(refs, ok):
    assert build.relevant({"ref_articles": refs}) is ok


def test_committed_corpus_is_clean():
    corpus = json.loads((ROOT / "legal" / "corpus.json").read_text(encoding="utf-8"))
    ids = [d["id"] for d in corpus["docs"]]
    assert len(ids) == len(set(ids))
    for d in corpus["docs"]:
        assert d["url"].startswith("https://www.law.go.kr/")
        if d["kind"] == "law":
            assert d["text"] and d["effective_date"] <= corpus["built_on"].replace("-", "")
        else:
            assert d["id"] == f"prec:{d['case_no']}"
            assert (d["summary"] or d["holdings"]) and build.relevant(d)
    raw = json.dumps(corpus, ensure_ascii=False)
    assert "OC=" not in raw and "판례내용" not in raw


def test_precedent_search_cache_depends_on_display(tmp_path):
    rows = {"PrecSearch": {"prec": [{"판례일련번호": "1", "사건번호": "2099다1"}]}}
    client(tmp_path, [rows]).search_precedents("보증금", display=10)
    c = LawClient(SECRET, cache_dir=tmp_path, http=FakeHttp([]), offline=True)
    assert c.search_precedents("보증금", display=10)[0]["case_no"] == "2099다1"
    with pytest.raises(LawUnavailable):  # 건수가 다르면 이전 캐시를 쓰지 않는다
        c.search_precedents("보증금", display=30)


def test_build_keeps_existing_corpus_when_nothing_collected(tmp_path, monkeypatch, capsys):
    out = tmp_path / "corpus.json"
    out.write_text('{"docs": ["기존"]}', encoding="utf-8")
    empty = tmp_path / "empty-cache"
    monkeypatch.setattr(build, "LawClient",
                        lambda oc, **kw: LawClient(None, cache_dir=empty, http=FakeHttp([]), **kw))
    assert build.main(["--offline", "--out", str(out)]) == 1
    assert out.read_text(encoding="utf-8") == '{"docs": ["기존"]}'
    assert "바꾸지 않음" in capsys.readouterr().out
