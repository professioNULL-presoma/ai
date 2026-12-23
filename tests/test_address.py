import json
from io import BytesIO
from urllib.parse import parse_qs

import pytest

from engine.market import address

ROAD = "부산광역시 가상구 테스트로 101"
LOT = "부산광역시 가상구 가상동 42-3"
ROW = dict(roadAddrPart1=ROAD, jibunAddr=LOT, bdNm="샘플빌", siNm="부산광역시", sggNm="가상구",
           emdNm="가상동", admCd="9999910100", bdMgtSn="9" * 25, mtYn="0", lnbrMnnm="42", lnbrSlno="3")


def payload(rows=(ROW,), count=1, error="0"):
    return json.dumps({"results": {"common": {"totalCount": str(count), "errorCode": error},
                                   "juso": rows}}).encode()


@pytest.mark.parametrize("raw, keyword, dong, ho", [
    (ROAD, ROAD, None, None),
    (ROAD + ", 샘플빌 301호", ROAD, None, "301"),
    ("테스트로  101  제101동 제301호 (가상동, 샘플빌)", "테스트로 101", "101", "301"),
    (LOT + " 101동301호", LOT, "101", "301"),
    ("가상동 42-3번지, A동 3층 301호", "가상동 42-3", "A", "301"),
])
def test_normalize(raw, keyword, dong, ho):
    queries = []
    def search(text):
        queries.append(text)
        return payload()
    result = address.resolve(raw, fetch=search)
    assert queries == [keyword] and result.status == "checked"
    item = result.address
    assert (item.adm_cd, item.bd_mgt_sn, item.bun, item.ji) == ("9999910100", "9" * 25, "0042", "0003")
    assert (item.dong, item.ho) == (dong, ho)
    assert "가상구" not in repr(result)


def test_mountain_zero_sub_number_and_building_suffix():
    lot = "부산광역시 가상구 가상동 산 42"
    row = dict(ROW, mtYn="1", lnbrSlno="0", jibunAddr=lot + " 샘플빌")
    result = address.resolve(lot + " 302호", fetch=lambda _: payload([row]))
    assert result.address.mountain and result.address.ji == "0000"


@pytest.mark.parametrize("raw", ["", "  ", "테스트로", "테스트로 1 101-301", ROAD + " 201호 301호",
                                 ROAD + " 지하 201호", ROAD + " (101동) 301호", ROAD + " 101동 102동 301호"])
def test_invalid_or_ambiguous_details_not_sent(raw):
    assert address.resolve(raw, fetch=lambda _: pytest.fail()).reason == "invalid_input"


@pytest.mark.parametrize("raw", [
    "101동 301호 " + ROAD, "101동301호" + ROAD, "부산광역시 가상구 101동 301호 테스트로 101",
    "테스트로101 101동 301", "제101동 301", "A동 301", "가동 301", "301호테스트로 101",
    "부산광역시 가상구 101동301호테스트로 101", "부산광역시 가상구 3층 테스트로 101",
    ROAD + " 301호 (3층)", ROAD + " 301호 (A동)", ROAD + " 다른빌 301호 (가상동, 샘플빌)",
    ROAD + " 301호 (다른빌, 샘플빌)",
])
def test_reject_misplaced_details_before_juso(raw):
    assert address.resolve(raw, fetch=lambda _: pytest.fail("검색어 전송")).reason == "invalid_input"


@pytest.mark.parametrize("suffix", [" 다른빌 301호", " 301호 (가상동, 다른빌)", " (다른빌) 301호"])
def test_reject_different_explicit_building(suffix):
    result = address.resolve(ROAD + suffix, fetch=lambda _: payload())
    assert result.reason == "mismatch" and result.address is None


def test_preserve_explicit_floor_and_name_when_juso_omits_name():
    queries = []

    def fetch(keyword):
        queries.append(keyword)
        return payload([dict(ROW, bdNm="")])

    result = address.resolve(ROAD + " 샘플빌 101동 2층 301호", fetch=fetch)
    assert queries == [ROAD]
    assert result.address.floor == "2" and result.address.requested_building == "샘플빌"
    assert result.address.building_name == ""
    assert "샘플빌" not in repr(result)


def test_numbered_road_and_numeric_legal_area_still_resolve():
    road = "부산광역시 가상구 테스트로101번길 7"
    lot = "부산광역시 가상구 가상로1가 42-3"
    row = dict(ROW, roadAddrPart1=road, jibunAddr=lot, emdNm="가상로1가")
    for base in (road, lot):
        assert address.resolve(base + " 101동 301호", fetch=lambda _: payload([row])).status == "checked"
    short_lot = "부산광역시 가상구 중동 42-3"
    short_row = dict(ROW, jibunAddr=short_lot, emdNm="중동")
    assert address.resolve(short_lot, fetch=lambda _: payload([short_row])).status == "checked"


@pytest.mark.parametrize("name", ["예시동", "예시로1가", "예시로 1가"])
@pytest.mark.parametrize("unit", ["3층301호", "제 3 층 제 301 호"])
def test_hyphenated_building_stays_local_and_jibun_uses_exact_legal_area(name, unit):
    area = name.replace(" ", "")
    base = f"가상시 샘플구 {area} 12-4"
    raw = f"가상시  샘플구 {name} 12-4 샘플-빌 {unit}"
    row = dict(ROW, siNm="가상시", sggNm="샘플구", emdNm=area, roadAddrPart1="가상시 샘플구 샘플길 10",
               jibunAddr=base + " 샘플 - 빌", bdNm="샘플-빌", lnbrMnnm="12", lnbrSlno="4")
    queries = []

    def fetch(keyword):
        queries.append(keyword)
        return payload([row])

    assert address.local_unit(raw) == ("3", "301")
    result = address.resolve(raw, fetch=fetch)
    assert queries == [base] and result.status == "checked"
    assert result.address.requested_building == "샘플-빌"
    assert (result.address.floor, result.address.ho) == ("3", "301")
    assert (result.address.bun, result.address.ji) == ("0012", "0004")


def test_road_area_note_and_spaced_details_are_not_in_keyword():
    raw = ROAD + " (가상동, 샘플 빌) 제 101 동 3 층 0301 호"
    queries = []

    def fetch(keyword):
        queries.append(keyword)
        return payload()

    result = address.resolve(raw, fetch=fetch)
    assert queries == [ROAD] and result.status == "checked"
    assert (result.address.dong, result.address.floor, result.address.ho) == ("101", "3", "0301")
    assert address.local_unit(raw) == ("3", "0301")
    assert address.resolve(raw.replace("가상동", "다른동"), fetch=fetch).reason == "mismatch"


@pytest.mark.parametrize("raw", [
    "가상시 가상시 샘플구 예시동 12-4 301호", "가상시 샘플구 샘플구 예시로1가 12-4 301호",
    LOT + " B- 301호", LOT + " B 301호", LOT + " B301호", LOT + " 301-1호",
    LOT + " 301A호", LOT + " 301호-1", LOT + " 3층301·302호", LOT + " 3층 301 1호",
    LOT + " 3층 지하 301호", LOT + " 지층 301호", LOT + " 101동301호 302호",
    LOT + " 샘플-빌 B 301호", LOT + " 샘플-빌 0층301호", LOT + " 000호",
])
def test_repeated_region_or_special_unit_never_calls_juso(raw):
    assert address.local_unit(raw) is None
    assert address.resolve(raw, fetch=lambda _: pytest.fail("unexpected query")).reason == "invalid_input"


def test_ambiguous_jibun_is_not_selected_by_building_name():
    response = payload([ROW, dict(ROW, bdNm="다른빌")], count=2)
    result = address.resolve(LOT + " 샘플빌 301호", fetch=lambda _: response)
    assert result.reason == "multiple" and result.address is None


@pytest.mark.parametrize("base, name, suffix", [
    (ROAD, "샘플빌2차", " [가상동 42-3]"),
    (LOT, "샘플빌 2단지", "[가상동 42-3번지]"),
    (ROAD, "샘플빌101", ""),
    (ROAD, "2차샘플빌", " [가상동 42-3]"),
    (ROAD, "샘플빌", ""),
])
def test_lot_note_and_numbered_building_stay_local(base, name, suffix, caplog):
    caplog.set_level("INFO", logger=address.__name__)
    raw = f"{base} {name} 제101동 제3층 제0301호{suffix}"
    queries = []
    result = address.resolve(raw, fetch=lambda q: queries.append(q) or payload([dict(ROW, bdNm=name)]))
    assert queries == [base] and result.status == "checked"
    assert (result.address.requested_building, result.address.dong) == (name, "101")
    assert address.local_unit(raw) == ("3", "0301")
    assert not any(part in caplog.text + repr(result) for part in (base, name, "0301", "42-3"))


def test_lot_note_without_unit_checks_mountain_and_legal_area():
    row = dict(ROW, emdNm="가상로1가", jibunAddr="부산광역시 가상구 가상로1가 산 42", mtYn="1", lnbrSlno="0")
    raw = ROAD + " [가상로 1가 산42]"
    assert address.resolve(raw, fetch=lambda _: payload([row])).status == "checked"
    assert address.resolve(raw.replace("산42", "42"), fetch=lambda _: payload([row])).reason == "mismatch"


@pytest.mark.parametrize("suffix", [
    " [다른동 42-3]", " [가상동 41-3]", " [가상동 42-4]", " [가상동 42]", " [가상동 산42-3]",
    " (다른동, 샘플빌) [가상동 42-3]",
])
def test_other_lot_never_confirms_a_single_candidate(suffix):
    result = address.resolve(ROAD + " 301호" + suffix, fetch=lambda _: payload())
    assert result.reason == "mismatch" and result.address is None


@pytest.mark.parametrize("name", ["샘플빌", "샘플빌3차", ""])
def test_numbered_building_must_be_confirmed(name):
    result = address.resolve(ROAD + " 샘플빌2차 301호 [가상동 42-3]", fetch=lambda _: payload([dict(ROW, bdNm=name)]))
    assert result.reason == "mismatch" and result.address is None


@pytest.mark.parametrize("tail", [
    "301호 [가상동 42-3] [가상동 42-3]", "301호 [가상동 42-3 외 1필지]", "301호 [가상동 42-3",
    "301호 [가상동]", "제동 제3층 제301호", "샘플빌 101 301호", "샘플빌 101동 102동 301호", "제301호 제302호",
    "A101 301호", "샘플빌2차 301호 [가상동 42-3] 302호",
])
def test_malformed_note_and_ambiguous_unit_never_sent_or_logged(tail, caplog):
    caplog.set_level("INFO", logger=address.__name__)
    raw = ROAD + " " + tail
    assert address.local_unit(raw) is None
    assert address.resolve(raw, fetch=lambda _: pytest.fail("외부 검색 금지")).reason == "invalid_input"
    assert caplog.messages == ["market api=juso outcome=invalid_input"]


def test_matching_lot_note_preserves_market_results():
    from tests.market_cases import inspect_case

    req, reg, facts, original = inspect_case(0)
    req = req.model_copy(update={"address": ROAD + " 제301호 [가상동 101]"})
    *_, report = inspect_case(0, request=req, registry_result=(reg, facts))
    assert report.address_reason == "unique" and report.items == original.items


@pytest.mark.parametrize("suffix, mode, reason", [
    ("[가상동 102]", "normal", "mismatch"), ("[가상동 101]", "ambiguous", "multiple"),
    ("[가상동 101]", "no_result", "no_result"), ("[가상동 101]", "timeout", "unavailable"),
])
def test_lot_note_never_bypasses_market_uncertainty(suffix, mode, reason):
    from tests.market_cases import inspect_case

    req, reg, facts, _ = inspect_case(0)
    req = req.model_copy(update={"address": ROAD + " 제301호 " + suffix})
    *_, report = inspect_case(0, mode, request=req, registry_result=(reg, facts))
    assert report.address_reason == reason
    assert all(i.status == "missing" and i.passed is i.value is None for i in report.items)


@pytest.mark.parametrize("change", [
    {"jibunAddr": "부산광역시 다른구 가상동 42-3"},
    {"jibunAddr": "부산광역시 가상구 다른가상동 42-3"},
    {"jibunAddr": "부산광역시 가상구 가상구 가상동 42-3"},
    {"roadAddrPart1": "부산광역시 다른구 테스트로 101"},
    {"sggNm": "다른구"},
])
def test_mismatched_administrative_area_even_for_single_candidate(change):
    result = address.resolve("테스트로 101", fetch=lambda _: payload([dict(ROW, **change)]))
    assert result.reason == "mismatch" and result.address is None


def test_city_district_and_township_are_not_duplicate_regions():
    region = "가상도 가상시 샘플구"
    base = region + " 가상읍 예시리 42-3"
    row = dict(ROW, siNm="가상도", sggNm="가상시 샘플구", emdNm="가상읍", liNm="예시리",
               roadAddrPart1=region + " 가상읍 샘플길 10", jibunAddr=base)
    result = address.resolve(base + " 301호", fetch=lambda _: payload([row]))
    assert result.status == "checked"


@pytest.mark.parametrize("body, reason", [
    (payload([], 0), "no_result"), (payload([ROW], 10), "multiple"), (payload([ROW, ROW], 1), "invalid_response"),
    (payload(error="E0001"), "service_error"), (b"<html>error", "invalid_response"),
    (payload([dict(ROW, admCd="")]), "invalid_response"), (payload([dict(ROW, bdMgtSn="1")]), "invalid_response"),
    (payload([dict(ROW, lnbrSlno="1")]), "mismatch"), (payload([dict(ROW, hstryYn="Y")]), "mismatch"),
    (payload([dict(ROW, hstryYn="1")]), "mismatch"),
    (payload([dict(ROW, roadAddrPart1=ROAD + "-1")]), "mismatch"), (b"x"*128001, "invalid_response"),
])
def test_fail_closed(body, reason):
    result = address.resolve(ROAD, fetch=lambda _: body)
    assert result.reason == reason and result.address is None
    assert result.status == ("unreadable" if reason == "invalid_response" else "missing")


def test_network_failure_and_no_key_never_echo_raw_values(monkeypatch, capsys, caplog, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JUSO_CONFM_KEY", raising=False)
    assert address.resolve(ROAD).reason == "no_key"
    def timeout(_):
        raise TimeoutError("sensitive-marker " + ROAD)
    result = address.resolve(ROAD, fetch=timeout)
    assert result.reason == "unavailable" and result.address is None
    output = repr(result) + repr(capsys.readouterr()) + caplog.text
    assert "sensitive-marker" not in output and ROAD not in output


@pytest.mark.parametrize("status, reason", [(200, "unique"), (302, "unavailable"), (503, "unavailable")])
def test_https_form_and_no_redirect(monkeypatch, status, reason, caplog):
    caplog.set_level("INFO", logger=address.__name__)
    monkeypatch.setenv("JUSO_CONFM_KEY", "test-only&+")
    class Connection:
        def __init__(self, host, timeout):
            assert host == "business.juso.go.kr" and 0 < timeout <= 4
        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/addrlink/addrLinkApi.do")
            form = parse_qs(body)
            assert form["keyword"] == [ROAD] and form["confmKey"] == ["test-only&+"]
        def getresponse(self):
            stream = BytesIO(payload())
            stream.status = status
            return stream
        def close(self):
            pass
    monkeypatch.setattr(address, "HTTPSConnection", Connection)
    assert address.resolve(ROAD + " 101동 301호").reason == reason
    assert "test-only" not in caplog.text and ROAD not in caplog.text
    if status != 200:
        assert f"outcome=http_{status}" in caplog.text


@pytest.mark.parametrize("short,full", [
    ("부산시 가상구", "부산광역시 가상구"), ("부산 가상구", "부산광역시 가상구"),
    ("서울시 가상구", "서울특별시 가상구"), ("세종시", "세종특별자치시"),
    ("수원 가상구", "수원시 가상구"), ("경기 수원 가상구", "경기도 수원시 가상구"),
    ("경기도 광주", "경기도 광주시"), ("광주시 북구", "광주광역시 북구"),
])
def test_region_expansion_only_before_the_road(short, full):
    city, _, district = full.partition(" ")
    row = dict(ROW, siNm=city, sggNm=district, roadAddrPart1=full+" 테스트로 101",
               jibunAddr=full+" 가상동 42-3")
    keywords = []
    result = address.resolve(short+" 테스트로 101 A동 0301호",
                             fetch=lambda term: keywords.append(term) or payload([row]))
    assert keywords == [full+" 테스트로 101"]
    assert result.reason == "unique" and (result.address.dong, result.address.ho) == ("A", "0301")


def test_abbreviation_does_not_discard_conflicts_or_guess_ambiguous_city():
    assert address.resolve("울산시 가상구 테스트로 101", fetch=lambda _: payload()).reason == "mismatch"
    for raw in ("광주시 테스트로 101", "부산 부산광역시 가상구 테스트로 101", "부산시 가상구 테스트로 101 301"):
        assert address.resolve(raw, fetch=lambda _: pytest.fail("외부 검색 금지")).reason == "invalid_input"


def test_juso_dotenv_and_private_logging(monkeypatch, tmp_path, caplog):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JUSO_CONFM_KEY", raising=False)
    (tmp_path / ".env").write_text("JUSO_CONFM_KEY=fixture-only", encoding="utf8")
    class Connection:
        def __init__(self, *args, **kwargs):
            pass
        def request(self, method, path, body, headers):
            assert parse_qs(body)["confmKey"] == ["fixture-only"]
        def getresponse(self):
            response = BytesIO(payload())
            response.status = 200
            return response
        def close(self):
            pass
    monkeypatch.setattr(address, "HTTPSConnection", Connection)
    caplog.set_level("INFO", logger=address.__name__)
    assert address.resolve(ROAD).status == "checked"
    monkeypatch.setenv("JUSO_CONFM_KEY", "")
    assert address.resolve(ROAD).reason == "no_key"
    assert "outcome=unique" in caplog.text and "outcome=no_key" in caplog.text
    assert "elapsed_ms=" in caplog.text and "fixture-only" not in caplog.text and ROAD not in caplog.text
