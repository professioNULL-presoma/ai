"""단독·다가구 비교 매매를 가상 XML로 검증한다."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from engine.market.detached_sales import URL, DetachedSales, lookup
from tests.test_public_data import ADDRESS, DAY, xml

HOUSE = dict(house_type="다가구주택", total_area_m2=Decimal("300"), land_area_m2=Decimal("150"))
SALE = dict(sggCd="99999", umdNm="가상동", houseType="다가구", jibun="7**",
            totalFloorAr="300.00", plottageAr="150", dealYear="2026", dealMonth="1",
            dealDay="14", dealAmount="52,000", cdealType=" ", cdealDay=" ", dealingGbn="중개거래")


def compare(*rows, address=ADDRESS, max_months=12, **house):
    def fetch(url, params):
        assert url == "https://apis.data.go.kr/1613000/RTMSDataSvcSHTrade/getRTMSDataSvcSHTrade"
        assert params["LAWD_CD"] == "99999" and params["numOfRows"] == "1000"
        assert set(params) == {"LAWD_CD", "DEAL_YMD", "pageNo", "numOfRows"}
        return xml(*rows) if params["DEAL_YMD"] == "202601" else xml()

    return lookup(address, DAY, **{**HOUSE, **house}, fetch=fetch, max_months=max_months)


def test_whole_building_comparables_at_both_inclusive_limits():
    rows = [dict(SALE, totalFloorAr="270", plottageAr="165"),
            dict(SALE, totalFloorAr="330", plottageAr="135", jibun="1**",
                 dealAmount="53,001", dealDay="18", dealingGbn="직거래")]
    rows += [dict(SALE, **change) for change in (
        {"sggCd": "99998"}, {"umdNm": "다른동"}, {"umdCd": "10101"}, {"houseType": "단독"},
        {"houseType": ""}, {"houseType": "다중"}, {"totalFloorAr": "330.01"}, {"plottageAr": "134.99"},
        {"plottageAr": ""}, {"totalFloorAr": ""}, {"dealDay": "19"}, {"dealMonth": "2"},
        {"dealYear": "2025"}, {"cdealType": "O"}, {"cdealDay": "20260118"},
        {"shareDealingType": "지분"}, {"dealingGbn": "지분거래"},
    )]
    data = compare(*rows)
    assert (data.status, data.price, data.trade_count, data.latest_date) == ("checked", 525_005_000, 2, DAY)
    assert all(word in data.source for word in ("건물 전체 비교 참고", "다가구", "±10%", "3개월"))
    assert not any(word in repr(data) for word in ("7**", "1**", "가상동"))


def test_detached_and_multi_household_are_separate_even_for_same_lot():
    row = dict(SALE, houseType="단독", dealAmount="45000", jibun="7-2")
    result = compare(row, SALE, house_type="단독주택")
    assert (result.price, result.trade_count) == (450_000_000, 1)
    assert "비교 참고" in result.source


def test_do_not_expand_a_rural_locality_to_the_entire_township():
    rural = SimpleNamespace(adm_cd="9999925011", emd_nm="가상읍", jibun_address="가상군 가상읍 예시리 7-2")
    data = compare(dict(SALE, umdNm="가상읍"), dict(SALE, umdNm="가상읍 다른리"),
                   dict(SALE, umdNm="가상읍 예시리"), address=rural)
    assert data.trade_count == 1
    rural.jibun_address = "가상군 가상읍 7-2"
    assert compare(dict(SALE, umdNm="가상읍"), address=rural) == DetachedSales()


@pytest.mark.parametrize("changes", [
    {"total_area_m2": None}, {"total_area_m2": Decimal("0")}, {"land_area_m2": Decimal("NaN")},
    {"land_area_m2": Decimal("-1")}, {"house_type": "다세대주택"}, {"house_type": "단독/다가구"},
])
def test_incomplete_target_skips_external_lookup(changes):
    assert lookup(ADDRESS, DAY, **{**HOUSE, **changes}, fetch=lambda *_: pytest.fail()) == DetachedSales()


@pytest.mark.parametrize("month,months", [("202511", 3), ("202509", 6), ("202502", 12), (None, 12)])
def test_first_complete_window_without_repeating_months(month, months):
    calls = []

    def fetch(url, params):
        calls.append(params["DEAL_YMD"])
        if calls[-1] == month:
            return xml(dict(SALE, dealYear=month[:4], dealMonth=month[4:]))
        return xml()

    result = lookup(ADDRESS, DAY, **HOUSE, fetch=fetch, max_months=12)
    assert len(calls) == len(set(calls)) == result.months == months
    assert calls[:3] == ["202601", "202512", "202511"]
    if month:
        assert result.latest_date == date(2025, int(month[4:]), 14)
        assert (result.price, result.trade_count) == (520_000_000, 1)
    else:
        assert result == DetachedSales(months=12)


@pytest.mark.parametrize("bad", [
    dict(SALE, dealAmount="3,50"), dict(SALE, dealDay="32"), dict(SALE, dealDay="+1"),
    dict(SALE, plottageAr="1e2"), dict(SALE, totalFloorAr="-300"),
    {k: v for k, v in SALE.items() if k not in ("cdealDay", "cdealType")},
])
def test_bad_comparable_never_leaves_a_partial_median(bad):
    assert compare(SALE, bad) == DetachedSales(status="unreadable")


@pytest.mark.parametrize("error,status", [(TimeoutError(), "missing"), (b"<invalid", "unreadable"),
                                           (xml(SALE, page=2, count=3), "unreadable")])
def test_multiple_pages_and_failure_after_received_trade(error, status):
    def fetch(url, params):
        if params["pageNo"] == "1":
            return xml(SALE, count=2)
        if isinstance(error, Exception):
            raise error
        return error

    assert lookup(ADDRESS, DAY, **HOUSE, fetch=fetch) == DetachedSales(status=status)


@pytest.mark.parametrize("field", ["houseType", "sggCd", "umdNm", "totalFloorAr", "plottageAr"])
def test_unidentified_row_does_not_confirm_twelve_empty_months(field):
    assert compare(dict(SALE, **{field: ""})) == DetachedSales()
    assert compare(dict(SALE, **{field: ""}, cdealType="O")) == DetachedSales(months=12)


def test_later_sale_with_missing_amount_does_not_invalidate_earlier_comparable():
    later = dict(SALE, dealDay="19", dealAmount="")
    assert compare(later, SALE) == compare(SALE)
    assert compare(later) == DetachedSales(months=12)


@pytest.mark.parametrize("mode", ["trade", "empty", "timeout"])
def test_extra_year_requires_full_response_and_excludes_deals_after_cutoff(mode):
    calls = []

    def fetch(url, params):
        month = params["DEAL_YMD"]
        calls.append(month)
        if month == "202601":
            return xml(dict(SALE, dealDay="19", plottageAr=""), dict(SALE, dealDay="19"))
        if month == "202402" and mode == "timeout":
            raise TimeoutError
        if month == "202412" and mode != "empty":
            return xml(dict(SALE, dealYear="2024", dealMonth="12"))
        return xml()

    result = lookup(ADDRESS, DAY, **HOUSE, max_months=24, fetch=fetch)
    assert len(calls) == len(set(calls)) == 24 and calls[-1] == "202402"
    if mode == "trade":
        assert result.months == 24 and result.latest_date == date(2024, 12, 14)
        assert result.trade_count == 1 and result.price == 520_000_000 and "24개월" in result.source
    else:
        assert result == DetachedSales(months=24 if mode == "empty" else 0)


def test_wrong_month_does_not_confirm_zero_transactions():
    assert compare(dict(SALE, dealMonth="2")) == DetachedSales()


def test_default_client_allowlist_paging_and_logs(monkeypatch, caplog):
    caplog.set_level("INFO")

    def serve(url, timeout):
        parsed = urlsplit(url)
        assert parsed._replace(query="").geturl() == URL
        params = parse_qs(parsed.query)
        assert params["serviceKey"] == ["fixture-only"]
        if params["DEAL_YMD"] != ["202601"]:
            return BytesIO(xml())
        if params["pageNo"] == ["1"]:
            return BytesIO(xml(SALE, count=2))
        return BytesIO(xml(dict(SALE, dealAmount="54,000"), page=2, count=2))

    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "fixture-only")
    monkeypatch.setattr("engine.market.public_data.build_opener", lambda _: SimpleNamespace(open=serve))
    result = lookup(ADDRESS, DAY, **HOUSE)
    assert (result.price, result.trade_count) == (530_000_000, 2)
    assert "api=getRTMSDataSvcSHTrade" in caplog.text
    assert not any(k in caplog.text for k in ("fixture-only", "serviceKey", "99999", "가상동", "7**", "52,000"))
