"""가상 필지와 가상 브이월드 응답만 사용한다."""
import asyncio
import json
import logging
from datetime import date
from decimal import Decimal
from time import monotonic
from types import SimpleNamespace

import httpx
import pytest

from engine.market import vworld_apartment as vw

UNIT = SimpleNamespace(adm_cd="9999910100", mountain=False, bun="0007", ji="0002",
                       dong="101", floor="3", ho="0301", building_name="가상공동주택")
ROW = dict(pnu="9999910100100070002", stdrYear="2026", stdrMt="01", dongNm="101", floorNm="3",
           hoNm="0301", aphusNm=UNIT.building_name, aphusCode="A1", prvuseAr="39.66",
           pblntfPc="210000000", lastUpdtDt="2026-05-14")
DAY = date(2026, 11, 20)


def page(*rows, **meta):
    body = dict(pageNo="1", numOfRows="100", totalCount=str(len(rows)), resultCode="", resultMsg="", field=rows)
    return json.dumps({"apartHousingPrices": {**body, **meta}}).encode()


@pytest.fixture(autouse=True)
def remote(monkeypatch):
    monkeypatch.setenv("VWORLD_API_KEY", "key-marker+/=")
    monkeypatch.setenv("VWORLD_DOMAIN", "demo.invalid")
    state = SimpleNamespace(queue=[], calls=[])

    async def send(self, request):
        logging.getLogger("httpcore.http11").debug("Location: %s", request.url)
        state.calls.append(request)
        result = state.queue.pop(0)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, int):
            return httpx.Response(result, stream=httpx.ByteStream(b"error-marker"))
        return httpx.Response(200, stream=httpx.ByteStream(result))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return state


def lookup(unit=UNIT, day=DAY, **kw):
    return asyncio.run(vw.lookup(unit, day, area_m2=Decimal("39.66"),
                                 deadline=kw.pop("deadline", monotonic() + 20), **kw))


def test_exact_duplicates_preserve_unit_and_ignore_update_as_publication_date(remote, caplog):
    caplog.set_level(logging.DEBUG)
    newer = dict(ROW, lastUpdtDt="2026-11-20", pblntfPc="210,000,000.00")
    remote.queue = [page(newer, ROW, newer), page(ROW, newer), page(newer)]
    assert lookup() == vw.Candidate("matched", 210_000_000, date(2026, 1, 1), DAY)
    assert lookup(day=date(2026, 10, 1)).updated == DAY
    assert lookup(day=date(2026, 10, 1)).amount == 210_000_000
    req = remote.calls[0]
    assert str(req.url).split("?")[0] == vw._URL
    assert dict(req.url.params) == dict(pnu=ROW["pnu"], stdrYear="2026", hoNm="0301",
                                        domain="demo.invalid", key="key-marker+/=", format="json",
                                        numOfRows="100", pageNo="1")
    assert not any(s in caplog.text for s in ("key-marker", ROW["pnu"], "demo.invalid", "0301"))
    logging.getLogger("httpcore.http11").debug("unrelated-marker")
    assert "unrelated-marker" in caplog.text


@pytest.mark.parametrize("dong,name", [
    (None, ""), ("", ""), ("가", "가동"), ("b동", "B동"), ("1", "1동"), ("햇살마루", "햇살마루"),
    ("North", "NORTH동"), ("1", "가상공동주택1동"), ("1동", "가상공동주택1"), (None, "햇살마루"),
])
def test_optional_floor_and_block_aliases(remote, dong, name):
    unit = SimpleNamespace(**{**vars(UNIT), "dong": dong, "floor": None})
    row = dict(ROW, dongNm=name, aphusNm="가상 공동주택 (7-2)")
    remote.queue = [page(row, row), page(row, dict(row, floorNm="4")), page(dict(row, aphusNm="가상공동주택(7-3)")),
                    page({k: v for k, v in row.items() if k != "dongNm"})]
    assert lookup(unit).amount == 210_000_000
    assert "dongNm" not in remote.calls[0].url.params
    assert lookup(unit).reason == "conflict"
    assert lookup(unit).reason == "no_match"
    assert lookup(unit).reason == "invalid_response"


def test_block_evidence_and_distinct_units(remote):
    unknown = SimpleNamespace(**{**vars(UNIT), "dong": None})
    other = dict(ROW, dongNm="다른건물101동")
    alias = dict(ROW, dongNm="가상공동주택101동", prvuseAr=39.66, pblntfPc=210000000)
    remote.queue = [page(other), page(dict(ROW, dongNm="")), page(ROW, other), page(other, ROW),
                    page(ROW, alias), page(ROW, dict(ROW, hoNm="0302"), dict(other, prvuseAr="39.67"))]
    assert lookup().reason == "no_match"
    assert lookup().reason == "no_match"
    assert lookup().amount is None
    assert lookup(unknown).reason == "conflict"
    assert lookup().amount == lookup().amount == 210_000_000


@pytest.mark.parametrize("day,year", [(date(2021, 4, 29), "2020"), (date(2021, 4, 30), "2021")])
def test_publication_cutoff_and_batch_update(remote, day, year):
    row = dict(ROW, stdrYear=year, lastUpdtDt="2024-03")
    remote.queue = [page(row), page(dict(row, stdrYear="2022")), page(dict(row, stdrMt="06")),
                    page(row, dict(row, lastUpdtDt="2024-04", pblntfPc="210000001"))]
    assert lookup(day=day, batch=True) == vw.Candidate("matched", 210_000_000, date(int(year), 1, 1))
    assert remote.calls[0].url.params["stdrYear"] == year
    assert lookup(day=day).reason == "no_match"
    assert lookup(day=day).reason == "outside_cutoff"
    assert lookup(day=day).reason == "conflict"


@pytest.mark.parametrize("change", [
    dict(pnu="9999910100100070003"), dict(dongNm="102"), dict(hoNm="301"), dict(hoNm="0302"),
    dict(stdrYear="2025"), dict(floorNm="2"), dict(prvuseAr="39.67"), dict(aphusNm="가상다른주택"),
    dict(aphusCode="A2"), dict(pblntfPc="210000001"), dict(ldCode="9999910101"), dict(regstrSeCode="2"),
])
def test_disagreeing_rows_are_not_selected(remote, change):
    changed = dict(ROW, **change)
    rows = (ROW, changed) if change.keys() <= {"aphusCode", "pblntfPc"} else (changed,)
    remote.queue = [page(*rows)]
    assert lookup().reason in {"no_match", "conflict"}
    assert len(remote.calls) == 1


@pytest.mark.parametrize("value,reason", [
    ("39.6588", "matched"), ("39.6501", "matched"), ("39.6699", "matched"),
    ("39.65", "no_match"), ("39.67", "no_match"), ("39.6701", "no_match"),
])
def test_area_difference_must_be_less_than_one_hundredth(remote, value, reason):
    remote.queue = [page(dict(ROW, prvuseAr=value))]
    assert lookup().reason == reason


def test_nearby_areas_do_not_collapse_distinct_candidates(remote):
    near = dict(ROW, prvuseAr="39.6588")
    remote.queue = [page(near, ROW), page(ROW, near), page(near, dict(near, prvuseAr="39.65880"))]
    assert lookup() == lookup() == vw.Candidate("conflict")
    assert lookup().amount == 210_000_000


@pytest.mark.parametrize("change", [
    {}, {"pageNo": "2"}, {"numOfRows": "0"}, {"resultMsg": "error"}, {"resultCode": "01"},
    {"totalCount": "1"}, {"field": [ROW]}, {"totalCount": 0},
])
def test_empty_response_with_page_metadata(remote, change):
    body = dict(pageNo="1", resultCode="", totalCount="0", numOfRows="100", resultMsg="")
    remote.queue = [json.dumps({"response": {**body, **change}}).encode()]
    assert lookup() == vw.Candidate("invalid_response" if change else "no_rows")
    assert len(remote.calls) == 1


@pytest.mark.parametrize("response,reason", [
    (b'{"response":{"totalCount":"0","resultCode":""}}', "no_rows"),
    (b'{"response":{"totalCount":"0"}}', "invalid_response"),
    (b'{"response":{"totalCount":"1","resultCode":""}}', "invalid_response"),
    (b'{"response":{"totalCount":"0","resultCode":"INCORRECT_KEY"}}', "invalid_response"),
    (b'{"response":{"totalCount":"0","resultCode":"","fields":[]}}', "invalid_response"),
    (b'{"response":{"totalCount":"1","totalCount":"0","resultCode":""}}', "invalid_response"),
    (b'{"data":{"response":{"totalCount":"0","resultCode":""}}}', "invalid_response"),
    (b'{"response":{"totalCount":0,"resultCode":""}}', "invalid_response"),
    (b"<response><resultCode/><totalCount>0</totalCount></response>", "invalid_response"),
    (403, "service_error"), (429, "service_error"), (302, "service_error"),
    (b"{", "invalid_response"), (b"x" * 1_000_001, "invalid_response"),
    (page(ROW, resultCode="INCORRECT_KEY"), "service_error"),
    (page(ROW, resultMsg="INCORRECT_KEY"), "service_error"),
    (page(ROW, totalCount="2"), "invalid_response"), (page(ROW, pageNo="2"), "invalid_response"),
    (page(ROW, totalCount="101"), "incomplete_page"), (page(ROW, field=ROW), "invalid_response"),
    (page(ROW, error="bad"), "invalid_response"), (page(), "invalid_response"),
    (page(ROW).replace(b'"hoNm":', b'"hoNm":"0302","hoNm":'), "invalid_response"),
    (page(ROW).replace(b'apartHousingPrices', b'other'), "invalid_response"),
    (page(dict(ROW, pblntfPc="0")), "invalid_response"),
    (page(dict(ROW, pblntfPc="0,000,001.00")), "invalid_response"),
    (page(dict(ROW, aphusNm="")), "invalid_response"),
    (page(dict(ROW, dongNm=None)), "invalid_response"),
    (page(dict(ROW, dongCode="extra")), "invalid_response"),
    (page(dict(ROW, lastUpdtDt="2026-02-30")), "invalid_response"),
    (page(dict(ROW, stdrMt="13")), "invalid_response"),
    (httpx.ConnectError("error-marker"), "network_error"),
])
def test_no_retry_or_price_for_unconfirmed_result(remote, response, reason, caplog):
    remote.queue = [response]
    result = lookup()
    assert result == vw.Candidate(reason)
    assert result.status == ("unreadable" if reason == "invalid_response" else "missing")
    assert len(remote.calls) == 1 and "error-marker" not in caplog.text


@pytest.mark.parametrize("failure", [502, 503, 504, httpx.ReadTimeout("x"), httpx.ConnectTimeout("x")])
def test_retry_once_with_backoff_and_shared_budget(remote, monkeypatch, failure):
    clock = [0.0]
    monkeypatch.setattr(vw, "monotonic", lambda: clock[0])

    async def wait(delay):
        assert delay == 0.25
        clock[0] += delay

    monkeypatch.setattr(vw.asyncio, "sleep", wait)
    remote.queue = [failure, page(ROW), 503, 504]
    assert lookup(deadline=5, batch=True).amount == 210_000_000
    assert [r.extensions["timeout"]["read"] for r in remote.calls] == [5, 4.75]
    assert lookup().reason == "transient_error"
    assert len(remote.calls) == 4 and remote.calls[-1].extensions["timeout"]["read"] == 4


def test_missing_target_key_domain_and_expired_budget_make_no_request(remote, monkeypatch):
    assert lookup(deadline=monotonic() - 1).reason == "timeout"
    for key, value in (("floor", "3층"), ("ho", ""), ("dong", "00"), ("dong", "동"), ("building_name", "")):
        unit = SimpleNamespace(**{**vars(UNIT), key: value})
        assert lookup(unit).reason == "invalid_target"
    for key in ("VWORLD_API_KEY", "VWORLD_DOMAIN"):
        with monkeypatch.context() as m:
            m.delenv(key)
            assert lookup().reason == "not_configured"
    assert not remote.calls


def test_no_queue_cancel_and_stalled_body(monkeypatch):
    async def run():
        started = asyncio.Event()

        async def stall(*args):
            started.set()
            await asyncio.sleep(20)

        monkeypatch.setattr(vw, "_get", stall)

        def request(seconds):
            return vw.lookup(UNIT, DAY, area_m2=Decimal("39.66"), deadline=monotonic() + seconds)

        pending = [asyncio.create_task(request(5)) for _ in range(2)]
        await started.wait()
        assert (await request(5)).reason == "busy"
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        before = monotonic()
        assert (await request(0.05)).reason == "timeout"
        assert monotonic() - before < 1

    asyncio.run(run())
