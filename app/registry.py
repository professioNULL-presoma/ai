"""사전 마스킹한 텍스트형 등기부 PDF에서 사실만 추출한다."""
import argparse
import json
import re
from datetime import date
from pathlib import Path

import pdfplumber

DATE = re.compile(r"(\d{4})년(\d{1,2})월(\d{1,2})일")
AMOUNT = re.compile(r"채권최고액(?:금)?(\d{1,3}(?:,\d{3})+|\d+)원")
DEPOSIT = re.compile(r"(?:임차|임대차)?보증금(?:금)?(\d{1,3}(?:,\d{3})+|\d+)원")
HEADING = re.compile(r"^[【〖\[](표제부|갑구|을구)[】〗\]]")
ROW = re.compile(r"^\s*(\d+(?:-\d+)?)\s+(.+)")
TARGET = re.compile(r"(\d+(?:-\d+)?)번")
PURPOSE = re.compile(
    r"민간임대주택등기|소유권(?:이전|보존)|등기명의인표시(?:변경|경정)?|"
    r"근저당권(?:설정|변경|이전)|가압류|압류|가처분|신탁|"
    r"(?:강제|임의)?경매개시결정|전세권설정|주택임차권"
)

CLAIM = "소유권이전청구권가등기"
# 짧은 '소유권이전'보다 먼저 매칭한다. 표 파서는 구역별 허용 목록을 그대로 쓴다.
TEXT_PURPOSE = re.compile(rf"{CLAIM}|{PURPOSE.pattern}")


def _sections(pages):
    groups = {"표제부": [], "갑구": [], "을구": []}
    section = None
    documents = 0
    for page, text in enumerate(pages, 1):
        if not text.strip():
            raise ValueError("빈 페이지")
        for line in text.splitlines():
            compact = "".join(line.split())
            if "주요등기사항요약" in compact:
                return groups
            if "등기사항전부증명서" in compact:
                documents += 1
                if documents > 1:
                    raise ValueError("복수 문서")
            if "이하여백" in compact:
                section = None
                continue
            heading = HEADING.match(compact)
            if heading:
                section = heading[1]
                compact = compact[heading.end():]
                line = compact
            if not section or not compact or compact.startswith("순위번호"):
                continue
            # 줄바꿈 뒤 가려진 금액(***원)은 일반 각주와 구별해 판독에 남긴다.
            if compact.startswith("*") and not re.match(r"\*+(?:만|억|천)?원", compact):
                continue
            if section != "표제부" and heading and "기록사항없음" not in compact:
                continue
            groups[section].append((page, line, compact))
    return groups


def _title(lines):
    # 소재지 원문 대신 건물 유형과 층·호수만 반환한다.
    text = "".join(value for _, _, value in lines)
    kind = re.search(r"집합건물|전유부분|1동의건물|건물의표시|토지의표시", text)
    unit = re.search(r"제?(\d+)층제?(\d+)호", text)
    if not any(re.match(r"^\d+\s+", line.strip()) for _, line, _ in lines) or not (kind or unit):
        return None
    return dict(page=lines[0][0], kind=kind[0] if kind else None,
                floor=int(unit[1]) if unit else None, unit=unit[2] if unit else None)


def _rows(lines):
    rows = {}
    empty = False
    for page, line, compact in lines:
        if compact.strip("-") == "기록사항없음":
            empty = True
            continue
        match = ROW.match(line)
        if match:
            rank, body = match.groups()
            if rank in rows:
                raise ValueError("중복 순위번호")
            rows[rank] = [page, "".join(body.split())]
        elif re.match(r"^\d+(?:-\d+)?(?:근저당|소유권|압류|가압류|신탁|경매)", compact):
            raise ValueError("순위번호 분리 실패")
        elif rows:
            rows[next(reversed(rows))][1] += compact
        elif not empty or re.search(r"등기|근저당|채권|소유권|압류|가처분|신탁|경매|\d", compact):
            raise ValueError("미확인 행")
    if bool(rows) == empty:
        raise ValueError("구역 누락 또는 기록사항 모순")
    return rows


# 건물 한정 부기의 날짜에 끼어든 열람용 워터마크만 복원한다.
BUILDING_NOTE = re.compile(
    r"(\d+)번등기는건물만에관한것임(?:열람(\d{2})용(\d{2})|(\d{4}))(년\d{1,2}월\d{1,2}일)부기"
)


def _check_mortgage_target(purpose, targets, records):
    if purpose in {"근저당권변경", "근저당권이전"}:
        if len(targets) != 1 or records.get(targets[0], {}).get("purpose") != "근저당권설정":
            raise ValueError("근저당권 변경·이전 대상 불명")


def _mortgage_amount(text, *, transfer=False):
    # 채무자만 바뀌면 금액이 없을 수 있다. 가려진 금액이나 두 번째 금액이 있으면 보류한다.
    value = AMOUNT.search(text)
    rest = text if value is None else text[:value.start()] + text[value.end():]
    if re.search(r"채권최고|최고액|[\d*＊●□](?:만|억|천)?원", rest):
        raise ValueError("채권최고액 판독 실패")
    # 이전 행은 금액이 없어도 유효하다. 단위가 잘리거나 한글로 적힌 금액은 누락으로 보지 않는다.
    if transfer and re.search(r"[₩￦금][\d*＊●□]|금[영일이삼사오육칠팔구십백천만억조]+원|[십백천만억조]원", rest):
        raise ValueError("근저당 이전 금액 확인 필요")
    return int(value[1].replace(",", "")) if value else None


def _entries(lines, section):
    records = {}
    for rank, (page, body) in _rows(lines).items():
        note = BUILDING_NOTE.fullmatch(body) if section == "을구" else None
        if note:
            target, left, right, year, tail = note.groups()
            if target not in records or not rank.startswith(target + "-"):
                raise ValueError("건물 한정 부기 대상 불명")
            day = DATE.fullmatch((year or left + right) + tail)
            records[rank] = dict(rank=rank, page=page, purpose="건물 한정 부기",
                                 targets=[target], registration_date=date(*map(int, day.groups())).isoformat(),
                                 amount=None, cancelled=False)
            continue
        receipt = DATE.search(body)
        if not receipt:
            raise ValueError("접수일 누락")
        prefix = body[:receipt.start()]
        # 축약형은 명시적인 말소 행에서만 허용하고 아래에서 원등기의 목적도 대조한다.
        short = re.fullmatch(r"(\d+(?:-\d+)?번)가등기말소", prefix)
        if short:
            prefix = short[1] + CLAIM + "말소"
        purpose = TEXT_PURPOSE.search(prefix)
        if not purpose or not re.fullmatch(r"(?:\d+(?:-\d+)?번)?", prefix[:purpose.start()]):
            raise ValueError("미지원 목적")
        if any(s in body for s in ("일부말소", "말소회복", "말소등기말소")):
            raise ValueError("복합 말소")
        # 표의 목적 열이 접수일 다음 줄까지 이어지는 경우가 있다.
        cancelled_entry = "말소" in prefix or "등기말소" in body[receipt.end():] or (
            prefix.endswith("등") and re.match(r"(?:\d{4}년\d{1,2}월\d{1,2}일)?기말소", body[receipt.end():])
        )
        if "말소" in body and not cancelled_entry:
            raise ValueError("말소 여부 불명")
        targets = TARGET.findall(body if cancelled_entry else prefix)
        name = purpose[0]
        if name == CLAIM:
            if section != "갑구" or (not cancelled_entry and targets):
                raise ValueError("가등기 구역 또는 대상 불일치")
            if cancelled_entry and (len(targets) != 1 or not prefix.startswith(targets[0] + "번")):
                raise ValueError("가등기 말소 대상 불명")
            if cancelled_entry and targets[0] in records:
                original = records[targets[0]]
                if original["cancelled"] or original["registration_date"] > date(*map(int, receipt.groups())).isoformat():
                    raise ValueError("가등기 말소 순서 불일치")
        # 말소 행은 대상이 여러 개이거나 목적이 다음 줄에 이어질 수 있다.
        suffix = prefix[purpose.end():]
        if cancelled_entry:
            # 여러 대상은 같은 종류만 허용한다. 줄바꿈 전의 '등'과 쉼표도 허용한다.
            more = rf"(?:,\d+(?:-\d+)?번{re.escape(name)})*"
            if not re.fullmatch(more + r"(?:등기말소|말소|등|,)?", suffix):
                raise ValueError("미지원 말소 목적")
        elif suffix and not (name == "소유권이전" and suffix in {"신탁", "및신탁", "·신탁", ",신탁"}):
            raise ValueError("미지원 등기 목적")
        if name == "민간임대주택등기" and section != "갑구":
            raise ValueError("민간임대주택등기 구역 불일치")
        if not cancelled_entry:
            _check_mortgage_target(name, targets, records)
        amount = None
        debtor_only = False
        if cancelled_entry:
            if any(m[0] != name for m in TEXT_PURPOSE.finditer(body)):
                raise ValueError("여러 종류의 말소 확인 필요")
            if not targets:
                raise ValueError("말소 대상 누락")
            for target in targets:
                if target not in records or records[target]["purpose"] != name:
                    raise ValueError("말소 대상 불일치")
                records[target]["cancelled"] = True
            name += "등기말소"
        elif name == "근저당권이전":
            # 이전은 금액 변경이 아니다. 표기된 금액은 기존 금액과 대조할 때만 쓴다.
            amount = _mortgage_amount(body, transfer=True)
        elif name in ("근저당권설정", "근저당권변경"):
            amount = _mortgage_amount(body)
            if amount is None:
                if not (name == "근저당권변경" and section == "을구" and "계약인수" in body
                        and "채무자" in body and rank.startswith(targets[0] + "-")):
                    raise ValueError("채권최고액 판독 실패")
                # 금액 변경 이력을 덮어쓰지 않는다. 계약일에 유효한 직전 금액은 엔진에서 계산한다.
                debtor_only = True
        records[rank] = dict(rank=rank, page=page, purpose=name, targets=targets,
                             registration_date=date(*map(int, receipt.groups())).isoformat(),
                             amount=amount, cancelled=False)
        if name == "주택임차권":
            # 증액 내역 등의 별도 금액은 합산하지 않는다. 중복 표기는 미확인으로 둔다.
            value = DEPOSIT.search(body) if body.count("보증금") == 1 else None
            records[rank]["deposit"] = int(value[1].replace(",", "")) if value else None
        if name in {"근저당권설정", "근저당권변경"} and "공동담보" in body:
            records[rank]["joint_collateral"] = True
        if debtor_only:
            records[rank]["debtor_only"] = True
        # 같은 순위의 이전일과 신탁 표시를 모두 보존한다.
        if name == "소유권이전" and "신탁" in body:
            records[rank]["trust"] = True
    return list(records.values())


# 인터넷등기소 5열 표. 목적과 권리자 칸을 합치면 주소가 순위로,
# 원인이나 설명에 적힌 말소 문구가 실제 말소로 인식될 수 있다.
GRID_RANK = re.compile(r"(\d+(?:-\d+)?)(?:\(전\d+(?:-\d+)?\))?")
GRID_TARGET = re.compile(r"(\d+(?:-\d+)?)번(\(\d+\))?(.+)")
SHARE = r"\d+번(?![^,\d]*말소)[^,\d]+지분(?:전부|\d+분의\d+중일부\(\d+분의\d+\))"
GRID_EXTRA = {
    "갑구": {"소유권이전청구권가등기", "소유권이전담보가등기", "금지사항등기",
           "임의경매신청", "파산선고", "파산폐지", "가압류변경", "강제경매경정"},
    "을구": {"근저당권부채권근질권설정", "전세권이전", "전세권가처분"},
}


def _grid_rows(sheets):
    groups = {"갑구": [], "을구": []}
    empty = set()
    section = None
    for page, (text, tables) in enumerate(sheets, 1):
        compact = "".join(text.split())
        if "주요등기사항요약" in compact:
            break
        headers = 0
        for table in tables:
            start = "".join((table[0][0] or "").split())
            heading = HEADING.match(start)
            if heading:
                section = heading[1]
            if section not in groups:
                continue
            if start != "순위번호" and not heading:
                continue
            rows = groups[section]
            header = False
            for cells in table:
                fields = ["".join((v or "").split()) for v in cells]
                rank = fields[0]
                if HEADING.match(rank):
                    continue
                if rank.strip("-") == "기록사항없음":
                    empty.add(section)
                    continue
                if len(fields) != 5:
                    raise ValueError("등기 표 열 수 불일치")
                if fields[:3] == ["순위번호", "등기목적", "접수"]:
                    header = True
                    headers += 1
                    continue
                if not header:
                    raise ValueError("등기 표 헤더 누락")
                if rank:
                    match = GRID_RANK.fullmatch(rank)
                    if not match:
                        raise ValueError("순위번호 불명")
                    rows.append([page, match[1], *fields[1:]])
                elif any(fields):
                    if not rows:
                        raise ValueError("이전 행 누락")
                    if fields[1] == "소유권이전" and rows[-1][2] == "소유권이전청구권가등기" and fields[2]:
                        # 가등기와 본등기가 순위 칸만 공유한다. 접수일은 서로 다르다.
                        rows.append([page, rows[-1][1], "가등기에기한본등기", *fields[2:]])
                        continue
                    # 칸을 병합한 신탁 부기 및 페이지 경계에서 잘린 행을 열별로 연결한다.
                    for i, part in enumerate(fields[1:], 2):
                        rows[-1][i] += part
        if compact.count("순위번호등기목적접수") != headers:
            raise ValueError("등기 표 누락")
    for sec, rows in groups.items():
        if bool(rows) == (sec in empty):
            raise ValueError("구역 누락 또는 기록사항 모순")
    return groups


def _grid_cancel(name, records):
    # 복수 목적 말소는 순위와 목적이 모두 일치할 때만 반영한다.
    parts = name.removesuffix("말소").split(",")
    targets = []
    for part in parts:
        match = GRID_TARGET.fullmatch(part)
        if not match:
            raise ValueError("말소 대상 누락")
        key = match[1] + (match[2] or "")
        old = records.get(key)
        if not old or old["cancelled"] or old["purpose"].endswith("말소") or key in targets:
            raise ValueError("말소 대상 불명")
        aliases = {"소유권이전청구권가등기": "가등기", "전세권가처분": "가처분등기",
                   "금지사항등기": "금지사항", "지분압류": "압류"}
        expected = old["purpose"]
        if match[3] not in {expected, expected + "등기", aliases.get(expected)}:
            raise ValueError("말소 대상 불일치")
        targets.append(key)
    for key in targets:
        records[key]["cancelled"] = True
    kinds = {records[key]["purpose"] for key in targets}
    return (kinds.pop() if len(kinds) == 1 else "복수권리") + "등기말소", targets


def _grid_entries(rows, section):
    records = {}
    for page, rank, purpose, receipt, cause, details in rows:
        flags = {}
        targets = []
        amount = None
        if section == "을구" and not purpose and BUILDING_NOTE.fullmatch(details):
            purpose = "건물 한정 부기"
            target = details.split("번")[0]
            if target not in records or not rank.startswith(target + "-"):
                raise ValueError("건물 한정 부기 대상 불명")
            targets = [target]
        day = DATE.match(receipt)
        if not receipt and purpose in {"건물 한정 부기", "금지사항등기"}:
            day = re.search(DATE.pattern + r"부기$", details)
        if not receipt and re.fullmatch(r"\d+(?:-\d+)?번(?:등기명의인표시변경|금지사항등기말소)", purpose):
            day = re.search(DATE.pattern + r"(?:부기|등기)$", details)
        if not day or len(DATE.findall(receipt)) > 1:
            raise ValueError("접수일 누락 또는 복수 접수")
        if not receipt:
            flags["date_source"] = "부기" if details.endswith("부기") else "등기"
        if purpose == "가등기에기한본등기":
            prior = records.get(rank)
            if section != "갑구" or not prior or prior["purpose"] != "소유권이전청구권가등기":
                raise ValueError("본등기 대상 불명")
            main_day = date(*map(int, day.groups())).isoformat()
            if main_day < prior["registration_date"] or "main_date" in prior:
                raise ValueError("본등기 날짜 확인 필요")
            prior.update(main_date=main_day, main_page=page)
            continue
        if section == "갑구":
            attached = re.fullmatch(r"(소유권이전|소유권보존)(신탁|신탁재산처분에의한신탁|(\d+)번신탁등기말소)", purpose)
            if attached:
                purpose = attached[1]
                if attached[3]:
                    target = attached[3]
                    if not records.get(target, {}).get("trust"):
                        raise ValueError("신탁 대상 불명")
                    flags["trust_cancel_target"] = target
                else:
                    flags["trust"] = True
            elif purpose == "공유자전원지분전부이전" or re.fullmatch(rf"{SHARE}(?:,{SHARE})*이전", purpose):
                flags["share_transfer"] = True
                purpose = "소유권이전"
            elif re.fullmatch(r"\d+번(?![^,\d]*말소)[^,\d]+지분압류", purpose):
                purpose = "지분압류"
        if any(token in purpose for token in ("일부말소", "말소회복", "말소등기말소")):
            raise ValueError("복합 말소")
        if purpose.endswith("말소"):
            purpose, targets = _grid_cancel(purpose, records)
        elif purpose != "건물 한정 부기":
            ref = GRID_TARGET.fullmatch(purpose)
            if ref:
                targets = [ref[1] + (ref[2] or "")]
                if targets[0] not in records:
                    raise ValueError("참조 순위 누락")
                purpose = ref[3]
            numbered = re.fullmatch(r"(\(\d+\))근저당권설정", purpose)
            if numbered:
                rank += numbered[1]
                purpose = "근저당권설정"
            if not PURPOSE.fullmatch(purpose) and purpose not in GRID_EXTRA[section] and purpose != "지분압류":
                raise ValueError("미지원 등기 목적")
            if purpose == "민간임대주택등기" and section != "갑구":
                raise ValueError("민간임대주택등기 구역 불일치")
            _check_mortgage_target(purpose, targets, records)
            if purpose == "근저당권이전":
                # 표의 열 경계가 어긋나 다른 칸에 놓인 두 번째 금액도 확인한다.
                amount = _mortgage_amount(receipt + cause + details, transfer=True)
            elif purpose in {"근저당권설정", "근저당권변경"}:
                if "공동담보" in details:
                    flags["joint_collateral"] = True
                amount = _mortgage_amount(details)
                if amount is None:
                    if not (purpose == "근저당권변경" and details.startswith("채무자")
                            and re.fullmatch(DATE.pattern + r"(?:계약인수|확정채무의면책적인수|회사합병)", cause)):
                        raise ValueError("채권최고액 판독 실패")
                    flags["debtor_only"] = True
            if purpose == "주택임차권":
                value = DEPOSIT.search(details) if details.count("보증금") == 1 else None
                flags["deposit"] = int(value[1].replace(",", "")) if value else None
                # 미반환액과 최초 보증금이 명시적으로 구분된 경우만 인정한다.
                if details.count("보증금") == 2:
                    balance = re.match(
                        rf"{DEPOSIT.pattern}\({DEPOSIT.pattern}중반환되지아니한금액\)", details)
                    if balance:
                        remaining, original = (int(n.replace(",", "")) for n in balance.groups())
                        if 0 < remaining <= original:
                            flags["deposit"] = remaining
        if rank in records:
            raise ValueError("중복 순위번호")
        records[rank] = dict(page=page, rank=rank, purpose=purpose, targets=targets,
                             registration_date=date(*map(int, day.groups())).isoformat(),
                             amount=amount, cancelled=False, **flags)
    # 주등기에 종속된 변경·이전 부기만 열람일 기준으로 표시한다.
    # 순위 접두사만으로 추정하지 않는다. 계약일 복원용 말소 이벤트는 그대로 둔다.
    dependent = {"근저당권변경", "근저당권이전", "건물 한정 부기",
                 "등기명의인표시변경", "전세권이전", "가압류변경"}
    for row in records.values():
        if row["purpose"] not in dependent or "-" not in row["rank"] or len(row["targets"]) != 1:
            continue
        parent = row["targets"][0]
        if parent.split("(")[0] == row["rank"].split("-")[0] and records[parent]["cancelled"]:
            row["cancelled"] = True
    return list(records.values())


def _viewed_on(pages):
    """열람일시만 사용한다. 접수일·발급일로 추정하거나 서로 다른 열람일 중 하나를 고르지 않는다."""
    dates = set()
    for page in pages:
        for line in page.splitlines():
            match = re.search(r"열람일(?:시|자)?[:：]?(\d{4})년(\d{1,2})월(\d{1,2})일", "".join(line.split()))
            if match:
                try:
                    dates.add(date(*map(int, match.groups())))
                except ValueError:
                    return None
    return dates.pop().isoformat() if len(dates) == 1 else None


def _grid_title(sheets):
    title = _title(_sections([text for text, _ in sheets])["표제부"])
    if not title:
        return None
    # 한 줄로 펼친 건물 전체 층수와 비고의 문서 번호가 호실로 섞이지 않게 한다.
    units = set()
    has_building_sections = False
    for page, (text, tables) in enumerate(sheets, 1):
        if re.search(r"(?:1동의건물|전유부분의건물)의표시", "".join(text.split())):
            has_building_sections = True
        for table in tables:
            heading = "".join((table[0][0] or "").split())
            if "1동의건물의표시" in heading:
                has_building_sections = True
            if "전유부분의건물의표시" not in heading:
                continue
            has_building_sections = True
            for index, row in enumerate(table):
                cells = ["".join((v or "").split()) for v in row]
                if "건물번호" not in cells:
                    continue
                column = cells.index("건물번호")
                for values in table[index + 1:]:
                    if not re.fullmatch(r"\d+(?:\(전\d+\))?", "".join((values[0] or "").split())):
                        break
                    value = "".join((values[column] or "").split()) if column < len(values) else ""
                    units.add(value)
                    title["page"] = page
                break
    if not has_building_sections:
        return title
    title.update(floor=None, unit=None)
    if len(units) == 1:
        # 문자 접두·접미사와 앞자리 0을 보존한다. 호수로 층을 추측하지 않는다.
        match = re.fullmatch(r"(?:제?(\d{1,3})층)?제?((?:[가-힣A-Za-z]-?)?\d{1,5}[가-힣A-Za-z]?)호", units.pop())
        if match:
            title.update(floor=int(match[1]) if match[1] else None, unit=match[2])
    return title


def _parse_grid(sheets):
    title = _grid_title(sheets)
    rows = _grid_rows(sheets)
    return dict(status="parsed" if title else "partial", title=title,
                viewed_on=_viewed_on(text for text, _ in sheets),
                gap=_grid_entries(rows["갑구"], "갑구"), eul=_grid_entries(rows["을구"], "을구"))


def parse_pages(pages):
    pages = list(pages)
    groups = _sections(pages)
    title = _title(groups["표제부"])
    return dict(status="parsed" if title else "partial", title=title,
                viewed_on=_viewed_on(pages),
                gap=_entries(groups["갑구"], "갑구"), eul=_entries(groups["을구"], "을구"))


def analyze(path):
    failed = dict(status="missing", title=None, gap=None, eul=None)
    if not path or not Path(path).is_file():
        return failed
    return read_document(path)


def read_document(path, *, max_pages=None):
    """경로 또는 메모리 스트림에서 읽는다. 원본을 디스크에 따로 저장하지 않는다."""
    failed = dict(status="unreadable", title=None, gap=None, eul=None)
    try:
        with pdfplumber.open(path) as pdf:
            if max_pages is not None and len(pdf.pages) > max_pages:
                return failed
            pages = []
            sheets = []
            for page in pdf.pages:
                # 워터마크의 큰 글자만 제외한다. 일반 본문에 있는 '열람용'은 보존한다.
                clean = page.filter(lambda obj: not (obj["object_type"] == "char"
                                    and obj["size"] >= 40 and obj["text"] in "열람용 "))
                text = clean.extract_text(x_tolerance=2) or ""
                if page.images and len(text.strip()) < 40:
                    return failed
                pages.append(text)
                sheets.append((text, clean.extract_tables()))
            failed["viewed_on"] = _viewed_on(pages)
            if any("순위번호등기목적접수" in "".join(t.split()) for t, _ in sheets):
                return _parse_grid(sheets)
    except Exception:
        # PDF 라이브러리의 예외 메시지에 원문이 포함될 수 있다.
        return failed
    try:
        return parse_pages(pages)
    except ValueError:
        return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    print(json.dumps(analyze(parser.parse_args().pdf), ensure_ascii=False, indent=2))
