"""브이월드 공동주택가격 조회와 호별 대조. 조회 기준일은 호출자가 정한다."""

import asyncio
import json
import logging
import os
import re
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


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read(text):
    # XML은 여러 행의 태그가 합쳐지거나 동명이 생략된다. JSON 배열의 경계를 보존한다.
    data = json.loads(text, object_pairs_hook=_unique, parse_float=Decimal)
    empty = {"totalCount": "0", "resultCode": ""}
    paged = {**empty, "pageNo": "1", "numOfRows": "100", "resultMsg": ""}
    if data in ({"response": empty}, {"response": paged}):
        return Candidate("no_rows")
    if not isinstance(data, dict) or set(data) != {"apartHousingPrices"}:
        raise ValueError
    page = data["apartHousingPrices"]
    keys = {"field", "totalCount", "pageNo", "numOfRows", "resultCode", "resultMsg"}
    if not isinstance(page, dict) or page.keys() - keys:
        raise ValueError
    if page.get("resultCode", "") not in ("", "00", "000", "0000") or page.get("resultMsg", "") != "":
        return Candidate("service_error")
    for key in ("pageNo", "numOfRows", "totalCount"):
        if not re.fullmatch(r"[1-9][0-9]*", str(page[key])):
            raise ValueError
    count, size = int(page["totalCount"]), int(page["numOfRows"])
    if str(page["pageNo"]) != "1" or size > 100:
        raise ValueError
    if count > size:
        return Candidate("incomplete_page")
    rows = page["field"]
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError
    for row in rows:
        if not isinstance(row, dict) or row.keys() - _COLUMNS:
            raise ValueError
        for key, value in row.items():
            if key in ("prvuseAr", "pblntfPc") and type(value) in (int, Decimal):
                row[key] = str(value)
            elif not isinstance(value, str) and not (value is None and key == "spclLandNm"):
                raise ValueError
    return rows


def _number(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{1,5}", value)) and int(value) > 0


def _dong(value, building):
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9A-Za-z가-힣 ]{1,50}", value):
        raise ValueError
    name = value.strip().removesuffix("동").rstrip().upper()
    # 같은 건물명 바로 뒤의 숫자만 별칭으로 인정한다. 다른 단지의 끝 번호는 쓰지 않는다.
    if _number(name):
        return name
    number = name.removeprefix(building.upper())
    if _number(number):
        return number
    if (not re.fullmatch(r"[0-9A-Za-z가-힣]+", name) or name.isdigit()
            or name in {"제", "동", "미상", "없음", "미확인", "NULL", "NONE"}):
        raise ValueError
    return name


def _building(name, address):
    # 같은 필지의 괄호 지번만 제거한다. 단지명에 포함된 동·차수는 보존한다.
    lot = ("산" if address.mountain else "") + str(int(address.bun))
    if int(address.ji):
        lot += "-" + str(int(address.ji))
    return "".join(name.split()).removesuffix(f"({lot})")


def _match(rows, params, address, area, building, dong, require_blank_dong):
    identities, updates = set(), []
    standard = date(int(params["stdrYear"]), 1, 1)
    for row in rows:
        if not all(row[k].strip() for k in ("pnu", "stdrYear", "floorNm", "hoNm", "aphusCode", "aphusNm")):
            raise ValueError
        if not _number(row["floorNm"]) or not _number(row["hoNm"]):
            raise ValueError
        if (row["pnu"] != params["pnu"] or row["stdrYear"] != params["stdrYear"]
                or row.get("ldCode", params["pnu"][:10]) != params["pnu"][:10]
                or row.get("regstrSeCode", params["pnu"][10]) != params["pnu"][10]):
            return Candidate("no_match")
        block = _dong(row["dongNm"], building)
        unit_area = _area(row["prvuseAr"])
        # 동이 없는 단일 건물은 호수로 조회한 응답 전체가 같은 호실을 가리켜야 한다.
        if require_blank_dong and block:
            return Candidate("no_match")
        if (row["hoNm"] != address.ho or abs(unit_area - area) >= Decimal("0.01")
                or (address.floor and row["floorNm"] != address.floor)):
            if require_blank_dong:
                return Candidate("no_match")
            continue
        if _building(row["aphusNm"], address) != building:
            return Candidate("no_match")
        if dong and block != dong:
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
        # 두 출처의 자릿수 차이만 허용한다. 응답끼리 면적이 다르면 같은 후보로 합치지 않는다.
        identities.add((row["aphusCode"], block, row["floorNm"], unit_area, amount))
        if len(stamp) == 10:
            updates.append(updated)
    if not identities:
        return Candidate("no_match")
    if len(identities) != 1:
        return Candidate("conflict")
    amount = identities.pop()[-1]
    return Candidate("matched", amount, standard, max(updates, default=None))


def regular_year(as_of: date) -> int:
    """1월 기준 정기 공시분에 적용하는 연도 경계. 갱신일과 구분한다."""
    return as_of.year if as_of >= date(as_of.year, 4, 30) else as_of.year - 1


async def lookup(address, as_of: date, *, area_m2: Decimal, deadline: float, batch=False,
                 require_blank_dong: bool = False) -> Candidate:
    """deadline은 호출자의 monotonic 절대 기한. batch는 요청 8초, 전체 12초 한도다."""
    budget, per_try = (12.0, 8.0) if batch else (8.0, 4.0)
    if not isfinite(deadline):
        return Candidate("invalid_target")
    end = min(deadline, monotonic() + budget)
    try:
        pnu = parcel(address)
        building = _building(address.building_name, address)
        dong = _dong(address.dong, building)
        # 정기 공시(1월 기준)만 사용한다. as_of는 호출자가 정한 조회 가능 마지막 날이다.
        year = regular_year(as_of)
        if (year < 1 or not _number(address.ho)
                or (address.floor not in (None, "") and not _number(address.floor))
                or not building or _area(str(area_m2)) != area_m2):
            return Candidate("invalid_target")
    except (AttributeError, TypeError, ValueError):
        return Candidate("invalid_target")
    key = os.environ.get("VWORLD_API_KEY", "").strip()
    domain = os.environ.get("VWORLD_DOMAIN", "").strip()
    if not key or not domain:
        return Candidate("not_configured")
    # 동 이름의 표기가 달라 누락되지 않도록 한 페이지를 모두 받아 로컬에서 대조한다.
    params = dict(pnu=pnu, stdrYear=str(year), hoNm=address.ho,
                  format="json", numOfRows="100", pageNo="1", key=key, domain=domain)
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
                result = (rows if isinstance(rows, Candidate) else
                          _match(rows, params, address, area_m2, building, dong, require_blank_dong))
                return result if monotonic() < end else Candidate("timeout")
            except (TimeoutError, httpx.TimeoutException):
                reason = "timeout"
            except (_Transient, httpx.ReadError, httpx.WriteError):
                reason = "transient_error"
            except (ValueError, LookupError, ArithmeticError, RecursionError, httpx.RemoteProtocolError):
                return Candidate("invalid_response")
            except (httpx.HTTPError, OSError):
                return Candidate("network_error")
            if attempt or end - monotonic() <= _BACKOFF:
                return Candidate(reason)
            await asyncio.sleep(_BACKOFF)
    finally:
        _PRIVATE.reset(token)
        _SLOTS.release()
