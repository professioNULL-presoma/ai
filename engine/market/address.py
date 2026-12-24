"""Juso 도로명·지번 검색. 동·호는 외부 검색어에서 제외하고 내부 매칭에만 사용한다."""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import urlencode

from app.config import Settings

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, repr=False)
class Address:
    adm_cd: str
    bun: str
    ji: str
    mountain: bool
    bd_mgt_sn: str
    road_address: str
    jibun_address: str
    dong: str | None
    ho: str | None
    si_nm: str
    sgg_nm: str
    emd_nm: str
    building_name: str
    requested_building: str = ""
    floor: str | None = None


@dataclass(frozen=True)
class Resolution:
    status: str
    reason: str
    address: Address | None = None


@dataclass(frozen=True, repr=False)
class _Query:
    base: str
    dong: str | None = None
    ho: str | None = None
    building: str = ""
    floor: str | None = None
    area: str = ""
    lot_note: str = ""


# 앞부분은 행정구역만 허용한다. 동·호가 도로명 앞에 있거나 '101동 301'이
# 지번처럼 보이는 입력을 Juso로 보낸 뒤 거르는 것은 늦다.
# 행정구역 앞에만 적용한다. 경기 광주시와 광주광역시는 구분한다.
_METRO = {short + suffix: full
          for short, full in {"서울": "서울특별시", "세종": "세종특별자치시",
                              **{n: n + "광역시" for n in "부산 대구 인천 광주 대전 울산".split()}}.items()
          for suffix in ("", "시")}
_PROVINCES = {
    "경기": "경기도", "강원": "강원특별자치도", "충북": "충청북도", "충남": "충청남도",
    "전북": "전북특별자치도", "전남": "전라남도", "경북": "경상북도", "경남": "경상남도",
    "제주": "제주특별자치도",
}
_CITIES = frozenset("""
    수원 성남 의정부 안양 부천 광명 평택 동두천 안산 고양 과천 구리 남양주 오산 시흥 군포 의왕 하남
    용인 파주 이천 안성 김포 화성 광주 양주 포천 여주 춘천 원주 강릉 동해 태백 속초 삼척 청주 충주 제천
    천안 공주 보령 아산 서산 논산 계룡 당진 전주 군산 익산 정읍 남원 김제 목포 여수 순천 나주 광양
    포항 경주 김천 안동 구미 영주 영천 상주 문경 경산 창원 진주 통영 사천 김해 밀양 거제 양산 제주 서귀포
""".split())
_REGION = r"[가-힣]+[시도군구읍면]"


def _expand_region(line: str) -> str:
    parts = line.split()
    if len(parts) < 3:
        return line
    first = parts[0]
    if first in ("광주", "광주시") and parts[1] not in {"동구", "서구", "남구", "북구", "광산구"}:
        # 상위 도 또는 광역시의 구가 없으면 두 도시 중 하나로 바꾸지 않는다.
        return ""
    if first in _METRO:
        parts[0] = _METRO[first]
    elif first in _PROVINCES or first in _PROVINCES.values():
        parts[0] = _PROVINCES.get(first, first)
        if parts[1] in _CITIES:
            parts[1] += "시"
    elif first in _CITIES:
        parts[0] += "시"
    return " ".join(parts)


_BASE = re.compile(
    rf"(?P<base>(?P<regions>(?:{_REGION} ){{0,5}}?)"
    r"(?:[가-힣0-9A-Za-z·.]+[로길]|[가-힣]+[동리읍면]|[가-힣]+(?: ?[0-9]+)?가) "
    r"(?:산 ?)?[0-9]{1,5}(?:-[0-9]{1,5})?)(?:번지)?(?=$|[ ,(])"
)
_UNIT = re.compile(
    r"(?:^|[ ,])(?:(?:제 *)?(?P<dong>[0-9]{1,5}|[A-Za-z가-힣]) *동 *)?"
    r"(?:(?:제 *)?(?P<floor>[0-9]{1,3}) *층 *)?(?:제 *)?(?P<ho>[0-9]{1,5}) *호$"
)
_LOT_NOTE = re.compile(
    r"\[ *(?P<lot>(?:[가-힣]+[동리]|[가-힣]+(?: ?[0-9]+)?가) "
    r"(?:산 ?)?[1-9][0-9]{0,3}(?:-[1-9][0-9]{0,3})?)(?:번지)? *\]$"
)
_BUILDING = re.compile(r"(?:[0-9]+(?:차|단지) *)?[가-힣A-Za-z](?:[가-힣A-Za-z0-9 .·-]*[가-힣A-Za-z0-9])?")


def _split(raw: str) -> _Query | None:
    if not isinstance(raw, str) or len(raw) > 200:
        return None
    line = " ".join(raw.split())
    # 끝의 [법정동 지번]은 검색어에서 제외하되 단일 응답의 지번과 반드시 대조한다.
    lot_note = ""
    if "[" in line or "]" in line:
        suffix = _LOT_NOTE.search(line)
        if not suffix or line.count("[") != 1 or line.count("]") != 1:
            return None
        lot_note = _compact(suffix["lot"])
        line = line[:suffix.start()].rstrip(" ,")
    line = _expand_region(line)
    match = _BASE.match(line)
    if not match or re.search(r"[0-9A-Za-z][동호층]", match["base"]):
        return None
    regions = match["regions"].split()
    if len(set(regions)) != len(regions):
        return None
    # '예시로 1가 12-4'에서 법정동 이름만 붙인다. 번지·층·호 숫자는 합치지 않는다.
    base = re.sub(r"(?<=[가-힣]) (?=[0-9]+가 )", "", match["base"])
    # 행정구역이 생략된 '가동 301'은 동·호 표기와 구분할 수 없다.
    if re.match(r"^(?:제)?[가-힣]동 ", base):
        return None
    tail = line[match.end():]
    # 도로명 뒤 '(법정동, 건물명)'의 건물명도 내부 대조에만 사용한다.
    note = re.search(r"\(([^()]*)\)", tail)
    building = ""
    area = ""
    if note:
        detail = note[1].strip()
        if not re.fullmatch(r"[가-힣A-Za-z .·,0-9-]+", detail) or re.search(r"[0-9A-Za-z]\s*[동호층]", detail):
            return None
        first, sep, label = detail.partition(",")
        if sep:
            if not first.strip().endswith(("동", "리", "가")) or "," in label or not label.strip():
                return None
            area = first.strip()
            building = label.strip()
        elif detail.endswith(("동", "리", "가")):
            area = detail
        else:
            building = detail
        tail = tail[:note.start()] + " " + tail[note.end():]
    tail = tail.strip(" ,")
    if not tail:
        return _Query(base, building=building, area=area, lot_note=lot_note)
    # '샘플빌 101동 301호'와 '101동301호' 모두 허용. 불명확한 숫자는 추측하지 않는다.
    unit = _UNIT.search(tail)
    if not unit or unit["dong"] == "제" or any(value and not value.strip("0") for value in unit.groups()):
        return None
    prefix = tail[:unit.start()].strip()
    # 하이픈은 건물명 내부에서만 허용한다. 'B- 301호', 'B 301호' 등은 해석하지 않는다.
    if prefix and (not _BUILDING.fullmatch(prefix)
                   or re.search(r"(?:^| )제?[A-Za-z]$|동$|지하|반지층|옥탑|층$|[0-9] *[동층호]", prefix)
                   or re.search(r"(?:^| )(?:제 *|[A-Za-z])?[0-9]+(?: |-|$)", prefix)):
        return None
    if prefix and building and _compact(prefix) != _compact(building):
        return None
    return _Query(base, unit["dong"], unit["ho"], prefix or building, unit["floor"], area, lot_note)


def local_unit(raw: str) -> tuple[str | None, str | None] | None:
    """외부 조회 장애 중에도 요청에 적힌 층·호를 원문 그대로 대조한다."""
    query = _split(raw)
    return (query.floor, query.ho) if query is not None else None


_EXTRA_LOTS = r"외 *[1-9][0-9]* *필지"
_REGISTRY_NOTE = re.compile(
    rf" *(?:(?P<lot>[가-힣0-9 .·]+[동리가읍면] (?:산 *)?[0-9]+(?:-[0-9]+)?(?:번지)?)"
    rf"(?: *{_EXTRA_LOTS})?|{_EXTRA_LOTS}) *\]"
)


def _registry_unit(raw: str) -> re.Match[str] | None:
    """검색 가능 여부와 별개로 명시된 동·층·호만 읽는다. 지번은 대조에 쓰지 않는다."""
    if not isinstance(raw, str) or len(raw) > 200:
        return None
    line, bracket, suffix = " ".join(raw.split()).partition("[")
    note = _REGISTRY_NOTE.fullmatch(suffix)
    if bracket and (not note or re.search(r"[0-9] *[층호]|(?:^| )제? *[0-9]+ *동", suffix)):
        return None
    # 주석 속 다른 호실 표기, 지하층, 마스킹된 상세 주소를 버리고 마지막 호수만 고르지 않는다.
    if (re.search(r"지하|반지층|옥탑|[*?○●□]", raw)
            or re.search(r"\([^()]*[0-9A-Za-z] *[동층호]|\( *제?[가-힣]동 *\)", line)):
        return None
    line = re.sub(r"\([가-힣A-Za-z .·,0-9-]+\)", " ", line).rstrip(" ,")
    unit = _UNIT.search(line)
    if not unit or unit["dong"] == "제" or any(v and not v.strip("0") for v in unit.groups()):
        return None
    prefix = line[:unit.start()].rstrip(" ,")
    if not prefix and not (note and note["lot"]):
        return None
    # 도로명 건물번호와 지번 외에 동·층·호 앞에 남은 별도 숫자나 B1 등은 추측하지 않는다.
    if (re.search(r"[0-9A-Za-z] *[동층호]|[층동-]$|[()\[\]]", prefix)
            or re.search(r"(?:^| )(?:제?[A-Za-z][0-9]*|제 *[0-9]+)$", prefix)
            or re.search(r"(?<![로길동리읍면가산]) [0-9]+$", prefix)):
        return None
    return unit


def registry_unit_issue(raw: str, document: dict) -> str | None:
    """입력과 표제부의 식별 정보만 대조한다. 소재지나 건물의 일치를 추정하지 않는다."""
    if document.get("status") == "missing":
        return None  # 미제출·다운로드 실패는 등기 모듈이 처리한다.
    if document.get("status") != "parsed":
        return "등기부를 읽지 못해 입력한 호수와 대조할 수 없습니다."
    unit = _registry_unit(raw)
    title = document.get("title") or {}
    if not unit:
        return "입력 주소에서 호수를 구분할 수 없습니다."
    if not title.get("unit"):
        return "등기부 표제부에서 호수를 확인할 수 없습니다."
    if unit["ho"] != title["unit"]:  # 0301호를 임의로 301호로 바꾸지 않는다.
        return "입력한 호수와 등기부 표제부의 호수가 다릅니다."
    floor = title.get("floor")
    if type(floor) is not int or not 1 <= floor <= 999:
        return "등기부 표제부에서 층을 확인할 수 없습니다."
    if unit["floor"] and unit["floor"] != str(floor):
        return "입력한 층과 등기부 표제부의 층이 다릅니다."
    # 표제부에 동이 없으면 층·호만 대조하고, 동은 사용자가 직접 확인하도록 안내한다.
    if title.get("dong") and unit["dong"] != title["dong"]:
        if unit["dong"]:
            return "입력한 동과 등기부 표제부의 동이 다릅니다."
        return "입력 주소와 등기부 표제부의 동을 대조할 수 없습니다."
    return None


class _NoKey(OSError):
    pass


class _ResponseError(OSError):
    def __init__(self, status: int):
        self.status = status


def _request(keyword: str) -> bytes:
    key = Settings().juso_confm_key.get_secret_value().strip()
    if not key:
        raise _NoKey
    # 키와 주소는 URL, 예외 메시지, 애플리케이션 로그에 남기지 않는다.
    payload = urlencode({
        "confmKey": key, "keyword": keyword, "resultType": "json",
        "currentPage": 1, "countPerPage": 2, "hstryYn": "N", "addInfoYn": "Y",
    })
    connection = HTTPSConnection("business.juso.go.kr", timeout=4)
    try:
        connection.request("POST", "/addrlink/addrLinkApi.do", payload,
                           {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
        response = connection.getresponse()
        if response.status != 200:
            raise _ResponseError(response.status)
        return response.read(128_001)
    finally:
        connection.close()


def _digits(row: dict, field: str, width: int, *, pad: bool = False) -> str:
    value = row[field]
    if not isinstance(value, str) or not re.fullmatch("[0-9]+", value):
        raise ValueError
    if pad:
        value = value.zfill(width)
    if len(value) != width or (not pad and not value.strip("0")):
        raise ValueError
    return value


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    """중복 응답 필드를 마지막 값으로 덮어쓰면 후보 수나 주소가 바뀔 수 있다."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _parse(row: dict, query: _Query) -> Resolution:
    road, jibun = row["roadAddrPart1"].strip(), row["jibunAddr"].strip()
    si, sgg, emd = (row[name].strip() for name in ("siNm", "sggNm", "emdNm"))
    if not all((road, jibun, si, emd)) or row["mtYn"] not in ("0", "1"):
        raise ValueError
    # 지번으로 검색해도 도로명 기본주소가 건물번호로 끝나야 한다.
    number = re.search(r"[로길]\s+(?:지하\s*)?([0-9]+)(?:-[0-9]+)?$", road)
    if not number or not number[1].strip("0") or re.search(r"[0-9A-Za-z]\s*[동층호]\s", road):
        raise ValueError
    building = (row.get("bdNm") or "").strip()
    # 숫자를 포함한 건물명은 동·호와 혼동할 수 있어 Juso의 건물명 확인이 필수다.
    if (query.building and (building or re.search(r"[0-9]", query.building))
            and _compact(building) != _compact(query.building)):
        return Resolution("missing", "mismatch")
    li = (row.get("liNm") or "").strip()
    if query.area and _compact(query.area) not in {_compact(emd), _compact(li)}:
        return Resolution("missing", "mismatch")
    bun = _digits(row, "lnbrMnnm", 4, pad=True)
    ji = _digits(row, "lnbrSlno", 4, pad=True)
    lot = ("산" if row["mtYn"] == "1" else "") + str(int(bun))
    if int(ji):
        lot += "-" + str(int(ji))
    if query.lot_note and query.lot_note != _compact((li or emd) + lot):
        return Resolution("missing", "mismatch")
    # 단일 후보여도 다른 행정구역 또는 보정된 번지로 연결하지 않는다.
    region = " ".join((si + " " + sgg).split())
    jibun_base = " ".join(filter(None, (region, emd, li, lot)))
    if (bun == "0000" or str(row.get("hstryYn", "0")) not in ("0", "N")
            or not " ".join(road.split()).startswith(region + " ")
            or _compact(jibun) not in {_compact(jibun_base), _compact(jibun_base + building)}):
        return Resolution("missing", "mismatch")
    key = _compact(query.base)
    if not any(_compact(" ".join(parts[i:])) == key
               for parts in (road.split(), jibun_base.split()) for i in range(len(parts))):
        return Resolution("missing", "mismatch")
    return Resolution("checked", "unique", Address(
        _digits(row, "admCd", 10), bun, ji, row["mtYn"] == "1", _digits(row, "bdMgtSn", 25),
        road, jibun, query.dong, query.ho, si, sgg, emd, building, query.building, query.floor,
    ))


def resolve(raw: str, *, fetch: Callable[[str], bytes] = _request) -> Resolution:
    """모호하거나 조회가 실패한 경우 주소와 후보 정보를 일절 돌려주지 않는다."""
    query = _split(raw)
    if not query:
        _LOG.info("market api=juso outcome=invalid_input")
        return Resolution("missing", "invalid_input")
    started = monotonic()
    try:
        result = _resolve(query, fetch)
        outcome = result.reason
    except _NoKey:
        result = Resolution("missing", "no_key")
        outcome = result.reason
    except (OSError, HTTPException) as error:
        result = Resolution("missing", "unavailable")
        outcome = "timeout" if isinstance(error, TimeoutError) else "network_error"
        if isinstance(error, _ResponseError):
            outcome = f"http_{error.status}"
    _LOG.info("market api=juso elapsed_ms=%d outcome=%s", round((monotonic() - started) * 1000), outcome)
    return result


def _resolve(query: _Query, fetch: Callable[[str], bytes]) -> Resolution:
    try:
        body = fetch(query.base)
        if len(body) > 128_000:
            raise ValueError
        results = json.loads(body, object_pairs_hook=_unique_fields)["results"]
        common = results["common"]
        if str(common["errorCode"]) != "0":
            return Resolution("missing", "service_error")
        count = str(common["totalCount"])
        if not re.fullmatch("[0-9]+", count):
            raise ValueError
        if int(count) != 1:
            return Resolution("missing", "multiple" if int(count) else "no_result")
        rows = results["juso"]
        if not isinstance(rows, list) or len(rows) != 1:
            raise ValueError
        return _parse(rows[0], query)
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return Resolution("unreadable", "invalid_response")
