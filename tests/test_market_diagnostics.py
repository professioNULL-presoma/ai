"""공공데이터 요청과 비식별 진단을 외부 네트워크 없이 검증한다."""

import csv
import logging
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from engine import market
from engine.market import public_data as pd
from scripts import integration_check as ic
from tests.market_cases import market_inputs
from tests.registry_demo import LOAN
from tests.test_check_pdf import pdf
from tests.test_public_data import ADDRESS, DAY, PRICE, SALE, UNIT, xml
from tests.test_service_market import REQ


@pytest.mark.parametrize("key", ["virtual+/=", "virtual%2B%2F%3D"])
@pytest.mark.parametrize("use,service,name", [
    ("오피스텔", "OffiTrade", "offiNm"),
    ("다세대주택", "RHTrade2", "mhouseNm"),
    ("연립주택", "RHTrade2", "mhouseNm"),
    ("아파트", "AptTradeDev", "aptNm"),
])
def test_transport_uses_documented_queries(monkeypatch, caplog, key, use, service, name):
    monkeypatch.delenv("VWORLD_API_KEY", raising=False)
    months = []

    def serve(url, timeout):
        parsed = urlsplit(url)
        assert parsed.scheme == "https" and parsed.netloc == "apis.data.go.kr"
        assert 0 < timeout <= 4
        params = parse_qs(parsed.query, strict_parsing=True)
        assert params.pop("serviceKey") == ["virtual+/="]
        assert parsed.query.count("serviceKey=virtual%2B%2F%3D") == 1
        if "BldRgstHubService" in parsed.path:
            assert params == {"sigunguCd": ["99999"], "bjdongCd": ["10100"], "platGbCd": ["0"],
                              "bun": ["0007"], "ji": ["0002"], "pageNo": ["1"], "numOfRows": ["100"]}
            if parsed.path.endswith("/getBrExposPubuseAreaInfo"):
                return BytesIO(xml(dict(UNIT, mainPurpsCdNm=use)))
            assert parsed.path.endswith("/getBrHsprcInfo") and use != "오피스텔"
            return BytesIO(xml())
        assert parsed.path == f"/1613000/RTMSDataSvc{service}/getRTMSDataSvc{service}"
        month, = params.pop("DEAL_YMD")
        months.append(month)
        assert params == {"LAWD_CD": ["99999"], "pageNo": ["1"], "numOfRows": ["1000"]}
        sale = dict(SALE)
        sale[name] = sale.pop("aptNm")
        if service == "RHTrade2":
            sale["houseType"] = use.removesuffix("주택")
        return BytesIO(xml(sale) if month == "202601" else xml())

    caplog.set_level("INFO", logger=pd.__name__)
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", key)
    monkeypatch.setattr(pd, "build_opener", lambda _: SimpleNamespace(open=serve))
    result = pd.lookup(ADDRESS, DAY)
    assert result.market_price == 130_000_000
    assert months == ["202601", "202512", "202511"]
    assert all(v not in caplog.text for v in ("virtual", "serviceKey", "99999", "샘플빌"))


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 503])
def test_http_codes_are_kept_and_not_counted_as_zero_trades(monkeypatch, caplog, status):
    def serve(url, timeout):
        if "BldRgstHubService" in url:
            return BytesIO(xml(dict(UNIT, mainPurpsCdNm="오피스텔")))
        raise HTTPError(url, status, "private-marker", {}, None)

    caplog.set_level("INFO", logger=pd.__name__)
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "virtual")
    monkeypatch.setattr(pd, "build_opener", lambda _: SimpleNamespace(open=serve))
    result = pd.lookup(ADDRESS, DAY)
    assert result.market_price is None and not result.market_no_match
    assert sum(f"outcome=http_{status}" in line for line in caplog.messages) == 1
    assert all(v not in caplog.text for v in ("virtual", "private-marker", "serviceKey"))


@pytest.mark.parametrize("header,reason", [
    ("<header><resultCode>20</resultCode></header>", "20"),
    ("<cmmMsgHeader><returnReasonCode>30</returnReasonCode></cmmMsgHeader>", "30"),
    ("<header><resultCode>private-marker</resultCode></header>", "unknown"),
    ("<header><resultCode>00</resultCode></header><cmmMsgHeader>"
     "<returnReasonCode>22</returnReasonCode></cmmMsgHeader>", "unknown"),
])
def test_service_error_does_not_reveal_response(caplog, header, reason):
    caplog.set_level("INFO", logger=pd.__name__)
    raw = f"<response>{header}<body><totalCount>0</totalCount></body></response>".encode()
    result = pd.lookup(ADDRESS, DAY, fetch=lambda *_: raw)
    assert result == pd.Snapshot()
    assert f"outcome=service_error reason={reason}" in caplog.text
    assert "private-marker" not in caplog.text and "no_rows" not in caplog.text


@pytest.mark.parametrize("empty", [True, False])
def test_summary_cli_separates_pages_and_matches_and_hides_identifiers(monkeypatch, tmp_path, capsys, empty):
    (tmp_path / "registry.pdf").write_bytes(pdf(LOAN))
    answers = tmp_path / "input.csv"
    with answers.open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["case_id", "label", "split", "registry_pdf", "address",
                         "deposit", "monthly_rent", "contract_date"])
        writer.writerow(["X_PRIVATE", "가상표식", "개발", "registry.pdf", REQ.address + " [가상동 101]",
                         REQ.deposit, 0, REQ.contract_date])
    monkeypatch.setattr(market, "resolve", market_inputs(0)["resolve_address"])
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "private-marker")

    def serve(url, timeout):
        if "getBrExposPubuseAreaInfo" in url:
            unit = dict(UNIT, dongNm="", bun="101", ji="0", mainPurpsCdNm="다세대주택")
            return BytesIO(xml(unit))
        if "getBrHsprcInfo" in url:
            previous = dict(PRICE, bun="101", ji="0", stdDay="20250101")
            return BytesIO(xml() if empty else xml(previous))
        assert "getRTMSDataSvcRHTrade2" in url
        raise HTTPError(url, 403, "private-marker", {}, None)

    monkeypatch.setattr(pd, "build_opener", lambda _: SimpleNamespace(open=serve))
    logger = logging.getLogger("engine.market")
    before = (logger.level, logger.propagate, list(logger.handlers))
    ic.main(["--answers", str(answers), "--limit", "0", "--market-summary"])
    assert before == (logger.level, logger.propagate, logger.handlers)
    output = capsys.readouterr().out
    assert "juso unique 2회" in output and "[가상동 101]" not in output
    assert "getBrHsprcInfo received 2회" in output
    if empty:
        assert "getBrHsprcInfo no_rows 2회" in output and "getBrHsprcInfo no_match" not in output
    else:
        assert "getBrHsprcInfo no_match reason=year_mismatch 2회" in output
        assert "getBrHsprcInfo no_rows" not in output
    assert "getRTMSDataSvcRHTrade2 http_403 2회" in output
    assert "1단계 점수 대상 시세 1개 이상 확인 0/1" in output
    assert "2단계 점수 대상 시세 1개 이상 확인 0/1" in output
    assert all(v not in output for v in ("X_PRIVATE", "가상표식", "private-marker", REQ.address, "serviceKey"))


def test_missing_optional_house_type_is_neither_a_match_nor_a_confirmed_zero(caplog):
    caplog.set_level("INFO", logger=pd.__name__)

    def serve(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml(dict(UNIT, mainPurpsCdNm="연립주택"))
        if url.endswith("getBrHsprcInfo"):
            return xml()
        assert url.endswith("getRTMSDataSvcRHTrade2")
        trade = dict(SALE)
        trade["mhouseNm"] = trade.pop("aptNm")
        return xml(trade) if params["DEAL_YMD"] == "202601" else xml()

    result = pd.lookup(ADDRESS, DAY, fetch=serve)
    assert result.market_price is None and not result.market_no_match
    assert caplog.messages.count("market api=getRTMSDataSvcRHTrade2 outcome=unconfirmed_house_type") == 1


def test_invalid_address_summary_excludes_input(caplog):
    from engine.market import address

    caplog.set_level("INFO", logger=address.__name__)
    raw = REQ.address + " [private-marker]"
    result = address.resolve(raw, fetch=lambda _: pytest.fail("잘못된 주소 외부 전송"))
    assert result.reason == "invalid_input" and "private-marker" not in caplog.text
    summary = ic._MarketSummary()
    for record in caplog.records:
        summary.emit(record)
    assert list(summary.render())[1:] == ["juso invalid_input 1회"]


def test_only_known_events_can_appear_in_summary():
    summary = ic._MarketSummary()
    for line in ("market api=juso elapsed_ms=10 outcome=http_429",
                 "market api=getBrExposPubuseAreaInfo outcome=no_unique_unit reason=duplicate_unit",
                 "market api=getRTMSDataSvcRHTrade2 outcome=service_error reason=30",
                 "market api=getBrHsprcInfo outcome=no_match reason=year_mismatch",
                 "market api=getBrHsprcInfo outcome=no_match reason=unit_id_mismatch",
                 "market api=getBrHsprcInfo outcome=invalid_response reason=invalid_price",
                 "market api=getBrHsprcInfo outcome=no_match reason=year_mismatch private-marker",
                 "market api=private-marker outcome=received",
                 "market api=juso outcome=http_",
                 "market api=juso outcome=received reason=private-marker"):
        summary.emit(logging.makeLogRecord({"msg": line}))
    assert sum(summary.counts.values()) == 6
    assert "private-marker" not in " ".join(summary.render())


@pytest.mark.parametrize("mode", ["other_lot", "missing_type", "late_match", "late_error"])
def test_summary_only_counts_confirmed_zero_once_per_lookup(caplog, mode):
    from tests.test_area_trades import MONTHS, compare

    caplog.set_level("INFO", logger="engine.market")
    sales = {month: [dict(jibun="8-9")] for month in MONTHS}
    if mode == "missing_type":
        sales[MONTHS[0]] = [dict(houseType="")]
    elif mode == "late_match":
        sales[MONTHS[-1]] = [{}]

    def fail(month, page):
        if mode == "late_error" and month == MONTHS[-1]:
            raise TimeoutError

    result, calls = compare(sales, use="다세대주택", fail=fail)
    assert calls == MONTHS
    summary = ic._MarketSummary()
    for record in caplog.records:
        summary.emit(record)
    assert result.market_no_match is (mode == "other_lot")
    assert summary.counts["getRTMSDataSvcRHTrade2", "confirmed_zero_trades", ""] == int(result.market_no_match)


def test_summary_separates_unavailable_individual_price_and_zero_sales(caplog):
    from tests.test_detached_sales import compare

    caplog.set_level("INFO", logger="engine.market")
    assert compare().months == 12
    summary = ic._MarketSummary()
    for record in caplog.records:
        summary.emit(record)
    summary.emit(logging.makeLogRecord({"msg": "market api=getIndvdHousingPriceAttr outcome=unavailable"}))
    assert summary.counts["getRTMSDataSvcSHTrade", "confirmed_zero_trades", ""] == 1
    assert summary.counts["getIndvdHousingPriceAttr", "unavailable", ""] == 1
