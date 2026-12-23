"""팀 가상 물건의 입력에서 조회 응답만 합성한다. 네트워크와 예시 market_items는 사용하지 않는다."""

from datetime import date
from functools import partial
from pathlib import Path

from engine import market, registry
from engine.market.address import resolve
from engine.market.public_data import lookup
from engine.market.ratios import HugInputs, RatioPolicy
from engine.schema import CheckRequest
from tests.registry_demo import sample
from tests.test_address import ROW, payload
from tests.test_public_data import PRICE, SALE, UNIT, xml

CASES = sorted(Path(__file__).parent.glob("fixtures/*/request.json"))
# 매매 비교금액(만원), 공동주택가격(만원). #23 가상 자료를 재현하는 테스트 값이다.
PRICES = [(15_000, 10_000), (20_000, 13_000), (18_000, 12_000), (15_000, 11_000), (16_000, 11_000)]
DAY = date(2026, 12, 18)
POLICY = RatioPolicy(jeonse_limit="0.7", senior_limit="1.26")


def inspect_case(index, mode="normal", *, deposit=None, override_facts=None, configured=True,
                 debt_status=None, request=None, registry_result=None):
    req = request or CheckRequest.model_validate_json(CASES[index].read_bytes())
    if deposit is not None:
        req = req.model_copy(update={"deposit": deposit})
    if registry_result is None:
        original = CheckRequest.model_validate_json(CASES[index].read_bytes())
        if (req.address, req.registry_s3_key) == (original.address, original.registry_s3_key):
            registry_result = sample(req)
        else:
            registry_result = registry.evaluate(req, {"status": "missing"})
    registry_items, facts = registry_result
    if override_facts is not None:
        facts = override_facts
    report = market.inspect_market(req, facts, debt_status=debt_status,
                                   **market_inputs(index, mode, configured=configured))
    return req, registry_items, facts, report


def market_inputs(index, mode="normal", *, configured=True):
    """모듈 단독 실행과 PDF 통합 테스트에 동일한 조회 응답을 사용한다."""
    road = f"부산광역시 가상구 테스트로 {101 + index}"
    number = str(101 + index)
    row = dict(ROW, roadAddrPart1=road, jibunAddr=f"부산광역시 가상구 가상동 {number}",
               lnbrMnnm=number, lnbrSlno="0", bdMgtSn=number.zfill(25))
    sale, price = PRICES[index]

    def search(keyword):
        assert keyword == road
        if mode == "timeout":
            raise TimeoutError
        if mode == "ambiguous":
            return payload([row, dict(row, bdMgtSn="8" * 25)], 2)
        if mode == "no_result":
            return payload([], 0)
        return payload([row])

    def data(url, params):
        assert mode not in ("timeout", "ambiguous", "no_result")
        if mode == "api_error":
            raise OSError
        if mode == "broken":
            return b"invalid xml"
        if url.endswith("getBrExposPubuseAreaInfo"):
            assert params["bun"] == number.zfill(4) and params["ji"] == "0000"
            return xml(dict(UNIT, dongNm="", hoNm="302호" if mode == "different_unit" else "301호",
                            bun=number, ji="0", bldNm="샘플빌"))
        if url.endswith("getBrHsprcInfo"):
            if mode == "no_price":
                return xml()
            return xml(dict(PRICE, bun=number, ji="0", hsprc=str(price * 10_000)))
        assert url.endswith("getRTMSDataSvcAptTradeDev")
        if mode == "sale_timeout" and params["DEAL_YMD"] == "202601":
            raise TimeoutError
        if mode in ("sale_timeout", "no_sales") or params["DEAL_YMD"] != "202612":
            return xml()
        trade = dict(SALE, dealMonth="12", dealDay="15", dealAmount=f"{sale:,}", jibun=number)
        if mode == "area_adjustment":
            # 55㎡ 1억 1천만 원과 65㎡ 1억 5,600만 원을 각각 59.9㎡로 환산한다.
            return xml(dict(trade, excluUseAr="55", dealAmount="11,000"),
                       dict(trade, excluUseAr="65", dealAmount="15,600"),
                       dict(trade, cdealType="O"))
        return xml(trade, dict(trade, dealAmount="99,999", cdealType="O"))

    options = {}
    if configured:
        # 아래의 지역·적용가격과 타 임차인 금액은 이 가상 사례에서만 별도로 확인한 것으로 설정한다.
        hug = HugInputs(house_price=price * 14_000, price_source="가상 적용가격", capital_area=False,
                        debt_confirmed=True, rent_conversion_rate="0.065") if mode == "normal" else None
        options = dict(policy=POLICY, prior_deposits=0, hug=hug)
    return dict(as_of=DAY, resolve_address=partial(resolve, fetch=search), query=partial(lookup, fetch=data, max_months=12),
                **options)
