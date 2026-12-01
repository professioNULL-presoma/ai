"""LLM이 인용한 근거 문장을 OCR 결과에서 다시 찾아 실제 원문·페이지·위치로 바꾼다.

LLM은 문장을 조금 바꿔 인용하거나 페이지를 틀리게 적을 수 있다. 화면의 "원문 근거"는
계약서에 실제로 있는 문장이어야 하므로, 원문에서 찾지 못한 인용은 버린다.

찾는 순서
1. 모든 페이지에서 정확히 일치하는 문장 (띄어쓰기·문장부호 차이만 무시). LLM이 말한 페이지를 우선
2. 없으면 비슷한 한 줄. 단 인용문의 숫자(금액·날짜)가 그 줄에 모두 있어야 한다
   (예: "청소비 5만원" 인용에 "청소비 15만원" 줄이 붙으면 안 됨. 줄에만 있는 조항 번호 "제1조"는 괜찮음)
"""

import difflib
import re
from collections import Counter

from app.schemas.common import DocumentPage, Evidence
from app.schemas.ocr import OcrLine

_IGNORED = re.compile(r"[\s.,·:;()\[\]{}'\"`~!?\-_/]")
MIN_LINE_RATIO = 0.8  # 줄 단위로 비슷한 정도를 볼 때 기준


_DIGITS = re.compile(r"\d+")


def _numbers(s: str) -> Counter:
    return Counter(_DIGITS.findall(s))


def _norm(s: str) -> str:
    """띄어쓰기·문장부호 차이(OCR이 자주 틀림)를 무시하고 비교한다."""
    return _IGNORED.sub("", s).lower()


def _lines_for(page: DocumentPage) -> list[OcrLine]:
    if page.lines:
        return page.lines
    # lines 없이 text만 온 경우: 줄 단위로 나눠 위치 없이 찾는다
    return [OcrLine(text=t, confidence=1.0, bbox=[0, 0, 0, 0]) for t in page.text.splitlines() if t.strip()]


def _exact_lines(quote_n: str, lines: list[OcrLine]) -> list[OcrLine]:
    """인용문을 이루는 줄들을 찾는다. 인용이 여러 줄에 걸쳐 있을 수 있다."""
    joined, spans = "", []
    for line in lines:
        n = _norm(line.text)
        spans.append((len(joined), len(joined) + len(n), line))
        joined += n
    start = joined.find(quote_n)
    if start < 0:
        return []
    end = start + len(quote_n)
    return [l for s, e, l in spans if s < end and e > start]


def _similar_line(quote: str, quote_n: str, lines: list[OcrLine]) -> tuple[OcrLine | None, float]:
    """인용문의 숫자가 모두 들어 있는 줄 중 가장 비슷한 한 줄 (OCR 오타, LLM의 작은 고쳐 쓰기 대응)."""
    quote_nums = _numbers(quote)
    best, best_ratio = None, 0.0
    for line in lines:
        n = _norm(line.text)
        if not n or quote_nums - _numbers(line.text):  # 인용문 숫자 중 줄에 없는 것이 있으면 제외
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
