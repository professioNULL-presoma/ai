"""LLM이 인용한 근거 문장을 OCR 결과에서 다시 찾아 실제 원문·페이지·위치로 바꾼다.

LLM은 문장을 조금 바꿔 인용하거나 페이지를 틀리게 적을 수 있다. 화면의 "원문 근거"는
계약서에 실제로 있는 문장이어야 하므로, 원문에서 찾지 못한 인용은 버린다.

찾는 순서
1. 모든 페이지에서 정확히 일치하는 문장 (띄어쓰기·문장부호 차이만 무시). LLM이 말한 페이지를 우선.
   단 숫자 중간에서 시작하거나 끝나는 일치는 버린다 ("5만원은…"이 "15만원은…"의 뒷부분과 일치하면 안 됨)
   정확히 일치해도 바로 뒤에 부정("하지 않는다", "수 없다")이 이어지면 버린다 ("보증금에서 공제" → "공제하지 않는다")
2. 없으면 비슷한 한 줄. 단 아래가 모두 같아야 한다 (글자가 비슷해도 뜻이 반대일 수 있음)
   - 인용문의 숫자와 단위(금액·날짜)가 그 줄에 모두 있어야 함
     (예: "5만원" 인용에 "15만원"·"5천원" 줄은 안 됨. 줄에만 있는 조항 번호 "제1조"는 괜찮음)
   - 부정 표현(않·없·못·아니·불가)과 당사자(임차인·임대인 등)가 같아야 함
     (예: "공제한다" ↔ "공제하지 않는다", "임차인 부담" ↔ "임대인 부담"은 안 됨)

숫자 사이의 점은 지우지 않는다. "1.5만원" ≠ "15만원", "2027.1.12" ≠ "2027.11.2".
천 단위 쉼표와 띄어쓰기는 지운다. "1,500만원" = "1500만원", "2027. 1. 12." = "2027.1.12"
"""

import difflib
import re
from collections import Counter

from app.schemas.common import DocumentPage, Evidence
from app.schemas.ocr import OcrLine

_IGNORED = re.compile(r"[\s.,·:;()\[\]{}'\"`~!?\-_/]")
MIN_LINE_RATIO = 0.8  # 줄 단위로 비슷한 정도를 볼 때 기준


# 숫자 + 바로 뒤 단위. "5만원" → ("5", "만"), "5,000,000" → ("5000000", ""), "24개월" → ("24", "개월"),
# "1.5만원" → ("1.5", "만"), "2027.1.12" → ("2027.1.12", "")
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)*)\s*(개월|[만천억백십원년월일개%㎡]?)")
_NUMBER_GAP = re.compile(r"(?<=\d)\s*([.,])\s*(?=\d)")  # "2027. 1. 12" → "2027.1.12"

# 뜻을 뒤집는 표현. 비슷한 줄로 찾을 때 인용문과 줄에서 개수가 같아야 한다
_MEANING = re.compile(r"않|아니|없|못|불가|임차인|임대인|세입자|집주인|중개(?:사|인|업자)")
# 정확히 일치한 인용 바로 뒤에 부정이 이어지는지 ("공제" + "하지않는다", "키울수" + "없다")
_NEGATION_AFTER = re.compile(r"^[가-힣]{0,2}?(?:지않|지아니|지못|않|못|없|아니|불가)")


def _amounts(s: str) -> Counter:
    s = _NUMBER_GAP.sub(r"\1", s)
    return Counter((n.replace(",", ""), unit) for n, unit in _AMOUNT.findall(s))


def _meaning(s: str) -> Counter:
    return Counter(_MEANING.findall(_norm(s)))


def _is_number_dot(s: str, i: int) -> bool:
    """s[i]의 점이 소수점·날짜 구분처럼 숫자 사이(띄어쓰기는 건너뜀)에 있는지."""
    j = i - 1
    while j >= 0 and s[j].isspace():
        j -= 1
    k = i + 1
    while k < len(s) and s[k].isspace():
        k += 1
    return j >= 0 and k < len(s) and s[j].isdigit() and s[k].isdigit()


def _norm(s: str) -> str:
    """띄어쓰기·문장부호 차이(OCR이 자주 틀림)를 무시하고 비교한다. 숫자 사이의 점은 남긴다."""
    return _norm_with_index(s)[0]


def _norm_with_index(s: str) -> tuple[str, list[int]]:
    """_norm 결과와, 결과의 각 글자가 원문 몇 번째 글자였는지."""
    chars, index = [], []
    for i, ch in enumerate(s):
        if not _IGNORED.match(ch) or (ch == "." and _is_number_dot(s, i)):
            chars.append(ch.lower())
            index.append(i)
    return "".join(chars), index


def _digit_continues(text: str, i: int, step: int) -> bool:
    """원문 text[i]에서 step 방향(−1 앞, +1 뒤)으로 숫자가 이어지는지. "1,500"처럼 쉼표·점이 낀 숫자도 이어진 것으로 본다."""
    j = i + step
    if not 0 <= j < len(text):
        return False
    if text[j].isdigit():
        return True
    k = j + step
    return text[j] in ",." and 0 <= k < len(text) and text[k].isdigit()


def _lines_for(page: DocumentPage) -> list[OcrLine]:
    if page.lines:
        return page.lines
    # lines 없이 text만 온 경우: 줄 단위로 나눠 위치 없이 찾는다
    return [OcrLine(text=t, confidence=1.0, bbox=[0, 0, 0, 0]) for t in page.text.splitlines() if t.strip()]


def _exact_lines(quote_n: str, lines: list[OcrLine]) -> list[OcrLine]:
    """인용문을 이루는 줄들을 찾는다. 인용이 여러 줄에 걸쳐 있을 수 있다."""
    joined, owner = "", []  # owner[k] = (줄 번호, 그 줄 원문에서의 위치)
    for li, line in enumerate(lines):
        n, idx = _norm_with_index(line.text)
        joined += n
        owner += [(li, i) for i in idx]

    pos = 0
    while (start := joined.find(quote_n, pos)) >= 0:
        end = start + len(quote_n) - 1
        (sl, si), (el, ei) = owner[start], owner[end]
        mid_start = quote_n[0].isdigit() and _digit_continues(lines[sl].text, si, -1)
        mid_end = quote_n[-1].isdigit() and _digit_continues(lines[el].text, ei, +1)
        negated = _NEGATION_AFTER.match(joined[end + 1:])
        if not (mid_start or mid_end or negated):
            return lines[sl:el + 1]
        pos = start + 1  # 숫자 중간에서 걸친 일치, 뒤에 부정이 붙는 일치는 버리고 다음 자리를 본다
    return []


def _similar_line(quote: str, quote_n: str, lines: list[OcrLine]) -> tuple[OcrLine | None, float]:
    """인용문과 숫자·단위, 부정·당사자 표현이 맞는 줄 중 가장 비슷한 한 줄 (OCR 오타, LLM의 작은 고쳐 쓰기 대응)."""
    quote_nums, quote_meaning = _amounts(quote), _meaning(quote)
    best, best_ratio = None, 0.0
    for line in lines:
        n = _norm(line.text)
        if not n or quote_nums - _amounts(line.text):  # 인용문의 숫자·단위 중 줄에 없는 것이 있으면 제외
            continue
        if _meaning(line.text) != quote_meaning:  # 부정·당사자가 다르면 뜻이 다른 문장
            continue
        ratio = difflib.SequenceMatcher(None, quote_n, n, autojunk=False).ratio()
        if ratio > best_ratio:
            best, best_ratio = line, ratio
    return (best, best_ratio) if best_ratio >= MIN_LINE_RATIO else (None, 0.0)


def _bbox(lines: list[OcrLine], page: DocumentPage) -> list[float] | None:
    if not page.lines or not page.width or not page.height:
        return None
    x1 = min(l.bbox[0] for l in lines) / page.width
    y1 = min(l.bbox[1] for l in lines) / page.height
    x2 = max(l.bbox[2] for l in lines) / page.width
    y2 = max(l.bbox[3] for l in lines) / page.height
    return [round(v, 4) for v in (x1, y1, x2, y2)]


def _evidence(page: DocumentPage, lines: list[OcrLine], clause_label: str | None) -> Evidence:
    return Evidence(page=page.page, clause_label=clause_label, text=" ".join(l.text for l in lines), bbox=_bbox(lines, page))


def locate(quote: str, page_hint: int, clause_label: str | None, pages: list[DocumentPage]) -> Evidence | None:
    """인용문을 원문에서 찾는다. 못 찾으면 None (근거로 쓰지 않음)."""
    quote_n = _norm(quote)
    if not quote_n:
        return None
    ordered = sorted(pages, key=lambda p: (p.page != page_hint, p.page))  # 같은 조건이면 힌트 페이지 우선

    # 1) 모든 페이지에서 정확히 일치하는 문장
    for page in ordered:
        found = _exact_lines(quote_n, _lines_for(page))
        if found:
            return _evidence(page, found, clause_label)

    # 2) 숫자가 같은 비슷한 줄 중 전체 페이지에서 가장 비슷한 것
    best_page, best_line, best_ratio = None, None, 0.0
    for page in ordered:
        line, ratio = _similar_line(quote, quote_n, _lines_for(page))
        if line is not None and ratio > best_ratio:
            best_page, best_line, best_ratio = page, line, ratio
    return _evidence(best_page, [best_line], clause_label) if best_line else None
