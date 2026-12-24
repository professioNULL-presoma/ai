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
                            prices=xml(), sales=True, remote=remote, titles=xml(), title_calls=0)

    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(state.unit)
        if url.endswith("getBrTitleInfo"):
            state.title_calls += 1
            if isinstance(state.titles, Exception):
                raise state.titles
            return state.titles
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
    assert sources.title_calls == 0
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


VILLA = dict(APARTMENT, dongNm="")
ROAD = "부산광역시 가상구 테스트로 101"
TITLE = dict(sigunguCd="99999", bjdongCd="10100", platGbCd="0", bun="101", ji="0",
             mgmBldrgstPk="fake-title", regstrKindCd="3", regstrGbCd="2", mainAtchGbCd="0",
             newPlatPlc=ROAD, dongNm="", bldNm="샘플빌", useAprDay="20200101")


@pytest.fixture
def villa(sources):
    sources.unit.update(mainPurpsCdNm="다세대주택", dongNm="", newPlatPlc=ROAD, flrGbCdNm="지상")
    sources.titles = xml(TITLE)
    sources.sales = False
    return sources


def test_check_single_villa_without_dong(client, villa):
    villa.remote.queue = [page(VILLA, VILLA)]
    items, _ = check(client, address=REQ.address)
    assert len(villa.remote.calls) == 1
    assert villa.title_calls == 1
    params = villa.remote.calls[0].url.params
    assert (params["pnu"], params["hoNm"], params["stdrYear"]) == (VILLA["pnu"], "301", "2026")
    assert "dongNm" not in params
    senior = items["senior_debt_ratio"]
    assert senior.value == 0.5 and senior.passed is True
    hug = items["guarantee_insurance"]
    assert hug.passed is None and "200,000,000원" in hug.evidence
    assert items["jeonse_ratio"].value is None


@pytest.mark.parametrize("titles", [
    xml(), xml(TITLE, dict(TITLE, mgmBldrgstPk="second")), xml(dict(TITLE, dongNm="101동")),
    xml(dict(TITLE, bldNm="다른빌")), xml(dict(TITLE, newPlatPlc=ROAD + "1")),
    xml(dict(TITLE, bun="102")), xml(dict(TITLE, mgmBldrgstPk="")),
    xml(dict(TITLE, useAprDay="20280101")), xml(dict(TITLE, regstrGbCd="1")),
    xml(TITLE, count=2), b"broken", TimeoutError(),
])
def test_no_dong_requires_unique_title(villa, titles):
    villa.titles = titles
    _, snapshot = market.load_snapshot(REQ)
    assert snapshot.public_price is None and snapshot.public_status == "missing"
    assert not villa.remote.calls


@pytest.mark.parametrize("change", [
    dict(dongNm="101동"), dict(flrNo=""), dict(flrGbCdNm="지하"), dict(hoNm="0301호"),
    dict(area=""), dict(bun="102"), dict(bldNm="다른빌"),
])
def test_no_dong_requires_identified_unit(villa, change):
    villa.unit.update(change)
    assert market.load_snapshot(REQ)[1].public_price is None
    assert not villa.remote.calls


@pytest.mark.parametrize("change", [
    dict(dongNm="101"), dict(dongNm="가동", floorNm="4"), dict(aphusNm="다른빌"),
    dict(aphusCode="B2"), dict(floorNm="4"), dict(prvuseAr="59.91"),
    dict(pnu="9999910100101020000"), dict(stdrYear="2025"), dict(stdrMt="06"),
    dict(pblntfPc="210000000"), dict(hoNm="0301"),
])
def test_no_dong_conflicting_candidate_never_scores(client, villa, change):
    other = dict(VILLA, **change)
    villa.remote.queue = [page(VILLA, other), page(other, VILLA)]
    for _ in range(2):
        items, _ = check(client, address=REQ.address)
        senior = items["senior_debt_ratio"]
        assert senior.value is senior.passed is None
        assert items["guarantee_insurance"].passed is None
    assert len(villa.remote.calls) == 2


@pytest.mark.parametrize("payload,reason", [
    (EMPTY, "no_rows"), (httpx.ReadTimeout("synthetic"), "timeout"),
    (page(APARTMENT), "no_match"), (page(dict(VILLA, hoNm="302")), "no_match"),
    (page({k: v for k, v in VILLA.items() if k != "dongNm"}), "invalid_response"),
])
def test_no_dong_rejected_or_unavailable(villa, payload, reason):
    villa.remote.queue = [payload, payload]
    _, snapshot = market.load_snapshot(REQ)
    assert snapshot.vworld_reason == reason
    assert snapshot.public_price is snapshot.public_date is None
    assert len(villa.remote.calls) == (2 if reason == "timeout" else 1)


@pytest.mark.parametrize("prices", [xml(dict(PRICE, bun="101", ji="0")), b"broken", TimeoutError()])
def test_no_dong_only_supplements_empty_price(villa, prices):
    villa.prices = prices
    market.load_snapshot(REQ)
    assert not villa.remote.calls and villa.title_calls == 0


def test_villa_reuses_title_without_unit_name(villa, monkeypatch):
    resolution = market.resolve(REQ.address)
    unnamed = replace(resolution.address, building_name="")
    monkeypatch.setattr(market, "resolve", lambda _: replace(resolution, address=unnamed))
    villa.unit["bldNm"] = ""
    villa.remote.queue = [page(VILLA)]
    _, snapshot = market.load_snapshot(REQ)
    assert snapshot.public_price == 200_000_000 and villa.title_calls == 1


def test_villa_no_road_does_not_send(villa, monkeypatch):
    resolution = market.resolve(REQ.address)
    no_road = replace(resolution.address, road_address="")
    monkeypatch.setattr(market, "resolve", lambda _: replace(resolution, address=no_road))
    assert market.load_snapshot(REQ)[1].public_price is None
    assert not villa.remote.calls


def test_no_dong_title_timeout_preserves_sale(sources):
    sources.unit.update(dongNm="", newPlatPlc=ROAD)
    sources.titles = TimeoutError()
    _, snapshot = market.load_snapshot(REQ)
    assert snapshot.market_price == 150_000_000 and snapshot.public_price is None
    assert not sources.remote.calls


def test_villa_does_not_restart_deadline(villa, monkeypatch):
    from engine.market import vworld_apartment as vw

    monkeypatch.setattr(public_data, "monotonic", lambda: 20)
    monkeypatch.setattr(vw, "monotonic", lambda: 32)
    _, snapshot = market.load_snapshot(REQ)
    assert snapshot.vworld_reason == "timeout" and not villa.remote.calls
