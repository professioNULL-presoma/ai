"""정식 /check와 eval을 같은 계약일·등기·대장 조건으로 검증한다. 모든 외부 응답은 가상이다."""

import csv
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app.services import storage
from engine import market, registry
from engine.check import run_check
from engine.market.ratios import RatioPolicy
from engine.schema import CheckRequest, CheckResponse, RegistryFacts
from tests.market_cases import CASES, market_inputs
from tests.test_check_pdf import pdf
from tests.test_run_eval import ANSWERS, run_eval

REQ = CheckRequest.model_validate_json(CASES[0].read_bytes()).model_copy(
    update={"contract_date": date(2026, 12, 18)}
)
LEASE = "1 주택임차권 2025년3월2일 보증금 금20,000,000원"


def mock_data(monkeypatch, mode="normal"):
    opts = market_inputs(0, mode, configured=False)
    resolve = Mock(wraps=opts["resolve_address"])
    lookup = Mock(wraps=opts["query"])
    monkeypatch.setattr(market, "resolve", resolve)
    monkeypatch.setattr(market, "lookup", lookup)
    return resolve, lookup


def test_check_reads_each_source_once_and_shows_only_registered_amount(client, monkeypatch):
    resolve, lookup = mock_data(monkeypatch)
    download = Mock(return_value=(pdf(LEASE), "application/pdf"))
    monkeypatch.setattr(storage, "download_from_s3", download)
    response = client.post("/check", json=REQ.model_dump(mode="json"))
    assert response.status_code == 200
    items = {item.id: item for item in CheckResponse.model_validate_json(response.content).items}
    assert len(items) == 13 and REQ.registry_s3_key not in response.text
    resolve.assert_called_once_with(REQ.address)
    lookup.assert_called_once()
    assert lookup.call_args.args[1] == REQ.contract_date - timedelta(days=1)
    download.assert_called_once_with(REQ.registry_s3_key)
    building = items["illegal_building"]
    assert building.status == "missing" and building.passed is None
    assert "정부24" in building.evidence and "원본" in building.evidence
    assert items["title_restriction"].passed is False
    assert items["jeonse_ratio"].value == pytest.approx(8/15)
    assert items["jeonse_ratio"].threshold == 0.70 and items["jeonse_ratio"].passed is True
    assert items["guarantee_insurance"].threshold is None
    ratio = items["senior_debt_ratio"]
    assert "주택임차권 보증금 20,000,000원" in ratio.evidence and "100.00%" in ratio.evidence
    assert ratio.status == "missing" and ratio.passed is ratio.value is ratio.threshold is None


@pytest.mark.parametrize("status", ["missing", "unreadable"])
def test_stale_registered_amount_is_not_reused(monkeypatch, status):
    mock_data(monkeypatch)
    facts = RegistryFacts(senior_debt_total=0, tenant_deposit_total=90_000_000)
    req = REQ.model_copy(update={"registry_s3_key": None}) if status == "missing" else REQ
    senior = market.inspect_market(req, facts, debt_status="checked" if status == "missing" else status).items[2]
    assert senior.status == status and "90,000,000" not in senior.evidence


@pytest.mark.parametrize("confirmed", [0, 10_000_000])
def test_verified_total_overrides_registry_entry_without_double_counting(monkeypatch, confirmed):
    mock_data(monkeypatch)
    facts = RegistryFacts(senior_debt_total=0, tenant_deposit_total=20_000_000)
    result = market.inspect_market(REQ, facts, prior_deposits=confirmed, policy=RatioPolicy.review())
    sale, guarantee, senior, _ = result.items
    assert sale.threshold == 0.9 and senior.threshold == 1.26
    assert senior.value == (REQ.deposit + confirmed) / 100_000_000
    assert "20,000,000" not in senior.evidence and guarantee.threshold is None


def test_contract_cutoff_and_future_date(monkeypatch):
    _, lookup = mock_data(monkeypatch)
    # 계약 당일인 15일 거래도 제외한다. 같은 날의 등기 처리 기준은 별개다.
    day = date(2026, 12, 15)
    req = REQ.model_copy(update={"contract_date": day})
    _, data = market.load_snapshot(req, max_months=24)
    assert lookup.call_args.args[1] == date(2026, 12, 14) and lookup.call_args.kwargs["max_months"] == 24
    assert data.market_price is None and data.market_no_match and data.market_months == 24
    future = REQ.model_copy(update={"contract_date": date.max})
    market.load_snapshot(future, as_of=date.max)
    assert lookup.call_args.args[1] == datetime.now(timezone(timedelta(hours=9))).date()
    market.load_snapshot(future, as_of=date(2025, 11, 30))
    assert lookup.call_args.args[1] == date(2025, 11, 30)
    market.load_snapshot(REQ.model_copy(update={"contract_date": date.min}))
    assert lookup.call_count == 3


@pytest.mark.parametrize("months", [12, 24])
def test_period_reaches_evidence_only_after_complete_search(monkeypatch, months):
    mock_data(monkeypatch, mode="no_sales")
    report = market.inspect_market(REQ, RegistryFacts(), max_months=months)
    assert report.snapshot.market_months == months
    assert f"{months}개월" in report.items[0].evidence and report.items[0].passed is None
    resolution = market.resolve(REQ.address)
    for incomplete in (0, 3, 6):
        data = replace(report.snapshot, market_months=incomplete)
        assert "140%" not in market.assess(REQ, RegistryFacts(), resolution, data).items[0].evidence


def test_eval_fixture_and_offline_document_cannot_trigger_external_requests(monkeypatch, tmp_path):
    monkeypatch.setattr(market, "load_snapshot", lambda *_a, **_k: pytest.fail("외부 조회"))
    monkeypatch.setattr(registry, "_download", lambda _: pytest.fail("S3 조회"))
    summary, _ = run_eval.run(ANSWERS, max_months=24, review_ratios=True)
    assert summary["market"]["fixture_count"] == 5
    assert summary["metrics"]["grade_agreement"] == 1.0
    with pytest.raises(ValueError):
        run_eval.run(ANSWERS, review_ratios=True)
    answers = _local_case(tmp_path)
    summary, _ = run_eval.run(answers)
    assert summary["market"]["max_months"] is None
    with pytest.raises(SystemExit) as exc:
        run_eval.main(["--answers", str(answers), "--market-months", "24", "--no-record"])
    assert exc.value.code == 2


def _local_case(root):
    (root / "sample.pdf").write_bytes(pdf(LEASE))
    answers = root / "answers.csv"
    with answers.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["case_id", "split", "address", "deposit", "monthly_rent", "contract_date", "registry_pdf"])
        writer.writerow(["S01", "개발", REQ.address, REQ.deposit, 0, REQ.contract_date, "sample.pdf"])
    return answers


@pytest.mark.parametrize("review,limit", [(False, "0.70"), (True, "0.90")])
def test_eval_uses_local_pdf_and_requested_policy_without_upload(monkeypatch, tmp_path, review, limit):
    _, lookup = mock_data(monkeypatch)
    monkeypatch.setattr(registry, "_download", lambda _: pytest.fail("로컬 문서 S3 조회"))
    answers = _local_case(tmp_path)
    summary, cases = run_eval.run(answers, max_months=24, review_ratios=review)
    assert summary["market"] == {
        "max_months": 24, "policy": {"jeonse_limit": limit, "senior_limit": "1.26"}, "fixture_count": 0,
    }
    assert lookup.call_args.kwargs == {"max_months": 24}
    assert REQ.address not in str((summary, cases))
    assert cases[0].checked == 3  # 근저당·권리 제한·전세가율
    with pytest.raises(ValueError):
        run_check(REQ, local_document={"status": "missing"})


@pytest.mark.parametrize("when", [None, REQ.contract_date, REQ.contract_date + timedelta(days=1)])
def test_unknown_or_late_price_dates_never_supply_a_ratio(when, monkeypatch):
    from tests.test_house_flow import BUILDING, OFFICE

    mock_data(monkeypatch)
    resolution = market.resolve(REQ.address)
    data = replace(OFFICE, market_date=when, public_date=when)
    report = market.assess(REQ, RegistryFacts(), resolution, data)
    assert report.snapshot.market_price is report.snapshot.public_price is None
    assert report.items[0].value is None and not report.snapshot.market_no_match
    house = BUILDING.whole_house
    data = replace(BUILDING, whole_house=replace(
        house, sales=replace(house.sales, latest_date=when), price=replace(house.price, standard=when),
    ))
    checked = market.assess(REQ, RegistryFacts(), resolution, data).snapshot.whole_house
    assert checked.sales.price is checked.price.amount is None and checked.sales.months == 0


def test_late_individual_price_update_does_not_remove_earlier_sale(monkeypatch):
    from tests.test_house_flow import BUILDING

    mock_data(monkeypatch)
    house = BUILDING.whole_house
    data = replace(BUILDING, whole_house=replace(house, price=replace(house.price, updated=REQ.contract_date)))
    checked = market.assess(REQ, RegistryFacts(), market.resolve(REQ.address), data).snapshot.whole_house
    assert checked.price.amount is None and checked.sales.price == house.sales.price


def test_preflight_live_sample_respects_contract_cutoff_and_month_limit(monkeypatch, capsys):
    from scripts import check_market_sources as cli

    monkeypatch.setenv("JUSO_CONFM_KEY", "synthetic")
    monkeypatch.setenv("DATA_GO_KR_SERVICE_KEY", "synthetic")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "getpass", lambda _: REQ.address)
    resolve, lookup = mock_data(monkeypatch)
    monkeypatch.setattr(cli, "resolve", resolve)
    monkeypatch.setattr(cli, "lookup", lookup)
    assert cli.main(["--live", "--contract-date", "2026-12-18", "--market-months", "24"]) == 0
    assert lookup.call_count == 5
    assert lookup.call_args.args[1] == date(2026, 12, 17)
    assert lookup.call_args.kwargs == {"max_months": 24}
    assert REQ.address not in capsys.readouterr().out


@pytest.mark.parametrize("amount,expected", [
    ("30000000", 1.1), ("20000000", 1.0), ("0", None), ("", None),
])
def test_eval_checks_registered_amount_without_adding_it_twice(monkeypatch, tmp_path, amount, expected):
    mock_data(monkeypatch)
    (tmp_path / "sample.pdf").write_bytes(pdf(LEASE))
    row = dict(case_id="S02", address=REQ.address, deposit=str(REQ.deposit), contract_date=REQ.contract_date.isoformat(),
               registry_pdf="sample.pdf", other_deposits=amount)
    _, result = run_eval.evaluate_case(row, tmp_path, run_eval.DEFAULT, max_months=12)
    items = {item.id: item for item in result.items}
    senior = items["senior_debt_ratio"]
    assert items["guarantee_insurance"].threshold is None
    assert senior.value == expected
    if expected is None:
        assert ("불일치" if amount == "0" else "등기 기준 참고 비율") in senior.evidence
        assert senior.threshold is senior.passed is None
    else:
        assert "별도 가산 없음" in senior.evidence
        assert senior.threshold == 1.26 and senior.passed is True


@pytest.mark.parametrize("amount,passed", [
    (None, None), (0, True), (70_799_999, True), (70_800_000, True), (70_800_001, False),
])
def test_check_scores_whole_building_from_user_deposits(client, monkeypatch, amount, passed):
    from tests.test_house_flow import BUILDING

    mock_data(monkeypatch)
    monkeypatch.setattr(market, "lookup", lambda *_: BUILDING)
    document = pdf("1 근저당권설정 2024년3월2일 채권최고액 금20,000,000원")
    monkeypatch.setattr(storage, "download_from_s3", Mock(return_value=(document, "application/pdf")))
    body = dict(REQ.model_dump(mode="json"), deposit=10_000_000, other_deposits=amount, user_checks={})
    response = client.post("/check", json=body)
    assert response.status_code == 200
    result = CheckResponse.model_validate_json(response.content)
    items = {item.id: item for item in result.items}
    assert len(items) == len(result.items) == 13
    assert items["prior_mortgage"].value == 20_000_000
    assert items["jeonse_ratio"].passed is items["guarantee_insurance"].passed is None
    senior = items["senior_debt_ratio"]
    assert senior.passed is passed
    if amount is None:
        assert senior.status == "missing" and senior.value is senior.threshold is None
    else:
        assert senior.status == "checked" and senior.threshold == 1.26
        assert senior.value == (30_000_000 + amount) / 80_000_000
        assert "사용자 입력" in senior.evidence
    assert result.score.checked == 2 + int(amount is not None)
    assert result.score.passed == 1 + int(passed is True)


@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("other", [0, 69_999_999, 70_000_000])
def test_check_keeps_known_lease_amounts_when_another_is_unreadable(client, monkeypatch, whole, other):
    from tests.test_house_flow import BUILDING, OFFICE

    mock_data(monkeypatch)
    snapshot = BUILDING if whole else replace(OFFICE, public_price=100_000_000)
    monkeypatch.setattr(market, "lookup", lambda *_: snapshot)
    document = pdf("1 주택임차권 2024년3월1일 보증금 금70,000,000원\n2 주택임차권 2024년4월1일")
    monkeypatch.setattr(storage, "download_from_s3", Mock(return_value=(document, "application/pdf")))
    body = dict(REQ.model_dump(mode="json"), deposit=70_000_000, other_deposits=other, user_checks={})
    response = client.post("/check", json=body)
    assert response.status_code == 200
    result = CheckResponse.model_validate_json(response.content)
    items = {item.id: item for item in result.items}
    assert items["title_restriction"].passed is False
    assert items["guarantee_insurance"].passed is None
    senior = items["senior_debt_ratio"]
    if other < 70_000_000:
        assert senior.status == "missing" and "불일치" in senior.evidence
        assert senior.value is senior.threshold is senior.passed is None
    else:
        assert senior.status == "checked" and senior.passed is False
        assert senior.value == (1.75 if whole else 1.4)
    assert "_tenant_deposit_subtotal" not in response.text


@pytest.mark.parametrize("amount", [False, True, -1, "0", "50000000", 1.5, 50_000_000.0])
def test_check_rejects_non_won_other_deposits_before_lookups(client, monkeypatch, amount):
    monkeypatch.setattr(market, "load_snapshot", lambda *_a, **_k: pytest.fail("외부 조회"))
    response = client.post("/check", json=dict(REQ.model_dump(mode="json"), other_deposits=amount))
    assert response.status_code == 422
