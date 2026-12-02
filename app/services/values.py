"""원문 문장에 적힌 금액·날짜·일(日)을 읽는다.

/extract가 돌려주는 값이 같은 항목의 원문 근거에 실제로 적혀 있는지 확인할 때 쓴다.
읽을 수 있는 형식은 넉넉하게 받는다(한 문장에서 나올 수 있는 값을 모두 후보로 모음).
확인은 "추출값이 후보 안에 있는가"로 하므로, 후보가 많아도 다른 값이 맞다고 잘못 판단하지는 않는다.

- 금액: "5,000,000원", "W5,000,000", "45만원", "50만 원", "1.5만원", "1억 5천만원", "금 오백만원정", "사십오만원"
- 날짜: "2027년 1월 12일", "2027.1.12", "2027. 01. 12.", "2027-01-12", "27년 1월 12일"
- 일: "매월 25일"
"""

import re
from datetime import date

_HANGUL_DIGIT = {"영": 0, "공": 0, "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "륙": 6, "칠": 7, "팔": 8, "구": 9}
_SMALL_UNIT = {"십": 10, "백": 100, "천": 1_000}
_BIG_UNIT = {"만": 10_000, "억": 100_000_000}
_NUMERAL_CHARS = "".join(_HANGUL_DIGIT) + "".join(_SMALL_UNIT) + "".join(_BIG_UNIT)

_THOUSANDS_COMMA = re.compile(r"(?<=\d),\s*(?=\d{3}(?!\d))")  # "5,000,000" → "5000000"
_UNIT_SPACE = re.compile(r"(?<=[\d십백천만억])\s+(?=[\d십백천만억원])")  # "1억 5천만 원" → "1억5천만원"
_ARABIC = re.compile(r"\d+(?:\.\d+)?(?:[십백천만억]+(?:\d+(?:\.\d+)?)?)*")
# 한글 금액은 조사("이", "일")와 헷갈리므로 바로 뒤에 "원"이 올 때만 읽는다
_HANGUL = re.compile(rf"(?<![\d.{_NUMERAL_CHARS}])[{_NUMERAL_CHARS}]+(?=원)")
_TOKEN = re.compile(r"\d+(?:\.\d+)?|.")

_DATE = re.compile(r"(?<!\d)(\d{4}|\d{2})\s*[년.\-/]\s*(\d{1,2})\s*[월.\-/]\s*(\d{1,2})(?!\d)")
_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*일")


def _evaluate(s: str) -> int | None:
    """"1억5천만" → 150000000, "사십오만" → 450000, "1.5만" → 15000"""
    total, section, cur = 0.0, 0.0, None
    for tok in _TOKEN.findall(s):
        if tok[0].isdigit():
            cur = float(tok)
        elif tok in _HANGUL_DIGIT:
            cur = _HANGUL_DIGIT[tok]
        elif tok in _SMALL_UNIT:
            section += (1 if cur is None else cur) * _SMALL_UNIT[tok]
            cur = None
        elif tok in _BIG_UNIT:
            total += ((section + (cur or 0)) or 1) * _BIG_UNIT[tok]
            section, cur = 0.0, None
    value = total + section + (cur or 0)
    return round(value) if abs(value - round(value)) < 1e-6 else None  # 원 단위로 떨어지지 않으면 금액이 아님


def amounts(text: str) -> set[int]:
    s = _UNIT_SPACE.sub("", _THOUSANDS_COMMA.sub("", text))
    found = {_evaluate(m) for m in _ARABIC.findall(s)} | {_evaluate(m) for m in _HANGUL.findall(s)}
    return {v for v in found if v is not None}


def dates(text: str) -> set[date]:
    out = set()
    for y, m, d in _DATE.findall(text):
        year = int(y) + (2000 if len(y) == 2 else 0)
        try:
            out.add(date(year, int(m), int(d)))
        except ValueError:
            pass
    return out


def days(text: str) -> set[int]:
    return {int(d) for d in _DAY.findall(text)}
