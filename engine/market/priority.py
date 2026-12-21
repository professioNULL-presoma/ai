"""최우선변제 참고표. 자격이나 실제 배당액은 판단하지 않는다."""

from collections import defaultdict
from datetime import date

from engine.market.debt import confirmed_debt
from engine.schema import CheckRequest, ItemId, ItemResult, ItemStatus, RegistryFacts

_SOURCE = "주택임대차보호법 제3조·제8조, 시행령 제10조·제11조 및 개정 부칙"
_REVIEWED = date(2026, 12, 22)
_MAY_2021 = date(2021, 5, 11)
_SEP_2018 = date(2018, 9, 18)
_MAR_2016 = date(2016, 3, 31)

# 시행일 내림차순, 각 호별 (제11조 보증금 기준, 제10조 일정액 상한). 단위는 만 원.
_TABLE = (
    (date(2023, 2, 21), ((16_500, 5_500), (14_500, 4_800), (8_500, 2_800), (7_500, 2_500))),
    (_MAY_2021,         ((15_000, 5_000), (13_000, 4_300), (7_000, 2_300), (6_000, 2_000))),
    (_SEP_2018,         ((11_000, 3_700), (10_000, 3_400), (6_000, 2_000), (5_000, 1_700))),
    (_MAR_2016,         ((10_000, 3_400), (8_000, 2_700), (6_000, 2_000), (5_000, 1_700))),
    (date(2014, 1, 1),  ((9_500, 3_200), (8_000, 2_700), (6_000, 2_000), (4_500, 1_500))),
)

_DENSE_CITIES = {
    "의정부시", "구리시", "하남시", "고양시", "수원시", "성남시", "안양시",
    "부천시", "광명시", "과천시", "의왕시", "군포시",
}
_OTHER_CITIES = {
    "동두천시", "오산시", "포천시", "양주시", "안성시", "여주시", "연천군", "가평군", "양평군",
}
_PROVINCES = {
    "강원특별자치도", "강원도", "충청북도", "충청남도", "전북특별자치도", "전라북도",
    "전라남도", "경상북도", "경상남도", "제주특별자치도",
}


def _gyeonggi(city: str, emd: str, when: date) -> int | None:
    if city in _DENSE_CITIES:
        return 2
    if city == "남양주시":
        if emd in {"호평동", "평내동", "금곡동", "일패동", "이패동", "삼패동", "가운동", "수석동", "지금동", "도농동"}:
            return 2
        if emd in {"별내동", "와부읍", "진접읍", "진건읍", "별내면", "오남읍", "화도읍", "수동면", "조안면"}:
            return 4
        return None  # 동 명칭 변경 등은 별도 확인
    if city == "용인시":
        return 2 if when >= _SEP_2018 else 3
    if city == "화성시":
        return 2 if when >= _SEP_2018 else 4
    if city == "김포시":
        return 2 if when >= _MAY_2021 else 3
    if city in {"안산시", "광주시"}:
        return 3
    if city == "파주시":
        return 3 if when >= _SEP_2018 else 4
    if city in {"이천시", "평택시"}:
        return 3 if when >= _MAY_2021 else 4
    if city in _OTHER_CITIES:
        return 4
    return None  # 시흥시의 반월특수지역 등 지구 경계를 추정하지 않는다.


def _clause(si: str, sgg: str, emd: str, when: date) -> int | None:
    """정규화된 주소를 해당 시점의 시행령 제11조 각 호에 대응시킨다."""
    if si == "서울특별시":
        return 1
    if si == "세종특별자치시":
        if when >= _SEP_2018:
            return 2
        return 3 if when >= _MAR_2016 else 4
    if si in _PROVINCES:
        return 4
    if si == "경기도" and sgg:
        return _gyeonggi(sgg.split()[0], emd, when)
    if si in {"부산광역시", "대구광역시", "광주광역시", "대전광역시", "울산광역시", "인천광역시"}:
        if sgg.endswith("군"):
            return 4
        if sgg.endswith("구") and si != "인천광역시":
            return 3
    # 인천의 경제자유구역·산업단지 예외 등은 행정구역명만으로 확인할 수 없다.
    return None


def _pending(reason: str, status: ItemStatus = ItemStatus.MISSING) -> ItemResult:
    return ItemResult(
        id=ItemId.PRIORITY_REPAYMENT, status=status,
        evidence=f"확인 필요. {reason}", source=_SOURCE,
    )


def _difference(deposit: int, threshold: int) -> str:
    if deposit == threshold:
        return "입력 보증금과 기준이 같습니다."
    direction = "높습니다" if deposit > threshold else "낮습니다"
    return f"입력 보증금이 기준보다 {abs(deposit - threshold):,}원 {direction}."


def priority_repayment(
    req: CheckRequest, facts: RegistryFacts, *, si_nm: str, sgg_nm: str, emd_nm: str,
    debt_status: str | None = None,
) -> ItemResult:
    """미말소 근저당을 시행 구간별로 안내한다. 단일 기준값은 최초 접수일 표를 따른다."""
    if debt_status == ItemStatus.UNREADABLE:
        return _pending("등기부 을구를 판독하지 못했습니다. 근저당 설정과 말소 내역을 확인하세요.",
                        ItemStatus.UNREADABLE)
    if debt_status not in (None, ItemStatus.CHECKED):
        return _pending("등기 자료가 없습니다. 등기부 을구에서 근저당 설정과 말소 내역을 확인하세요.")
    dates = facts.mortgage_dates
    if confirmed_debt(facts, as_of=req.contract_date) is None:
        if any(day > req.contract_date for day in dates):
            return _pending("계약일 뒤 접수된 담보가 포함돼 있습니다. 계약일 기준 자료를 확인하세요.")
        return _pending("등기부에서 말소되지 않은 담보물권의 유무와 설정 접수일을 확인하세요.")
    if dates:
        when = min(dates)
        if when < _TABLE[-1][0] or max(dates) > _REVIEWED:
            return _pending("담보 접수일이 확인한 법령표 범위 밖입니다. 당시 시행령과 부칙을 확인하세요.")
        basis = f"미말소 근저당 {len(dates)}건 중 최초 접수일 {when}"
    else:
        basis = f"미말소 근저당 채권최고액 합계 0원. {_REVIEWED} 기준 참고표"

    si, sgg, emd = si_nm.strip(), sgg_nm.strip(), emd_nm.strip()
    # 최초 접수일 순으로 묶는다. 지역 구분이 달라진 시점도 각 접수일로 확인한다.
    periods = defaultdict(list)
    for day in sorted(dates or [_REVIEWED]):
        clause = _clause(si, sgg, emd, day)
        if clause is None:
            return _pending("주소의 시·군·구와 과밀억제권역 등 지역 구분을 확인하세요.")
        start, limits = next(row for row in _TABLE if row[0] <= day)
        threshold, cap = limits[clause - 1]
        periods[start, clause, threshold, cap].append(day)

    descriptions = []
    for (start, clause, threshold, cap), receipts in periods.items():
        group = f" ({receipts[0]}부터 {len(receipts)}건)" if len(periods) > 1 else ""
        descriptions.append(
            f"{start} 시행 제{clause}호{group} 보증금 기준은 {threshold:,}만 원 이하, "
            f"일정액 상한은 {cap:,}만 원입니다. {_difference(req.deposit, threshold * 10_000)}"
        )
    _, _, first_threshold, _ = next(iter(periods))
    area = si if si != "경기도" else f"{si} {sgg.split()[0]}"
    if sgg.endswith("군") and si.endswith("광역시"):
        area += " 군 지역"
    note = "개정 전 취득한 담보권에는 종전 기준이 적용되므로 권리별로 확인하세요. " if dates else ""
    return ItemResult(
        id=ItemId.PRIORITY_REPAYMENT, status=ItemStatus.CHECKED,
        value=req.deposit, threshold=first_threshold * 10_000,
        evidence=(
            f"{basis}. {area} 기준, 입력 보증금 {req.deposit:,}원. {' '.join(descriptions)} "
            f"{note}경매신청 등기 전 주택 인도·주민등록, 주택가액의 절반 한도와 다른 임차인과의 배분을 확인하세요."
        ),
        source=_SOURCE + (" · 수도권정비계획법 시행령 별표 1" if si == "경기도" else ""),
    )
