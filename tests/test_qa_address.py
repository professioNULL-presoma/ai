"""응답을 한 건으로 좁힌 이후에도 기본주소와 식별자를 검사한다."""
import pytest

from engine.market.address import resolve
from tests.test_address import LOT, ROAD, ROW, payload


@pytest.mark.parametrize("bad", [
    {"admCd": "0" * 10}, {"bdMgtSn": "0" * 25},
    {"roadAddrPart1": "부산광역시 가상구 가상빌"},
    {"roadAddrPart1": "부산광역시 가상구 가상빌 301"},
    {"roadAddrPart1": ROAD + " 302호"},
    {"roadAddrPart1": ROAD + " 102동 302"},
    {"roadAddrPart1": "부산광역시 가상구 테스트로 0"},
])
def test_incomplete_identity(bad):
    result = resolve(LOT + " 301호", fetch=lambda _: payload([dict(ROW, **bad)]))
    assert result.status != "checked" and result.address is None


def test_nonzero_id_and_hyphenated_building_number():
    row = dict(ROW, roadAddrPart1=ROAD + "-2", lnbrSlno="0", jibunAddr=LOT[:-2])
    assert resolve(LOT[:-2], fetch=lambda _: payload([row])).status == "checked"


def test_duplicate_json_candidate_count_is_not_overwritten():
    raw = payload().replace(b'"totalCount":', b'"totalCount": "2", "totalCount":')
    result = resolve(ROAD, fetch=lambda _: raw)
    assert result.status == "unreadable" and result.address is None


def test_numbered_road_and_zero_lot_suffix_are_valid():
    row = dict(ROW, roadAddrPart1="부산광역시 가상구 테스트로101번길 7-2",
               lnbrSlno="0000", jibunAddr=LOT[:-2])
    result = resolve(LOT[:-2], fetch=lambda _: payload([row]))
    assert result.status == "checked" and result.address.ji == "0000"


def test_underground_road_number_in_jibun_response():
    row = dict(ROW, roadAddrPart1="부산광역시 가상구 테스트대로 지하 101")
    assert resolve(LOT, fetch=lambda _: payload([row])).status == "checked"
