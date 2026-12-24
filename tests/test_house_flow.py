"""가상 주소·대장·등기 자료로 건물과 호별 가격이 서로 섞이지 않는지 확인한다."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from engine import market
from engine.market.address import resolve
from engine.market.public_data import Snapshot, WholeHouse, lookup
from engine.market.detached_sales import DetachedSales
from engine.market.individual import Price
from engine.market.ratios import HugInputs, RatioPolicy
from engine.market.whole_house import WholeHouseEvidence
from engine.schema import CheckRequest, CheckResponse, ItemId, RegistryFacts, Score
from tests.check_flow import check_document
from tests.test_address import ROAD, payload

DAY = date(2026, 12, 18)
REQ = CheckRequest(address=f"{ROAD} 301호", contract_date=DAY, registry_s3_key="fixtures/sample.pdf",
                   deposit=10_000_000, monthly_rent=0)
FACTS = RegistryFacts(senior_debt_total=20_000_000, mortgage_dates=[date(2024, 3, 2)])
POLICY = RatioPolicy(jeonse_limit="0.7", senior_limit="0.8")
HUG = HugInputs(house_price=100_000_000, price_source="가상 심사 적용가", capital_area=False,
                debt_confirmed=True)
HOUSE = WholeHouse(
    building_id="가상대장-1", total_area_m2=Decimal("235.4"), land_area_m2=Decimal("145"),
    sales=DetachedSales(status="checked", price=200_000_000, trade_count=2,
                        latest_date=date(2026, 12, 1), months=3),
    price=Price(status="checked", amount=80_000_000, standard=date(2026, 1, 1), updated=date(2026, 5, 1)),
)
BUILDING = Snapshot(building_status="checked", building_use="다가구주택", whole_house=HOUSE)
PROOF = WholeHouseEvidence(
    building_id=HOUSE.building_id, as_of=DAY, owner_confirmed=True, prior_deposits=30_000_000,
    application_date=DAY, households_confirmed=True, junior_priority=5_000_000, vacant_priority=5_000_000,
)
OFFICE = Snapshot(
    building_status="checked", building_use="오피스텔", area_m2=Decimal("33.2"),
    market_status="checked", market_price=50_000_000, market_date=date(2026, 11, 1), trade_count=1,
    public_status="checked", public_price=60_000_000, public_date=date(2026, 1, 1),
    public_source="국세청 오피스텔 기준시가",
)


def resolve_sample(raw):
    return resolve(raw, fetch=lambda _: payload())


def inspect(snapshot=BUILDING, *, req=REQ, facts=FACTS, evidence=PROOF, **options):
    calls = []

    def query(address, day):
        calls.append((address.ho, day))
        return snapshot

    report = market.inspect_market(
        req, facts, resolve_address=resolve_sample, query=query, as_of=date(2026, 12, 20),
        policy=POLICY, whole_evidence=evidence, **options,
    )
    assert calls == [("301", DAY - timedelta(days=1))]
    assert tuple(i.id for i in report.items) == market.ITEM_IDS
    return report.items


@pytest.mark.parametrize("use", ["단독주택", "다가구주택"])
def test_whole_prices_have_separate_roles(use):
    sale, limit, senior, priority = inspect(replace(BUILDING, building_use=use), hug=HUG)
    # 채권 2천 + 다른 선순위 3천 + 내 보증금 1천만 원. 매매 2억 / 개별주택가격 8천만 원.
    assert sale.status == "missing" and sale.value is sale.threshold is sale.passed is None
    assert "30.00%" in sale.evidence and "실거래가" in sale.source
    assert senior.value == 0.75 and senior.passed is True and "개별주택가격" in senior.source
    assert limit.threshold == 30_000_000 and limit.passed is True and HUG.price_source in limit.source
    assert priority.status == "checked" and priority.passed is None
    assert all(HOUSE.building_id not in i.model_dump_json() for i in (sale, limit, senior))


@pytest.mark.parametrize("evidence", [
    None, PROOF.model_copy(update={"building_id": "가상대장-2"}),
    PROOF.model_copy(update={"as_of": date(2026, 12, 17)}),
    PROOF.model_copy(update={"owner_confirmed": False}),
    PROOF.model_copy(update={"prior_deposits": None}),
])
def test_unit_zero_cannot_replace_missing_or_inconsistent_house_evidence(evidence):
    items = inspect(evidence=evidence, prior_deposits=0, hug=HUG)
    assert all(i.status == "missing" and i.passed is i.value is None for i in items[:3])
    assert items[3].status == "checked"


@pytest.mark.parametrize("stale", [replace(OFFICE, building_use="다가구주택"), replace(OFFICE, whole_house=HOUSE)])
def test_conflicting_building_types_never_use_cached_prices(stale):
    assert all(i.passed is i.value is None for i in inspect(stale, prior_deposits=0, hug=HUG)[:3])


@pytest.mark.parametrize("status", ["unreadable", "missing"])
def test_failed_building_lookup_ignores_stale_house(status):
    items = inspect(replace(BUILDING, building_status=status), hug=HUG)
    assert all(i.passed is i.value is None for i in items[:3])


def test_missing_document_and_unreadable_debt_override_old_facts():
    for item in inspect(req=REQ.model_copy(update={"registry_s3_key": None}), hug=HUG):
        assert item.status == "missing" and item.value is item.passed is None
    for item in inspect(debt_status="unreadable", hug=HUG)[1:]:
        assert item.status == "unreadable" and item.value is item.passed is None


def test_unreadable_public_price_keeps_sales_comparison_but_provides_no_hug_price():
    house = replace(HOUSE, price=replace(HOUSE.price, status="unreadable"))
    sale, limit, senior, _ = inspect(replace(BUILDING, whole_house=house))
    assert "30.00%" in sale.evidence and sale.value is None
    assert limit.status == "missing" and limit.passed is None
    assert senior.status == "unreadable" and senior.value is senior.passed is None


def test_officetel_uses_only_its_own_unit_values():
    sale, limit, senior, _ = inspect(OFFICE, evidence=None, prior_deposits=0)
    assert sale.value == 0.2 and sale.passed is True
    assert senior.value == 0.5 and senior.passed is True
    assert "기준시가" in senior.evidence and OFFICE.public_source in senior.source
    assert "2026-01-01" in senior.source
    assert limit.status == "missing" and limit.threshold is None
    missing = inspect(replace(OFFICE, public_status="missing"), evidence=None, prior_deposits=0)
    assert missing[0] == sale and missing[2].value is missing[2].passed is None


@pytest.mark.parametrize("unit", ["301", "302"])
def test_contract_date_and_whole_house_flow_into_thirteen_items(unit):
    from tests.test_detached_sales import SALE
    from tests.test_individual import ROW, xml as price_xml
    from tests.test_public_data import xml

    def fetch(url, params):
        if url.endswith("getBrExposPubuseAreaInfo"):
            return xml()
        if url.endswith("getBrTitleInfo"):
            return xml(dict(
                sigunguCd="99999", bjdongCd="10100", bun="42", ji="3", platGbCd="0",
                regstrGbCd="1", regstrKindCd="2", mainAtchGbCd="0", mgmBldrgstPk=HOUSE.building_id,
                bylotCnt="0", atchBldCnt="0", newPlatPlc=ROAD, bldNm="샘플빌", useAprDay="20180101",
                mainPurpsCdNm="단독주택", etcPurps="다가구주택", fmlyCnt="4", totArea="211.55", platArea="140",
            ))
        assert url.endswith("getRTMSDataSvcSHTrade")
        if params["DEAL_YMD"] != "202612":
            return xml()
        return xml(dict(SALE, totalFloorAr="211.55", plottageAr="140", dealMonth="12", dealAmount="20,000"))

    def price_fetch(url, params):
        assert url.endswith("getIndvdHousingPriceAttr") and params["pnu"] == "9999910100100420003"
        return price_xml(dict(ROW, pnu=params["pnu"], housePc="80000000"))

    def query(addr, day):
        snapshot = lookup(addr, day, fetch=fetch, individual_fetch=price_fetch)
        assert snapshot.market_price is snapshot.public_price is None
        assert snapshot.whole_house.sales.price == 200_000_000
        assert snapshot.whole_house.price.amount == 80_000_000
        return snapshot

    # 두 번째 담보는 계약 다음 날 접수됐다. 첫 번째 담보만 합산한다.
    document = dict(
        status="parsed", title={"page": 1, "floor": 3, "unit": unit},
        gap=[dict(page=1, rank="1", purpose="소유권보존", registration_date="2018-01-01")],
        eul=[dict(page=2, rank="1", purpose="근저당권설정", registration_date="2024-03-02", amount=20_000_000),
             dict(page=2, rank="2", purpose="근저당권설정", registration_date="2026-12-19", amount=90_000_000)],
    )

    response = check_document(REQ, document, resolve_address=resolve_sample, query=query, as_of=DAY,
                              whole_evidence=PROOF, policy=POLICY, hug=HUG)
    assert len(response.items) == 13 and {i.id for i in response.items} == set(ItemId)
    assert CheckResponse.model_validate_json(response.model_dump_json()) == response
    if unit != "301":
        assert all(i.passed is i.value is None for i in response.items if i.id in market.ITEM_IDS)
        assert response.score == Score(checked=0, passed=0, missing=11)
        return
    assert next(i.value for i in response.items if i.id == ItemId.PRIOR_MORTGAGE) == 20_000_000
    # 등기 세 항목과 보증 금액, 합산 비율만 집계한다. 호별 전세가율과 안내 항목은 제외한다.
    assert response.score == Score(checked=5, passed=4, missing=6)


@pytest.mark.parametrize("snapshot", [Snapshot(), Snapshot(building_status="unreadable"), OFFICE])
def test_whole_evidence_requires_matching_building_even_with_other_amounts(snapshot):
    for item in inspect(snapshot, prior_deposits=0, hug=HUG)[:3]:
        assert item.status in ("missing", "unreadable")
        assert item.passed is item.value is None


def test_building_price_cli_does_not_count_whole_house_as_unit(monkeypatch, capsys):
    from scripts import check_market_sources as cli

    monkeypatch.setenv("JUSO_CONFM_KEY", "fake")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "fake")
    monkeypatch.setenv("VWORLD_API_KEY", "do-not-print")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "getpass", lambda _: REQ.address)
    monkeypatch.setattr(cli, "resolve", resolve_sample)
    monkeypatch.setattr(cli, "lookup", lambda *_: BUILDING)
    assert cli.main(["--live"]) == 0
    text = capsys.readouterr().out
    assert "호실 0 공시 5 거래 5 건물 전체 5" in text
    assert "do-not-print" not in text and ROAD not in text
