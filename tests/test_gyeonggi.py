"""가상 필지로 개별주택가격 로컬 색인과 기준일을 확인한다."""

import csv
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest

from engine.market import gyeonggi as gg

SNAPSHOT = date(2026, 9, 17)
PNU = "4199910100100070002"
HEADER = ("토지고유번호", "토지소재지", "동일련번호", "공시년도", "기준월", "주택공시가격",
          "토지대장면적", "토지산정면적", "연면적", "주거용도면적")
HOUSE = (PNU, "가상시 가상동", "00001", "2026", "01", "310000000", "100.010", "100", "210.120", "200.100")


def replace(row, index, value):
    return (*row[:index], value, *row[index + 1:])


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(gg, "_database", lambda year: tmp_path / f"gg_{year}.sqlite3")
    return gg._database(2026)


def build(database, *rows, header=HEADER, expected=None):
    source = database.with_suffix(".csv")
    with source.open("w", newline="", encoding="cp949") as stream:
        csv.writer(stream).writerows((header, *rows))
    return gg.build_index(source, SNAPSHOT, len(rows) if expected is None else expected)


def test_current_year_only_snapshot_cutoff_and_exact_field_mapping(database):
    prior = replace(replace(HOUSE, 3, "2025"), 5, "0")
    mountain = replace(HOUSE, 0, PNU[:10] + "2" + PNU[11:])
    assert build(database, prior, mountain, HOUSE) == 2
    assert gg.rows(PNU, SNAPSHOT - timedelta(days=1)) == []
    assert gg.rows(PNU, date(2027, 1, 1)) == []
    assert gg.rows(PNU, SNAPSHOT) == [{
        "pnu": PNU, "stdrYear": "2026", "stdrMt": "01", "housePc": "310000000",
        "ladRegstrAr": "100.010", "calcPlotAr": "100", "buldAllTotAr": "210.120",
        "buldCalcTotAr": "200.100", "lastUpdtDt": "2026-09-17",
    }]
    assert gg.rows(mountain[0], date(2026, 12, 31))[0]["pnu"] == mountain[0]
    assert "가상동".encode() not in database.read_bytes()


def test_missing_database_other_regions_and_malformed_queries(database):
    assert gg.rows(PNU, SNAPSHOT) == []
    assert not database.exists()
    database.write_bytes(b"not sqlite")
    for code in ("", "11" + PNU[2:], PNU[:-1], PNU[:10] + "0" + PNU[11:], PNU + " "):
        assert gg.rows(code, SNAPSHOT) == []
    with pytest.raises(ValueError):
        gg.rows(PNU, SNAPSHOT)


def test_return_all_buildings_and_months_but_reject_duplicate_identity(database):
    second = replace(replace(HOUSE, 2, "00002"), 5, "330000000")
    revised = replace(HOUSE, 4, "06  ")
    assert build(database, second, revised, HOUSE) == 3
    before = gg.rows(PNU, SNAPSHOT)
    assert [(r["stdrMt"], r["housePc"]) for r in before] == [
        ("01", "310000000"), ("01", "330000000"), ("06", "310000000"),
    ]
    with pytest.raises(ValueError):
        build(database, HOUSE, replace(HOUSE, 5, "270000000"))
    assert gg.rows(PNU, SNAPSHOT) == before


@pytest.mark.parametrize("invalid", [
    HOUSE[:-1], (*HOUSE, "extra"), replace(HOUSE, 0, PNU[:-1]), replace(HOUSE, 0, "26" + PNU[2:]),
    replace(HOUSE, 1, " "), replace(HOUSE, 2, ""), replace(HOUSE, 3, "2026.0"), replace(HOUSE, 3, "2025"),
    replace(HOUSE, 4, "02"), replace(HOUSE, 5, "-10"), replace(HOUSE, 5, "0"), replace(HOUSE, 5, "1e8"),
    replace(HOUSE, 6, "NaN"), replace(HOUSE, 7, "0.0"), replace(HOUSE, 8, ""), replace(HOUSE, 9, "1,000"),
])
def test_invalid_source_cannot_install_partial_database(database, invalid):
    with pytest.raises(ValueError):
        build(database, invalid)
    assert not database.exists()


def test_bad_header_and_short_download_keep_last_complete_index(database):
    build(database, HOUSE)
    with pytest.raises(ValueError):
        build(database, HOUSE, header=replace(HEADER, 6, "토지산정면적"))
    with pytest.raises(ValueError):
        build(database, HOUSE, expected=2)
    assert gg.rows(PNU, SNAPSHOT)[0]["housePc"] == HOUSE[5]


def test_portal_final_blank_line_only_after_all_declared_records(database):
    assert build(database, HOUSE, (), expected=1) == 1
    with pytest.raises(ValueError):
        build(database, HOUSE, (), replace(HOUSE, 2, "00002"), expected=1)
    with pytest.raises(ValueError):
        build(database, HOUSE, (), expected=2)
    with pytest.raises(ValueError):
        build(database, HOUSE, (), (), expected=1)


@pytest.mark.parametrize("change", [
    "UPDATE snapshot SET day='2025-09-17'", "UPDATE snapshot SET day='20260917'",
    "DELETE FROM snapshot", "INSERT INTO snapshot SELECT * FROM snapshot",
    "DROP TABLE prices", "DELETE FROM prices", "UPDATE prices SET price='0'",
    "UPDATE prices SET total=NULL", "UPDATE prices SET month='12'",
])
def test_corrupt_index_raises_instead_of_substituting_a_price(database, change):
    build(database, HOUSE)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(change)
    with pytest.raises(ValueError):
        gg.rows(PNU, SNAPSHOT)
