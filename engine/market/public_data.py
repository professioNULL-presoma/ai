"""대장에서 확인한 주택 유형에 따라 호별 가격과 건물 전체 가격을 분리한다."""

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from http.client import HTTPException
from itertools import chain
from statistics import median
from time import monotonic
from typing import TYPE_CHECKING
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode
from urllib.request import HTTPRedirectHandler, build_opener

from app.config import Settings

_LOG = logging.getLogger(__name__)

if TYPE_CHECKING:
    from engine.market.address import Address
    from engine.market.detached_sales import DetachedSales
    from engine.market.individual import Price

_BASE = "https://apis.data.go.kr/1613000/"
_HUB = _BASE + "BldRgstHubService/"
_SERVICE_ERRORS = {"01", "04", "05", "10", "12", "20", "22", "23", "29", "30", "31"}
_SALES = {
    "아파트": ("AptTradeDev", "aptNm"),
    "다세대주택": ("RHTrade2", "mhouseNm"),
    "연립주택": ("RHTrade2", "mhouseNm"),
    "오피스텔": ("OffiTrade", "offiNm"),
}
_Row = dict[str, str]
_Fetch = Callable[[str, _Row], bytes]


@dataclass(frozen=True, repr=False)
class WholeHouse:
    building_id: str
    total_area_m2: Decimal
    land_area_m2: Decimal
    sales: "DetachedSales"
    price: "Price"


@dataclass(frozen=True)
class Snapshot:
    building_status: str = "missing"
    building_use: str | None = None
    area_m2: Decimal | None = None
    violation: bool | None = None  # 전유공용면적에는 위반 여부를 확인할 근거가 없다.
    market_status: str = "missing"
    market_price: int | None = None
    market_date: date | None = None
    market_source: str = "국토교통부 매매 실거래가"
    trade_count: int = 0
    public_status: str = "missing"
    public_price: int | None = None
    public_date: date | None = None
    public_source: str = "건축HUB 공동주택가격(전유부)"
    whole_house: WholeHouse | None = None
    market_no_match: bool = False  # 설정한 최대 기간을 정상 대조하고 적합한 거래가 없을 때만 참
    market_months: int = 0  # 가격 또는 0건을 확정한 기간. 미확인이면 0
    vworld_reason: str | None = None  # 공동주택 보완 조회만 해당. 외부 응답 원문은 저장하지 않는다.


def _trade_windows(max_months: int | None) -> tuple[int, ...]:
    limit = Settings().market_max_months if max_months is None else max_months
    if type(limit) is not int or limit not in (12, 24):
        raise ValueError("매매 조회 기간 상한은 12 또는 24개월이어야 합니다.")
    return (3, 6, 12, 24) if limit == 24 else (3, 6, 12)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 인증키가 포함된 URL을 다른 대상으로 전달하지 않는다.


def _remote(*, budget: float = 8, timeout: float = 4) -> _Fetch:
    key = Settings().data_go_kr_service_key.get_secret_value().strip()
    deadline = monotonic() + budget
    opener = build_opener(_NoRedirect)
    allowed = {_HUB + "getBrExposPubuseAreaInfo", _HUB + "getBrHsprcInfo", _HUB + "getBrTitleInfo"}
    allowed.add(_BASE + "RTMSDataSvcSHTrade/getRTMSDataSvcSHTrade")
    allowed.update(_BASE + f"RTMSDataSvc{s}/getRTMSDataSvc{s}" for s, _ in _SALES.values())

    def fetch(url: str, params: _Row) -> bytes:
        if url not in allowed:
            raise OSError
        started = monotonic()
        outcome = "network_error"
        try:
            remaining = deadline - started
            if not key:
                outcome = "no_key"
                raise OSError
            if remaining <= 0:
                outcome = "budget_exhausted"
                raise TimeoutError
            query = urlencode({**params, "serviceKey": unquote(key)})
            with opener.open(f"{url}?{query}", timeout=min(remaining, timeout)) as response:
                data = response.read(4_000_001)
            if monotonic() > deadline:
                outcome = "budget_exhausted"
                raise TimeoutError
            if not data:
                outcome = "empty_response"
                raise OSError
            outcome = "received"
            return data
        except HTTPError as error:
            outcome = f"http_{error.code}"
            raise
        except (TimeoutError, URLError) as error:
            if outcome != "budget_exhausted" and isinstance(getattr(error, "reason", error), TimeoutError):
                outcome = "timeout"
            raise
        finally:
            _LOG.info("market api=%s elapsed_ms=%d outcome=%s", url.rsplit("/", 1)[-1],
                      round((monotonic() - started) * 1000), outcome)

    return fetch


def _pages(fetch: _Fetch, url: str, params: _Row) -> Iterator[_Row]:
    # 로깅에는 정해진 서비스명만 사용한다. HTTP 성공과 실제 데이터 유무는 구분한다.
    try:
        yield from _read_pages(fetch, url, params)
    except (ET.ParseError, ValueError, ArithmeticError, LookupError):
        _LOG.info("market api=%s outcome=invalid_response", url.rsplit("/", 1)[-1])
        raise


def _read_pages(fetch: _Fetch, url: str, params: _Row) -> Iterator[_Row]:
    """한 페이지씩 읽는다. 소비자는 끝까지 읽은 뒤에만 계산 결과를 확정한다."""
    hub = url.startswith(_HUB)
    requested = 100 if hub else 1000
    limit = 1000 if hub else 10
    seen = 0
    total = size = None
    for page in range(1, limit + 1):
        xml = fetch(url, {**params, "pageNo": str(page), "numOfRows": str(requested)})
        if len(xml) > 4_000_000 or b"<!DOCTYPE" in xml.upper():
            raise ValueError
        root = ET.fromstring(xml)
        # 모호한 페이지 정보나 중복된 결과 코드를 첫 값으로 임의 해석하지 않는다.
        for path in ("header", "header/resultCode", "body", "body/totalCount", "body/pageNo", "body/numOfRows"):
            if len(root.findall(path)) > 1:
                raise ValueError
        code = root.findtext("header/resultCode")
        if code is None and root.find("cmmMsgHeader") is None:
            raise ValueError
        if code not in {"00", "000", "0000"} or root.find("cmmMsgHeader") is not None:
            # HTTP 상태와 공공데이터포털의 XML 오류 코드는 별개다. 메시지나 원문은 남기지 않는다.
            codes = root.findall("header/resultCode") + root.findall("cmmMsgHeader/returnReasonCode")
            reason = (codes[0].text or "").strip() if len(codes) == 1 else None
            _LOG.info("market api=%s outcome=service_error reason=%s", url.rsplit("/", 1)[-1],
                      reason if reason in _SERVICE_ERRORS else "unknown")
            raise OSError
        count = int(root.findtext("body/totalCount", ""))
        if count < 0 or (total is not None and count != total):
            raise ValueError
        total = count
        if int(root.findtext("body/pageNo", "1")) != page:
            raise ValueError
        items = root.findall("body/items/item")
        if seen + len(items) > total or (not items and seen != total):
            raise ValueError
        if total == 0:
            _LOG.info("market api=%s outcome=no_rows", url.rsplit("/", 1)[-1])
            return
        reported = root.findtext("body/numOfRows")
        if reported is not None:
            width = int(reported)
            if not 1 <= width <= requested or (size is not None and width != size):
                raise ValueError
            size = width
        elif size is None:
            # 페이지당 행 수를 생략하는 응답은 첫 페이지에서 실제 폭을 확인한다.
            size = len(items)
        if size > requested or len(items) != min(size, total - seen):
            raise ValueError
        if total > (size or requested) * limit:
            raise OSError
        for item in items:
            row = {c.tag: (c.text or "").strip() for c in item}
            if len(row) != len(item):
                raise ValueError
            seen += 1
            if "rnum" in row and int(row["rnum"]) != seen:
                raise ValueError
            yield row
        if seen == total:
            return
    raise OSError


def _label(value: str, suffix: str) -> str:
    return re.sub(r"^제(?=[0-9])", "", value.replace(" ", "").removesuffix(suffix))


def _same_lot(row: _Row, lot: _Row) -> bool:
    return all(row.get(k) and row[k].zfill(len(v)) == v for k, v in lot.items())


def _name_matches(row: _Row, name: str) -> bool:
    reported = row.get("bldNm", "").replace(" ", "")
    return not name or not reported or reported == name.replace(" ", "")


def _no_unit(reason: str) -> None:
    # 행별로 기록하지 않는다. 요청·응답의 값 대신 대조가 중단된 단계만 남긴다.
    _LOG.info("market api=getBrExposPubuseAreaInfo outcome=no_unique_unit reason=%s", reason)


def _unit(rows: Iterable[_Row], lot: _Row, address: "Address") -> _Row | None:
    # 동을 생략한 경우 같은 필지에 별도 동 표기가 섞이면 하나로 단정하지 않는다.
    match = None
    labels = set()
    same_lot = same_dong = False
    for row in rows:
        if not _same_lot(row, lot):
            continue
        same_lot = True
        if (row.get("exposPubuseGbCd") != "1"
                or row.get("regstrKindCd") != "4" or row.get("mainAtchGbCd") != "0"
                or row.get("regstrGbCd", "2") != "2"):
            continue
        dong = row.get("dongNm", "").replace(" ", "")
        labels.add(dong)
        if address.dong and _label(dong, "동") != address.dong:
            continue
        same_dong = True
        if _label(row.get("hoNm", ""), "호") != address.ho:
            continue
        if match is not None:
            if not address.dong and len(labels) > 1:
                return _no_unit("ambiguous_dong")
            return _no_unit("duplicate_unit")
        match = row
    if not match:
        if not same_lot:
            return _no_unit("lot_mismatch")
        if not labels:
            return _no_unit("ineligible_unit")
        return _no_unit("ho_mismatch" if same_dong else "dong_mismatch")
    if not address.dong and len(labels) != 1:
        return _no_unit("ambiguous_dong")
    unit = match
    if not _name_matches(unit, address.building_name):
        return _no_unit("building_mismatch")
    requested = getattr(address, "requested_building", "").replace(" ", "")
    requested_floor = getattr(address, "floor", None)
    if requested_floor:
        floor = unit.get("flrNo", "")
        if (not re.fullmatch(r"[0-9]+", floor) or int(floor) != int(requested_floor)
                or int(floor) == 0 or unit.get("flrGbCdNm") not in (None, "", "지상")):
            return _no_unit("floor_mismatch")
    road = _road(getattr(address, "road_address", ""))
    hub_road = _road(unit.get("newPlatPlc", ""))
    if road and hub_road and road != hub_road:
        return _no_unit("road_mismatch")
    if not address.dong and unit.get("dongNm"):
        # 일부 대장은 동 칸에 건물명 전체를 넣는다. 별도 동번호는 추정하지 않는다.
        if (not requested or requested != unit["dongNm"].replace(" ", "")
                or re.fullmatch(r"(?:주건축물)?제?[0-9A-Za-z가-힣]동|(?:주건축물)?제?[0-9]+동?", requested)
                or not road or road != hub_road or not requested_floor
                or unit.get("flrGbCdNm") != "지상"
                or any(v and v.replace(" ", "") != requested
                       for v in (address.building_name, unit.get("bldNm")))):
            return _no_unit("unverified_dong")
        if not unit.get("bldNm"):
            unit = dict(unit, bldNm=unit["dongNm"])
    name = address.building_name or unit.get("bldNm", "")
    if requested and requested != name.replace(" ", ""):
        # 다세대의 두 건물명이 모두 비었을 때만 표제부에서 입력한 이름을 재확인한다.
        if name or unit.get("mainPurpsCdNm") != "다세대주택":
            return _no_unit("requested_building_mismatch")
    return unit


def _road(value: str) -> str:
    """끝에 붙은 참고항목만 제외한다. 괄호 뒤의 다른 건물번호를 버리지 않는다."""
    return re.sub(r"\s+", "", re.sub(r"\([^()]*\)\s*$", "", value))


def _area(value: str) -> Decimal:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError
    area = Decimal(value)
    if area <= 0:
        raise ValueError
    return area


def _positive(value: str) -> int:
    if not re.fullmatch(r"[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+", value):
        raise ValueError
    amount = int(value.replace(",", ""))
    if amount <= 0:
        raise ValueError
    return amount


def _hub_date(value: str) -> date:
    # ISO 주차 형식은 건축HUB의 연월일로 해석하지 않는다.
    if not re.fullmatch(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def _no_price(result: Snapshot, reason: str) -> Snapshot:
    _LOG.info("market api=getBrHsprcInfo outcome=no_match reason=%s", reason)
    return result


def _public(rows: Iterable[_Row], lot: _Row, unit: _Row, day: date, result: Snapshot,
            name: str, road: str) -> Snapshot:
    prices = set()
    rejected = set()
    for row in rows:
        if not _same_lot(row, lot):
            rejected.add("lot_mismatch")
            continue
        if row.get("regstrKindCd") != "4":
            rejected.add("wrong_register")
            continue
        if row.get("mgmBldrgstPk") != unit["mgmBldrgstPk"]:
            rejected.add("unit_id_mismatch")
            continue
        try:
            standard = _hub_date(row["stdDay"]) if row.get("stdDay") else None
            if standard and standard.year != day.year:
                rejected.add("year_mismatch")
                continue
            if (standard and standard > day) or (row.get("crtnDay") and _hub_date(row["crtnDay"]) > day):
                rejected.add("future_date")
                continue
            # 이전 연도의 옛 건물명으로 올해 가격을 기각하지 않는다.
            if not _name_matches(row, name):
                return _no_price(result, "building_mismatch")
            if any(row.get(k) and _label(row[k], s) != _label(unit.get(k, ""), s)
                   for k, s in (("dongNm", "동"), ("hoNm", "호"))):
                rejected.add("unit_label_mismatch")
                continue
            if standard is None or not row.get("hsprc"):
                rejected.add("missing_price_fields")
                continue
            price_road = _road(row.get("newPlatPlc", ""))
            if road and price_road and road != price_road:
                return _no_price(result, "road_mismatch")
            # NUMBER(30,9)의 0 소수부만 제거한다. 원 미만이 있으면 반올림하지 않는다.
            price = re.sub(r"\.0{1,9}$", "", row["hsprc"])
            prices.add((standard, _positive(price)))
        except ValueError:
            _LOG.info("market api=getBrHsprcInfo outcome=invalid_response reason=invalid_price")
            raise
    if not prices:
        # 여러 페이지에 걸쳐 가장 멀리 대조한 단계 한 개만 기록한다.
        for reason in ("missing_price_fields", "unit_label_mismatch", "future_date", "year_mismatch",
                       "unit_id_mismatch", "wrong_register", "lot_mismatch"):
            if reason in rejected:
                return _no_price(result, reason)
        return result  # 정상 0행은 _read_pages가 no_rows를 기록했다.
    latest, won = max(prices)
    if sum(d == latest for d, _ in prices) != 1:
        return _no_price(result, "ambiguous_price")
    return replace(result, public_price=won, public_date=latest, public_status="checked")


def _single_title(rows: Iterable[_Row], lot: _Row, unit: _Row, road: str, day: date) -> _Row | None:
    """한 필지 전체를 확인해 해당 전유부와 연결할 수 있는 주건축물 한 동만 허용한다."""
    title = None
    for row in rows:
        if not _same_lot(row, lot):
            return None
        if row.get("mainAtchGbCd") == "1":
            continue
        if row.get("mainAtchGbCd") != "0" or title is not None:
            return None
        title = row
    if (not title or not title.get("mgmBldrgstPk") or title.get("regstrKindCd") != "3"
            or title.get("regstrGbCd") != "2" or not road or _road(title.get("newPlatPlc", "")) != road
            or _label(title.get("dongNm", ""), "동") != _label(unit.get("dongNm", ""), "동")):
        return None
    if title.get("useAprDay") and _hub_date(title["useAprDay"]) > day:
        return None
    return title


def _deal_date(row: _Row) -> date | None:
    # 기준일 이후 거래는 면적·가격의 누락 여부까지 포함해 비교에 영향을 주지 않는다.
    raw = f"{row.get('dealYear', '')}-{row.get('dealMonth', '')}-{row.get('dealDay', '')}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}", raw):
        return None
    try:
        return date(int(row["dealYear"]), int(row["dealMonth"]), int(row["dealDay"]))
    except ValueError:
        return None


@dataclass(frozen=True)
class _Trade:
    when: date
    area: Fraction
    amount: str
    identity: str
    cancellation_known: bool


def _summarize(result: Snapshot, months: int, target: Fraction, selected: list[_Trade]) -> Snapshot:
    # 면적 우선순위로 채택한 표본끼리만 건물 식별자와 해제 여부를 확인한다.
    if len({trade.identity for trade in selected if trade.identity}) > 1:
        _LOG.info("market api=trade outcome=ambiguous_names")
        return result
    if not all(trade.cancellation_known for trade in selected):
        raise ValueError
    # 만원에서 원으로 바꾸고, 면적이 다르면 각 거래의 ㎡당 단가에 대상 전용면적을 곱한다.
    # 중앙값을 낸 뒤에만 1원 미만을 버린다. 짝수 건의 평균에도 부동소수점을 거치지 않는다.
    amounts = (_positive(trade.amount) * 10_000 * target / trade.area for trade in selected)
    basis = "동일 전용면적" if selected[0].area == target else "전용면적 ±10% ㎡당 환산"
    return replace(
        result, market_status="checked", market_price=int(median(amounts)), market_months=months,
        market_date=max(trade.when for trade in selected), trade_count=len(selected),
        market_source=f"{result.market_source}({months}개월 · {basis} 중앙값)",
    )


def _trades(fetch: _Fetch, address: "Address", day: date, use: str, result: Snapshot,
            building: str, *, windows: tuple[int, ...], approved: date | None = None) -> Snapshot:
    service, name = _SALES[use]
    url = _BASE + f"RTMSDataSvc{service}/getRTMSDataSvc{service}"
    jibun = ("산" if address.mountain else "") + str(int(address.bun))
    if int(address.ji):
        jibun += f"-{int(address.ji)}"
    building = building.replace(" ", "")
    # 이름 없는 단일 주건축물은 사용승인연도를 추가로 대조한다.
    if not building and (use != "다세대주택" or approved is None):
        return result
    if not result.area_m2:
        return result
    target = Fraction(result.area_m2)
    exact: list[_Trade] = []
    nearby: list[_Trade] = []
    uncertain = False
    unconfirmed_type = False
    month = day.replace(day=1)
    for months in range(1, windows[-1] + 1):
        params = {"LAWD_CD": address.adm_cd[:5], "DEAL_YMD": month.strftime("%Y%m")}
        for row in _pages(fetch, url, params):
            if row.get("cdealType") or row.get("cdealDay"):
                continue
            if ((row.get("sggCd") and row["sggCd"] != params["LAWD_CD"])
                    or (row.get("umdNm") and row["umdNm"] != address.emd_nm)
                    or (row.get("jibun") and row["jibun"].replace(" ", "") != jibun)):
                continue
            when = _deal_date(row)
            if when is not None and when.replace(day=1) == month and when > day:
                continue
            # 대상 필지일 수 있는 행을 대조하지 못했다면 정상 0건으로 확정할 수 없다.
            if not all(row.get(k) for k in ("sggCd", "umdNm", "jibun")):
                uncertain = True
                continue
            if row.get("umdCd") and row["umdCd"] != address.adm_cd[5:]:
                uncertain = True
                continue
            # 아파트 상세 응답의 별도 본·부번도 지번과 일치해야 한다. 0000은 부번 0이다.
            if use == "아파트" and any(
                row.get(key) and (not re.fullmatch(r"[0-9]{1,4}", row[key]) or int(row[key]) != int(expected))
                for key, expected in (("bonbun", address.bun), ("bubun", address.ji))
            ):
                uncertain = True
                continue
            if row.get("aptDong") and _label(row["aptDong"], "동") != address.dong:
                if not address.dong:
                    uncertain = True
                continue
            # 연립·다세대는 같은 API에 실리므로 응답의 주택유형까지 대조한다.
            kind = row.get("houseType")
            if service == "RHTrade2" and kind not in ("연립주택", "다세대주택", "연립", "다세대"):
                uncertain = True
                unconfirmed_type = True
                continue
            if kind and kind not in (use, use.removesuffix("주택")):
                continue
            trade_name = row.get(name, "").replace(" ", "")
            if building:
                if not trade_name:
                    uncertain = True
                    continue
                if trade_name != building:
                    continue
            elif row.get("buildYear") != str(approved.year):
                if not re.fullmatch(r"[0-9]{4}", row.get("buildYear", "")):
                    uncertain = True
                continue
            area = Fraction(_area(row["excluUseAr"]))
            if abs(area - target) * 10 > target:
                continue
            if when is None:
                raise ValueError
            if when.replace(day=1) != month:
                uncertain = True
                continue
            if approved and when < approved:
                continue
            identity = row.get("aptSeq", "") if use == "아파트" else trade_name
            candidates = exact if area == target else nearby
            candidates.append(_Trade(when, area, row.get("dealAmount", ""), identity,
                                     "cdealType" in row or "cdealDay" in row))
        # 한 단계의 모든 월·페이지가 성공해야 확정하고, 다음 단계에서는 아직 조회하지 않은 월만 읽는다.
        if months in windows:
            if exact or nearby:
                return _summarize(result, months, target, exact or nearby)
            _LOG.info("market api=%s months=%d outcome=no_match", service, months)
        month = (month - timedelta(days=1)).replace(day=1)
    if uncertain:
        if unconfirmed_type:
            _LOG.info("market api=getRTMSDataSvcRHTrade2 outcome=unconfirmed_house_type")
        return result
    _LOG.info("market api=getRTMSDataSvc%s outcome=confirmed_zero_trades", service)
    return replace(result, market_no_match=True, market_months=windows[-1],
                   market_source=f"{result.market_source}({windows[-1]}개월 · 전용면적 ±10% 내 비교 거래 0건)")


_UNAVAILABLE = (OSError, HTTPException)
_UNREADABLE = (ET.ParseError, ValueError, ArithmeticError, LookupError)


def _house_type(title: _Row) -> str | None:
    if title.get("mainPurpsCdNm") != "단독주택":
        return None
    detail = re.sub(r"\s+", "", title.get("etcPurps", ""))
    families = title.get("fmlyCnt", "")
    multi = re.fullmatch(r"(?:단독주택\(다가구(?:주택)?\)|다가구(?:주택)?)(?:\(([0-9]+)가구\))?", detail)
    if multi:
        if not re.fullmatch(r"[1-9][0-9]*", families) or (multi[1] and multi[1] != families):
            return None
        return "다가구주택"
    if detail in {"단독주택", "단독주택(단독주택)", "주택", "농가주택"} and families == "1":
        return "단독주택"
    return None


def _house(address: "Address", day: date, lot: _Row, fetch: _Fetch, price_fetch: _Fetch | None,
           *, max_months: int) -> Snapshot:
    from engine.market import detached_sales, individual

    # 일반건축물대장(1/2)은 전유부와 달리 건물 한 동에 대한 자료다.
    road = _road(getattr(address, "road_address", ""))
    if not road:
        return Snapshot()
    rows = _pages(fetch, _HUB + "getBrTitleInfo", lot)
    title = next(rows, None)
    if (not title or next(rows, None) is not None or not _same_lot(title, lot)
            or title.get("regstrGbCd") != "1" or title.get("regstrKindCd") != "2"
            or title.get("mainAtchGbCd") != "0" or not title.get("mgmBldrgstPk")
            or title.get("bylotCnt") != "0" or title.get("atchBldCnt") != "0"
            or _road(title.get("newPlatPlc", "")) != road
            or not _name_matches(title, address.building_name)):
        return Snapshot()
    if address.dong and _label(title.get("dongNm", ""), "동") != address.dong:
        return Snapshot()
    name = getattr(address, "requested_building", "").replace(" ", "")
    if name and name != title.get("bldNm", "").replace(" ", ""):
        return Snapshot()
    use = _house_type(title)
    approval = title.get("useAprDay")
    if not use or not approval:
        return Snapshot()
    approved = _hub_date(approval)
    if approved > day:
        return Snapshot()
    if not title.get("totArea") or not title.get("platArea"):
        return Snapshot()
    total, land = _area(title["totArea"]), _area(title["platArea"])
    price = individual.lookup(address, day, total_area_m2=total, land_area_m2=land, fetch=price_fetch)
    if price.standard and price.standard < approved:
        # 같은 필지에 있던 이전 건물의 가격일 수 있다.
        price = individual.Price(source=price.source)
    sales = detached_sales.lookup(address, day, house_type=use, total_area_m2=total,
                                  land_area_m2=land, fetch=fetch, max_months=max_months)
    return Snapshot(building_status="checked", building_use=use, whole_house=WholeHouse(
        title["mgmBldrgstPk"], total, land, sales, price,
    ))


@dataclass(frozen=True, repr=False)
class _ApartmentTarget:
    adm_cd: str
    mountain: bool
    bun: str
    ji: str
    building_name: str
    dong: str | None
    ho: str
    floor: str | None


def _supplement(result: Snapshot, address: "Address", unit: _Row, building: str,
                as_of: date, deadline: float, *, title: _Row | None) -> Snapshot:
    from engine.market import vworld_apartment as vw

    # 호수만 같은 다른 동을 추정하지 않는다. 전유부에서 확인한 층도 대조한다.
    single = (title is not None and not unit.get("dongNm") and not title.get("dongNm")
              and _name_matches(title, building) and bool(unit.get("flrNo"))
              and bool(_road(getattr(address, "road_address", ""))))
    if (not address.ho or not building or (not address.dong and not single)
            or unit.get("flrGbCdNm") not in (None, "", "지상")):
        candidate = vw.Candidate("invalid_target")
    else:
        floor = getattr(address, "floor", None) or unit.get("flrNo")
        target = _ApartmentTarget(address.adm_cd, address.mountain, address.bun, address.ji,
                                  building, address.dong, address.ho, floor)
        # /check는 동기 작업 스레드에서, 평가는 동기 CLI에서 실행한다.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            candidate = asyncio.run(vw.lookup(
                target, as_of, area_m2=result.area_m2, deadline=deadline,
                batch=True, require_blank_dong=not address.dong,
            ))
        else:
            candidate = vw.Candidate("busy")
    _LOG.info("market api=getApartHousingPriceAttr outcome=%s", candidate.reason)
    source = "국토교통부 브이월드 공동주택가격"
    if candidate.amount is None:
        detail = {
            "no_rows": "조회 0건", "no_match": "호실·건물 또는 대조 조건 불일치",
            "invalid_target": "동·층·건물 등 조회 조건 미확인", "conflict": "후보 충돌",
            "outside_cutoff": "기준월 불일치", "invalid_response": "응답 판독 실패",
            "not_configured": "조회 설정 미확인", "timeout": "시간 초과",
            "busy": "조회 대기", "incomplete_page": "전체 후보 미확인",
        }.get(candidate.reason, "조회 실패")
        source += f" · {detail}"
    return replace(result, public_source=source, public_price=candidate.amount,
                   public_status=candidate.status, public_date=candidate.standard,
                   vworld_reason=candidate.reason)


def lookup(address: "Address", as_of: date, *, fetch: _Fetch | None = None,
           individual_fetch: _Fetch | None = None, max_months: int | None = None) -> Snapshot:
    """as_of까지의 자료만 대조한다. 최대 기간은 기본 설정 또는 평가용 인자로 정한다."""
    windows = _trade_windows(max_months)
    result = Snapshot()
    if not address.ho and not getattr(address, "road_address", ""):
        return result
    # 기존 매매 조회에 먼저 시간을 배정한다. 가상 fetch에 실제 외부 호출을 섞지 않는다.
    deadline = monotonic() + 12 if fetch is None else None
    supplement = False
    if fetch is None:
        fetch = _remote()
    lot = {"sigunguCd": address.adm_cd[:5], "bjdongCd": address.adm_cd[5:],
           "platGbCd": "1" if address.mountain else "0", "bun": address.bun, "ji": address.ji}
    try:
        if not address.ho:
            return _house(address, as_of, lot, fetch, individual_fetch, max_months=windows[-1])
        rows = _pages(fetch, _HUB + "getBrExposPubuseAreaInfo", lot)
        first = next(rows, None)
        if first is None:
            return _house(address, as_of, lot, fetch, individual_fetch, max_months=windows[-1])
        # 전유부가 있는데 호실이 불분명한 경우에는 일반대장 가격으로 대체하지 않는다.
        unit = _unit(chain((first,), rows), lot, address)
        if not unit:
            return result
        if not unit.get("mgmBldrgstPk"):
            _no_unit("missing_unit_id")
            return result
        try:
            area = _area(unit["area"])
        except _UNREADABLE:
            _LOG.info("market api=getBrExposPubuseAreaInfo outcome=invalid_response reason=invalid_area")
            raise
        use = unit["mainPurpsCdNm"]
        result = replace(result, building_status="checked", building_use=use, area_m2=area)
    except _UNAVAILABLE:
        return result
    except _UNREADABLE:
        return replace(result, building_status="unreadable")
    if use not in _SALES:
        _LOG.info("market api=getBrExposPubuseAreaInfo outcome=unsupported_use")
        return result
    building = address.building_name or unit.get("bldNm", "")
    road = _road(getattr(address, "road_address", "")) or _road(unit.get("newPlatPlc", ""))
    approved = None
    title = None
    basis = ""
    if use == "다세대주택" and not building:
        requested = getattr(address, "requested_building", "").replace(" ", "")
        try:
            titles = _pages(fetch, _HUB + "getBrTitleInfo", lot)
            title = _single_title(titles, lot, unit, road, as_of)
            if title:
                building = title.get("bldNm", "")
                if building:
                    basis = "표제부 건물명 대조"
                elif title.get("useAprDay"):
                    approved = _hub_date(title["useAprDay"])
                    basis = "단일 주건축물·사용승인연도 대조"
            else:
                _LOG.info("market api=getBrTitleInfo outcome=no_unique_title")
        except _UNAVAILABLE:
            pass
        except _UNREADABLE:
            if requested:
                return Snapshot(building_status="unreadable")
            result = replace(result, market_status="unreadable")
        if requested and requested != building.replace(" ", ""):
            return Snapshot()
    if use == "오피스텔":
        from engine.market import officetel

        result = replace(result, public_source="국세청 오피스텔 기준시가")
        if unit.get("flrGbCdNm") == "지상" and unit.get("flrNo"):
            value = officetel.lookup(address, as_of, area_m2=area, building=building, floor=unit["flrNo"])
            result = replace(result, public_price=value.amount, public_status=value.status, public_date=value.date)
    else:
        try:
            prices = _pages(fetch, _HUB + "getBrHsprcInfo", lot)
            first_price = next(prices, None)
            if first_price is None:
                supplement = True
            else:
                result = _public(chain((first_price,), prices), lot, unit, as_of, result, building, road)
        except _UNAVAILABLE:
            pass
        except _UNREADABLE:
            result = replace(result, public_status="unreadable")
    if not building and approved is None:
        _LOG.info("market api=trade outcome=no_building_name")
        # 전유부 식별자로 확인한 공시가격은 유지한다.
        return result
    result = replace(result, market_source=f"국토교통부 {use} 매매 실거래가")
    try:
        result = _trades(fetch, address, as_of, use, result, building, windows=windows, approved=approved)
        if basis and (result.market_status == "checked" or result.market_no_match):
            result = replace(result, market_source=f"{result.market_source} · {basis}")
    except _UNAVAILABLE:
        pass
    except _UNREADABLE:
        result = replace(result, market_status="unreadable")
    if supplement and deadline is not None:
        # 호실이 하나만 검색돼도 단일 건물의 증거는 아니다. 기존 표제부 조회가 있으면 재사용한다.
        if (not address.dong and not unit.get("dongNm") and title is None and building
                and unit.get("flrNo") and getattr(address, "road_address", "")):
            try:
                titles = _pages(fetch, _HUB + "getBrTitleInfo", lot)
                title = _single_title(titles, lot, unit, road, as_of)
            except _UNAVAILABLE + _UNREADABLE:
                _LOG.info("market api=getBrTitleInfo outcome=unverified_single_building")
        return _supplement(result, address, unit, building, as_of, deadline, title=title)
    return result
