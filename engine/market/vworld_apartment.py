"""승인받은 비개인 표본의 공동주택가격 대조 전용. /check와 평가에는 연결하지 않는다."""

import asyncio
import logging
import os
import re
import xml.etree.ElementTree as ET
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import isfinite
from threading import BoundedSemaphore
from time import monotonic

import httpx

from engine.market.individual import parcel
from engine.market.public_data import _area, _positive

_URL = "https://api.vworld.kr/ned/data/getApartHousingPriceAttr"
_SLOTS = BoundedSemaphore(2)
_BACKOFF = 0.25
# HTTP/1.1 디버그 로그에는 요청 URL을 반사한 Location 헤더도 남는다. 이 요청에서만 숨긴다.
_PRIVATE = ContextVar("vworld_private", default=False)
logging.getLogger("httpcore.http11").addFilter(lambda record: not _PRIVATE.get())
_COLUMNS = set("""
    pnu ldCode ldCodeNm regstrSeCode regstrSeCodeNm mnnmSlno stdrYear stdrMt aphusCode
    aphusSeCode aphusSeCodeNm spclLandNm aphusNm dongNm floorNm hoNm prvuseAr pblntfPc lastUpdtDt
""".split())


@dataclass(frozen=True, repr=False)
class Candidate:
    reason: str
    amount: int | None = None
    standard: date | None = None
    updated: date | None = None

    @property
    def status(self):
        if self.amount is not None:
            return "checked"
        return "unreadable" if self.reason == "invalid_response" else "missing"


class _Transient(Exception):
    pass


async def _get(params, limit):
    # URL에 인증 정보가 있어 요청 URL을 로깅하는 Client와 자동 리다이렉트를 사용하지 않는다.
    timeout = httpx.Timeout(limit, connect=min(3.0, limit))
    request = httpx.Request("GET", _URL, params=params, headers={"Accept-Encoding": "identity"},
                            extensions={"timeout": timeout.as_dict()})
    async with httpx.AsyncHTTPTransport(trust_env=False, retries=0) as transport:
        response = await transport.handle_async_request(request)
        try:
            if response.status_code in (502, 503, 504):
                raise _Transient
            if response.status_code != 200:
                return Candidate("service_error")
            data = bytearray()
            async for chunk in response.aiter_raw():
                if len(data) + len(chunk) > 1_000_000:
                    raise ValueError
                data.extend(chunk)
            return data.decode("utf-8-sig")
        finally:
            await response.aclose()


def _check_children(node, tags):
    if (node.text or "").strip() or any(c.tag not in tags or (c.tail or "").strip() for c in node):
        raise ValueError


def _read(text):
    if "<!DOCTYPE" in text.upper() or "\0" in text:
        raise ValueError
    root = ET.fromstring(text)
    if root.tag == "ExceptionReport" or root.find("exception") is not None:
        return Candidate("service_error")
    # 한 페이지를 전부 읽어야 가격을 대조할 수 있다. 구조 밖의 행·오류를 무시하지 않는다.
    _check_children(root, {"resultCode", "resultMsg", "pageNo", "numOfRows", "totalCount", "fields"})
    if (root.tag != "response" or len(root) != len({c.tag for c in root})
            or any(len(c) for c in root if c.tag != "fields")):
        raise ValueError
    if root.findtext("resultCode") not in (None, "00", "000", "0000"):
        return Candidate("service_error")
    for key in ("pageNo", "numOfRows", "totalCount"):
        if len(root.findall(key)) != 1 or not re.fullmatch(r"[0-9]+", root.findtext(key) or ""):
            raise ValueError
    count = int(root.findtext("totalCount"))
    fields = root.find("fields")
    if fields is not None:
        _check_children(fields, {"field"})
    size = int(root.findtext("numOfRows"))
    if root.findtext("pageNo") != "1" or not 1 <= size <= 100:
        raise ValueError
    if count > size:
        return Candidate("incomplete_page")
    if len(root.findall("fields/field")) != count:
        raise ValueError
    if not count:
        return Candidate("no_rows")
    rows = []
    for field in fields:
        _check_children(field, _COLUMNS)
        row = {child.tag: (child.text or "").strip() for child in field}
        if len(field) != len(row) or any(len(child) for child in field):
            raise ValueError
        rows.append(row)
    return rows


def _match(rows, params, address, day, area):
    eligible = []
    for row in rows:
        if not all(row[k] for k in ("pnu", "stdrYear", "dongNm", "floorNm", "hoNm", "aphusCode", "aphusNm")):
            raise ValueError
        if (any(row[k] != params[k] for k in ("pnu", "stdrYear", "dongNm", "hoNm"))
                or row.get("ldCode", params["pnu"][:10]) != params["pnu"][:10]
                or row.get("regstrSeCode", params["pnu"][10]) != params["pnu"][10]
                or row["floorNm"] != address.floor or _area(row["prvuseAr"]) != area
                or row["aphusNm"] != address.building_name):
            return Candidate("no_match")
        if not re.fullmatch(r"[0-9]{2}", row["stdrMt"]) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row["lastUpdtDt"]):
            raise ValueError
        standard = date(day.year, int(row["stdrMt"]), 1)
        updated = date.fromisoformat(row["lastUpdtDt"])
        if row["pblntfPc"].startswith("0"):
            raise ValueError
        amount = _positive(re.sub(r"\.0{1,9}$", "", row["pblntfPc"]))
        if standard <= updated <= day:
            eligible.append((standard, updated, row["aphusCode"], amount))
    if not eligible:
        return Candidate("outside_cutoff")
    standard, updated, code, amount = max(eligible)
    if any(c != code or (s == standard and a != amount) for s, _, c, a in eligible):
        return Candidate("conflict")
    return Candidate("matched", amount, standard, updated)


async def lookup(address, as_of: date, *, area_m2: Decimal, deadline: float, batch=False) -> Candidate:
    """deadline은 호출자의 monotonic 절대 기한. 독립 일괄 검증만 더 길게 기다린다."""
    budget, per_try = (12.0, 8.0) if batch else (8.0, 4.0)
    if not isfinite(deadline):
        return Candidate("invalid_target")
    end = min(deadline, monotonic() + budget)
    try:
        pnu = parcel(address)
        if (not all(re.fullmatch(r"[0-9]{1,5}", s or "") and int(s) > 0
                    for s in (address.dong, address.floor, address.ho))
                or not address.building_name.strip() or _area(str(area_m2)) != area_m2):
            return Candidate("invalid_target")
    except (AttributeError, TypeError, ValueError):
        return Candidate("invalid_target")
    key = os.environ.get("VWORLD_API_KEY", "").strip()
    domain = os.environ.get("VWORLD_DOMAIN", "").strip()
    if not key or not domain:
        return Candidate("not_configured")
    params = dict(pnu=pnu, stdrYear=str(as_of.year), dongNm=address.dong, hoNm=address.ho,
                  format="xml", numOfRows="100", pageNo="1", key=key, domain=domain)
    if not _SLOTS.acquire(blocking=False):
        return Candidate("busy")
    token = _PRIVATE.set(True)
    try:
        for attempt in range(2):
            started = monotonic()
            remaining = end - started
            if remaining <= 0:
                return Candidate("timeout")
            limit = min(per_try, remaining)
            try:
                payload = await asyncio.wait_for(_get(params, limit), timeout=limit)
                if monotonic() >= started + limit:
                    raise TimeoutError
                rows = payload if isinstance(payload, Candidate) else _read(payload)
                result = rows if isinstance(rows, Candidate) else _match(rows, params, address, as_of, area_m2)
                return result if monotonic() < end else Candidate("timeout")
            except (TimeoutError, httpx.TimeoutException):
                reason = "timeout"
            except (_Transient, httpx.ReadError, httpx.WriteError):
                reason = "transient_error"
            except (ET.ParseError, ValueError, LookupError, ArithmeticError, httpx.RemoteProtocolError):
                return Candidate("invalid_response")
            except (httpx.HTTPError, OSError):
                return Candidate("network_error")
            if attempt or end - monotonic() <= _BACKOFF:
                return Candidate(reason)
            await asyncio.sleep(_BACKOFF)
    finally:
        _PRIVATE.reset(token)
        _SLOTS.release()
