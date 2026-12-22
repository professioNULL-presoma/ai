"""필지 전체 가격. 전용면적·토지만의 공시지가를 주택가격으로 사용하지 않는다."""

import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import build_opener

from engine.market.public_data import (
    _NoRedirect, _UNAVAILABLE, _UNREADABLE, _Fetch, _Row, _area, _positive,
)

URL = "https://api.vworld.kr/ned/data/getIndvdHousingPriceAttr"
_SOURCE = "국토교통부 브이월드 개별주택가격"
_GG = "경기부동산포털 개별주택가격"
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Price:
    status: str = "missing"
    amount: int | None = None
    standard: date | None = None
    source: str = _SOURCE
    updated: date | None = None


def parcel(address) -> str:
    """정규화한 법정동코드 10자리 + 일반/산 + 본번/부번 각 4자리."""
    code = address.adm_cd + ("2" if address.mountain else "1") + address.bun + address.ji
    if (not re.fullmatch(r"[0-9]{10}", address.adm_cd) or not isinstance(address.mountain, bool)
            or not re.fullmatch(r"[0-9]{4}", address.bun) or address.bun == "0000"
            or not re.fullmatch(r"[0-9]{4}", address.ji)):
        raise ValueError
    return code


def _request(url: str, params: _Row) -> bytes:
    key = os.environ.get("VWORLD_API_KEY", "").strip()
    if not key or url != URL:
        raise OSError
    domain = os.environ.get("VWORLD_DOMAIN", "127.0.0.1").strip()
    query = urlencode({**params, "key": key, "domain": domain})
    # 별도 인증 체계다. 공공데이터포털의 serviceKey는 공유하지 않는다.
    with build_opener(_NoRedirect).open(f"{url}?{query}", timeout=4) as response:
        return response.read(1_000_001)


def _rows(pnu: str, day: date, fetch: _Fetch) -> list[_Row]:
    # 단일 필지·기준연도 조회에 한정한다. 단일 페이지로 확인할 수 없으면 보류한다.
    data = fetch(URL, {"pnu": pnu, "stdrYear": str(day.year), "format": "xml",
                       "numOfRows": "100", "pageNo": "1"})
    if len(data) > 1_000_000 or b"<!DOCTYPE" in data.upper():
        raise ValueError
    root = ET.fromstring(data)
    if root.tag != "response" or len(root.findall("resultCode")) > 1:
        raise ValueError
    if root.findtext("resultCode") not in (None, "00", "000", "0000"):
        raise OSError
    if any(len(root.findall(tag)) != 1 for tag in ("pageNo", "numOfRows", "totalCount")):
        raise ValueError
    count = int(root.findtext("totalCount"))
    if count > 100:
        raise OSError
    if root.findtext("pageNo") != "1" or not 0 <= count <= int(root.findtext("numOfRows")) <= 100:
        raise ValueError
    items = root.findall("fields/field")
    if len(items) != count or len(root.findall("fields")) > 1:
        raise ValueError
    result = []
    for item in items:
        row = {c.tag: (c.text or "").strip() for c in item}
        if len(item) != len(row):
            raise ValueError
        result.append(row)
    return result


def _select(rows: list[_Row], pnu: str, day: date, total: Decimal, land: Decimal, source: str) -> Price:
    missing = Price(source=source)
    eligible = []
    for row in rows:
        if (row["pnu"] != pnu or row["stdrYear"] != str(day.year)
                or row.get("ldCode", pnu[:10]) != pnu[:10]
                or row.get("regstrSeCode", pnu[10]) != pnu[10]):
            return missing
        month = row["stdrMt"]
        if not re.fullmatch(r"[0-9]{2}", month):
            raise ValueError
        standard = date(day.year, int(month), 1)
        updated = date.fromisoformat(row["lastUpdtDt"])
        if standard <= updated <= day:
            eligible.append((standard, updated, row))
    if not eligible:
        return missing
    standard = max(s for s, _, _ in eligible)
    current = [(d, row) for s, d, row in eligible if s == standard]
    if len(current) > 1 and any(
        not r.get("bildRegstrEsntlNo") or not r.get("dongCode") for _, r in current
    ):
        return missing
    seen = set()
    latest = standard
    for updated, row in current:
        # 동일 필지의 주거용 부분만 산정했거나 다른 건물과 구분할 수 없는 경우 보류한다.
        if not (_area(row["buldAllTotAr"]) == _area(row["buldCalcTotAr"]) == total
                and _area(row["ladRegstrAr"]) == _area(row["calcPlotAr"]) == land):
            return missing
        amount = _positive(re.sub(r"\.0+$", "", row["housePc"]))
        seen.add((row.get("bildRegstrEsntlNo"), row.get("dongCode"), amount))
        latest = max(latest, updated)
    if len(seen) != 1:
        return missing
    return Price("checked", seen.pop()[2], standard, source, latest)


def lookup(address, as_of: date, *, total_area_m2: Decimal, land_area_m2: Decimal,
           fetch: _Fetch | None = None) -> Price:
    """통신 예외에 들어 있는 키나 응답 원문을 공개하지 않는다."""
    source = _SOURCE
    try:
        pnu = parcel(address)
        if fetch is None and not os.environ.get("VWORLD_API_KEY", "").strip() and pnu.startswith("41"):
            from engine.market.gyeonggi import rows as local_rows

            source = _GG
            rows = local_rows(pnu, as_of)
        else:
            rows = _rows(pnu, as_of, fetch or _request)
        return _select(rows, pnu, as_of, total_area_m2, land_area_m2, source)
    except _UNAVAILABLE:
        _LOG.info("market api=getIndvdHousingPriceAttr outcome=unavailable")
        return Price(source=source)
    except _UNREADABLE:
        _LOG.info("market api=getIndvdHousingPriceAttr outcome=invalid_response")
        return Price("unreadable", source=source)
