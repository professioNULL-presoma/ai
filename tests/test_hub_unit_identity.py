"""동 칸에 건물명이 기재된 경우와 실제 별동을 구분한다."""
from types import SimpleNamespace

import pytest

from engine.market.public_data import Snapshot, lookup
from tests.test_public_data import ADDRESS, DAY, UNIT, responses, xml

ROAD = "가상시 샘플구 예시로 12"
REQUEST = dict(vars(ADDRESS), dong=None, floor="3", requested_building="샘플빌", road_address=ROAD)
BUILDING = dict(UNIT, bldNm="샘플빌", dongNm="샘플 빌", flrNo="3", flrGbCdNm="지상",
                newPlatPlc=ROAD + " (예시동, 샘플빌)", regstrGbCd="2")


@pytest.mark.parametrize("bld", ["", "샘플빌"])
def test_requested_name_can_match_a_building_label_in_the_dong_column(bld):
    req = SimpleNamespace(**dict(REQUEST, building_name=""))
    item = lookup(req, DAY, fetch=responses(units=xml(dict(BUILDING, bldNm=bld))))
    assert item.building_status == item.public_status == item.market_status == "checked"


@pytest.mark.parametrize("request_fields,unit_fields", [
    ({"floor":None},{}),({"floor":"4"},{}), ({"requested_building":""},{}),
    ({"requested_building":"다른빌"},{}), ({"building_name":"다른빌"},{}),
    ({"road_address":ROAD+"-1"},{}), ({},{"newPlatPlc":""}), ({},{"flrGbCdNm":"지하"}),
    ({},{"dongNm":"주건축물제1동"}), ({},{"bldNm":"다른빌"}), ({},{"dongNm":"A동"}),
    ({},{"regstrGbCd":"1"}), ({"dong":"101"},{}),
    ({"requested_building":"101동","building_name":""},{"dongNm":"101동","bldNm":"101동"}),
])
def test_ambiguous_building_label_cannot_produce_price(request_fields,unit_fields):
    req = SimpleNamespace(**dict(REQUEST, **request_fields))
    assert lookup(req, DAY, fetch=responses(units=xml(dict(BUILDING,**unit_fields)))) == Snapshot()


def test_same_label_must_be_unique_across_all_primary_units():
    req = SimpleNamespace(**REQUEST)
    for other in [dict(BUILDING, hoNm="303", dongNm="또다른동"), dict(BUILDING)]:
        assert lookup(req,DAY,fetch=responses(units=xml(BUILDING,other))) == Snapshot()
