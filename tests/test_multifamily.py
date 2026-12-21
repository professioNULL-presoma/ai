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

    return lookup(address, DAY, fetch=fetch), calls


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


def test_rowhouse_keeps_original_limit():
    data, calls = compare(home=dict(HOME, mainPurpsCdNm="연립주택", bldNm="샘플빌"), sales={})
    assert calls == ["202601", "202512", "202511"] and data.market_price is None
