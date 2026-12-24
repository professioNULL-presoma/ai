"""정식 /check를 실행하고 외부 저장소와 기관 전송만 가상 응답으로 대체한다."""
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from app.services import storage
from engine import market
from engine.market import public_data
from engine.schema import CheckResponse, RegistryFacts
from tests.market_cases import market_inputs
from tests.test_check_pdf import pdf
from tests.test_public_data import PRICE, UNIT, xml
from tests.test_service_market import REQ
from tests.test_vworld_apartment import ROW, page, remote  # noqa: F401

REQUEST = REQ.model_copy(update={"address": REQ.address.replace("301호", "101동 301호"),
                                 "other_deposits": 0, "deposit": 100_000_000})
APARTMENT = dict(ROW, pnu="9999910100101010000", hoNm="301", aphusNm="샘플빌",
                 prvuseAr="59.909", pblntfPc="200000000")
EMPTY = b'{"response":{"pageNo":"1","numOfRows":"100","totalCount":"0","resultCode":"","resultMsg":""}}'


@pytest.fixture
def sources(monkeypatch, remote):
    opts = market_inputs(0, "no_price", configured=False)
    state = SimpleNamespace(unit=dict(UNIT, bun="101", ji="0", bldNm="샘플빌", flrNo="3"),
                            prices=xml(), sales=True, remote=remote)

    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(state.unit)
        if url.endswith("getBrHsprcInfo"):
            if isinstance(state.prices, Exception):
                raise state.prices
            return state.prices
        return opts["query"].keywords["fetch"](url, params) if state.sales else xml()

    monkeypatch.setattr(market, "resolve", opts["resolve_address"])
    monkeypatch.setattr(public_data, "_remote", lambda: fetch)
    monkeypatch.setattr(storage, "download_from_s3", lambda _: (pdf("기록사항 없음"), "application/pdf"))
    return state


def check(client, **updates):
    res = client.post("/check", json=REQUEST.model_copy(update=updates).model_dump(mode="json"))
    assert res.status_code == 200
    assert all(s not in res.text for s in ("key-marker", "demo.invalid", APARTMENT["pnu"]))
    result = CheckResponse.model_validate_json(res.content)
    assert len(result.items) == 13
    return {i.id: i for i in result.items}, result.score


def test_check_price_not_sale_or_hug_approval(client, sources, caplog):
    from scripts.integration_check import _MarketSummary

    caplog.set_level("INFO", logger="engine.market")
    sources.remote.queue = [page(APARTMENT, APARTMENT), EMPTY]
    items, score = check(client)
    senior = items["senior_debt_ratio"]
    assert senior.value == 0.5 and senior.passed is True
    assert "브이월드" in senior.source and "2026-01-01" in senior.source
    assert items["jeonse_ratio"].value == pytest.approx(2 / 3)
    hug = items["guarantee_insurance"]
    assert hug.passed is hug.threshold is None and "200,000,000원" in hug.evidence
    assert sources.remote.calls[0].extensions["timeout"]["read"] == 8
    empty, next_score = check(client)
    assert "조회 0건" in empty["senior_debt_ratio"].source
    assert empty["senior_debt_ratio"].value is None and next_score.checked == score.checked - 1
    assert all(item == empty[key] for key, item in items.items()
               if key not in {"senior_debt_ratio", "guarantee_insurance"})
    summary = _MarketSummary()
    for record in caplog.records:
        summary.emit(record)
    for reason in ("matched", "no_rows"):
        assert summary.counts["getApartHousingPriceAttr", reason, ""] == 1
    assert all(s not in caplog.text for s in ("key-marker", "demo.invalid", APARTMENT["pnu"]))


def test_no_sale_and_unconfirmed_other_deposits(client, sources):
    sources.sales = False
    sources.remote.queue = [page(APARTMENT)]
    items, _ = check(client, other_deposits=None)
    sale = items["jeonse_ratio"]
    assert sale.passed is sale.value is None and "매매 0건" in sale.evidence
    assert "브이월드" not in sale.source and "200,000,000" not in sale.evidence
    assert items["senior_debt_ratio"].passed is None


@pytest.mark.parametrize("payload, reason", [
    (EMPTY, "no_rows"), (b"invalid", "invalid_response"),
    (page(dict(APARTMENT, dongNm="102")), "no_match"), (page(dict(APARTMENT, hoNm="302")), "no_match"),
    (page(dict(APARTMENT, floorNm="4")), "no_match"), (page(dict(APARTMENT, prvuseAr="59.91")), "no_match"),
    (page(dict(APARTMENT, aphusNm="다른건물")), "no_match"),
    (page(dict(APARTMENT, stdrYear="2025")), "no_match"),
    (page(APARTMENT, dict(APARTMENT, pblntfPc="210000000")), "conflict"),
    (httpx.ReadTimeout("synthetic"), "timeout"),
])
def test_rejected_keeps_sales(sources, payload, reason):
    sources.remote.queue = [payload, payload]
    _, snapshot = market.load_snapshot(REQUEST)
    assert snapshot.vworld_reason == reason and snapshot.market_price == 150_000_000
    assert snapshot.public_price is snapshot.public_date is None
    assert snapshot.public_status == ("unreadable" if reason == "invalid_response" else "missing")
    assert len(sources.remote.calls) == (2 if reason == "timeout" else 1)


@pytest.mark.parametrize("prices, expected", [
    (xml(dict(PRICE, bun="101", ji="0")), 95_000_000),
    (xml(dict(PRICE, bun="101", ji="0", mgmBldrgstPk="other")), None),
    (TimeoutError(), None), (b"broken", None),
])
def test_only_normal_empty_hub_price_triggers_lookup(sources, prices, expected):
    sources.prices = prices
    _, snapshot = market.load_snapshot(REQUEST)
    assert snapshot.public_price == expected and not sources.remote.calls


def test_incomplete_target_does_not_send(sources):
    sources.unit["dongNm"] = ""
    assert market.load_snapshot(REQ)[1].public_price is None
    sources.unit.update(dongNm="101동", area="")
    assert market.load_snapshot(REQUEST)[1].building_status == "unreadable"
    assert not sources.remote.calls


@pytest.mark.parametrize("month, day, year", [(4, 30, "2025"), (5, 1, "2026")])
def test_contract_eve_determines_regular_publication(sources, month, day, year):
    sources.remote.queue = [page(dict(APARTMENT, stdrYear=year))]
    req = REQUEST.model_copy(update={"contract_date": date(2026, month, day)})
    _, snapshot = market.load_snapshot(req)
    assert sources.remote.calls[0].url.params["stdrYear"] == year
    assert snapshot.public_date == date(int(year), 1, 1)


def test_prepublication_contract_rejects_later_snapshot(sources):
    sources.remote.queue = [page(APARTMENT)]
    _, snapshot = market.load_snapshot(REQUEST)
    earlier = market._dated_prices(snapshot, date(2026, 4, 29))
    assert earlier.public_price is earlier.public_date is None
    assert earlier.vworld_reason == "outside_cutoff"
    for stale in (replace(snapshot, public_date=date(2025, 1, 1)),
                  replace(snapshot, public_date=date(2026, 6, 1)),
                  replace(snapshot, vworld_reason="no_rows")):
        assert market._dated_prices(stale, date(2026, 12, 17)).public_price is None
    sources.remote.queue = [page(dict(APARTMENT, stdrYear="2025"))]
    report = market.inspect_market(REQUEST, RegistryFacts(), as_of=date(2026, 4, 29))
    assert report.snapshot.public_date == date(2025, 1, 1)


def test_eval_external_mode_only_with_synthetic_transport(sources, tmp_path, capsys):
    from tests.test_run_eval import run_eval

    (tmp_path / "unit.pdf").write_bytes(pdf("기록사항 없음"))
    answers = tmp_path / "synthetic.csv"
    answers.write_text(
        "case_id,split,address,deposit,contract_date,registry_pdf,other_deposits,senior_debt_ratio\n"
        f'S01,개발,"{REQUEST.address}",100000000,2026-12-18,unit.pdf,0,true\n', encoding="utf-8")
    args = ["--answers", str(answers), "--split", "개발", "--no-record"]
    assert run_eval.main(args) == 0 and not sources.remote.calls
    sources.remote.queue = [page(APARTMENT)]
    assert run_eval.main([*args, "--live-market"]) == 0 and len(sources.remote.calls) == 1
    output = capsys.readouterr().out
    assert all(s not in output for s in (REQUEST.address, "key-marker", "demo.invalid", APARTMENT["pnu"]))
