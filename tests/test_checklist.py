import pytest

from engine import market, registry
from engine.check import run_check
from engine.schema import (
    INFO_ITEM_IDS, CheckRequest, CheckResponse, ItemId, ItemResult, RegistryFacts, Score,
)
from tests.market_cases import CASES, inspect_case


def assemble(req, reg, facts, market_items):
    return run_check(req, registry_run=lambda _: (reg, facts), market_run=lambda *_: market_items)


@pytest.mark.parametrize("index,counts", [
    (0, (11, 11, 0)), (1, (11, 8, 0)), (2, (11, 10, 0)), (3, (11, 10, 0)), (4, (3, 3, 8)),
])
def test_thirteen_items_round_trip(index, counts):
    req, reg, facts, report = inspect_case(index)
    response = assemble(req, reg, facts, report.items)
    checked, passed, missing = counts
    assert response.score == Score(checked=checked, passed=passed, missing=missing)
    assert all(i.passed is None for i in response.items if i.id in INFO_ITEM_IDS)
    assert len(response.items) == 13
    assert {i.id for i in response.items} == set(ItemId)
    encoded = response.model_dump_json()
    assert "registry_s3_key" not in encoded and "fixtures/" not in encoded
    assert CheckResponse.model_validate_json(encoded) == response


@pytest.mark.parametrize("key", [None, "fixtures/02_senior_mortgage.pdf", "not-a-sample.pdf"])
def test_same_address_document_replaced_or_removed(key):
    original, _, old_facts, _ = inspect_case(0)
    assert old_facts.senior_debt_total == 0
    req = original.model_copy(update={"registry_s3_key": key})
    _, reg, facts, report = inspect_case(0, request=req)
    assert facts == RegistryFacts()
    assert all(i.status == "missing" and i.passed is None for i in reg[:3] + report.items[1:])
    assert assemble(req, reg, facts, report.items).score == Score(checked=5, passed=5, missing=6)
    if key is None:
        *_, stale = inspect_case(0, request=req, override_facts=old_facts, debt_status="checked")
        assert all(i.status == "missing" and i.passed is None for i in stale.items[1:])


@pytest.mark.parametrize("total,dates", [(0, ["2025-02-12"]), (1, []), (None, ["2025-02-12"])])
def test_same_conflict_blocks_all_debt_dependent_outputs(total, dates):
    *_, report = inspect_case(0, override_facts=RegistryFacts(senior_debt_total=total, mortgage_dates=dates))
    assert report.items[0].passed is True
    assert all(i.status == "missing" and i.value is i.threshold is i.passed is None for i in report.items[1:])


def test_direct_answers_false_and_unknown_have_different_denominators():
    req, reg, facts, report = inspect_case(0)
    req = req.model_copy(update={"user_checks": {"contract_party": False, "deposit_account": None}})
    response = assemble(req, reg, facts, report.items)
    assert response.score == Score(checked=8, passed=7, missing=3)
    assert next(i for i in response.items if i.id == ItemId.CONTRACT_PARTY).passed is False


@pytest.mark.parametrize("mode", ["timeout", "ambiguous", "no_result", "broken", "api_error"])
def test_failed_lookups_do_not_earn_points(mode):
    req, reg, facts, report = inspect_case(0, mode)
    assert assemble(req, reg, facts, report.items).score == Score(checked=8, passed=8, missing=3)


def test_zero_evidence_keeps_grade_on_hold():
    req = CheckRequest.model_validate_json(CASES[0].read_bytes()).model_copy(update={"user_checks": {}})

    def empty(ids):
        return [ItemResult(id=i, status="unreadable") for i in ids]

    response = assemble(req, empty(registry.ITEM_IDS), RegistryFacts(), empty(market.ITEM_IDS))
    assert response.score == Score(checked=0, passed=0, missing=11)
    # #37의 2단계 결과 형식부터 등기를 확인하지 못한 경우 등급 자체를 생략한다.
    if "registry_viewed_on" in CheckResponse.model_fields:
        assert response.grade is None and response.registry_viewed_on is None
    else:
        assert response.grade == "확인 필요"
