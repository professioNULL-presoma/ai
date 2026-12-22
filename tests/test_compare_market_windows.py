"""개발용 가상 주소만 조회하고 시험 표본과 개별 결과는 출력하지 않는다."""

import json
from datetime import date
from types import SimpleNamespace

import pytest

from engine.market.public_data import Snapshot
from scripts import compare_market_windows as windows

DAY = date(2026, 1, 31)


def sample(path, count=60):
    path.write_text("split,case_id,address,contract_date,fixture\n"
                    "시험,hidden,미조회 주소,2026-02-01,\n"
                    + "".join(f"개발,C{i},가상주소{i},2026-02-01,\n" for i in range(count)), encoding="utf8")
    return ["--answers", str(path)]


def test_dry_run_and_invalid_cohort_do_not_connect(monkeypatch, tmp_path):
    monkeypatch.setattr(windows, "resolve", lambda _: pytest.fail())
    path = tmp_path / "cases.csv"
    assert windows.main(sample(path)) == 0
    assert windows.main(sample(path, 59) + ["--live"]) == 2
    path.write_text(path.read_text("utf8") + "개발,C1,가상주소,2026-02-01,\n", encoding="utf8")
    assert windows.main(["--answers", str(path), "--live"]) == 2


def test_development_pairing_uses_same_cutoff_and_skips_failed_and_test_cases(tmp_path, monkeypatch, capsys):
    seen = []
    fetched = []
    monkeypatch.setattr(windows, "resolve", lambda label: SimpleNamespace(address=label))
    monkeypatch.setattr(windows, "BatchFetch", lambda: lambda url, args: fetched.append(url) or b"dummy")

    def fake(address, day, fetch, max_months):
        assert address.startswith("가상주소") and day == DAY
        seen.append(max_months)
        assert fetch("sample", {"page": 1}) == b"dummy"
        group = int(address[4:]) % 5
        if group == 0 or (group == 1 and max_months == 24):
            return Snapshot(building_status="checked", market_status="checked", market_price=10,
                            market_date=day, market_months=3 if group == 0 else 24, trade_count=1)
        if group == 3 or (group == 4 and max_months == 24):
            return Snapshot()
        return Snapshot(building_status="checked", market_no_match=True, market_months=max_months)

    monkeypatch.setattr(windows, "lookup", fake)
    assert windows.main(sample(tmp_path / "dev.csv") + ["--live"]) == 0
    result = capsys.readouterr().out
    assert "가상주소" not in result and "미조회" not in result
    assert json.loads(result) == {
        "개발 표본": 60, "추가로 확인한 물건": 12,
        "12개월": {"거래 확인": 12, "정상 0건": 36, "미확인": 12},
        "24개월": {"거래 확인": 24, "정상 0건": 12, "미확인": 24},
    }
    assert seen.count(12) == 60 and seen.count(24) == 36 and len(fetched) == 60


def test_whole_building_and_out_of_range_transactions():
    sales = SimpleNamespace(price=10, trade_count=1, months=24, latest_date=DAY, status="checked")
    data = Snapshot(building_status="checked", whole_house=SimpleNamespace(sales=sales))
    assert windows.outcome(data, DAY, 24) == "거래 확인"
    assert windows.outcome(data, DAY, 12) == "미확인"
    assert windows.outcome(data, date(2026, 1, 30), 24) == "미확인"
    sales.status, sales.price, sales.latest_date, sales.trade_count = "missing", None, None, 0
    assert windows.outcome(data, DAY, 24) == "정상 0건"
    sales.months = 0
    assert windows.outcome(data, DAY, 24) == "미확인"
