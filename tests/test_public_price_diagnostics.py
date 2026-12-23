"""건축HUB 공동주택가격의 행 유무와 대조 실패를 가상 XML로 구별한다."""
import pytest

from engine.market.public_data import lookup
from tests.test_public_data import ADDRESS, DAY, PRICE, UNIT, responses, xml


def run_lookup(caplog, *rows):
    caplog.set_level("INFO", logger="engine.market.public_data")
    unit = dict(UNIT, mainPurpsCdNm="다세대주택", newPlatPlc="가상시 샘플길 1")
    result = lookup(ADDRESS, DAY, fetch=responses(units=xml(unit), prices=xml(*rows)))
    prefix = "market api=getBrHsprcInfo outcome="
    events = [line.removeprefix(prefix) for line in caplog.messages if line.startswith(prefix)]
    assert all(v not in caplog.text for v in ("private-marker", "fake-301", "샘플길", "95000000"))
    return result, events


def test_empty_price_response_is_counted_once(caplog):
    result, events = run_lookup(caplog)
    assert result.public_status == "missing" and result.public_price is None
    assert events == ["no_rows"]


@pytest.mark.parametrize("change,reason", [
    ({"bun": "9"}, "lot_mismatch"),
    ({"regstrKindCd": "3"}, "wrong_register"),
    ({"mgmBldrgstPk": "private-marker"}, "unit_id_mismatch"),
    ({"hoNm": "302호"}, "unit_label_mismatch"),
    ({"bldNm": "private-marker"}, "building_mismatch"),
    ({"newPlatPlc": "private-marker"}, "road_mismatch"),
    ({"stdDay": ""}, "missing_price_fields"),
    ({"hsprc": ""}, "missing_price_fields"),
    ({"stdDay": "20250101"}, "year_mismatch"),
    ({"stdDay": "20260119"}, "future_date"),
    ({"crtnDay": "20260119"}, "future_date"),
])
def test_price_rejection_reason_is_anonymous(caplog, change, reason):
    result, events = run_lookup(caplog, dict(PRICE, **change))
    assert result.public_status == "missing" and result.public_price is None
    assert events == [f"no_match reason={reason}"]


@pytest.mark.parametrize("reverse", [True, False])
def test_reports_furthest_price_check_once_in_any_order(caplog, reverse):
    rows = [dict(PRICE, mgmBldrgstPk="private-marker"), dict(PRICE, stdDay="20250101")]
    result, events = run_lookup(caplog, *(rows[::-1] if reverse else rows))
    assert result.public_price is None and events == ["no_match reason=year_mismatch"]


@pytest.mark.parametrize("change", [
    {"hsprc": "95000000.1"}, {"stdDay": "private-marker"}, {"stdDay": "2026-W01-5"},
    {"crtnDay": "2026-W01-5"}, {"stdDay": "2026W015"}, {"crtnDay": "20260230"},
])
def test_invalid_price_is_not_counted_as_no_match(caplog, change):
    result, events = run_lookup(caplog, dict(PRICE, **change))
    assert result.public_status == "unreadable" and result.public_price is None
    assert events == ["invalid_response reason=invalid_price"]


@pytest.mark.parametrize("date", ["20260101", "2026-01-01"])
def test_accepts_calendar_dates_for_standard_and_creation(caplog, date):
    result, events = run_lookup(caplog, dict(PRICE, stdDay=date, crtnDay=date))
    assert result.public_price == 95_000_000 and not events


def test_ambiguous_price_with_same_date_is_not_scored(caplog):
    result, events = run_lookup(caplog, PRICE, dict(PRICE, hsprc="94000000"))
    assert result.public_price is None and events == ["no_match reason=ambiguous_price"]


@pytest.mark.parametrize("reverse", [True, False])
def test_old_name_cannot_block_current_price_but_current_conflict_can(caplog, reverse):
    former = dict(PRICE, bldNm="private-marker", stdDay="20250101")
    rows = [former, dict(PRICE, hsprc="95000000.000000000")]
    result, events = run_lookup(caplog, *(rows[::-1] if reverse else rows))
    assert result.public_price == 95_000_000 and result.public_status == "checked" and not events
    result, events = run_lookup(caplog, PRICE, dict(former, stdDay="20260101"))
    assert result.public_price is None and events == ["no_match reason=building_mismatch"]


def test_historical_name_is_skipped_before_current_price_on_later_page(caplog):
    caplog.set_level("INFO", logger="engine.market.public_data")
    pages = []

    def fetch(url, params):
        if not url.endswith("getBrHsprcInfo"):
            return responses()(url, params)
        pages.append(params["pageNo"])
        if params["pageNo"] == "1":
            return xml(dict(PRICE, bldNm="private-marker", stdDay="20250101"), count=2)
        return xml(PRICE, page=2, count=2)

    result = lookup(ADDRESS, DAY, fetch=fetch)
    assert pages == ["1", "2"] and result.public_price == 95_000_000
    assert "getBrHsprcInfo outcome=no_match" not in caplog.text


def test_missing_amount_does_not_hide_current_conflicting_name(caplog):
    result, events = run_lookup(caplog, PRICE, dict(PRICE, bldNm="private-marker", hsprc=""))
    assert result.public_price is None and events == ["no_match reason=building_mismatch"]
