"""키 유무만 확인한다. --live로 실행할 때만 승인된 비개인 표본을 직접 입력한다."""

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone
from getpass import getpass

from app.config import Settings
from engine.market import price_cutoff
from engine.market.address import resolve
from engine.market.batch import BatchFetch
from engine.market.public_data import lookup


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Juso와 주택 유형별 외부 자료를 실제로 조회")
    parser.add_argument("--batch", action="store_true", help="대단지 검증용 최대 900초·1,300회로 전체 페이지 조회")
    parser.add_argument("--contract-date", type=date.fromisoformat, help="계약 전날까지 조회 (YYYY-MM-DD)")
    parser.add_argument("--market-months", type=int, choices=[12, 24], help="조회 상한 12개월 또는 24개월")
    options = parser.parse_args(args)
    settings = Settings()
    ready = True
    for key in ("JUSO_CONFM_KEY", "DATA_GO_KR_SERVICE_KEY"):
        present = bool(getattr(settings, key.lower()).get_secret_value().strip())
        ready &= present
        print(key, "설정됨" if present else "미설정")
    for name in ("VWORLD_API_KEY", "VWORLD_DOMAIN"):
        print(name, "설정됨" if os.getenv(name, "").strip() else "미설정")
    if not options.live:
        return 0
    if not ready or not sys.stdin.isatty():
        print("필요한 키를 설정한 로컬 대화형 터미널에서 실행하세요. 외부 요청 없음.")
        return 2

    day = (price_cutoff(options.contract_date) if options.contract_date is not None
           else datetime.now(timezone(timedelta(hours=9))).date())
    if day is None:
        parser.error("계약 전날을 확인할 수 없습니다.")
    print("검증이 허가된 비개인 표본만 사용하세요. 도로명·지번은 외부 조회에 사용됩니다.")
    if not options.batch:
        print("공동주택가격 보완 시 브이월드에 필지번호·호수·기준연도를 보냅니다.")
    print("빈 줄을 입력하면 종료합니다.")
    total = resolved = matched = priced = traded = 0
    whole = 0
    for case in range(1, 6):
        raw = getpass(f"표본 {case} 주소 입력(표시 안 함) ").strip()
        if not raw:
            break
        total += 1
        result = resolve(raw)
        if not result.address:
            print(case, result.status, result.reason)
            continue
        resolved += 1
        client = BatchFetch(seconds=900, calls=1300, attempts=5) if options.batch else None
        query_options = {"fetch": client} if client else {}
        if options.market_months is not None:
            query_options["max_months"] = options.market_months
        data = lookup(result.address, day, **query_options)
        if data.whole_house:
            whole += 1
            price = data.whole_house.price.status
            trade = data.whole_house.sales.status
            print(case, "건물 전체", data.building_status, "개별주택가격", price, "비교 매매", trade)
        else:
            price, trade = data.public_status, data.market_status
            matched += data.building_status == "checked"
            label = "기준시가" if data.building_use == "오피스텔" else "공시"
            print(case, "건물", data.building_status, label, price, "거래", trade)
        priced += price == "checked"
        traded += trade == "checked"
        if client:
            print("공공데이터 요청", sum(client.requests.values()), "재시도", client.retries)
    print("입력", total, "주소", resolved, "호실", matched, "공시", priced, "거래", traded, "건물 전체", whole)
    return 0 if min(resolved, matched + whole, priced, traded) == 5 else 1


if __name__ == "__main__":
    raise SystemExit(main())
