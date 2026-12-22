"""국세청 호별 고시자료(공공데이터포털 3036455) 로컬 색인 및 조회."""

import argparse
import os
import re
import shutil
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from zipfile import ZipFile

if TYPE_CHECKING:
    from engine.market.address import Address

_HEADERS = ("상가건물번호", "상가종류코드", "고시일자", "법정동코드", "특수지코드", "번지", "호",
            "상가건물블록주소", "상가건물동주소", "건물층구분코드", "상가건물층주소",
            "상가건물호주소", "고시가격", "전용면적", "공유면적")
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _database(year: int) -> Path:
    configured = os.environ.get("JIPSA_NTS_DB")
    return Path(configured) if configured else Path.home() / ".local/share/jipsa" / f"nts_{year}.sqlite3"


@contextmanager
def _workbook(path: Path):
    """공개 원본 ZIP 안의 XLSX 한 개 또는 그 XLSX 자체를 연다."""
    with ZipFile(path) as archive:
        if "xl/workbook.xml" in archive.namelist():
            yield archive
            return
        files = [item for item in archive.infolist() if item.filename.lower().endswith(".xlsx")]
        if len(files) != 1:
            raise ValueError("국세청 XLSX 파일을 하나만 지정해야 합니다.")
        with tempfile.TemporaryFile() as tmp:
            with archive.open(files[0]) as stream:
                shutil.copyfileobj(stream, tmp)
            with ZipFile(tmp) as book:
                yield book


def _sheet(stream, strings: list[str]):
    # 2026 원본은 압축 해제 시 시트당 약 300 MB다. 처리한 행을 즉시 해제한다.
    row_tag, data_tag, dim_tag = (_NS + tag for tag in ("row", "sheetData", "dimension"))
    expected = rows = 0
    data = None
    for event, element in ET.iterparse(stream, events=("start", "end")):
        if event == "start":
            if element.tag == data_tag:
                data = element
            elif element.tag == dim_tag:
                bounds = re.fullmatch(r"A1:O([0-9]+)", element.get("ref", ""))
                if bounds:
                    expected = int(bounds[1])
            continue
        if element.tag != row_tag:
            continue
        rows += 1
        if data is None or element.get("r") != str(rows):
            raise ValueError("시트의 행 순서가 올바르지 않습니다.")
        fields = [""] * len(_HEADERS)
        for cell in element:
            index = ord(cell.attrib["r"][0]) - ord("A")
            if not 0 <= index < len(fields) or cell.attrib["r"][1:] != str(rows):
                raise ValueError("고시자료 열 구성이 달라졌습니다.")
            value = cell[0].text if len(cell) else ""
            if cell.get("t") == "s":
                value = strings[int(value)]
            fields[index] = (value or "").strip()
        data.clear()
        if rows == 1:
            if tuple(fields) != _HEADERS:
                raise ValueError("고시자료 열 구성이 달라졌습니다.")
        elif fields[1] == "오피스텔":
            yield fields
    if rows != expected or rows < 2:
        raise ValueError("시트 행 수가 맞지 않습니다.")


def _rows(book: ZipFile, year: int):
    shared = ET.fromstring(book.read("xl/sharedStrings.xml"))
    strings = ["".join(item.itertext()) for item in shared]
    del shared
    sheets = ET.fromstring(book.read("xl/workbook.xml")).findall(f"{_NS}sheets/{_NS}sheet")
    if not sheets:
        raise ValueError("고시자료 시트가 없습니다.")
    for number in range(1, len(sheets) + 1):
        with book.open(f"xl/worksheets/sheet{number}.xml") as stream:
            for row in _sheet(stream, strings):
                bld_id, _, day, adm, kind, bun, ji, name, dong, level, floor, ho, price, private, shared_area = row
                if Date.fromisoformat(day).year != year:
                    raise ValueError("선택한 연도와 고시일자가 다릅니다.")
                if level == "지상층":
                    yield (adm, kind, bun.zfill(4), ji.zfill(4), bld_id, name, dong, floor, ho,
                           day, price, private, shared_area)


def build_index(source: Path, year: int, *, path: Path | None = None) -> int:
    """전체 시트의 색인이 완료된 경우에만 기존 파일을 교체한다."""
    target = path or _database(year)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        pending = Path(work) / "building.sqlite3"
        with _workbook(source) as book, closing(sqlite3.connect(pending)) as db, db:
            db.execute("""CREATE TABLE units (
                adm TEXT, kind TEXT, bun TEXT, ji TEXT, bld_id TEXT, name TEXT, dong TEXT,
                floor TEXT, ho TEXT, day TEXT, price TEXT, private TEXT, shared TEXT)""")
            db.executemany("INSERT INTO units VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", _rows(book, year))
            count = db.total_changes
            if not count:
                raise ValueError("오피스텔 지상층 자료가 없습니다.")
            db.execute("CREATE INDEX lot ON units(adm,kind,bun,ji)")
        pending.replace(target)
    return count


@dataclass(frozen=True)
class Price:
    status: str = "missing"
    amount: int | None = None
    date: Date | None = None
    unit_price: int | None = None
    area_m2: Decimal | None = None


def _label(value: str, suffix: str) -> str:
    value = value.replace(" ", "").removesuffix(suffix)
    return re.sub(r"^제(?=[0-9])", "", value)


def _area(value: str) -> Decimal:
    # Excel에서 숫자로 저장된 면적에 붙은 부동소수점 오차만 제거한다.
    if not re.fullmatch(r"[0-9]{1,8}(?:[.][0-9]{1,18})?", value):
        raise ValueError
    area = Decimal(value)
    fixed = area.quantize(Decimal("0.0001"))
    if abs(area - fixed) > Decimal("0.000000001"):
        raise ValueError
    return fixed


def lookup(address: "Address", as_of: Date, *, area_m2: Decimal, building: str,
           floor: str = "", path: Path | None = None) -> Price:
    """건축HUB에서 확인한 지상 오피스텔 한 호의 해당 연도 기준시가만 반환한다."""
    target = path or _database(as_of.year)
    name = building.replace(" ", "")
    dong = _label(address.dong or "", "동")
    ho = _label(address.ho or "", "호")
    if not (ho and name and name != "-" and isinstance(area_m2, Decimal) and area_m2.is_finite()
            and area_m2 > 0 and re.fullmatch(r"[0-9]{10}", address.adm_cd)
            and re.fullmatch(r"[0-9]{1,4}", address.bun) and address.bun.strip("0")
            and re.fullmatch(r"[0-9]{1,4}", address.ji)):
        return Price()
    if any(v and v.replace(" ", "") != name for v in
           (address.building_name, getattr(address, "requested_building", ""))):
        return Price()
    unit_floor = getattr(address, "floor", None)
    if any(v and not re.fullmatch(r"0*[1-9][0-9]*", v) for v in (floor, unit_floor)):
        return Price()
    if unit_floor and floor and unit_floor.lstrip("0") != floor.lstrip("0"):
        return Price()
    floor = (floor or unit_floor or "").lstrip("0")
    lot = (address.adm_cd, "산" if address.mountain else "일반지번",
           address.bun.zfill(4), address.ji.zfill(4))
    try:
        if not target.is_file():
            return Price()
        with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""SELECT bld_id,name,dong,floor,ho,day,price,private,shared
                                 FROM units WHERE adm=? AND kind=? AND bun=? AND ji=?""", lot)
            matches = []
            for bld_id, block, wing, story, room, day, price, private, shared in rows:
                if _label(room, "호") != ho:
                    continue
                if not wing or (wing not in ("1(단일)", "-") and not dong):
                    continue
                code = "" if wing in ("1(단일)", "-") else _label(wing, "동")
                if code != dong or block.replace(" ", "") != name or not bld_id:
                    continue
                if not re.fullmatch(r"0*[1-9][0-9]*", story) or (floor and story.lstrip("0") != floor):
                    continue
                effective = Date.fromisoformat(day)
                if effective.year == as_of.year and effective <= as_of:
                    matches.append((effective, price, private, shared))
        if len(matches) != 1:
            return Price()
        effective, price, private, shared = matches[0]
        exclusive = _area(private)
        if exclusive <= 0 or not re.fullmatch(r"[1-9][0-9]{0,11}", price):
            raise ValueError
        if area_m2 != exclusive:
            return Price()
        total = exclusive + _area(shared)
        # API 금액은 원 단위 정수이므로 1원 미만의 소수는 버린다.
        return Price("checked", int(total * int(price)), effective, int(price), total)
    except OSError:
        return Price()
    except (sqlite3.Error, ValueError, ArithmeticError, TypeError, AttributeError):
        return Price("unreadable")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="국세청 오피스텔 기준시가 색인")
    parser.add_argument("source", type=Path)
    parser.add_argument("year", type=int)
    parser.add_argument("--db", type=Path)
    args = parser.parse_args()
    print(f"오피스텔 지상층 {build_index(args.source, args.year, path=args.db):,}행 색인 완료")
