"""단독·다가구의 건물 전체 비교 매매. 일부 공개된 지번으로 대상 건물을 추정하지 않는다."""

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from engine.market.public_data import (
    _BASE, _UNAVAILABLE, _UNREADABLE, _Fetch, _Row, _area, _pages, _positive, _remote,
)

if TYPE_CHECKING:
    from engine.market.address import Address

URL = _BASE + "RTMSDataSvcSHTrade/getRTMSDataSvcSHTrade"
_LOG = logging.getLogger(__name__)
_WINDOWS = (3, 6, 12)
_TYPES = {"단독": "단독", "단독주택": "단독", "다가구": "다가구", "다가구주택": "다가구"}
_SOURCE = "국토교통부 단독·다가구 매매 실거래가(건물 전체 비교 참고)"


@dataclass(frozen=True)
class DetachedSales:
    status: str = "missing"
    price: int | None = None
    trade_count: int = 0
    latest_date: date | None = None
    source: str = _SOURCE
    months: int = 0


def _locality(address: "Address") -> str:
    # 읍·면에서 리를 확인하지 못한 경우 읍·면 전체로 넓히지 않는다.
    emd = address.emd_nm
    if not emd.endswith(("읍", "면")):
        return emd
    match = re.search(rf"(?:^|\s){re.escape(emd)}\s+([가-힣0-9]+리)\s", address.jibun_address)
    return f"{emd} {match[1]}" if match else ""


def _similar(value: str, target: Decimal) -> bool:
    # 내부 비교 범위는 면적별 ±10%로 둔다. 면적이 없으면 비교하지 않는다.
    return bool(value) and abs(_area(value) - target) * 10 <= target


def _trade(row: _Row, month: date, as_of: date, total: Decimal, land: Decimal) -> tuple[date, int] | None:
    # 국토부 주택 매매 공개 대상은 일체 거래다. 별도 지분 표시가 들어와도 사용하지 않는다.
    if (row.get("cdealType") or row.get("cdealDay") or row.get("shareDealingType")
            or "지분" in row.get("dealingGbn", "")):
        return None
    if (not _similar(row.get("totalFloorAr", ""), total)
            or not _similar(row.get("plottageAr", ""), land)):
        return None
    if not re.fullmatch(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}",
                        f"{row['dealYear']}-{row['dealMonth']}-{row['dealDay']}"):
        raise ValueError
    when = date(int(row["dealYear"]), int(row["dealMonth"]), int(row["dealDay"]))
    if when.replace(day=1) != month or when > as_of:
        return None
    if "cdealType" not in row and "cdealDay" not in row:
        raise ValueError
    return when, _positive(row["dealAmount"]) * 10_000


def lookup(address: "Address", as_of: date, *, house_type: str, total_area_m2: Decimal,
           land_area_m2: Decimal, fetch: _Fetch | None = None) -> DetachedSales:
    """대장에서 확인한 세부 주택유형과 연면적·대지면적을 받아 유사 건물의 참고 중앙값(원)을 구한다."""
    kind = _TYPES.get(house_type)
    locality = _locality(address)
    if (not kind or not locality or not re.fullmatch(r"[0-9]{10}", address.adm_cd)
            or any(not isinstance(a, Decimal) or not a.is_finite() or a <= 0
                   for a in (total_area_m2, land_area_m2))):
        return DetachedSales()
    if fetch is None:
        fetch = _remote()
    month = as_of.replace(day=1)
    deals = []
    try:
        for months in range(1, _WINDOWS[-1] + 1):
            params = {"LAWD_CD": address.adm_cd[:5], "DEAL_YMD": month.strftime("%Y%m")}
            for row in _pages(fetch, URL, params):
                if (row.get("sggCd") != params["LAWD_CD"] or row.get("umdNm") != locality
                        or (row.get("umdCd") and row["umdCd"] != address.adm_cd[5:])
                        or _TYPES.get(row.get("houseType")) != kind):
                    continue
                deal = _trade(row, month, as_of, total_area_m2, land_area_m2)
                if deal:
                    deals.append(deal)
            if months in _WINDOWS:
                if deals:
                    prices = sorted(price for _, price in deals)
                    n = len(prices)
                    midpoint = (prices[(n - 1) // 2] + prices[n // 2]) // 2
                    source = f"{_SOURCE} · {kind} 동일 법정동·연면적 및 대지면적 각각 ±10% · {months}개월 중앙값"
                    return DetachedSales("checked", midpoint, n, max(d for d, _ in deals), source, months)
                _LOG.info("market api=getRTMSDataSvcSHTrade months=%d outcome=no_match", months)
            month = (month - timedelta(days=1)).replace(day=1)
    except _UNAVAILABLE:
        return DetachedSales()
    except _UNREADABLE:
        return DetachedSales(status="unreadable")
    return DetachedSales(months=_WINDOWS[-1])
