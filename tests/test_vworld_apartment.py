"""가상 필지와 가상 브이월드 응답만 사용한다."""
import asyncio
import logging
from datetime import date
from decimal import Decimal
from time import monotonic
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import httpx
import pytest

from engine.market import vworld_apartment as vw

UNIT = SimpleNamespace(adm_cd="9999910100", mountain=False, bun="0007", ji="0002",
                       dong="101", floor="3", ho="0301", building_name="가상공동주택")
ROW = dict(pnu="9999910100100070002", stdrYear="2026", stdrMt="01", dongNm="101", floorNm="3",
           hoNm="0301", aphusNm=UNIT.building_name, aphusCode="A1", prvuseAr="39.66",
           pblntfPc="210000000", lastUpdtDt="2026-05-14")
DAY = date(2026, 11, 20)


def xml(*rows):
    root = ET.fromstring(f"<response><pageNo>1</pageNo><numOfRows>100</numOfRows>"
                         f"<totalCount>{len(rows)}</totalCount><fields/></response>")
    for row in rows:
        field = ET.SubElement(root.find("fields"), "field")
        for name, value in row.items():
            ET.SubElement(field, name).text = value
    return ET.tostring(root, encoding="utf-8")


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


def test_exact_duplicates_preserve_unit_and_cutoff(remote, caplog):
    caplog.set_level(logging.DEBUG)
    newer = dict(ROW, lastUpdtDt="2026-11-20", pblntfPc="210,000,000.00")
    remote.queue = [xml(newer, ROW, newer), xml(ROW, newer), xml(newer)]
    assert lookup() == vw.Candidate("matched", 210_000_000, date(2026, 1, 1), DAY)
    assert lookup(day=date(2026, 10, 1)).updated == date(2026, 5, 14)
    assert lookup(day=date(2026, 10, 1)).reason == "outside_cutoff"
    req = remote.calls[0]
    assert str(req.url).split("?")[0] == vw._URL
    assert dict(req.url.params) == dict(pnu=ROW["pnu"], stdrYear="2026", dongNm="101", hoNm="0301",
                                        domain="demo.invalid", key="key-marker+/=", format="xml",
                                        numOfRows="100", pageNo="1")
    assert not any(s in caplog.text for s in ("key-marker", ROW["pnu"], "demo.invalid", "0301"))
    logging.getLogger("httpcore.http11").debug("unrelated-marker")
    assert "unrelated-marker" in caplog.text


@pytest.mark.parametrize("change", [
    dict(pnu="9999910100100070003"), dict(dongNm="102"), dict(hoNm="301"), dict(hoNm="0302"),
    dict(stdrYear="2025"), dict(floorNm="2"), dict(prvuseAr="39.67"), dict(aphusNm="가상다른주택"),
    dict(aphusCode="A2"), dict(pblntfPc="210000001"), dict(ldCode="9999910101"), dict(regstrSeCode="2"),
])
def test_disagreeing_rows_are_not_selected(remote, change):
    remote.queue = [xml(ROW, dict(ROW, **change))]
    assert lookup().reason in {"no_match", "conflict"}
    assert len(remote.calls) == 1


@pytest.mark.parametrize("response,reason", [
    (xml(), "no_rows"), (403, "service_error"), (429, "service_error"), (302, "service_error"),
    (b"<response><resultCode>INCORRECT_KEY</resultCode></response>", "service_error"),
    (b"<response>", "invalid_response"), (b"<html/>", "invalid_response"),
    (b"<!DOCTYPE response>" + xml(ROW), "invalid_response"), (b"x" * 1_000_001, "invalid_response"),
    (xml(ROW).replace(b"<totalCount>1", b"<totalCount>2"), "invalid_response"),
    (xml(ROW).replace(b"<hoNm>", b"<hoNm>0301</hoNm><hoNm>"), "invalid_response"),
    (xml(dict(ROW, pblntfPc="0")), "invalid_response"),
    (xml(dict(ROW, pblntfPc="0,000,001.00")), "invalid_response"),
    (xml(dict(ROW, aphusNm="")), "invalid_response"),
    (xml(ROW).replace(b"<fields>", b"<fields><error/>"), "invalid_response"),
    (xml().replace(b"<fields />", b"<fields><error/></fields>"), "invalid_response"),
    (xml(ROW).replace(b"</pageNo>", b"<error/></pageNo>"), "invalid_response"),
    (xml(ROW).replace(b"</fields>", b"</fields><field><hoNm>302</hoNm></field>"), "invalid_response"),
    (xml(dict(ROW, dongCode="extra")), "invalid_response"),
    (xml(ROW).replace(b"<totalCount>1", b"<totalCount>101"), "incomplete_page"),
    (xml(dict(ROW, lastUpdtDt="2026-02-30")), "invalid_response"),
    (xml(dict(ROW, stdrMt="13")), "invalid_response"),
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
    remote.queue = [failure, xml(ROW), 503, 504]
    assert lookup(deadline=5, batch=True).amount == 210_000_000
    assert [r.extensions["timeout"]["read"] for r in remote.calls] == [5, 4.75]
    assert lookup().reason == "transient_error"
    assert len(remote.calls) == 4 and remote.calls[-1].extensions["timeout"]["read"] == 4


def test_missing_target_key_domain_and_expired_budget_make_no_request(remote, monkeypatch):
    assert lookup(deadline=monotonic() - 1).reason == "timeout"
    for key in ("floor", "ho", "dong", "building_name"):
        unit = SimpleNamespace(**{**vars(UNIT), key: ""})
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
