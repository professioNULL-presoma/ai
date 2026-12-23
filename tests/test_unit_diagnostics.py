"""가상 전유부 응답으로 조회 중단 사유와 원문 비노출을 검증한다."""

from types import SimpleNamespace

import pytest

from engine.market import address, public_data as pd
from tests.test_address import ROAD, payload
from tests.test_hub_pages import page
from tests.test_public_data import ADDRESS, DAY, UNIT, responses, xml


@pytest.mark.parametrize("details, rows, reason", [
    ({}, [dict(bun="8")], "lot_mismatch"),
    ({}, [dict(exposPubuseGbCd="2")], "ineligible_unit"),
    ({}, [dict(dongNm="102동")], "dong_mismatch"),
    ({}, [dict(hoNm="0301호")], "ho_mismatch"),
    ({}, [dict(hoNm="302호"), dict(dongNm="102동")], "ho_mismatch"),
    ({}, [{}, dict(area="58")], "duplicate_unit"),
    (dict(dong=None), [{}, dict(dongNm="102동")], "ambiguous_dong"),
    (dict(dong=None), [{}, dict(dongNm="102동", hoNm="302호")], "ambiguous_dong"),
    (dict(dong=None), [{}], "unverified_dong"),
    ({}, [dict(bldNm="다른가상건물")], "building_mismatch"),
    (dict(requested_building="다른가상건물"), [{}], "requested_building_mismatch"),
    (dict(floor="3"), [dict(flrNo="3", flrGbCdNm="지하")], "floor_mismatch"),
    (dict(road_address=ROAD), [dict(newPlatPlc=ROAD + "-1")], "road_mismatch"),
    ({}, [dict(mgmBldrgstPk="")], "missing_unit_id"),
])
def test_unit_failure_has_one_fixed_reason(details, rows, reason, caplog):
    caplog.set_level("INFO", logger=pd.__name__)
    target = SimpleNamespace(**dict(vars(ADDRESS), **details))

    def fetch(url, params):
        assert url.endswith("getBrExposPubuseAreaInfo")
        return xml(*(dict(UNIT, **row) for row in rows))

    assert pd.lookup(target, DAY, fetch=fetch) == pd.Snapshot()
    assert caplog.messages == [
        f"market api=getBrExposPubuseAreaInfo outcome=no_unique_unit reason={reason}"
    ]


@pytest.mark.parametrize("area", [None, "", "0", "가상원문"])
def test_invalid_area_does_not_count_as_an_ambiguous_unit(area, caplog):
    caplog.set_level("INFO", logger=pd.__name__)
    unit = dict(UNIT, area=area)
    if area is None:
        del unit["area"]
    result = pd.lookup(ADDRESS, DAY, fetch=responses(units=xml(unit)))
    assert result == pd.Snapshot(building_status="unreadable")
    assert caplog.messages == [
        "market api=getBrExposPubuseAreaInfo outcome=invalid_response reason=invalid_area"
    ]


@pytest.mark.parametrize("last, status, diagnostic", [
    (page([UNIT], 2, 2, 1), "missing", "no_unique_unit reason=duplicate_unit"),
    (page([UNIT], 1, 2, 1), "unreadable", "invalid_response"),
    (page([UNIT], 2, 3, 1), "unreadable", "invalid_response"),
])
def test_late_page_never_confirms_an_earlier_candidate(last, status, diagnostic, caplog):
    caplog.set_level("INFO", logger=pd.__name__)

    def fetch(url, params):
        assert url.endswith("getBrExposPubuseAreaInfo")
        return page([UNIT], 1, 2, 1) if params["pageNo"] == "1" else last

    assert pd.lookup(ADDRESS, DAY, fetch=fetch) == pd.Snapshot(building_status=status)
    assert caplog.messages == [f"market api=getBrExposPubuseAreaInfo outcome={diagnostic}"]


def test_juso_unit_is_matched_locally_on_the_last_page(caplog):
    queries = []

    def search(keyword):
        queries.append(keyword)
        return payload()

    resolved = address.resolve(ROAD + " 제101동 제3층 제301호", fetch=search)
    assert queries == [ROAD]
    assert resolved.status == "checked"
    caplog.set_level("INFO", logger=pd.__name__)
    target = dict(UNIT, bun="42", ji="3", flrNo="3", flrGbCdNm="지상", hoNm="제301호",
                  newPlatPlc=ROAD, mainPurpsCdNm="가상용도")
    pages = []

    def fetch(url, params):
        assert url.endswith("getBrExposPubuseAreaInfo")
        assert "dongNm" not in params and "hoNm" not in params
        n = int(params["pageNo"])
        pages.append(n)
        return page([target if n == 71 else dict(target, hoNm="302호")], n, 71, 1)

    assert pd.lookup(resolved.address, DAY, fetch=fetch).building_status == "checked"
    assert pages == list(range(1, 72))
    assert not any("no_unique_unit" in line for line in caplog.messages)
