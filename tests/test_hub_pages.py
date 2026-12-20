"""공개 예시와 같은 건수의 가상 XML로 완결성·중복·예산 소진을 확인한다."""
from datetime import date
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from engine.market import batch, public_data as pd
from tests.test_public_data import ADDRESS, DAY, LOT, PRICE, UNIT, responses, xml


def page(rows, number, count, width):
    return xml(*rows, page=number, count=count).replace(
        b"<items>", f"<numOfRows>{width}</numOfRows><items>".encode()
    )


def test_full_price_history_stream_reaches_page_839():
    visited = []
    # 일치하는 가격은 마지막 페이지에만 둔다.
    def fetch(url, params):
        if not url.endswith("getBrHsprcInfo"):
            return responses()(url, params)
        number = int(params["pageNo"])
        assert params["numOfRows"] == "100"
        visited.append(number)
        if number == 839:
            return page([{} for _ in range(26)] + [dict(PRICE, rnum="83827")], number, 83827, 100)
        return page([{} for _ in range(100)], number, 83827, 100)

    item = pd.lookup(ADDRESS, DAY, fetch=fetch)
    assert item.public_price == 95_000_000 and item.public_status == "checked"
    assert visited == list(range(1,840))


@pytest.mark.parametrize("error",["count","ordinal","page","width","short","timeout","duplicates","empty"])
def test_invalid_final_page_cannot_publish_an_earlier_match(error):
    def fetch(url, params):
        if not url.endswith("getBrExposPubuseAreaInfo"):
            pytest.fail("전유부 전체를 검증하기 전 후속 조회")
        n = int(params["pageNo"])
        if n < 12:
            return page([dict(UNIT, hoNm="301호" if n==1 else "302호", rnum=str(n))],n,12,1)
        if error == "timeout":
            raise TimeoutError
        row = dict(UNIT, hoNm="301호" if error=="duplicates" else "303호", rnum="10" if error=="ordinal" else "12")
        return page([] if error in ("empty","short") else [row], 11 if error=="page" else n,
                    13 if error=="count" else 12, 2 if error=="width" else 1)
    item = pd.lookup(ADDRESS, DAY, fetch=fetch)
    assert item.area_m2 is item.public_price is item.market_price is None
    assert item.building_status == ("missing" if error in ("timeout","duplicates") else "unreadable")


def test_empty_page_with_zero_row_capacity_is_missing():
    result = pd.lookup(ADDRESS, DAY, fetch=responses(units=page([], 1, 0, 0)))
    assert result == pd.Snapshot()


def test_oversized_lot_and_zero_results_are_missing():
    for count, rows in [(100001,[UNIT]*100),(0,[])]:
        item = pd.lookup(ADDRESS,DAY,fetch=responses(units=page(rows,1,count,100)))
        assert item == pd.Snapshot()


def test_batch_uses_retry_and_budget_without_sending_a_real_key(monkeypatch):
    answers = iter([TimeoutError(), OSError(), b"ok"])
    def request(url, params):
        v = next(answers)
        if isinstance(v, Exception):
            raise v
        return v
    monkeypatch.setattr(batch, "_remote", lambda **kw: request)
    monkeypatch.setattr(batch, "sleep", lambda seconds: None)
    fetch = batch.BatchFetch(calls=3)
    assert fetch("sample",{}) == b"ok"
    with pytest.raises(TimeoutError):
        fetch("sample",{})
    assert fetch.retries == 2 and fetch.requests["sample"] == 3


@pytest.mark.parametrize("code",[401,403,429])
def test_batch_does_not_retry_auth_or_quota(monkeypatch,code):
    def request(*args):
        raise HTTPError("private", code, "failure", {}, None)
    monkeypatch.setattr(batch,"_remote",lambda **kw: request)
    client = batch.BatchFetch()
    with pytest.raises(OSError) as error:
        client("sample",{})
    assert "private" not in str(error.value)
    assert client.retries == 0 and client.requests["sample"] == 1


def test_remote_rejects_non_public_hosts_and_empty_bodies(monkeypatch):
    from io import BytesIO
    calls = []
    def serve(url,timeout):
        calls.append(True)
        return BytesIO(b"")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY","sample")
    monkeypatch.setattr(pd,"build_opener",lambda *args: SimpleNamespace(open=serve))
    request = pd._remote()
    with pytest.raises(OSError):
        request("https://invalid.example",{})
    assert not calls
    with pytest.raises(OSError):
        request(pd._HUB + "getBrHsprcInfo", LOT)
    assert calls == [True]
