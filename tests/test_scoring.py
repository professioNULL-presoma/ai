import json
from pathlib import Path

import pytest

from engine import registry, stub
from engine.check import run_check
from engine.config import ScoringConfig
from engine.schema import CheckRequest, Grade, ItemId, ItemResult, ItemStatus, assert_no_verdict
from engine.scoring import SCORED_IDS, grade, score, user_check_items

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_registry(req):
    return stub.load_items(req, "registry_items.json", registry.ITEM_IDS), stub.load_facts(req)


def ok(i):
    return ItemResult(id=i, status=ItemStatus.CHECKED, passed=True)


def bad(i):
    return ItemResult(id=i, status=ItemStatus.CHECKED, passed=False)


def miss(i):
    return ItemResult(id=i, status=ItemStatus.MISSING)


ORDER = sorted(SCORED_IDS)


def test_scored_ids_are_eleven():
    assert len(SCORED_IDS) == 11
    assert ItemId.PRIORITY_REPAYMENT not in SCORED_IDS
    assert ItemId.BALANCE_DAY_REGISTRY not in SCORED_IDS


@pytest.mark.parametrize(
    "case, grade_",
    [
        ("01_all_pass", Grade.GOOD),
        ("02_senior_mortgage", Grade.CAUTION),
        ("03_trust", Grade.NEEDS_CHECK),
        ("04_jeonse_ratio_over", Grade.CAUTION),
        ("05_no_registry", Grade.NEEDS_CHECK),
    ],
)
def test_fixture_grades(case, grade_):
    req = CheckRequest.model_validate_json((FIXTURES / case / "request.json").read_text(encoding="utf-8"))
    res = run_check(req, registry_run=fixture_registry, market_run=stub.fixture_market)
    assert res.grade is grade_
    assert res.score.checked + res.score.missing == 11
    assert_no_verdict(res.notice)


def test_fixture_counts():
    req = CheckRequest.model_validate_json((FIXTURES / "05_no_registry" / "request.json").read_text(encoding="utf-8"))
    s = run_check(req, registry_run=fixture_registry, market_run=stub.fixture_market).score
    assert (s.checked, s.passed, s.missing) == (4, 4, 7)


def test_missing_is_not_counted_as_pass():
    items = [ok(i) for i in ORDER[:6]] + [miss(i) for i in ORDER[6:]]
    s = score(items)
    assert (s.checked, s.passed, s.missing) == (6, 6, 5)


def test_absent_items_count_as_missing():
    assert score([ok(ORDER[0])]).missing == 10


def test_info_items_excluded():
    info = ItemResult(id=ItemId.PRIORITY_REPAYMENT, status=ItemStatus.CHECKED)
    assert score([info] + [ok(i) for i in ORDER]).checked == 11


def test_duplicate_item_rejected():
    with pytest.raises(ValueError):
        score([ok(ORDER[0]), ok(ORDER[0])])


def test_zero_checked_is_needs_check_even_without_coverage_rule():
    items = [miss(i) for i in ORDER]
    g, notice = grade(items, score(items), ScoringConfig(min_coverage=0))
    assert g is Grade.NEEDS_CHECK
    assert "0개를 확인" in notice


def test_low_coverage_all_pass_is_not_good():
    items = [ok(i) for i in ORDER[:5]] + [miss(i) for i in ORDER[5:]]  # 5/11 < 절반
    assert grade(items, score(items))[0] is Grade.NEEDS_CHECK


def test_half_coverage_all_pass_is_good():
    items = [ok(i) for i in ORDER[:6]] + [miss(i) for i in ORDER[6:]]
    assert grade(items, score(items))[0] is Grade.GOOD


@pytest.mark.parametrize("n_bad, expected", [(3, Grade.CAUTION), (4, Grade.NEEDS_CHECK)])
def test_caution_boundary(n_bad, expected):
    # 10개 확인: 7/10 = 0.70 → 주의, 6/10 → 확인 필요. 강제 항목은 피한다
    plain = [i for i in ORDER if i not in ScoringConfig().force_ids]
    checked = plain[:8] + sorted(ScoringConfig().force_ids)
    items = [bad(i) if k < n_bad else ok(i) for k, i in enumerate(checked)]
    items += [miss(i) for i in ORDER if i not in checked]
    assert score(items).checked == 10
    assert grade(items, score(items))[0] is expected


@pytest.mark.parametrize("forced", sorted(ScoringConfig().force_ids))
def test_force_rule(forced):
    items = [bad(i) if i == forced else ok(i) for i in ORDER]
    assert grade(items, score(items))[0] is Grade.NEEDS_CHECK
    off = ScoringConfig(force_rule=False)
    assert grade(items, score(items), off)[0] is Grade.CAUTION


def test_user_checks():
    items = {i.id: i for i in user_check_items({"contract_party": True, "tax_arrears": False})}
    assert items[ItemId.CONTRACT_PARTY].passed is True
    assert items[ItemId.TAX_ARREARS].passed is False
    assert items[ItemId.DEPOSIT_ACCOUNT].status is ItemStatus.MISSING
    assert items[ItemId.LANDLORD_HUG_LIST].status is ItemStatus.MISSING


def test_config_validation():
    with pytest.raises(ValueError):
        ScoringConfig(caution_rate=0.9, good_rate=0.8)


def test_response_has_all_items():
    req = CheckRequest.model_validate_json((FIXTURES / "01_all_pass" / "request.json").read_text(encoding="utf-8"))
    res = run_check(req, registry_run=fixture_registry, market_run=stub.fixture_market)
    ids = {i.id for i in res.items}
    assert ids == set(ItemId)
    assert json.loads(res.model_dump_json())["grade"] == "확인 양호"
