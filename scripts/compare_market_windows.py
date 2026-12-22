"""개발 표본의 12·24개월 매매 조회 결과만 집계한다. 주소, PDF와 건별 결과를 출력하지 않는다."""

import argparse
import csv
import json
import logging
from collections import Counter
from datetime import date
from pathlib import Path

from engine.market import price_cutoff
from engine.market.address import resolve
from engine.market.batch import BatchFetch
from engine.market.public_data import lookup


def read_cases(path):
    cases = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            if row.get("split") != "개발":
                continue
            key = row["case_id"].strip()
            address = row["address"].strip()
            cutoff = price_cutoff(date.fromisoformat(row["contract_date"]))
            if not key or key in seen or not address or row.get("fixture") or not cutoff:
                raise ValueError
            seen.add(key)
            cases.append((address, cutoff))
    if not cases:
        raise ValueError
    return cases


def outcome(data, cutoff, maximum):
    if data.building_status != "checked":
        return "미확인"
    if data.whole_house:
        sales = data.whole_house.sales
        if not sales:
            return "미확인"
        when, amount, count = sales.latest_date, sales.price, sales.trade_count
        status, months, empty = sales.status, sales.months, sales.months == maximum
    else:
        when, amount, count = data.market_date, data.market_price, data.trade_count
        status, months, empty = data.market_status, data.market_months, data.market_no_match
    if status == "checked" and amount and count and when and when <= cutoff and 0 < months <= maximum:
        return "거래 확인"
    if empty and months == maximum and status == "missing" and amount is None and not count and not when:
        return "정상 0건"
    return "미확인"


def compare(cases):
    counts = {m: Counter({"거래 확인": 0, "정상 0건": 0, "미확인": 0}) for m in (12, 24)}
    gained = 0
    for address, cutoff in cases:
        first = second = "미확인"
        resolved = resolve(address)
        if resolved.address is not None:
            # 같은 사례의 두 비교에서 한 번 읽은 공공데이터 페이지를 재사용한다.
            batch = BatchFetch()
            pages = {}

            def fetch(url, params):
                key = (url, tuple(sorted(params.items())))
                if key not in pages:
                    pages[key] = batch(url, params)
                return pages[key]

            def check(months):
                data = lookup(resolved.address, cutoff, fetch=fetch, max_months=months)
                return outcome(data, cutoff, months)

            first = check(12)
            # 24개월도 3·6·12개월을 먼저 확인한다. 불완전한 조회는 별도로 센다.
            second = check(24) if first == "정상 0건" else first
        counts[12][first] += 1
        counts[24][second] += 1
        gained += first == "정상 0건" and second == "거래 확인"
    return {"개발 표본": len(cases), "12개월": counts[12], "24개월": counts[24], "추가로 확인한 물건": gained}


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--answers", type=Path, default=Path("eval/private/answers.csv"))
    parser.add_argument("--expected", type=int, default=60)
    parser.add_argument("--live", action="store_true", help="승인된 주소를 외부 공공 API에 조회")
    options = parser.parse_args(args)
    try:
        cases = read_cases(options.answers)
    except (OSError, ValueError, KeyError, AttributeError, TypeError, csv.Error):
        print("개발용 CSV의 경로·필수 열·중복·계약일을 확인하세요. 외부 호출 없음.")
        return 2
    if len(cases) != options.expected:
        print(f"개발 표본 {len(cases)}건. 예상 건수와 달라 조회하지 않았습니다.")
        return 2
    if not options.live:
        print(f"개발 표본 {len(cases)}건 확인. 외부 호출 없음.")
        return 0
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        result = compare(cases)
    except Exception:
        print("검증을 중단했습니다. 설정과 외부 요청 한도를 확인하세요.")
        return 1
    finally:
        logging.disable(previous)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
