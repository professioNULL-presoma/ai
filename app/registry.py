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
            if not section or not compact or compact.startswith(("순위번호", "*")):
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
        purpose = PURPOSE.search(prefix)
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
        if name == "근저당권변경" and not cancelled_entry:
            if len(targets) != 1 or records.get(targets[0], {}).get("purpose") != "근저당권설정":
                raise ValueError("변경 대상 불명")
        amount = None
        debtor_only = False
        if cancelled_entry:
            if any(m[0] != name for m in PURPOSE.finditer(body)):
                raise ValueError("여러 종류의 말소 확인 필요")
            if not targets:
                raise ValueError("말소 대상 누락")
            for target in targets:
                if target not in records or records[target]["purpose"] != name:
                    raise ValueError("말소 대상 불일치")
                records[target]["cancelled"] = True
            name += "등기말소"
        elif name in ("근저당권설정", "근저당권변경"):
            value = AMOUNT.search(body)
            if value:
                amount = int(value[1].replace(",", ""))
            elif (name == "근저당권변경" and section == "을구" and "계약인수" in body
                  and "채무자" in body and "채권최고" not in body and "최고액" not in body
                  and rank.startswith(targets[0] + "-")):
                # 금액 변경 이력을 덮어쓰지 않는다. 계약일에 유효한 직전 금액은 엔진에서 계산한다.
                debtor_only = True
            else:
                raise ValueError("채권최고액 판독 실패")
        records[rank] = dict(rank=rank, page=page, purpose=name, targets=targets,
                             registration_date=date(*map(int, receipt.groups())).isoformat(),
                             amount=amount, cancelled=False)
        if name == "주택임차권":
            # 증액 내역 등의 별도 금액은 합산하지 않는다. 중복 표기는 미확인으로 둔다.
            value = DEPOSIT.search(body) if body.count("보증금") == 1 else None
            records[rank]["deposit"] = int(value[1].replace(",", "")) if value else None
        if debtor_only:
            records[rank]["debtor_only"] = True
        # 같은 순위의 이전일과 신탁 표시를 모두 보존한다.
        if name == "소유권이전" and "신탁" in body:
            records[rank]["trust"] = True
    return list(records.values())


def parse_pages(pages):
    groups = _sections(pages)
    title = _title(groups["표제부"])
    return dict(status="parsed" if title else "partial", title=title,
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
            for page in pdf.pages:
                text = page.extract_text(x_tolerance=2) or ""
                if page.images and len(text.strip()) < 40:
                    return failed
                pages.append(text)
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
