"""단독·다가구의 건물 전체 비교 매매. 일부 공개된 지번으로 대상 건물을 추정하지 않는다."""

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from engine.market.public_data import (
    _BASE, _UNAVAILABLE, _UNREADABLE, _Fetch, _area, _deal_date, _pages, _positive, _remote, _trade_windows,
)

if TYPE_CHECKING:
    from engine.market.address import Address

URL = _BASE + "RTMSDataSvcSHTrade/getRTMSDataSvcSHTrade"
_LOG = logging.getLogger(__name__)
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


def lookup(address: "Address", as_of: date, *, house_type: str, total_area_m2: Decimal,
           land_area_m2: Decimal, fetch: _Fetch | None = None, max_months: int | None = None) -> DetachedSales:
    """대장에서 확인한 세부 주택유형과 연면적·대지면적을 받아 유사 건물의 참고 중앙값(원)을 구한다."""
    windows = _trade_windows(max_months)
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
    uncertain = False
    try:
        for months in range(1, windows[-1] + 1):
            params = {"LAWD_CD": address.adm_cd[:5], "DEAL_YMD": month.strftime("%Y%m")}
            for row in _pages(fetch, URL, params):
                if row.get("cdealType") or row.get("cdealDay"):
                    continue
                if ((row.get("sggCd") and row["sggCd"] != params["LAWD_CD"])
                        or (row.get("umdNm") and row["umdNm"] != locality)):
                    continue
                when = _deal_date(row)
                if when is not None and when.replace(day=1) == month and when > as_of:
                    continue
                if not row.get("sggCd") or not row.get("umdNm"):
                    uncertain = True
                    continue
                if (row.get("umdCd") and row["umdCd"] != address.adm_cd[5:]) or not row.get("houseType"):
                    uncertain = True
                    continue
                if _TYPES.get(row["houseType"]) != kind:
                    continue
                # 국토부 주택 매매 공개 대상은 일체 거래다. 별도 지분 표시가 들어와도 사용하지 않는다.
                if row.get("shareDealingType") or "지분" in row.get("dealingGbn", ""):
                    continue
                if not row.get("totalFloorAr") or not row.get("plottageAr"):
                    uncertain = True
                    continue
                if (not _similar(row["totalFloorAr"], total_area_m2)
                        or not _similar(row["plottageAr"], land_area_m2)):
                    continue
                if when is None:
                    raise ValueError
                if when.replace(day=1) != month:
                    uncertain = True
                    continue
                if "cdealType" not in row and "cdealDay" not in row:
                    raise ValueError
                deals.append((when, _positive(row["dealAmount"]) * 10_000))
            if months in windows:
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
    # 최대 기간을 모두 대조해 0건을 확정한 경우만 참고 가격으로 연결한다.
    if uncertain:
        return DetachedSales()
    _LOG.info("market api=getRTMSDataSvcSHTrade outcome=confirmed_zero_trades")
    return DetachedSales(months=windows[-1])
