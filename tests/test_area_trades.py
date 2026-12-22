"""주택 유형별 실제 응답 형식을 본뜬 XML로 면적 환산과 미조회 원인을 구분한다."""

from datetime import date
from types import SimpleNamespace

import pytest

from engine.market.public_data import lookup
from tests.test_public_data import ADDRESS, DAY, PRICE, SALE, UNIT, xml

TYPES = {
    "아파트": ("AptTradeDev", "aptNm"),
    "오피스텔": ("OffiTrade", "offiNm"),
    "연립주택": ("RHTrade2", "mhouseNm"),
    "다세대주택": ("RHTrade2", "mhouseNm"),
}
MONTHS = ["202601", *(f"2025{m:02}" for m in range(12, 1, -1))]


def compare(sales, *, use="아파트", address=ADDRESS, fail=None, max_months=12):
    calls = []
    service, name = TYPES[use]

    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(dict(UNIT, mainPurpsCdNm=use, area="50"))
        if url.endswith("getBrHsprcInfo"):
            return xml(PRICE)
        assert url.endswith("getRTMSDataSvc" + service)
        assert set(params) == {"LAWD_CD", "DEAL_YMD", "numOfRows", "pageNo"}
        month = params["DEAL_YMD"]
        calls.append(month)
        if fail:
            failure = fail(month, params["pageNo"])
            if failure is not None:
                return failure
        unit = {k: v for k, v in SALE.items() if k != "aptNm"}
        unit.update(dealYear=month[:4], dealMonth=month[4:], excluUseAr="50", **{name: "샘플빌"})
        if service == "RHTrade2":
            unit["houseType"] = use.removesuffix("주택")
        return xml(*(dict(unit, **fields) for fields in sales.get(month, [])))

    return lookup(address, DAY, fetch=fetch, max_months=max_months), calls


@pytest.mark.parametrize("use", TYPES)
@pytest.mark.parametrize("month,window", [("202511", 3), ("202510", 6), ("202502", 12)])
def test_first_complete_window_with_nearby_trade_precedes_older_exact_area(use, month, window):
    sales = {month: [dict(excluUseAr="45", dealAmount="9,000")]}
    if window < 12:
        sales[MONTHS[window]] = [dict(dealAmount="20,000")]
    result, calls = compare(sales, use=use)
    assert calls == MONTHS[:window] and result.market_months == window
    assert result.market_status == "checked" and not result.market_no_match
    assert result.market_price == 100_000_000 and result.trade_count == 1
    assert result.market_date == date(int(month[:4]), int(month[4:]), 14)
    assert all(s in result.market_source for s in (use, f"{window}개월", "±10%", "㎡당", "중앙값"))


@pytest.mark.parametrize("use", TYPES)
def test_comparing_12_and_24_months_excludes_later_deals_and_stops_at_first_window(use, monkeypatch):
    # 기준일 다음 날의 누락 자료도 이전 시점의 비교 결과에 영향을 주면 안 된다.
    sales = {"202601": [dict(dealDay="19", excluUseAr=""), dict(dealDay="19", dealAmount="12,345")],
             "202501": [dict(excluUseAr="45", dealAmount="9,000")]}
    monkeypatch.setenv("MARKET_MAX_MONTHS", "24")
    short, calls = compare(sales, use=use, max_months=12)
    assert calls == MONTHS and short.market_no_match and short.market_months == 12
    long, calls = compare(sales, use=use, max_months=None)
    assert calls == [*MONTHS, "202501", *(f"2024{m:02}" for m in range(12, 1, -1))]
    assert long.market_price == 100_000_000 and long.market_date == date(2025, 1, 14)
    assert long.market_months == 24 and not long.market_no_match and "24개월" in long.market_source
    sales["202511"] = [dict(dealAmount="11,000")]
    first, calls = compare(sales, use=use, max_months=24)
    assert calls == MONTHS[:3] and first.market_months == 3 and first.market_price == 110_000_000


def test_optional_window_must_be_complete_to_confirm_empty():
    empty, calls = compare({}, max_months=24)
    assert len(calls) == len(set(calls)) == 24 and calls[-1] == "202402"
    assert empty.market_no_match and empty.market_months == 24
    assert "24개월" in empty.market_source and "0건" in empty.market_source

    def fail(month, page):
        if month == "202402":
            raise TimeoutError

    partial, calls = compare({"202501": [dict(dealAmount="11,000")]}, max_months=24, fail=fail)
    assert len(calls) == 24 and partial.market_status == "missing" and not partial.market_no_match
    assert partial.market_months == 0 and partial.market_price is None and partial.public_price == 95_000_000


@pytest.mark.parametrize("limit", [0, 6, 13, 36, "24", 24.0])
def test_invalid_window_does_not_trigger_network_requests(limit):
    with pytest.raises(ValueError):
        lookup(ADDRESS, DAY, max_months=limit, fetch=lambda *_: pytest.fail("기간 설정 확인 전 요청"))


@pytest.mark.parametrize("use", TYPES)
def test_exact_area_in_last_month_takes_priority_over_newer_nearby_trade(use):
    result, calls = compare({
        "202601": [dict(excluUseAr="49", dealAmount="99,999", aptSeq="other")],
        "202512": [dict(excluUseAr="50.00", dealAmount="11,000", aptSeq="same")],
        "202511": [dict(dealAmount="13,000", aptSeq="same")],
    }, use=use)
    assert calls == MONTHS[:3]
    assert (result.market_price, result.trade_count, result.market_date) == (120_000_000, 2, date(2025, 12, 14))
    assert "동일 전용면적" in result.market_source and "환산" not in result.market_source


def test_per_deal_conversion_precedes_median_and_sub_won_truncation():
    result, _ = compare({"202601": [
        dict(excluUseAr="46", dealAmount="10,001"), dict(excluUseAr="51", dealAmount="12,000"),
    ]})
    # (2,500,250,000/23 + 2,000,000,000/17) / 2. 개별 금액을 먼저 절사하면 1원 작아진다.
    assert result.market_price == 113_176_790 and result.trade_count == 2


def test_both_boundaries_included_but_not_cancelled_future_or_other_house():
    result, _ = compare({"202601": [
        dict(excluUseAr="45", dealAmount="9,000"), dict(excluUseAr="55", dealAmount="13,200"),
        dict(excluUseAr="44.9999"), dict(excluUseAr="55.0001"),
        dict(excluUseAr="49", cdealType="O"), dict(excluUseAr="52", cdealDay="26.01.08"),
        dict(excluUseAr="49", dealDay="19"), dict(excluUseAr="52", mhouseNm="다른빌"),
        dict(excluUseAr="49", houseType="다세대"), dict(excluUseAr="52", jibun="8-1"),
    ]}, use="연립주택")
    assert result.trade_count == 2 and result.market_price == 110_000_000


@pytest.mark.parametrize("use", TYPES)
def test_only_full_twelve_months_without_eligible_trades_qualifies_for_reference(use):
    result, calls = compare({"202601": [dict(cdealDay="26.01.16"), dict(excluUseAr="55.1")]}, use=use)
    assert calls == MONTHS and result.market_months == 12
    assert result.market_status == "missing" and result.market_no_match
    assert "12개월" in result.market_source and "0건" in result.market_source
    assert result.market_price is result.market_date is None and result.trade_count == 0


@pytest.mark.parametrize("failure,expected", [
    ("timeout", "missing"), ("service", "missing"), ("xml", "unreadable"), ("partial", "unreadable"),
])
def test_final_month_failure_does_not_trigger_reference(failure, expected):
    def fail(month, page):
        if month != MONTHS[-1]:
            return None
        if failure == "timeout":
            raise TimeoutError
        if failure == "service":
            return b"<response><header><resultCode>30</resultCode></header></response>"
        if failure == "partial" and page == "1":
            return xml(dict(SALE, dealYear="2025", dealMonth="2", excluUseAr="47"), count=2)
        return b"<broken>"

    result, calls = compare({}, fail=fail)
    assert calls[:12] == MONTHS
    assert result.market_status == expected and not result.market_no_match and result.market_months == 0
    assert result.market_price is None and result.public_price == 95_000_000


@pytest.mark.parametrize("fields", [
    dict(excluUseAr="0"), dict(excluUseAr="invalid"), dict(dealAmount="1,,234"),
    dict(excluUseAr="49", dealAmount=""), dict(dealDay="32"), dict(dealYear="2_026"), dict(aptNm=""), dict(jibun=""),
    dict(bonbun="8"), dict(umdCd="10000"),
])
def test_invalid_amount_area_date_or_uncertain_lot_never_turns_into_zero_transactions(fields):
    result, _ = compare({"202601": [fields]})
    assert result.market_price is None and not result.market_no_match


def test_ambiguous_nearby_apartments_or_missing_building_are_not_zero_transactions():
    result, _ = compare({"202512": [dict(excluUseAr="49", aptSeq="a"), dict(excluUseAr="51", aptSeq="b")]})
    assert result.market_status == "missing" and not result.market_no_match
    result, calls = compare({}, address=SimpleNamespace(**dict(vars(ADDRESS), building_name="")))
    assert not calls and not result.market_no_match


def test_joint_api_requires_matching_housing_type_for_nearby_area():
    result, _ = compare({"202601": [dict(excluUseAr="49", houseType="")]}, use="다세대주택")
    assert result.market_price is None and not result.market_no_match


def test_confirmed_single_title_can_finish_without_a_building_name():
    from tests.test_multifamily import DEAL, NO_NAME, compare as compare_title

    data, calls = compare_title(titles=xml(NO_NAME), sales={})
    assert calls == ["title", *MONTHS] and data.market_no_match
    assert data.public_status == "checked" and "사용승인연도" in data.market_source
    for rows in ([dict(DEAL, buildYear="")], [DEAL, dict(DEAL, mhouseNm="다른빌")],
                 [dict(DEAL, excluUseAr="")]):
        data, _ = compare_title(titles=xml(NO_NAME), sales={"202601": xml(*rows)})
        assert not data.market_no_match and data.market_price is None


def test_unrelated_district_with_unreported_lot_is_not_a_target_candidate():
    result, _ = compare({"202601": [dict(umdNm="이웃동", jibun="")]})
    assert result.market_no_match
