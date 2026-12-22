"""경기데이터드림 개별주택가격 전체 CSV를 연도별로 색인해 필지 단위로 읽는다."""

import argparse
import csv
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path

_HEADERS = ("토지고유번호", "토지소재지", "동일련번호", "공시년도", "기준월", "주택공시가격",
            "토지대장면적", "토지산정면적", "연면적", "주거용도면적")
_FIELDS = ("pnu", "stdrYear", "stdrMt", "housePc", "ladRegstrAr", "calcPlotAr",
           "buldAllTotAr", "buldCalcTotAr", "lastUpdtDt")
_PNU = re.compile(r"41[0-9]{8}[12](?!0000)[0-9]{8}")
_AREA = re.compile(r"[0-9]{1,9}(?:[.][0-9]{1,6})?")


def _database(year: int) -> Path:
    return Path.home() / ".local/share/jipsa" / f"gg_{year}.sqlite3"


def _validate(record: tuple, snapshot: date) -> None:
    pnu, seq, month, price, *areas = record
    if (not all(isinstance(v, str) for v in record)
            or not _PNU.fullmatch(pnu) or not re.fullmatch(r"[0-9]{1,5}", seq)
            or month not in ("01", "06") or int(month) > snapshot.month
            or not re.fullmatch(r"[1-9][0-9]{0,13}", price)
            or any(not _AREA.fullmatch(v) or not v.strip("0.") for v in areas)):
        raise ValueError("경기도 개별주택가격 자료의 필지·기준월·가격·면적을 확인해야 합니다.")


def _records(source: Path, snapshot: date, expected_rows: int):
    # 원본 전체를 메모리에 올리지 않는다. 다른 연도는 행 구조와 연도만 확인한다.
    year = str(snapshot.year)
    with source.open(encoding="cp949", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if tuple(next(reader, ())) != _HEADERS:
            raise ValueError("개별주택가격 CSV의 열 구성이 다릅니다.")
        count = 0
        for count, row in enumerate(reader, 1):
            # 경기데이터드림 전체 CSV는 마지막 데이터 행 뒤에 빈 줄 한 개를 붙인다.
            if not row and count == expected_rows + 1 and next(reader, None) is None:
                return
            if (len(row) != len(_HEADERS) or len(row[3]) != 4
                    or not row[3].isascii() or not row[3].isdigit()):
                raise ValueError("CSV의 행 또는 공시년도가 올바르지 않습니다.")
            if row[3] != year:
                continue
            pnu, address, seq, _, month, price, *areas = row
            if not address.strip():
                raise ValueError("토지소재지가 누락됐습니다.")
            record = (pnu, seq, month.strip(), price, *areas)
            _validate(record, snapshot)
            yield record
        if count != expected_rows:
            raise ValueError("공식 전체 행 수와 CSV 행 수가 다릅니다.")


def build_index(source: Path, snapshot_date: date, expected_rows: int, *, path: Path | None = None) -> int:
    """포털의 데이터 기준일과 전체 행 수를 대조하고 완성된 색인만 교체한다."""
    target = path or _database(snapshot_date.year)
    if target.resolve() == source.resolve() or expected_rows <= 0:
        raise ValueError("색인 경로 또는 전체 행 수를 확인해야 합니다.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        pending = Path(work) / "gg.sqlite3"
        try:
            with closing(sqlite3.connect(pending)) as db, db:
                db.execute("""CREATE TABLE prices (
                    pnu TEXT, seq TEXT, month TEXT, price TEXT, land TEXT, plot TEXT, total TEXT, housing TEXT,
                    PRIMARY KEY(pnu, month, seq)) WITHOUT ROWID""")
                db.executemany("INSERT INTO prices VALUES (?,?,?,?,?,?,?,?)",
                               _records(source, snapshot_date, expected_rows))
                count = db.total_changes
                if not count:
                    raise ValueError("해당 공시년도의 행이 없습니다.")
                db.execute("CREATE TABLE snapshot (day TEXT, indexed INTEGER)")
                db.execute("INSERT INTO snapshot VALUES (?,?)", (snapshot_date.isoformat(), count))
        except (csv.Error, sqlite3.Error, UnicodeError) as exc:
            raise ValueError("CSV 형식 또는 같은 필지·월·동일련번호의 중복을 확인해야 합니다.") from exc
        pending.replace(target)
    return count


def rows(pnu: str, as_of: date) -> list[dict[str, str]]:
    """당해 연도 스냅샷에서만 조회하고 같은 필지의 여러 동을 임의로 합치지 않는다."""
    if not isinstance(pnu, str) or not _PNU.fullmatch(pnu):
        return []
    path = _database(as_of.year)
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            [(day, count)] = db.execute("SELECT day, indexed FROM snapshot LIMIT 2")
            snapshot = date.fromisoformat(day)
            if (day != snapshot.isoformat() or snapshot.year != as_of.year
                    or not isinstance(count, int) or count <= 0
                    or db.execute("SELECT count(*) FROM prices").fetchone()[0] != count):
                raise ValueError
            if as_of < snapshot:
                return []
            matches = db.execute("""SELECT pnu, seq, month, price, land, plot, total, housing
                                    FROM prices WHERE pnu=? ORDER BY month, seq""", (pnu,))
            result = []
            seen = set()
            for record in matches:
                _validate(record, snapshot)
                code, seq, month, price, *areas = record
                if code != pnu or (month, seq) in seen:
                    raise ValueError
                seen.add((month, seq))
                values = (code, str(snapshot.year), month, price, *areas, day)
                result.append(dict(zip(_FIELDS, values, strict=True)))
            return result
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise ValueError("경기도 개별주택가격 색인을 확인해야 합니다.") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="경기데이터드림 개별주택가격 CSV 색인")
    parser.add_argument("source", type=Path)
    parser.add_argument("snapshot_date", type=date.fromisoformat, help="포털 데이터 기준일자(YYYY-MM-DD)")
    parser.add_argument("expected_rows", type=int, help="헤더를 제외한 포털 전체 행 수")
    args = parser.parse_args()
    print(f"경기도 개별주택가격 {build_index(args.source, args.snapshot_date, args.expected_rows):,}행 색인 완료")
