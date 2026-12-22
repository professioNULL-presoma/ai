"""전유부와 일반건축물대장 분기부터 두 가격 출처까지 가상 자료로 대조한다."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from engine.market.public_data import Snapshot, lookup
from tests.test_individual import ROW, xml as price_xml
from tests.test_officetel import ROW as OFFICE, _load
from tests.test_public_data import ADDRESS, LOT, UNIT, xml

DAY = date(2026, 12, 15)
ROAD = "가상시 테스트구 예시로 123"
HOME = SimpleNamespace(**dict(vars(ADDRESS), road_address=ROAD, dong=None, building_name=""))
TITLE = dict(LOT, regstrGbCd="1", regstrKindCd="2", mainAtchGbCd="0", mgmBldrgstPk="fake-house",
             bylotCnt="0", atchBldCnt="0", newPlatPlc=ROAD + " (가상동)", mainPurpsCdNm="단독주택",
             etcPurps="단독주택(다가구주택)", fmlyCnt="3", useAprDay="20200101", totArea="211.55", platArea="140")


def sample(*titles, address=HOME, units=(), price=price_xml(ROW), fail=False, max_months=12):
    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            assert address.ho
            return xml(*units)
        if url.endswith("getBrTitleInfo"):
            assert not units
            return xml(*titles)
        assert url.endswith("getRTMSDataSvcSHTrade")
        if fail:
            raise TimeoutError
        return xml()

    def individual(url, params):
        assert url.endswith("getIndvdHousingPriceAttr")
        assert params["pnu"] == ROW["pnu"] and "serviceKey" not in params
        return price

    return lookup(address, DAY, fetch=fetch, individual_fetch=individual, max_months=max_months)


@pytest.mark.parametrize("ho", [None, "301"])
@pytest.mark.parametrize("detail,families,expected", [
    ("단독주택(다가구주택)", "3", "다가구주택"), ("다가구주택", "2", "다가구주택"),
    ("다가구주택(3가구)", "3", "다가구주택"),
    ("단독주택", "1", "단독주택"), ("주택", "1", "단독주택"),
])
def test_building_only_and_partial_trade_failure(ho, detail, families, expected):
    address = SimpleNamespace(**dict(vars(HOME), ho=ho))
    result = sample(dict(TITLE, etcPurps=detail, fmlyCnt=families), address=address, fail=True)
    assert result.building_use == expected and result.building_status == "checked"
    assert result.area_m2 is result.market_price is result.public_price is None
    house = result.whole_house
    assert house.building_id == "fake-house" and "fake-house" not in repr(result)
    assert (house.total_area_m2, house.land_area_m2) == (Decimal("211.55"), Decimal("140"))
    assert house.price.amount == 315_000_000 and house.sales.status == "missing"


@pytest.mark.parametrize("patch", [
    dict(regstrGbCd="2"), dict(regstrKindCd="3"), dict(mainAtchGbCd="1"), dict(mgmBldrgstPk=""),
    dict(bylotCnt="1"), dict(atchBldCnt="1"), dict(newPlatPlc=ROAD+"4"), dict(bun="11"),
    dict(etcPurps="단독주택, 근린생활시설"), dict(etcPurps="주택", fmlyCnt="2"),
    dict(mainPurpsCdNm="공동주택"), dict(etcPurps="다가구주택)"), dict(etcPurps=""),
    dict(etcPurps="다가구주택(2가구)"), dict(etcPurps="다가구주택(0가구)"), dict(fmlyCnt="0"),
    dict(useAprDay="20270101"), dict(useAprDay=""), dict(platArea=""), dict(totArea=""),
])
def test_not_one_confirmed_residential_building(patch):
    assert sample(dict(TITLE, **patch)) == Snapshot()


def test_no_replacement_after_conflicting_unit_or_title():
    assert sample(TITLE, TITLE) == sample() == Snapshot()
    assert sample(TITLE, units=(dict(UNIT, hoNm="302"),)) == Snapshot()
    for patch in (dict(requested_building="다른주택"), dict(dong="9"), dict(building_name="다른주택")):
        address = SimpleNamespace(**dict(vars(HOME), **patch))
        assert sample(dict(TITLE, bldNm="가상주택"), address=address) == Snapshot()
    assert sample(dict(TITLE, useAprDay="bad")).building_status == "unreadable"
    assert sample(TITLE, price=b"not an xml document").whole_house.price.status == "unreadable"


@pytest.mark.parametrize("level,expected", [("지상", 120_930_000), ("지하", None), ("", None)])
def test_unit_to_indexed_officetel_price(monkeypatch, tmp_path, level, expected):
    db = _load(tmp_path, OFFICE)
    monkeypatch.setenv("JIPSA_NTS_DB", str(db))
    address = SimpleNamespace(**dict(vars(ADDRESS), building_name="가상 빌"))
    unit = dict(UNIT, mainPurpsCdNm="오피스텔", area="30.2", flrGbCdNm=level, flrNo="3")

    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(unit)
        assert url.endswith("getRTMSDataSvcOffiTrade")
        return xml()

    snapshot = lookup(address, DAY, fetch=fetch)
    assert snapshot.whole_house is None and snapshot.public_price == expected
    assert "국세청" in snapshot.public_source and snapshot.market_status == "missing"


def test_single_setting_controls_the_entire_building_and_unit_windows(monkeypatch):
    monkeypatch.setenv("MARKET_MAX_MONTHS", "24")
    assert sample(TITLE, max_months=None).whole_house.sales.months == 24
    assert sample(TITLE, max_months=12).whole_house.sales.months == 12
    assert sample(TITLE, max_months=24, fail=True).whole_house.sales.months == 0


def test_previous_building_price_rejected_even_on_same_lot():
    snapshot = sample(dict(TITLE, useAprDay="20260601"))
    assert snapshot.whole_house.price.status == "missing"
    assert snapshot.whole_house.price.amount is None
    assert snapshot.whole_house.sales.months == 12
