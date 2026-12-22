"""실제 고시자료와 같은 열을 가진 가상의 국세청 XLSX로 색인부터 검증한다."""

import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from engine.market.officetel import Price, build_index, lookup

DAY = date(2026, 5, 1)
ADDRESS = dict(adm_cd="9999910100", mountain=False, bun="0007", ji="0002",
               dong="101", ho="301", building_name="가상 빌", floor="3")
ROW = dict(상가건물번호="17", 상가종류코드="오피스텔", 고시일자="20260101",
           법정동코드="9999910100", 특수지코드="일반지번", 번지="0007", 호="0002",
           상가건물블록주소="가상빌", 상가건물동주소="제101동", 건물층구분코드="지상층",
           상가건물층주소="3", 상가건물호주소="301호", 고시가격="3000000",
           전용면적="30.199999999999999", 공유면적="10.11")
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _workbook(path, *sheets):
    data = BytesIO()
    with ZipFile(data, "w") as book:
        titles = ET.Element("workbook", xmlns=NS)
        names = ET.SubElement(titles, "sheets")
        shared = ET.Element("sst", xmlns=NS)
        for i, records in enumerate(sheets, 1):
            ET.SubElement(names, "sheet", name=str(i))
            root = ET.Element("worksheet", xmlns=NS)
            ET.SubElement(root, "dimension", ref=f"A1:O{len(records)+1}")
            body = ET.SubElement(root, "sheetData")
            for n, fields in enumerate([ROW.keys(), *(row.values() for row in records)], 1):
                row = ET.SubElement(body, "row", r=str(n))
                for j, text in enumerate(fields):
                    cell = ET.SubElement(row, "c", r=chr(65+j) + str(n))
                    if n == 1 or j < 12:
                        cell.set("t", "s")
                        ET.SubElement(ET.SubElement(shared, "si"), "t").text = text
                        text = str(len(shared)-1)
                    ET.SubElement(cell, "v").text = text
            book.writestr(f"xl/worksheets/sheet{i}.xml", ET.tostring(root))
        book.writestr("xl/sharedStrings.xml", ET.tostring(shared))
        book.writestr("xl/workbook.xml", ET.tostring(titles))
    with ZipFile(path, "w") as archive:
        archive.writestr("오피스텔.xlsx", data.getvalue())
        archive.writestr("기타.csv", "unused")


def _load(tmp_path, *records):
    source, db = tmp_path / "source.zip", tmp_path / "색인 자료.sqlite3"
    _workbook(source, [dict(ROW, 상가종류코드="상가"), dict(ROW, 건물층구분코드="지하층")], records)
    assert build_index(source, 2026, path=db) == len(records)
    return db


def _lookup(db, *, when=DAY, area="30.2", floor="3", **changes):
    return lookup(SimpleNamespace(**{**ADDRESS, **changes}), when, path=db,
                  building="가상빌", area_m2=Decimal(area), floor=floor)


def test_all_sheets_unit_price_times_private_and_shared_area(tmp_path, monkeypatch):
    db = _load(tmp_path, ROW, dict(ROW, 상가건물호주소="302호"))
    monkeypatch.setenv("JIPSA_NTS_DB", str(db))
    assert _lookup(None) == Price("checked", 120_930_000, date(2026, 1, 1), 3_000_000, Decimal("40.31"))


@pytest.mark.parametrize("change", [
    dict(when=date(2025, 12, 31)), dict(when=date(2027, 1, 1)), dict(adm_cd="9999910110"),
    dict(mountain=True), dict(bun="0008"), dict(ji="0000"), dict(dong=None), dict(dong="102"),
    dict(ho=None), dict(ho="1301"), dict(building_name="옆건물"), dict(requested_building="옆건물"),
    dict(floor="4"), dict(floor="0"), dict(area="30.2001"), dict(area="NaN"),
])
def test_wrong_lot_building_unit_area_or_year_is_missing(tmp_path, change):
    assert _lookup(_load(tmp_path, ROW), **change) == Price()


@pytest.mark.parametrize("wing", ["1(단일)", "-"])
def test_only_single_wing_can_omit_dong(tmp_path, wing):
    db = _load(tmp_path, dict(ROW, 상가건물동주소=wing))
    assert _lookup(db, dong=None).status == "checked"
    assert _lookup(db) == Price()


def test_blank_dong_does_not_prove_single_building(tmp_path):
    db = _load(tmp_path, dict(ROW, 상가건물동주소=""))
    assert _lookup(db, dong=None) == Price()


def test_unconfirmed_lot_and_zero_lot_are_not_regular_lots(tmp_path):
    assert _lookup(_load(tmp_path, dict(ROW, 특수지코드="가,확정예정지번"))) == Price()
    assert _lookup(_load(tmp_path, dict(ROW, 번지="0000")), bun="0000") == Price()


def test_conflicting_units_or_not_yet_effective(tmp_path):
    assert _lookup(_load(tmp_path, ROW, dict(ROW, 상가건물번호="18"))) == Price()
    assert _lookup(_load(tmp_path, dict(ROW, 고시일자="20260502"))) == Price()


@pytest.mark.parametrize("change", [dict(고시가격="0"), dict(고시가격="1e9"), dict(전용면적="NaN"),
                                    dict(공유면적=""), dict(공유면적="-2"), dict(공유면적="1.00008")])
def test_corrupt_record_is_unreadable(tmp_path, change):
    assert _lookup(_load(tmp_path, dict(ROW, **change))) == Price("unreadable")


def test_failed_update_preserves_existing_index(tmp_path):
    db = _load(tmp_path, ROW)
    source = tmp_path / "bad.zip"
    _workbook(source, [ROW], [dict(ROW, 고시일자="20250101")])
    with pytest.raises(ValueError):
        build_index(source, 2026, path=db)
    assert _lookup(db).amount == 120_930_000


def test_missing_file_is_not_created_and_broken_index_is_unreadable(tmp_path):
    db = tmp_path / "absent.sqlite3"
    assert _lookup(db) == Price()
    assert not db.exists()
    db.write_bytes(b"not an index")
    assert _lookup(db) == Price("unreadable")
