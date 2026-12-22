"""공공데이터의 충돌·누락이 잘못된 가격을 만들지 않는지 확인한다."""
from types import SimpleNamespace

import pytest

from engine.market.public_data import lookup
from tests.test_hub_pages import page
from tests.test_public_data import ADDRESS, DAY, PRICE, SALE, UNIT, responses, xml

ROAD = "가상시 가상구 샘플길 1"


@pytest.mark.parametrize("dong", ["101", None])
def test_road_conflict(dong):
    addr = SimpleNamespace(**dict(vars(ADDRESS), road_address=ROAD, dong=dong))
    unit = dict(UNIT, dongNm=dong or "", newPlatPlc="가상시 가상구 다른길 2")
    result = lookup(addr, DAY, fetch=responses(units=xml(unit)))
    assert result.area_m2 is result.public_price is result.market_price is None


def test_road_note_does_not_invalidate_same_address():
    addr = SimpleNamespace(**dict(vars(ADDRESS), road_address=ROAD))
    unit = dict(UNIT, newPlatPlc=ROAD + " (가상동, 샘플빌)")
    result = lookup(addr, DAY, fetch=responses(units=xml(unit)))
    assert result.public_price == 95_000_000 and result.market_price == 130_000_000


@pytest.mark.parametrize("bad", ["5_9.9", "59.9e0"])
def test_malformed_unit_area(bad):
    result = lookup(ADDRESS, DAY, fetch=responses(units=xml(dict(UNIT, area=bad))))
    assert result.building_status == "unreadable" and result.public_price is None


@pytest.mark.parametrize("bad", ["5_9.9", "59.9e0"])
def test_malformed_trade_area(bad):
    result = lookup(ADDRESS, DAY, fetch=responses(trades=xml(dict(SALE, excluUseAr=bad))))
    assert result.public_price == 95_000_000 and result.market_price is None


def test_duplicate_cancellation_field():
    data = xml(SALE).replace(b"<cdealType>", b"<cdealType>O</cdealType><cdealType>")
    assert data.count(b"<cdealType>") == 2
    result = lookup(ADDRESS, DAY, fetch=responses(trades=data))
    assert result.market_price is None and result.public_price == 95_000_000


def test_duplicate_unit_field():
    data = xml(UNIT).replace(b"<hoNm>", b"<hoNm>302</hoNm><hoNm>")
    result = lookup(ADDRESS, DAY, fetch=responses(units=data))
    assert result.building_status == "unreadable" and result.market_price is None


def test_unreported_width_on_second_page():
    def fetch(url, params):
        if not url.endswith("getBrHsprcInfo"):
            return responses()(url, params)
        if params["pageNo"] == "1":
            return page([PRICE], 1, 3, 1)
        return xml({}, {}, page=2, count=3)
    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert result.public_price is None and result.market_price == 130_000_000


def test_duplicate_total_count_cannot_hide_more_candidates():
    data = xml(UNIT).replace(b"</totalCount>", b"</totalCount><totalCount>2</totalCount>")
    result = lookup(ADDRESS, DAY, fetch=responses(units=data))
    assert result.building_status == "unreadable" and result.public_price is None


def test_missing_width_accepts_short_last_page():
    def fetch(url, params):
        if not url.endswith("getBrHsprcInfo"):
            return responses()(url, params)
        if params["pageNo"] == "1":
            return xml({}, {}, page=1, count=3)
        return xml(PRICE, page=2, count=3)

    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert result.public_price == 95_000_000


def test_extra_number_after_road_note_is_not_discarded():
    addr = SimpleNamespace(**dict(vars(ADDRESS), road_address=ROAD))
    unit = dict(UNIT, newPlatPlc=ROAD + " (가상동) 2")
    result = lookup(addr, DAY, fetch=responses(units=xml(unit)))
    assert result.area_m2 is result.public_price is result.market_price is None


@pytest.mark.parametrize("juso", [True, False])
def test_conflicting_price_road_only_blocks_public_price(juso):
    addr = SimpleNamespace(**dict(vars(ADDRESS), road_address=ROAD if juso else ""))
    unit = dict(UNIT, newPlatPlc=ROAD + " (가상동)")
    price = dict(PRICE, newPlatPlc=ROAD + "-2")
    result = lookup(addr, DAY, fetch=responses(units=xml(unit), prices=xml(price)))
    assert result.public_price is None and result.market_price == 130_000_000
