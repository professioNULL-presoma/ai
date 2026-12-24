"""승인받은 비개인 표본의 공동주택가격 대조 전용. /check와 평가에는 연결하지 않는다."""

import asyncio
import json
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
    if (node.attrib or (node.text or "").strip()
            or any(c.attrib or c.tag not in tags or (c.tail or "").strip() for c in node)):
        raise ValueError


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read(text):
    if "<!DOCTYPE" in text.upper() or "\0" in text:
        raise ValueError
    # 확인된 축약형 0건만 별도로 허용한다. 가격은 XML에서만 읽는다.
    if text.lstrip().startswith("{"):
        data = json.loads(text, object_pairs_hook=_unique)
        if data == {"response": {"totalCount": "0", "resultCode": ""}}:
            return Candidate("no_rows")
        raise ValueError
    root = ET.fromstring(text)
    if root.tag == "ExceptionReport" or root.find("exception") is not None:
        return Candidate("service_error")
    # 한 페이지를 전부 읽어야 가격을 대조할 수 있다. 구조 밖의 행·오류를 무시하지 않는다.
    _check_children(root, {"resultCode", "resultMsg", "pageNo", "numOfRows", "totalCount", "fields"})
    if (root.tag != "response" or len(root) != len({c.tag for c in root})
            or any(len(c) for c in root if c.tag != "fields")):
        raise ValueError
    if {c.tag: c.text or "" for c in root} == {"totalCount": "0", "resultCode": ""}:
        return Candidate("no_rows")
    if root.findtext("resultCode") not in (None, "00", "000", "0000") or root.findtext("resultMsg"):
        return Candidate("service_error")
    for key in ("pageNo", "numOfRows", "totalCount"):
        if not re.fullmatch(r"[0-9]+", root.findtext(key) or ""):
            raise ValueError
    count = int(root.findtext("totalCount"))
    size = int(root.findtext("numOfRows"))
    if root.findtext("pageNo") != "1" or not 1 <= size <= 100:
        raise ValueError
    if count > size:
        return Candidate("incomplete_page")
    fields = root.find("fields")
    if fields is None or len(fields) != count:
        raise ValueError
    _check_children(fields, {"field"})
    if not count:
        return Candidate("no_rows")
    rows = []
    for field in fields:
        _check_children(field, _COLUMNS)
        if any(len(child) for child in field):
            raise ValueError
        rows.append(_unique([(child.tag, (child.text or "").strip()) for child in field]))
    return rows


def _number(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{1,5}", value)) and int(value) > 0


def _dong(value):
    if value is None or value == "":
        return ""
    match = re.fullmatch(r"([0-9]{1,5}|[A-Za-z가-힣])(?: *동)?", value)
    if not match or match[1] in ("동", "제") or not match[1].strip("0"):
        raise ValueError
    return match[1].upper()


def _building(name, address):
    # 같은 필지의 괄호 지번만 제거한다. 단지명에 포함된 동·차수는 보존한다.
    lot = ("산" if address.mountain else "") + str(int(address.bun))
    if int(address.ji):
        lot += "-" + str(int(address.ji))
    return "".join(name.split()).removesuffix(f"({lot})")


def _match(rows, params, address, area):
    identities, updates = set(), []
    standard = date(int(params["stdrYear"]), 1, 1)
    for row in rows:
        if not all(row[k] for k in ("pnu", "stdrYear", "floorNm", "hoNm", "aphusCode", "aphusNm")):
            raise ValueError
        if not _number(row["floorNm"]):
            raise ValueError
        if (any(row[k] != params[k] for k in ("pnu", "stdrYear", "hoNm"))
                or _dong(row["dongNm"]) != params.get("dongNm", "")
                or row.get("ldCode", params["pnu"][:10]) != params["pnu"][:10]
                or row.get("regstrSeCode", params["pnu"][10]) != params["pnu"][10]
                or (address.floor and row["floorNm"] != address.floor) or _area(row["prvuseAr"]) != area
                or _building(row["aphusNm"], address) != _building(address.building_name, address)):
            return Candidate("no_match")
        if not re.fullmatch(r"[0-9]{2}", row["stdrMt"]) or not 1 <= int(row["stdrMt"]) <= 12:
            raise ValueError
        if row["stdrMt"] != "01":
            return Candidate("outside_cutoff")
        # 일괄 갱신일은 공시일이 아니다. 연월만 제공되면 임의의 일자를 반환하지 않는다.
        stamp = row["lastUpdtDt"]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?", stamp):
            raise ValueError
        updated = date.fromisoformat(stamp + "-01" if len(stamp) == 7 else stamp)
        if updated < standard or row["pblntfPc"].startswith("0"):
            raise ValueError
        amount = _positive(re.sub(r"\.0{1,9}$", "", row["pblntfPc"]))
        identities.add((row["aphusCode"], row["floorNm"], amount))
        if len(stamp) == 10:
            updates.append(updated)
    if len(identities) != 1:
        return Candidate("conflict")
    _, _, amount = identities.pop()
    return Candidate("matched", amount, standard, max(updates, default=None))


async def lookup(address, as_of: date, *, area_m2: Decimal, deadline: float, batch=False) -> Candidate:
    """deadline은 호출자의 monotonic 절대 기한. 독립 일괄 검증만 더 길게 기다린다."""
    budget, per_try = (12.0, 8.0) if batch else (8.0, 4.0)
    if not isfinite(deadline):
        return Candidate("invalid_target")
    end = min(deadline, monotonic() + budget)
    try:
        pnu = parcel(address)
        dong = _dong(address.dong)
        # 정기 공시(1월 기준)만 사용한다. as_of는 호출자가 정한 조회 가능 마지막 날이다.
        year = as_of.year if as_of >= date(as_of.year, 4, 30) else as_of.year - 1
        if (year < 1 or not _number(address.ho)
                or (address.floor not in (None, "") and not _number(address.floor))
                or not _building(address.building_name, address) or _area(str(area_m2)) != area_m2):
            return Candidate("invalid_target")
    except (AttributeError, TypeError, ValueError):
        return Candidate("invalid_target")
    key = os.environ.get("VWORLD_API_KEY", "").strip()
    domain = os.environ.get("VWORLD_DOMAIN", "").strip()
    if not key or not domain:
        return Candidate("not_configured")
    params = dict(pnu=pnu, stdrYear=str(year), hoNm=address.ho,
                  format="xml", numOfRows="100", pageNo="1", key=key, domain=domain)
    if dong:
        params["dongNm"] = dong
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
                result = rows if isinstance(rows, Candidate) else _match(rows, params, address, area_m2)
                return result if monotonic() < end else Candidate("timeout")
            except (TimeoutError, httpx.TimeoutException):
                reason = "timeout"
            except (_Transient, httpx.ReadError, httpx.WriteError):
                reason = "transient_error"
            except (ET.ParseError, ValueError, LookupError, ArithmeticError, RecursionError, httpx.RemoteProtocolError):
                return Candidate("invalid_response")
            except (httpx.HTTPError, OSError):
                return Candidate("network_error")
            if attempt or end - monotonic() <= _BACKOFF:
                return Candidate(reason)
            await asyncio.sleep(_BACKOFF)
    finally:
        _PRIVATE.reset(token)
        _SLOTS.release()
