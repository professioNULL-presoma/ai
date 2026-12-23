"""마스킹 등기부에서 계약일 기준 확인 항목과 market용 사실값을 만든다."""
import os
from dataclasses import dataclass
from datetime import date
from io import BytesIO

from app.registry import read_document
from engine.schema import CheckRequest, ItemId, ItemResult, ItemStatus, RegistryFacts

ITEM_IDS = (
    ItemId.PRIOR_MORTGAGE, ItemId.TITLE_RESTRICTION,
    ItemId.RECENT_TRANSFER, ItemId.ILLEGAL_BUILDING,
)
MORTGAGE, RESTRICTION, TRANSFER, BUILDING = ITEM_IDS
SOURCE = "등기사항전부증명서"
REVIEW_GAP = {"소유권이전담보가등기", "금지사항등기", "임의경매신청", "파산선고"}
RESTRICTIONS = {"소유권이전청구권가등기", "지분압류", "신탁", "압류", "가압류", "가처분", "경매개시결정", "강제경매개시결정", "임의경매개시결정"}


@dataclass(frozen=True)
class BuildingFacts:
    """건축HUB에서 같은 물건임을 확인한 후 전달하는 정규화 값."""
    violation: bool | None
    residential: bool | None
    officetel: bool = False
    unreadable: bool = False


def _building(data):
    args = dict(id=BUILDING, source="건축물대장")
    use = ""
    if data is not None:
        if data.officetel:
            use = "업무시설(오피스텔)"
        elif type(data.residential) is bool:
            use = "주택" if data.residential else "주택 외"
    hint = "확인 필요. 정부24에서 최신 건축물대장 원본의 위반건축물 표시와 변동사항을 확인해 주세요."
    # 주택 외 용도가 확인되면 위반 표시를 조회하지 못해도 용도 기준은 미통과다.
    if data is not None and data.residential is False and not data.officetel:
        label = "미확인"
        if type(data.violation) is bool and not data.unreadable:
            label = "있음" if data.violation else "없음"
        return ItemResult(**args, status=ItemStatus.CHECKED, passed=False,
                          evidence=f"용도 주택 외(주거 용도 기준 미통과). 위반건축물 표시 {label}. {hint}")
    if data is None or type(data.violation) is not bool or data.unreadable:
        invalid = data is not None and (data.unreadable or data.violation is not None)
        return ItemResult(**args, status=ItemStatus.UNREADABLE if invalid else ItemStatus.MISSING,
                          evidence=(f"용도 {use}. " if use else "") + hint)
    if not data.violation and not use:
        return ItemResult(**args, status=ItemStatus.MISSING, evidence="용도 미확인. " + hint)
    label = "있음" if data.violation else "없음"
    return ItemResult(**args, status=ItemStatus.CHECKED, passed=not data.violation,
                      evidence=f"위반건축물 표시 {label}, 용도 {use or '미확인'}")


def _active(rows, cutoff):
    # 파서의 cancelled는 열람일 기준이다. 계약일 이후의 변경과 말소는 반영하지 않는다.
    active = {}
    # 부기등기는 주등기 바로 아래에 표시된다. 같은 접수일은 원문 순서를 유지한다.
    for row in sorted(rows, key=lambda r: r["registration_date"]):
        if row.get("main_date") and date.fromisoformat(row["main_date"]) <= cutoff:
            row = dict(row, purpose="소유권이전", page=row["main_page"], registration_date=row["main_date"])
        if date.fromisoformat(row["registration_date"]) > cutoff:
            continue
        if target := row.get("trust_cancel_target"):
            # 신탁만 말소한다. 같은 순위의 소유권 이전 기록은 남긴다.
            if not active.get(target, {}).get("trust"):
                raise ValueError("신탁 말소 대상 불명")
            active[target] = dict(active[target], trust=False)
        if not row["page"] or not row["rank"]:
            raise ValueError("원문 위치 확인 필요")
        # 변경·이전 접수 당시에 유효한 원설정이 있어야 한다. 이후 말소는 그대로 적용한다.
        if row["purpose"] in {"근저당권변경", "근저당권이전"}:
            target, = row["targets"]
            if active.get(target, {}).get("purpose") != "근저당권설정":
                raise ValueError("근저당 변경·이전 원설정 확인 필요")
            if row["purpose"] == "근저당권이전" and row.get("amount") is not None:
                # 이전 접수일에 유효한 마지막 금액 변경만 대조한다. 채무자 변경은 건너뛴다.
                current = next((r["amount"] for r in reversed(active.values())
                                if r["purpose"] == "근저당권변경" and r["targets"] == [target]
                                and r["amount"] is not None), active[target]["amount"])
                if row["amount"] != current:
                    raise ValueError("근저당 이전 채권최고액 불일치")
        if row["purpose"].endswith("등기말소"):
            if not row["targets"]:
                raise ValueError("말소 대상 없음")
            for target in row["targets"]:
                del active[target]
        else:
            active[row["rank"]] = row
    return sorted(active.values(), key=lambda r: r["registration_date"])


def _same_day_claim_note(rows, contract_date):
    # 복수권리 말소에서도 원래 순위가 가등기인 대상만 안내한다.
    claims = {r["rank"] for r in rows if r["purpose"] == "소유권이전청구권가등기"}
    day = contract_date.isoformat()
    ranks = [
        f"{target}번" for r in rows
        if r["registration_date"] == day and r["purpose"].endswith("등기말소")
        for target in r["targets"] if target in claims
    ]
    if not ranks:
        return ""
    return f"갑구 {', '.join(ranks)} 소유권이전청구권가등기 {day} 말소 (계약일 당일 말소라 잔금일 등기에서 다시 확인 필요)"


def _ref(row):
    label = "지분 이전" if row.get("share_transfer") else row["purpose"]
    return f'{row["page"]}쪽 {row["rank"]}번 {label} {row["registration_date"]} {row.get("date_source", "접수")}'


def _checked(key, passed, evidence, **values):
    return ItemResult(id=key, status=ItemStatus.CHECKED, passed=passed,
                      evidence=evidence, source=SOURCE, **values)


def _mortgages(rows):
    loans = {}
    joint = set()
    for row in rows:
        name = row["purpose"]
        if row.get("joint_collateral"):
            joint.update(row["targets"] if name == "근저당권변경" else [row["rank"]])
        if name == "건물 한정 부기" or (name == "근저당권변경" and row.get("debtor_only") and row["amount"] is None):
            continue
        if name in {"근저당권설정", "근저당권변경"} and not row["amount"]:
            raise ValueError("채권최고액 확인 필요")
        if name == "근저당권설정":
            loans[row["rank"]] = (row, row)
        elif name == "근저당권변경":
            target, = row["targets"]
            if target in loans:
                loans[target] = (loans[target][0], row)
        elif name not in {"근저당권이전", "등기명의인표시", "등기명의인표시변경", "등기명의인표시경정"}:
            raise ValueError("지원하지 않는 을구 권리")
    total = sum(latest["amount"] for _, latest in loans.values())
    dates = [date.fromisoformat(first["registration_date"]) for first, _ in loans.values()]
    notes = []
    for first, latest in loans.values():
        link = "" if first is latest else f' → {_ref(latest)}'
        marker = ", 공동담보 표시(호실별 배분 전)" if first["rank"] in joint else ""
        notes.append(f'{_ref(first)}{link}, 채권최고액 {latest["amount"]:,}원{marker}')
    evidence = "을구 " + (" / ".join(notes) or "계약일 기준 남아 있는 근저당권 설정 기록 없음")
    return _checked(MORTGAGE, not loans, evidence, value=total), total, dates


def _transfer(row, cutoff, days):
    if row is None:
        return _checked(TRANSFER, True, "갑구 소유권 이전 기록 없음"), None
    last = date.fromisoformat(row["registration_date"])
    evidence = "갑구 " + _ref(row)
    if days is None:
        return ItemResult(id=TRANSFER, status=ItemStatus.MISSING, source=SOURCE,
                          evidence=evidence + ", 최근 이전 기준 기간 미설정"), last
    elapsed = (cutoff - last).days
    return _checked(TRANSFER, elapsed > days, f"{evidence}, 계약일과 {elapsed}일 차이",
                    value=elapsed, threshold=days), last


def evaluate(req: CheckRequest, document: dict, *, recent_days: int | None = None,
             building: BuildingFacts | None = None) -> tuple[list[ItemResult], RegistryFacts]:
    """app.registry가 반환한 문서만 사용한다. partial은 물건 식별이 불완전하다."""
    if recent_days is not None and (type(recent_days) is not int or recent_days < 0):
        raise ValueError("최근 이전 기준 기간은 0 이상의 정수여야 합니다")
    building_item = _building(building)
    status = document.get("status")
    unknown = ItemStatus.MISSING if status == "missing" else ItemStatus.UNREADABLE

    try:
        viewed_on = date.fromisoformat(document["viewed_on"]) if status != "missing" else None
    except (KeyError, TypeError, ValueError):
        viewed_on = None

    def unavailable():
        items = [ItemResult(id=k, status=unknown, source=SOURCE) for k in ITEM_IDS[:3]]
        return [*items, building_item], RegistryFacts(viewed_on=viewed_on)

    if status != "parsed" or not document.get("title") or not document["title"].get("page"):
        return unavailable()
    try:
        gap = _active(document["gap"], req.contract_date)
        eul = _active(document["eul"], req.contract_date)
        if not any(r["purpose"] in {"소유권이전", "소유권보존"} for r in gap):
            return unavailable()
        allowed = RESTRICTIONS | REVIEW_GAP | {"파산폐지", "강제경매경정", "가압류변경", "민간임대주택등기", "소유권이전", "소유권보존", "등기명의인표시", "등기명의인표시변경", "등기명의인표시경정"}
        if any(r["purpose"] not in allowed for r in gap):
            return unavailable()
        leases = [r for r in eul if r["purpose"] == "주택임차권"]
        other_rights = {"전세권설정", "전세권이전", "전세권가처분", "근저당권부채권근질권설정"}
        loan, total, dates = _mortgages(r for r in eul if r["purpose"] not in other_rights | {"주택임차권"})
        limits = [
            "갑구 " + _ref(r) + (", 신탁 표시" if r.get("trust") else "")
            for r in gap if r["purpose"] in RESTRICTIONS or r.get("trust")
        ]
        # 보증금이 불명확해도 임차권 등기 자체는 권리 제한 근거다.
        deposits = [row.get("deposit") for row in leases]
        known_deposits = sum(amount for amount in deposits if amount is not None)
        tenant_total = None if None in deposits else known_deposits
        for row, amount in zip(leases, deposits):
            label = "미확인" if amount is None else f"{amount:,}원"
            limits.append(f"을구 {_ref(row)}, 보증금 {label}")
        review = ["갑구 " + _ref(r) for r in gap if r["purpose"] in REVIEW_GAP]
        review.extend("을구 " + _ref(r) for r in eul if r["purpose"] in other_rights)
        if review:
            review = ["별도 확인 필요 " + " / ".join(review)]
        evidence = " / ".join(limits + review) or "갑구·을구 계약일 기준 확인 대상 권리 제한 기록 없음"
        if note := _same_day_claim_note(document["gap"], req.contract_date):
            evidence = evidence + " / " + note if limits or review else note
        if review and not limits:
            restriction = ItemResult(id=RESTRICTION, status=ItemStatus.UNREADABLE,
                                     source=SOURCE, evidence=evidence)
        else:
            restriction = _checked(RESTRICTION, not limits, evidence)
        last = next((r for r in reversed(gap) if r["purpose"] == "소유권이전"), None)
        transfer, last_date = _transfer(last, req.contract_date, recent_days)
        facts = RegistryFacts(senior_debt_total=total, tenant_deposit_total=tenant_total,
                              mortgage_dates=dates, last_transfer_date=last_date, viewed_on=viewed_on)
        if tenant_total is None:
            facts._tenant_deposit_subtotal = known_deposits
        return [loan, restriction, transfer, building_item], facts
    except (KeyError, ValueError, TypeError):
        return unavailable()


def _download(key):
    from app.config import get_settings
    from app.services.storage import StorageError, download_from_s3

    settings = get_settings()
    try:
        data, _ = download_from_s3(key)
    except StorageError:
        return {"status": "missing"}
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        return {"status": "unreadable"}
    return read_document(BytesIO(data), max_pages=settings.max_pages)


def run(req: CheckRequest, *, building: BuildingFacts | None = None,
        recent_days: int | None = None) -> tuple[list[ItemResult], RegistryFacts]:
    """백엔드가 소유권을 확인한 마스킹 PDF 키만 전달한다."""
    key = (req.registry_s3_key or "").strip()
    document = _download(key) if key else {"status": "missing"}
    if recent_days is None:
        raw = os.getenv("REGISTRY_RECENT_TRANSFER_DAYS", "").strip()
        recent_days = int(raw) if raw else None
    return evaluate(req, document, recent_days=recent_days, building=building)
