from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest

from engine.market.public_data import Snapshot, lookup

DAY = date(2026, 1, 18)
ADDRESS = SimpleNamespace(adm_cd="9999910100", bun="0007", ji="0002", mountain=False,
                          emd_nm="가상동", building_name="샘플빌", dong="101", ho="301",
                          requested_building="", floor=None)
LOT = dict(sigunguCd="99999", bjdongCd="10100", platGbCd="0", bun="7", ji="2")
UNIT = dict(LOT, mgmBldrgstPk="fake-301", regstrKindCd="4", mainAtchGbCd="0",
            exposPubuseGbCd="1", dongNm="제101동", hoNm="301호", area="59.90", mainPurpsCdNm="아파트")
PRICE = dict(LOT, mgmBldrgstPk="fake-301", regstrKindCd="4", stdDay="20260101", hsprc="95000000")
SALE = dict(sggCd="99999", umdNm="가상동", jibun="7-2", aptNm="샘플빌", excluUseAr="59.9",
            dealYear="2026", dealMonth="1", dealDay="14", dealAmount="13,000", cdealDay="", cdealType=" ")


def xml(*rows, page=1, count=None):
    root = ET.fromstring("<response><header><resultCode>000</resultCode></header><body/></response>")
    body = root.find("body")
    ET.SubElement(body, "totalCount").text = str(len(rows) if count is None else count)
    ET.SubElement(body, "pageNo").text = str(page)
    items = ET.SubElement(body, "items")
    for row in rows:
        item = ET.SubElement(items, "item")
        for name, value in row.items():
            ET.SubElement(item, name).text = value
    return ET.tostring(root, encoding="utf-8")


def responses(units=xml(UNIT), prices=xml(PRICE), trades=xml(SALE)):
    def fetch(url, params):
        assert "serviceKey" not in params and "hoNm" not in params
        if url.endswith("getBrExposPubuseAreaInfo"):
            assert params["sigunguCd"] == "99999" and params["bun"] == "0007"
            return units
        if url.endswith("getBrHsprcInfo"):
            return prices
        assert params["LAWD_CD"] == "99999"
        return trades if params["DEAL_YMD"] == "202601" else xml()
    return fetch


def test_price_and_trade_provenance_and_comparison():
    sales = [SALE, dict(SALE, dealDay="18", dealAmount="11,000")]
    sales += [dict(SALE, **change) for change in [
        {"cdealType": "O"}, {"cdealDay": "26.01.18"}, {"dealDay": "19"}, {"dealMonth": "2"},
        {"aptDong": "102"}, {"jibun": "7-3"}, {"sggCd": "99998"}, {"umdNm": "다른동"},
        {"umdCd": "10101"}, {"excluUseAr": "59.89"}, {"aptNm": "이웃빌"},
    ]]
    fetch = responses(xml(UNIT, dict(UNIT, exposPubuseGbCd="2")), trades=xml(*sales))
    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert result.area_m2 == Decimal("59.90") and result.violation is None
    assert result.public_status == result.market_status == result.building_status == "checked"
    assert (result.market_price, result.trade_count, result.market_date) == (120_000_000, 2, DAY)
    assert (result.public_price, result.public_date) == (95_000_000, date(2026, 1, 1))
    assert "건축HUB" in result.public_source and "아파트" in result.market_source


@pytest.mark.parametrize("units", [xml(), xml(UNIT, UNIT), xml(dict(UNIT, dongNm="102")),
                                   xml(dict(UNIT, hoNm="1301호")), xml(dict(UNIT, platGbCd="1")),
                                   xml(dict(UNIT, mainAtchGbCd="1")), xml(dict(UNIT, mgmBldrgstPk=""))])
def test_requires_unique_unit(units):
    assert lookup(ADDRESS, DAY, fetch=responses(units=units)) == Snapshot()


@pytest.mark.parametrize("prices", [xml(), xml(dict(PRICE, mgmBldrgstPk="fake-302")),
                                    xml(dict(PRICE, hoNm="302호")), xml(dict(PRICE, dongNm="102동")),
                                    xml(dict(PRICE, stdDay="20250101")), xml(dict(PRICE, stdDay="20260119")),
                                    xml(dict(PRICE, crtnDay="20260119")),
                                    xml(PRICE, dict(PRICE, hsprc="94000000"))])
def test_no_other_units_or_ambiguous_prices(prices):
    result = lookup(ADDRESS, DAY, fetch=responses(prices=prices))
    assert result.public_status == "missing" and result.public_price is None
    assert result.market_price == 130_000_000


def test_empty_unit_fields_do_not_select_another_building():
    address = SimpleNamespace(**{**vars(ADDRESS), "dong": None})
    assert lookup(address, DAY, fetch=responses()) == Snapshot()
    assert lookup(address, DAY, fetch=responses(units=xml(UNIT, dict(UNIT, dongNm="")))) == Snapshot()
    assert lookup(address, DAY, fetch=responses(units=xml(dict(UNIT, dongNm="")))).public_price == 95_000_000
    address.ho = None
    assert lookup(address, DAY, fetch=lambda *_: pytest.fail("호 미입력")) == Snapshot()


@pytest.mark.parametrize("use,endpoint,name", [("연립주택", "RHTrade2", "mhouseNm"),
                                               ("다세대주택", "RHTrade2", "mhouseNm"),
                                               ("오피스텔", "OffiTrade", "offiNm")])
def test_type_and_month_boundaries(use, endpoint, name):
    seen = []

    def fetch(url, params):
        if "DEAL_YMD" not in params:
            return responses(units=xml(dict(UNIT, mainPurpsCdNm=use)))(url, params)
        assert url.endswith(f"RTMSDataSvc{endpoint}/getRTMSDataSvc{endpoint}")
        seen.append(params["DEAL_YMD"])
        return xml(dict(SALE, dealYear="2025", dealMonth="11", houseType=use, **{name: "샘플빌"}))

    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert seen == ["202601", "202512", "202511"]
    assert result.trade_count == 1 and result.market_date == date(2025, 11, 14)
    assert (result.public_price is None) == (use == "오피스텔")


def test_pagination_and_partial_results():
    def fetch(url, params):
        if url.endswith("getBrHsprcInfo"):
            if params["pageNo"] == "1":
                return xml(dict(PRICE, mgmBldrgstPk="fake-302"), count=2)
            return xml(PRICE, page=2, count=2)
        if params.get("DEAL_YMD") == "202512":
            raise TimeoutError
        return responses()(url, params)

    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert result.public_price == 95_000_000
    assert result.market_status == "missing" and result.trade_count == 0 and result.market_price is None


def test_failed_api_and_unreadable_response_are_distinct():
    error = b"<response><header><resultCode>30</resultCode></header></response>"
    assert lookup(ADDRESS, DAY, fetch=responses(units=error)) == Snapshot()
    assert lookup(ADDRESS, DAY, fetch=responses(units=b"broken")).building_status == "unreadable"
    result = lookup(ADDRESS, DAY, fetch=responses(prices=xml(dict(PRICE, stdDay="bad")),
                                                trades=xml(dict(SALE, dealAmount="1,,2"))))
    assert result.market_status == result.public_status == "unreadable"
    assert result.public_price is result.market_price is None


def test_reject_conflicting_building_names_on_the_same_lot():
    assert lookup(ADDRESS, DAY, fetch=responses(units=xml(dict(UNIT, bldNm="다른빌")))) == Snapshot()
    price = xml(dict(PRICE, bldNm="다른빌"))
    assert lookup(ADDRESS, DAY, fetch=responses(prices=price)).public_price is None


def test_hub_name_filters_other_sales_when_juso_has_no_building_name():
    address = SimpleNamespace(**{**vars(ADDRESS), "building_name": "", "requested_building": "샘플빌"})
    sales = xml(SALE, dict(SALE, aptNm="이웃빌", dealAmount="50,000"), dict(SALE, aptNm=""))
    result = lookup(address, DAY, fetch=responses(units=xml(dict(UNIT, bldNm="샘플 빌")), trades=sales))
    assert result.public_price == 95_000_000
    assert result.market_price == 130_000_000 and result.trade_count == 1


@pytest.mark.parametrize("reported", ["", "이웃빌"])
def test_unverified_input_building_blocks_unit_match(reported):
    address = SimpleNamespace(**{**vars(ADDRESS), "building_name": "", "requested_building": "샘플빌"})
    assert lookup(address, DAY, fetch=responses(units=xml(dict(UNIT, bldNm=reported)))) == Snapshot()


def test_unit_id_still_matches_public_price_but_no_trades_without_building_name():
    address = SimpleNamespace(**{**vars(ADDRESS), "building_name": ""})

    def fetch(url, params):
        assert "DEAL_YMD" not in params
        return responses()(url, params)

    result = lookup(address, DAY, fetch=fetch)
    assert result.public_price == 95_000_000
    assert result.market_status == "missing" and result.trade_count == 0 and result.market_price is None


@pytest.mark.parametrize("fields", [{}, {"flrNo": "3"}, {"flrNo": "2", "flrGbCdNm": "지하"}])
def test_explicit_floor_must_match_hub_before_price_lookup(fields):
    address = SimpleNamespace(**{**vars(ADDRESS), "floor": "2"})

    def fetch(url, params):
        assert url.endswith("getBrExposPubuseAreaInfo")
        return xml(dict(UNIT, **fields))

    assert lookup(address, DAY, fetch=fetch) == Snapshot()
    valid = xml(dict(UNIT, flrNo="002", flrGbCdNm="지상"))
    assert lookup(address, DAY, fetch=responses(units=valid)).public_price == 95_000_000


def test_hub_number_only_accepts_integer_won():
    price = xml(dict(PRICE, bldNm="샘플 빌", hsprc="95000000.000000000"))
    assert lookup(ADDRESS, DAY, fetch=responses(prices=price)).public_price == 95_000_000
    partial = xml(dict(PRICE, hsprc="95000000.1"))
    assert lookup(ADDRESS, DAY, fetch=responses(prices=partial)).public_status == "unreadable"


def test_unconfigured_and_no_secret_output(monkeypatch, caplog, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    caplog.set_level("INFO", logger="engine.market.public_data")
    monkeypatch.delenv("DATA_GO_KR_SERVICE_KEY", raising=False)
    assert lookup(ADDRESS, DAY) == Snapshot()

    def fail(*_):
        raise OSError("dummy-untrusted-value")

    assert lookup(ADDRESS, DAY, fetch=fail) == Snapshot()
    assert capsys.readouterr() == ("", "")
    assert "outcome=no_key" in caplog.text and "dummy-untrusted-value" not in caplog.text


def test_default_client_encodes_once_without_logging_secrets(monkeypatch, caplog, capsys):
    caplog.set_level("INFO", logger="engine.market.public_data")
    def serve(url, timeout):
        assert 0 < timeout <= 4
        parsed = urlsplit(url)
        assert parsed.scheme == "https" and parsed.hostname == "apis.data.go.kr"
        params = parse_qs(parsed.query)
        assert params.pop("serviceKey") == ["dummy+/="]
        return BytesIO(responses()(parsed.path, {k: v[0] for k, v in params.items()}))

    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "dummy%2B%2F%3D")
    monkeypatch.setattr("engine.market.public_data.build_opener", lambda _: SimpleNamespace(open=serve))
    assert lookup(ADDRESS, DAY).market_status == "checked"
    assert capsys.readouterr() == ("", "")
    assert "elapsed_ms=" in caplog.text and "outcome=received" in caplog.text
    assert not any(v in caplog.text for v in ("dummy", "99999", "serviceKey", "https:", "가상동", "샘플빌"))


@pytest.mark.parametrize("month,expected", [("202601", 3), ("202510", 6), ("202507", 12), (None, 12)])
def test_officetel_uses_first_complete_window_only(month, expected):
    calls = []
    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(dict(UNIT, mainPurpsCdNm="오피스텔"))
        assert url.endswith("OffiTrade")
        ym = params["DEAL_YMD"]
        calls.append(ym)
        item = dict(SALE, dealYear=ym[:4], dealMonth=ym[4:], offiNm="샘플빌")
        if ym == month:
            return xml(item)
        if month == "202510" and ym == "202508":
            return xml(dict(item, dealAmount="11,000"))
        return xml(dict(item, cdealType="O"), dict(item, excluUseAr="53.90"), dict(item, offiNm="다른빌"))
    result = lookup(ADDRESS, DAY, fetch=fetch, max_months=12)
    assert len(set(calls)) == len(calls) == expected
    assert f"({expected}개월" in result.market_source
    assert result.market_price == (None if not month else 120_000_000 if month == "202510" else 130_000_000)
    assert result.market_status == ("checked" if month else "missing")
    assert result.public_price is None


@pytest.mark.parametrize("bad,expected", [(False, "missing"), (True, "unreadable")])
def test_officetel_does_not_use_partial_window_or_retry_earlier_months(bad, expected):
    calls = []
    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(dict(UNIT, mainPurpsCdNm="오피스텔"))
        ym = params["DEAL_YMD"]
        calls.append(ym)
        if ym == "202510":
            return xml(dict(SALE, dealYear="2025", dealMonth="10", offiNm="샘플빌"))
        if ym == "202509":
            if bad:
                return b"<invalid>"
            raise TimeoutError
        return xml()
    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert result.market_status == expected and result.market_price is None
    assert calls == ["202601", "202512", "202511", "202510", "202509"]


def test_public_key_dotenv_priority_and_error_classification(monkeypatch, tmp_path, caplog):
    from urllib.error import HTTPError
    from engine.market import public_data as pd
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATA_GO_KR_SERVICE_KEY", raising=False)
    (tmp_path / ".env").write_text("DATA_GO_KR_SERVICE_KEY=fixture-only", encoding="utf8")
    caplog.set_level("INFO", logger=pd.__name__)
    def serve(url, timeout):
        assert parse_qs(urlsplit(url).query)["serviceKey"] == ["fixture-only"]
        raise HTTPError(url, 503, "sensitive-marker", {}, None)
    monkeypatch.setattr(pd, "build_opener", lambda _: SimpleNamespace(open=serve))
    assert lookup(ADDRESS, DAY) == Snapshot()
    assert "outcome=http_503" in caplog.text and "elapsed_ms=" in caplog.text
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "")
    assert lookup(ADDRESS, DAY) == Snapshot()
    assert "outcome=no_key" in caplog.text
    assert not any(k in caplog.text for k in ("fixture-only", "serviceKey", "99999", "sensitive-marker"))


def test_read_after_deadline_is_rejected_and_logged(monkeypatch, caplog):
    from engine.market import public_data as pd
    caplog.set_level("INFO", logger=pd.__name__)
    now = [1.0]
    def serve(url, timeout):
        now[0] += 8.1
        return BytesIO(xml(UNIT))
    monkeypatch.setattr(pd, "monotonic", lambda: now[0])
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "fake")
    monkeypatch.setattr(pd, "build_opener", lambda _: SimpleNamespace(open=serve))
    assert lookup(ADDRESS, DAY) == Snapshot()
    assert "outcome=budget_exhausted" in caplog.text
