"""개별주택가격 공식 XML 구조를 가상 필지·가격과 모의 HTTP 응답으로 검증한다."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest

from engine.market import gyeonggi, individual

DAY = date(2026, 11, 5)
LOT = SimpleNamespace(adm_cd="9999910100", mountain=False, bun="0007", ji="0002")
PNU = "9999910100100070002"
GG_LOT = SimpleNamespace(**dict(vars(LOT), adm_cd="4199910100"))
GG_PNU = "4199910100100070002"
AREAS = dict(total_area_m2=Decimal("211.55"), land_area_m2=Decimal("140"))
ROW = dict(pnu=PNU, ldCode=LOT.adm_cd, regstrSeCode="1", stdrYear="2026", stdrMt="01",
           bildRegstrEsntlNo="virtual-ledger", dongCode="00001", housePc="315000000.00",
           buldAllTotAr="211.550", buldCalcTotAr="211.55", ladRegstrAr="140.0", calcPlotAr="140",
           lastUpdtDt="2026-05-21")


@pytest.fixture(autouse=True)
def no_external_services(monkeypatch, tmp_path):
    monkeypatch.delenv("VWORLD_API_KEY", raising=False)
    monkeypatch.setattr(individual, "build_opener", lambda *_: pytest.fail("예상하지 않은 외부 요청"))
    monkeypatch.setattr(gyeonggi, "_database", lambda year: tmp_path / f"gg_{year}.sqlite3")


def xml(*rows):
    root = ET.Element("response")
    ET.SubElement(root, "numOfRows").text = "100"
    ET.SubElement(root, "pageNo").text = "1"
    ET.SubElement(root, "totalCount").text = str(len(rows))
    fields = ET.SubElement(root, "fields")
    for row in rows:
        field = ET.SubElement(fields, "field")
        for name, value in row.items():
            ET.SubElement(field, name).text = value
    return ET.tostring(root, encoding="utf-8")


def lookup(*rows, day=DAY, lot=LOT):
    return individual.lookup(lot, day, **AREAS, fetch=lambda *_: xml(*rows))


def test_same_house_updated_twice_uses_latest_available_update_regardless_of_order():
    revised = dict(ROW, lastUpdtDt="2026-11-05", housePc="315,000,000")
    price = lookup(revised, ROW)
    assert lookup(ROW, revised) == price
    assert (price.status, price.amount, price.standard, price.updated) == (
        "checked", 315_000_000, date(2026, 1, 1), DAY,
    )
    assert "브이월드" in price.source
    assert lookup(ROW, revised, day=date(2026, 5, 21)).updated == date(2026, 5, 21)
    assert lookup(ROW, revised, day=date(2026, 5, 20)) == individual.Price()


def test_latest_eligible_standard_month_and_no_fallback_for_partial_coverage():
    june = dict(ROW, stdrMt="06", housePc="317000000", lastUpdtDt="2026-09-17")
    assert lookup(ROW, june, day=date(2026, 9, 16)).amount == 315_000_000
    price = lookup(june, ROW, day=date(2026, 9, 17))
    assert (price.standard, price.amount) == (date(2026, 6, 1), 317_000_000)
    assert lookup(ROW, dict(june, calcPlotAr="139.99")) == individual.Price()
    assert lookup(dict(june, lastUpdtDt="2026-05-31")) == individual.Price()


@pytest.mark.parametrize("conflict", [
    {"pnu": "9999910100100070003"}, {"ldCode": "9999910101"}, {"regstrSeCode": "2"},
    {"stdrYear": "2025"}, {"buldAllTotAr": "211.54"}, {"buldCalcTotAr": "200"},
    {"ladRegstrAr": "140.1"}, {"calcPlotAr": "100"}, {"housePc": "315000001"},
    {"bildRegstrEsntlNo": "other-ledger"}, {"dongCode": "00002"},
])
def test_do_not_select_one_conflicting_record_or_sum_buildings(conflict):
    assert lookup(ROW, dict(ROW, lastUpdtDt="2026-11-05", **conflict)) == individual.Price()


@pytest.mark.parametrize("omitted", [
    {"bildRegstrEsntlNo"}, {"dongCode"}, {"bildRegstrEsntlNo", "dongCode"},
])
@pytest.mark.parametrize("blank", [True, False])
def test_multiple_updates_must_include_both_identifiers(omitted, blank):
    row = {k: v for k, v in ROW.items() if k not in omitted}
    if blank:
        row.update({name: " " for name in omitted})
    assert lookup(row, dict(row, lastUpdtDt="2026-11-05")) == individual.Price()


def test_mountain_bit_and_zero_subnumber_are_part_of_the_parcel():
    mountain = SimpleNamespace(**dict(vars(LOT), mountain=True, ji="0000"))
    assert individual.parcel(mountain) == "9999910100200070000"
    row = dict(ROW, pnu=individual.parcel(mountain), regstrSeCode="2")
    assert lookup(row, lot=mountain).status == "checked"
    assert lookup(dict(row, regstrSeCode="1"), lot=mountain) == individual.Price()
    assert lookup(row) == individual.Price()


@pytest.mark.parametrize("change", [
    {"adm_cd": "99999"}, {"mountain": "0"}, {"bun": "0000"}, {"bun": "7"}, {"ji": "00-2"},
])
def test_incomplete_parcel_never_sent(change):
    lot = SimpleNamespace(**{**vars(LOT), **change})
    result = individual.lookup(lot, DAY, **AREAS, fetch=lambda *_: pytest.fail())
    assert result == individual.Price("unreadable")


@pytest.mark.parametrize("change", [
    {"stdrMt": "1"}, {"stdrMt": "13"}, {"lastUpdtDt": "2026-02-29"},
    {"housePc": "0"}, {"housePc": "31,5000"}, {"housePc": "315000000.01"},
    {"buldAllTotAr": "NaN"}, {"calcPlotAr": "1.4e2"},
])
def test_bad_numbers_or_dates_discard_entire_selection(change):
    assert lookup(ROW, dict(ROW, **change)) == individual.Price("unreadable")


@pytest.mark.parametrize("payload", [
    b"<error/>", b"<response>", b"<!DOCTYPE response>" + xml(ROW), b" " * 1_000_001,
    xml(ROW).replace(b"<pageNo>1</pageNo>", b""),
    xml(ROW).replace(b"<pageNo>1", b"<pageNo>2"),
    xml(ROW).replace(b"<pageNo>", b"<pageNo>1</pageNo><pageNo>"),
    xml(ROW).replace(b"<numOfRows>100", b"<numOfRows>101"),
    xml(ROW).replace(b"<totalCount>1", b"<totalCount>2"),
    xml(ROW).replace(b"<totalCount>1", b"<totalCount>-1"),
    xml(ROW).replace(b"<fields>", b"<fields/><fields>"),
    xml(ROW).replace(b"<field>", b"<field><housePc>1</housePc>"),
    xml(ROW).replace(b"<fields>", b"<resultCode>00</resultCode>" * 2 + b"<fields>"),
    xml({k: v for k, v in ROW.items() if k != "lastUpdtDt"}),
])
def test_broken_xml_duplicate_fields_or_incomplete_page_are_unreadable(payload):
    result = individual.lookup(LOT, DAY, **AREAS, fetch=lambda *_: payload)
    assert result == individual.Price("unreadable")


@pytest.mark.parametrize("payload", [
    xml(), xml(ROW).replace(b"<totalCount>1", b"<totalCount>101"),
    b"<response><resultCode>30</resultCode></response>",
])
def test_no_rows_too_many_rows_or_auth_failure_are_missing(payload):
    assert individual.lookup(LOT, DAY, **AREAS, fetch=lambda *_: payload) == individual.Price()


def test_local_fallback_only_for_unkeyed_gyeonggi_and_no_duplicate_merging(monkeypatch):
    assert "경기" in individual.lookup(GG_LOT, DAY, **AREAS).source
    assert individual.lookup(GG_LOT, DAY, **AREAS).status == "missing"
    local = {k: v for k, v in ROW.items() if k not in ("ldCode", "regstrSeCode", "dongCode", "bildRegstrEsntlNo")}
    local.update(pnu=GG_PNU, lastUpdtDt="2026-09-17")
    records = [local]

    def fake_rows(pnu, day):
        assert (pnu, day) == (GG_PNU, DAY)
        return records

    monkeypatch.setattr(gyeonggi, "rows", fake_rows)
    assert individual.lookup(LOT, DAY, **AREAS) == individual.Price()
    result = individual.lookup(GG_LOT, DAY, **AREAS)
    assert (result.amount, result.updated) == (315_000_000, date(2026, 9, 17))
    assert "경기" in result.source
    records.append(dict(local))
    assert individual.lookup(GG_LOT, DAY, **AREAS).status == "missing"


def test_invalid_local_database_is_unreadable():
    gyeonggi._database(DAY.year).write_bytes(b"broken")
    result = individual.lookup(GG_LOT, DAY, **AREAS)
    assert result.status == "unreadable" and result.amount is None and "경기" in result.source


def test_dedicated_key_query_allowlist_and_no_secret_logging(monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "portal-marker")
    assert individual.lookup(LOT, DAY, **AREAS) == individual.Price()
    monkeypatch.setenv("VWORLD_API_KEY", "vworld-marker+/=")
    monkeypatch.setenv("VWORLD_DOMAIN", "example.invalid")
    with pytest.raises(OSError):
        individual._request("https://example.invalid/", {})

    def serve(url, timeout):
        parts = urlsplit(url)
        assert parts._replace(query="").geturl() == "https://api.vworld.kr/ned/data/getIndvdHousingPriceAttr"
        assert parse_qs(parts.query) == {
            "key": ["vworld-marker+/="], "domain": ["example.invalid"], "pnu": [GG_PNU],
            "stdrYear": ["2026"], "format": ["xml"], "pageNo": ["1"], "numOfRows": ["100"],
        }
        if not success:
            raise HTTPError(url, 403, "response-marker", {}, None)
        return BytesIO(xml(dict(ROW, pnu=GG_PNU, ldCode=GG_LOT.adm_cd)))

    monkeypatch.setattr(gyeonggi, "rows", lambda *_: pytest.fail("인증 오류를 다른 가격으로 덮지 않음"))
    monkeypatch.setattr(individual, "build_opener", lambda *_: SimpleNamespace(open=serve))
    success = True
    assert individual.lookup(GG_LOT, DAY, **AREAS).amount == 315_000_000
    success = False
    assert individual.lookup(GG_LOT, DAY, **AREAS) == individual.Price()
    assert "getIndvdHousingPriceAttr" in caplog.text
    assert not any(k in caplog.text for k in (
        GG_PNU, "portal-marker", "vworld-marker", "example.invalid", "response-marker", "https://",
    ))
