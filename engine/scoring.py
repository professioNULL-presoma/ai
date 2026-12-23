"""항목 결과를 모아 점수와 등급을 낸다.

- 점수 대상은 안내 항목 2개를 뺀 11개다.
- missing·unreadable은 분모에 넣지 않고 score.missing에 센다. 결과에 아예 없는 항목도 missing으로 센다.
- 등기부 항목(근저당·권리 제한·최근 이전)을 하나도 확인하지 못하면 등급을 매기지 않는다 (grade=None, 1단계 결과).
- 확인한 항목이 점수 대상의 절반 미만이면 통과율과 상관없이 확인 필요로 둔다 (확인 범위가 좁은데 양호로 보이지 않게).
"""

from engine.config import DEFAULT, ScoringConfig
from engine.schema import (
    INFO_ITEM_IDS,
    USER_CHECK_IDS,
    Grade,
    ItemId,
    ItemResult,
    ItemStatus,
    Score,
    assert_no_verdict,
)

SCORED_IDS = frozenset(ItemId) - INFO_ITEM_IDS
# 하나라도 확인돼야 등기부를 읽은 것으로 보고 등급을 매긴다.
REGISTRY_IDS = frozenset({ItemId.PRIOR_MORTGAGE, ItemId.TITLE_RESTRICTION, ItemId.RECENT_TRANSFER})

USER_CHECK_SOURCE = "사용자 직접 확인"
_USER_CHECK_LABEL = {
    ItemId.CONTRACT_PARTY: "계약 상대방과 등기부 소유자 일치",
    ItemId.DEPOSIT_ACCOUNT: "보증금 입금 계좌 명의",
    ItemId.TAX_ARREARS: "임대인 세금 체납",
    ItemId.LANDLORD_HUG_LIST: "HUG 임대인 보증사고 이력",
}
# true는 기준 통과 쪽으로 확인한 것, false는 확인했는데 그렇지 않은 것. 모르거나 조회하지 않았으면 null(missing)
_USER_CHECK_EVIDENCE = {
    ItemId.CONTRACT_PARTY: {True: "계약 상대방이 등기부 소유자와 같다고 사용자가 확인",
                            False: "계약 상대방이 등기부 소유자와 다르다고 사용자가 표시"},
    ItemId.DEPOSIT_ACCOUNT: {True: "보증금 입금 계좌가 소유자 명의라고 사용자가 확인",
                             False: "보증금 입금 계좌가 소유자 명의가 아니라고 사용자가 표시"},
    ItemId.TAX_ARREARS: {True: "임대인 세금 체납이 없다고 사용자가 확인 (납세증명서 등)",
                         False: "임대인 세금 체납이 있다고 사용자가 표시"},
    ItemId.LANDLORD_HUG_LIST: {True: "HUG 조회에서 임대인 보증사고 이력이 없다고 사용자가 확인",
                               False: "HUG 조회에서 임대인 보증사고 이력이 있다고 사용자가 표시"},
}
_LABEL = {
    ItemId.JEONSE_RATIO: "전세가율",
    ItemId.GUARANTEE_INSURANCE: "전세보증보험 가입 가능",
    ItemId.SENIOR_DEBT_RATIO: "선순위 채권 비율",
    ItemId.PRIOR_MORTGAGE: "앞선 담보",
    ItemId.TITLE_RESTRICTION: "권리 제한 등기",
    ItemId.RECENT_TRANSFER: "최근 소유권 이전",
    ItemId.ILLEGAL_BUILDING: "위반건축물",
    **_USER_CHECK_LABEL,
}


def user_check_items(user_checks: dict[str, bool | None]) -> list[ItemResult]:
    """사용자 체크를 항목 결과로 바꾼다. 체크하지 않은 항목은 missing."""
    items = []
    for item_id in sorted(USER_CHECK_IDS):
        value = user_checks.get(item_id)
        if value is None:
            items.append(ItemResult(id=item_id, status=ItemStatus.MISSING, source=USER_CHECK_SOURCE))
        else:
            items.append(ItemResult(id=item_id, status=ItemStatus.CHECKED, passed=value,
                                    evidence=_USER_CHECK_EVIDENCE[item_id][value], source=USER_CHECK_SOURCE))
    return items


def score(items: list[ItemResult]) -> Score:
    ids = [i.id for i in items]
    if dupes := {i for i in ids if ids.count(i) > 1}:
        raise ValueError(f"같은 항목이 두 번 들어왔습니다: {sorted(dupes)}")
    scored = [i for i in items if i.id in SCORED_IDS]
    checked = [i for i in scored if i.status is ItemStatus.CHECKED]
    return Score(
        checked=len(checked),
        passed=sum(1 for i in checked if i.passed),
        missing=len(SCORED_IDS) - len(checked),
    )


def grade(items: list[ItemResult], s: Score, cfg: ScoringConfig = DEFAULT) -> tuple[Grade | None, str]:
    """(등급, 안내 문구). 문구는 확인 범위와 사실만 말하고 결론은 쓰지 않는다."""
    scope = f"점수 대상 {len(SCORED_IDS)}개 중 {s.checked}개를 확인했고 {s.passed}개가 기준을 통과했습니다."
    if s.missing:
        scope += f" {s.missing}개는 자료가 없거나 읽지 못해 확인하지 못했습니다."

    failed = [i.id for i in items if i.id in SCORED_IDS and i.status is ItemStatus.CHECKED and i.passed is False]
    forced = [i for i in failed if cfg.force_rule and i in cfg.force_ids]

    if not any(i.id in REGISTRY_IDS and i.status is ItemStatus.CHECKED for i in items):
        # 1단계(주소·보증금만): 등기부 없이는 확인 범위가 늘 좁아 등급을 매기지 않는다.
        return None, assert_no_verdict(
            f"{scope} 등기부를 올리면 근저당과 권리 제한까지 확인해 등급을 알려 드립니다."
        )
    if forced:
        names = ", ".join(_LABEL[i] for i in sorted(forced))
        g, tail = Grade.NEEDS_CHECK, f"{names} 항목이 기준을 통과하지 못해 계약 전 직접 확인이 필요합니다."
    elif s.checked == 0 or s.checked < len(SCORED_IDS) * cfg.min_coverage:
        g, tail = Grade.NEEDS_CHECK, "확인한 항목이 적어 등급을 판단할 근거가 부족합니다. 빠진 자료를 채운 뒤 다시 확인해 보세요."
    elif s.passed >= s.checked * cfg.good_rate:
        rest = "확인하지 못한 항목과 잔금일 등기 변동은" if s.missing else "잔금일 등기 변동은"
        g, tail = Grade.GOOD, f"확인한 항목은 모두 기준을 통과했습니다. {rest} 따로 살펴보세요."
    elif s.passed >= s.checked * cfg.caution_rate:
        names = ", ".join(_LABEL[i] for i in sorted(failed))
        g, tail = Grade.CAUTION, f"{names} 항목이 기준을 통과하지 못했습니다. 근거를 보고 계약 조건을 다시 살펴보세요."
    else:
        names = ", ".join(_LABEL[i] for i in sorted(failed))
        g, tail = Grade.NEEDS_CHECK, f"{names} 항목이 기준을 통과하지 못했습니다. 계약 전 공공 상담기관과 함께 확인해 보세요."
    return g, assert_no_verdict(f"{scope} {tail}")
