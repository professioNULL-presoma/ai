"""가상 사례 전용. 저장소 루트에서 python -m scripts.market_report <출력 폴더>로 실행한다."""

import argparse
import json
from html import escape
from pathlib import Path

from tests.market_cases import inspect_case

NAMES = ("기본 예시", "선순위 담보", "신탁 등기", "전세가율 초과", "등기부 없음")
VARIANTS = {
    "no_result": "주소 검색 0건", "ambiguous": "주소 후보 여러 건", "timeout": "주소 검색 시간 초과",
    "different_unit": "다른 호실", "no_price": "공시가격 누락", "api_error": "건축물 조회 실패",
    "broken": "건축물 응답 판독 실패",
    "area_adjustment": "유사 면적 거래 환산", "no_sales": "12개월 비교 거래 0건",
    "sale_timeout": "마지막 달 매매 조회 실패",
}
HEADINGS = ["전세가율", "보증 금액 한도", "선순위 합산 비율", "최우선변제 안내"]


def cases():
    for index, name in enumerate(NAMES):
        yield index, name, "normal"
    for mode, name in VARIANTS.items():
        yield 0, name, mode


def build():
    rows = []
    for index, name, mode in cases():
        req, _, facts, report = inspect_case(index, mode)
        data = report.snapshot
        rows.append({
            "case": name, "scenario": mode, "simulated": True, "address_result": report.address_reason,
            "deposit": req.deposit, "senior_debt_total": facts.senior_debt_total,
            "building_status": data.building_status, "violation": data.violation,
            "market_price": data.market_price, "market_date": data.market_date.isoformat() if data.market_date else None,
            "trade_count": data.trade_count, "public_price": data.public_price,
            "market_no_match": data.market_no_match,
            "public_date": data.public_date.isoformat() if data.public_date else None,
            "items": [i.model_dump(mode="json") for i in report.items],
        })
    return rows


def _label(item):
    if item["status"] == "unreadable":
        return "판독 불가", "pending"
    if item["status"] == "missing":
        return "확인 필요", "pending"
    if item["passed"] is None:
        return "안내", "info"
    return ("기준 이내", "met") if item["passed"] else ("기준 초과", "over")


def _won(value):
    return "미확인" if value is None else f"{value:,}원"


def _row(row):
    values, details = [], []
    for title, item in zip(HEADINGS, row["items"], strict=True):
        label, style = _label(item)
        number = item["value"]
        value = ""
        if number is not None and item["id"] in ("jeonse_ratio", "senior_debt_ratio"):
            value = f"{number:.1%}"
            limit = item["threshold"]
            if item["passed"] is False and limit is not None and value == f"{limit:.1%}":
                # 1원 초과도 반올림 탓에 기준과 같은 수치로 표시되지 않게 한다.
                value = f"{limit:.1%} 초과"
        elif item["id"] == "guarantee_insurance" and item["threshold"] is not None:
            value = _won(item["threshold"])
        values.append(f'<div class="cell"><small>{title}</small><b class="{style}">{label}</b> {value}</div>')
        details.append(f'<p><strong>{title}</strong> {escape(item["evidence"] or "")}'
                       f'<span>{escape(item["source"] or "")}</span></p>')
    trades = f"{row['trade_count']}건" if row["trade_count"] or row["market_no_match"] else "미확인"
    return f"""<details><summary><strong>{escape(row['case'])}</strong>{''.join(values)}</summary>
    <div class="detail">보증금 {_won(row['deposit'])} · 채권최고액 {_won(row['senior_debt_total'])} ·
    비교 거래 {trades} · 공시가격 {_won(row['public_price'])}
    {''.join(details)}</div></details>"""


def render(rows):
    return """<!doctype html><html lang="ko"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>집사 | 시세 모듈 로컬 검증</title>
    <style>
    body{margin:0;background:#f5f7f9;color:#1a2c39;font:15px/1.65 'Malgun Gothic',sans-serif;word-break:keep-all}
    main{max-width:1100px;margin:auto;padding:40px 5vw}h1{font-size:clamp(26px,4vw,34px);margin:7px 0}
    h2{font-size:19px;margin:32px 0 10px}p{margin:8px 0}header{color:#006757;font-weight:bold}
    aside{padding:15px 20px;background:#e3efef;border-left:4px solid #12776e;margin-top:18px}
    details{background:#fff;border:1px solid #dee5ec;border-radius:9px;margin-bottom:7px}
    summary{cursor:pointer;display:grid;align-items:center;gap:12px;padding:16px;grid-template-columns:1.1fr 1fr 1.25fr 1fr .85fr}
    summary:hover{background:#f1f9f8}summary strong:before{content:'＋ ';color:#007c72}
    details[open] summary strong:before{content:'－ '}small,span{display:block;color:#516577;font-size:13px}
    span{overflow-wrap:anywhere}b{font-size:13px;font-weight:600}.met{color:#006554}.over{color:#ad371a}
    .info{color:#305f95}.pending{color:#7f5b0a}.detail{padding:16px 24px;border-top:1px solid #e5ebef}
    .detail p{margin-top:14px}footer{margin-top:32px;color:#506376}a{color:#174d75}
    @media(max-width:830px){summary{grid-template-columns:1fr 1fr}summary strong{grid-column:1/-1}}
    </style><main><header>집사　/　가상 데이터 검증　·　2026.12.22</header>
    <h1>시세 모듈의 네 가지 결과</h1>
    <p>각 행을 펼치면 계산 근거와 출처를 볼 수 있습니다. 실제 매물 조회나 서비스 화면 검증 결과는 포함하지 않았습니다.</p>
    <aside>테스트 전용으로 전세가율 70%, 선순위 합산 126%, 별도 확인한 타 임차인 보증금 0원을 가정했습니다.
    보증 금액 한도는 가상 적용가격에서 선순위 금액을 차감한 결과입니다. 가입 가능 여부와 반환 확률은 표시하지 않습니다.</aside>
    <h2>가상 물건 5건</h2>
    <p>선순위 담보가 있는 두 번째 물건의 보증 금액 한도는 4,380만 원입니다. 다섯 번째 물건은 등기 정보가 없어 채권을 0원으로 처리하지 않았습니다.</p>
    """ + "".join(_row(r) for r in rows[:5]) + """
    <h2>첫 번째 물건에서 조회 조건을 바꾼 10건</h2>
    <p>공시가격이 없어도 비교 매매 자료를 확인하면 전세가율은 계산할 수 있습니다. 주소가 확정되지 않으면 모든 항목을 보류합니다.</p>
    <p>마지막 세 건은 면적 환산, 거래 0건, 조회 실패를 비교합니다. 12개월 동안 거래가 없을 때만 140%를 적용한 참고 비율을 근거에 표시하며 점수에서 제외합니다.</p>
    """ + "".join(_row(r) for r in rows[5:]) + """
    <footer>등기 사실과 외부 응답을 모의했습니다. 신탁과 위반건축물 등 다른 항목은 이 표의 범위 밖입니다.
    최우선변제 안내는 점수에서 제외합니다. 법률 자문을 제공하지 않습니다.</footer></main></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    folder = parser.parse_args().output
    folder.mkdir(parents=True, exist_ok=True)
    rows = build()
    (folder / "market-cases.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "market-cases.html").write_text(render(rows), encoding="utf-8")
