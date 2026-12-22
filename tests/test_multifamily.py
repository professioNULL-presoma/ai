"""다세대 비교에서 가상 표제부·매매만 사용한다."""

from types import SimpleNamespace

import pytest

from engine.market.public_data import lookup
from tests.test_public_data import ADDRESS, DAY, PRICE, SALE, UNIT, xml

ROAD = "가상시 예시구 테스트로 101"
ADDRESSLESS = SimpleNamespace(**dict(vars(ADDRESS), road_address=ROAD, building_name=""))
HOME = dict(UNIT, mainPurpsCdNm="다세대주택", newPlatPlc=ROAD, bldNm="")
TITLE = dict(HOME, regstrKindCd="3", regstrGbCd="2", mgmBldrgstPk="title-only",
             useAprDay="20180318", newPlatPlc=ROAD+" (가상동)", bldNm="샘플빌")
NO_NAME = dict(TITLE, bldNm="")
DEAL = dict(SALE, mhouseNm="샘플 빌", houseType="다세대", buildYear="2018")


def compare(*, address=ADDRESSLESS, home=HOME, titles=xml(TITLE), sales=None, fail_at=None):
    calls = []
    if sales is None:
        sales = {"202601": xml(DEAL)}

    def fetch(url, params):
        assert "hoNm" not in params and "dongNm" not in params
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(home)
        if url.endswith("getBrHsprcInfo"):
            return xml(PRICE)
        if url.endswith("getBrTitleInfo"):
            assert set(params) == {"sigunguCd", "bjdongCd", "platGbCd", "bun", "ji", "pageNo", "numOfRows"}
            calls.append("title")
            if fail_at == "title" or params["pageNo"] == fail_at:
                raise TimeoutError
            return titles
        assert url.endswith("getRTMSDataSvcRHTrade2")
        month = params["DEAL_YMD"]
        calls.append(month)
        if month == fail_at:
            raise TimeoutError
        return sales.get(month, xml())

    return lookup(address, DAY, fetch=fetch, max_months=12), calls


def test_title_name_requires_exact_match_but_not_a_unit_pk():
    data, calls = compare(titles=xml(TITLE, dict(TITLE, mainAtchGbCd="1")),
                          sales={"202601": xml(DEAL, dict(DEAL, mhouseNm="다른빌", dealAmount="99,999"))})
    assert calls == ["title", "202601", "202512", "202511"]
    assert data.market_price == 130_000_000 and data.trade_count == 1
    assert "표제부 건물명" in data.market_source and data.public_price == 95_000_000


def test_explicit_building_name_must_be_confirmed_before_any_price():
    address = SimpleNamespace(**dict(vars(ADDRESSLESS), requested_building="샘플빌"))
    assert compare(address=address)[0].market_price == 130_000_000
    for title in [NO_NAME, dict(TITLE, bldNm="다른빌")]:
        data, calls = compare(address=address, titles=xml(title))
        assert data.building_status == "missing" and data.public_price is data.market_price is None
        assert calls == ["title"]


@pytest.mark.parametrize("titles", [
    xml(), xml(TITLE, TITLE), xml(TITLE, dict(TITLE, dongNm="제102동", mgmBldrgstPk="second")),
    xml(dict(TITLE, dongNm="102동")), xml(dict(TITLE, newPlatPlc=ROAD+"-1")),
    xml(dict(TITLE, mainAtchGbCd="1")), xml(dict(TITLE, regstrKindCd="4")),
    xml(dict(TITLE, platGbCd="1")), xml(dict(TITLE, mgmBldrgstPk="")), xml(dict(TITLE, useAprDay="20260119")),
    xml(dict(NO_NAME, useAprDay="")), xml(dict(TITLE, newPlatPlc="")), xml(dict(TITLE, bun="8")),
])
def test_ambiguous_title_never_unlocks_sales_or_erases_public_price(titles):
    data, calls = compare(titles=titles)
    assert data.market_status == "missing" and data.public_price == 95_000_000 and calls == ["title"]


@pytest.mark.parametrize("bad,fail,status", [
    (b"<broken>", None, "unreadable"), (xml(dict(TITLE, useAprDay="20180230")), None, "unreadable"),
    (xml(dict(NO_NAME, useAprDay="2018-W12-1")), None, "unreadable"),
    (xml(TITLE), "title", "missing"), (xml(TITLE, count=2), "2", "missing"),
])
def test_title_failure_is_isolated(bad, fail, status):
    data, calls = compare(titles=bad, fail_at=fail)
    assert data.market_status == status and data.public_price == 95_000_000
    assert set(calls) == {"title"}


def test_single_building_without_name_needs_exact_type_area_year_and_lot():
    rows = [DEAL] + [dict(DEAL, dealAmount="99,999", **x) for x in [
        {"houseType": ""}, {"houseType": "연립"}, {"excluUseAr": "59.89"}, {"jibun": "7-3"},
        {"umdNm": "다른동"}, {"umdCd": "11111"}, {"sggCd": "11111"}, {"cdealDay": "20260117"},
        {"buildYear": "2017"}, {"buildYear": ""}, {"dealDay": "19"}, {"cdealType": "O"},
    ]]
    data, calls = compare(titles=xml(NO_NAME), sales={"202601": xml(*rows)})
    assert data.market_price == 130_000_000 and data.trade_count == 1
    assert "사용승인연도" in data.market_source and len(calls) == 4


def test_no_sale_before_approval_or_when_names_conflict_across_months():
    earlier = dict(DEAL, buildYear="2026")
    data, _ = compare(titles=xml(dict(NO_NAME, useAprDay="20260115")), sales={"202601": xml(earlier)})
    assert data.market_price is None
    other = dict(DEAL, dealYear="2025", dealMonth="12", mhouseNm="다른빌")
    data, _ = compare(titles=xml(NO_NAME), sales={"202601": xml(DEAL), "202512": xml(other)})
    assert data.market_price is None and data.market_status == "missing"


@pytest.mark.parametrize("month,count", [("202601", 3), ("202510", 6), ("202502", 12), ("202501", 12)])
def test_multifamily_only_loads_new_months_and_stops_at_completed_window(month, count):
    sales = {month: xml(dict(DEAL, dealYear=month[:4], dealMonth=month[4:]))}
    data, calls = compare(address=ADDRESS, sales=sales)
    assert "title" not in calls and len(calls) == len(set(calls)) == count
    assert f"({count}개월" in data.market_source
    assert data.market_price == (None if month == "202501" else 130_000_000)


def test_extension_uses_complete_window_and_no_partial_prices():
    sales = {"202509": xml(dict(DEAL, dealMonth="9", dealYear="2025")),
             "202508": xml(dict(DEAL, dealMonth="8", dealYear="2025", dealAmount="11,000"))}
    data, months = compare(home=dict(HOME, bldNm="샘플빌"), sales=sales)
    assert data.market_price == 120_000_000 and len(months) == 6 and data.trade_count == 2
    data, months = compare(home=dict(HOME, bldNm="샘플빌"), sales=sales, fail_at="202508")
    assert data.market_status == "missing" and data.market_price is None and len(months) == 6


def test_rowhouse_finishes_all_months_before_no_match():
    data, calls = compare(home=dict(HOME, mainPurpsCdNm="연립주택", bldNm="샘플빌"), sales={})
    assert len(calls) == len(set(calls)) == 12 and calls[-1] == "202502"
    assert data.market_no_match and data.market_price is None


def test_default_client_allows_title_endpoint_without_transmitting_unit_or_key_in_logs(monkeypatch, caplog):
    from io import BytesIO
    from urllib.parse import urlsplit, parse_qs
    from engine.market import public_data as pd

    calls = []

    def serve(url, timeout):
        parsed = urlsplit(url)
        assert parsed.hostname == "apis.data.go.kr"
        params = parse_qs(parsed.query)
        assert params.pop("serviceKey") == ["fake=="]
        assert "dongNm" not in params and "hoNm" not in params
        calls.append(parsed.path.split("/")[-1])
        if parsed.path.endswith("getBrExposPubuseAreaInfo"):
            return BytesIO(xml(HOME))
        if parsed.path.endswith("getBrTitleInfo"):
            return BytesIO(xml(NO_NAME))
        if parsed.path.endswith("getBrHsprcInfo"):
            return BytesIO(xml(PRICE))
        return BytesIO(xml(DEAL) if params["DEAL_YMD"] == ["202601"] else xml())

    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "fake==")
    monkeypatch.setattr(pd, "build_opener", lambda _: SimpleNamespace(open=serve))
    caplog.set_level("INFO", logger=pd.__name__)
    result = lookup(ADDRESSLESS, DAY)
    assert calls.count("getBrTitleInfo") == 1 and result.market_price == 130_000_000
    assert "getBrTitleInfo" in caplog.text and "elapsed_ms=" in caplog.text
    assert not any(token in caplog.text for token in ("fake", "serviceKey", "99999", "샘플빌", "가상동"))
