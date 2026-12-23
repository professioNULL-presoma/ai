import json

import pytest

from engine import market
from engine.check import run_check
from engine.schema import ItemResult, RegistryFacts
from legal.refs import item_refs
from tests.market_cases import inspect_case


@pytest.mark.parametrize("index,expected,ratios", [
    (0, [True, True, True, None], (8/15, .8)),
    (1, [True, False, False, None], (.5, 22/13)),
    (2, [True, True, True, None], (7/18, 7/12)),
    (3, [False, True, True, None], (.8, 12/11)),
    (4, [True, None, None, None], (9/16, None)),
])
def test_registry_to_market(index, expected, ratios):
    req, registry_items, facts, report = inspect_case(index)
    items = report.items
    assert len({i.id for i in registry_items + items}) == 8
    assert tuple(i.id for i in items) == market.ITEM_IDS
    assert [i.passed for i in items] == expected
    assert items[0].value == pytest.approx(ratios[0])
    if ratios[1] is None:
        assert items[2].value is None
    else:
        assert items[2].value == pytest.approx(ratios[1])
    assert report.snapshot.trade_count == 1 and report.snapshot.violation is None
    assert "2026-12-15" in items[0].source and "1건" in items[0].source
    assert "2026-01-01" in items[2].source
    assert items[-1].status == ("missing" if facts.senior_debt_total is None else "checked")
    assert all(ItemResult.model_validate_json(i.model_dump_json()) == i for i in items)
    assert req.address not in json.dumps([i.model_dump() for i in items], ensure_ascii=False)


@pytest.mark.parametrize("mode,reason", [
    ("timeout", "unavailable"), ("ambiguous", "multiple"), ("no_result", "no_result"),
])
def test_no_guess_or_downstream_query(mode, reason):
    *_, report = inspect_case(0, mode)
    assert report.address_reason == reason
    assert len(report.items) == 4
    assert all(i.status == "missing" and i.passed is i.value is None for i in report.items)


@pytest.mark.parametrize("mode,expected", [("api_error", "missing"), ("different_unit", "missing"),
                                            ("broken", "unreadable")])
def test_building_error_preserves_independent_information(mode, expected):
    *_, report = inspect_case(0, mode)
    assert report.items[0].status == report.items[2].status == expected
    assert all(i.passed is None for i in report.items)
    assert report.items[3].status == "checked"


def test_no_price_does_not_remove_independent_trade():
    *_, report = inspect_case(0, "no_price")
    assert report.items[0].passed is True
    assert report.items[1].status == report.items[2].status == "missing"


def test_unchanged_address_does_not_freeze_amount_or_facts():
    *_, changed = inspect_case(0, deposit=110_000_000)
    assert changed.items[0].passed is False
    *_, empty = inspect_case(0, override_facts=RegistryFacts())
    assert all(i.status == "missing" for i in empty.items[1:])


def test_default_threshold_never_assumes_zero_prior_deposits():
    *_, report = inspect_case(0, configured=False)
    assert report.items[0].value == pytest.approx(8/15)
    assert report.items[0].threshold == 0.70 and report.items[0].passed is True
    assert all(i.status == "missing" and i.passed is None for i in report.items[1:3])


def test_public_entrypoint_does_not_fall_back_to_fixture(monkeypatch):
    req, _, facts, _ = inspect_case(0)
    monkeypatch.setenv("JUSO_CONFM_KEY", "")
    assert all(i.status == "missing" for i in market.run(req, facts))


def test_debt_parse_failure_overrides_stale_price_inputs():
    from engine.market.address import resolve
    from engine.market.public_data import Snapshot
    from tests.test_address import ROW, payload

    req, _, facts, _ = inspect_case(0)
    resolution = resolve(ROW["roadAddrPart1"], fetch=lambda _: payload())
    report = market.inspect_market(req, facts, resolve_address=lambda _: resolution,
                                   query=lambda *_: Snapshot(), debt_status="unreadable")
    assert all(i.status == "unreadable" and i.passed is None for i in report.items[1:])


def test_real_entrypoint_with_both_http_transports_substituted(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit
    from tests.test_address import ROW, payload
    from tests.test_public_data import ADDRESS, DAY, responses

    class Juso:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, body, headers):
            assert parse_qs(body)["keyword"] == [ROW["roadAddrPart1"]]

        def getresponse(self):
            response = BytesIO(payload([dict(ROW, jibunAddr="부산광역시 가상구 가상동 7-2",
                                              lnbrMnnm="7", lnbrSlno="2")]))
            response.status = 200
            return response

        def close(self):
            pass

    def serve(url, timeout):
        parts = urlsplit(url)
        params = {k: v[0] for k, v in parse_qs(parts.query).items() if k != "serviceKey"}
        return BytesIO(responses()(parts.path, params))

    monkeypatch.setenv("JUSO_CONFM_KEY", "fake")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "fake")
    monkeypatch.setattr("engine.market.address.HTTPSConnection", Juso)
    monkeypatch.setattr("engine.market.public_data.build_opener", lambda _: SimpleNamespace(open=serve))
    req, _, facts, _ = inspect_case(0)
    req = req.model_copy(update={"contract_date": DAY,
                                 "address": ROW["roadAddrPart1"] + f" {ADDRESS.dong}동 {ADDRESS.ho}호"})
    result = market.run(req, facts)
    assert result[0].value == pytest.approx(req.deposit / 130_000_000)
    assert result[0].threshold == 0.70 and result[0].passed is True
    assert all(i.passed is None for i in result[1:])
    assert result[3].status == "checked"

    # 공통 실행 경로에서도 가상 시세를 주입하지 않으면 실제 시세 모듈을 사용한다.
    _, reg, _, _ = inspect_case(0)
    combined = run_check(req, registry_run=lambda _: (reg, facts))
    assert len(combined.items) == 13
    fields = {"law_refs", "precedents"}
    actual = [i for i in combined.items if i.id in market.ITEM_IDS]
    assert [i.model_dump(exclude=fields) for i in actual] == [i.model_dump(exclude=fields) for i in result]
    for item in actual:
        assert (item.law_refs, item.precedents) == item_refs(item.id)


def test_report_distinguishes_one_won_above_displayed_threshold():
    from scripts.market_report import build, render

    rows = build()
    *_, report = inspect_case(0, deposit=105_000_001)
    rows[0]["items"][0] = report.items[0].model_dump(mode="json")
    assert "70.0% 초과" in render(rows)


def test_generated_report_has_no_raw_address_or_object_key():
    from scripts.market_report import build, render

    data = build()
    html = render(data)
    assert len(data) == html.count("<details>") == 15
    assert data[1]["items"][1]["threshold"] == 43_800_000
    assert data[4]["senior_debt_total"] is None
    assert "테스트로" not in html and "registry_s3_key" not in json.dumps(data)
    assert all(len(row["items"]) == 4 for row in data)


def test_source_preflight_is_offline_and_redacted(monkeypatch, capsys):
    from scripts import check_market_sources as check

    monkeypatch.setenv("JUSO_CONFM_KEY", "private-test-marker")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "")
    monkeypatch.setattr(check, "resolve", lambda _: pytest.fail("unexpected lookup"))
    assert check.main([]) == 0
    assert check.main(["--live"]) == 2
    output = capsys.readouterr().out
    assert "private-test-marker" not in output and "미설정" in output


def test_completed_source_check_only_prints_statuses(monkeypatch, capsys):
    from engine.market.address import resolve
    from engine.market.public_data import Snapshot
    from scripts import check_market_sources as check
    from tests.test_address import ROAD, payload

    monkeypatch.setenv("JUSO_CONFM_KEY", "private-test-marker")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "private-test-marker")
    monkeypatch.setattr(check.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(check, "getpass", lambda _: ROAD + " 301호")
    monkeypatch.setattr(check, "resolve", lambda raw: resolve(raw, fetch=lambda _: payload()))
    monkeypatch.setattr(check, "lookup", lambda *_: Snapshot(
        building_status="checked", public_status="checked", market_status="checked"))
    assert check.main(["--live"]) == 0
    output = capsys.readouterr().out
    assert "입력 5 주소 5 호실 5 공시 5 거래 5" in output
    assert ROAD not in output and "private-test-marker" not in output
