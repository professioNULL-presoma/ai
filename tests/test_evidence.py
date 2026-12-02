import pytest

from app.schemas.common import DocumentPage
from app.schemas.ocr import OcrLine
from app.services.evidence import locate

PAGES = [
    DocumentPage(page=1, text="제1조 보증금 금 오백만원정(W5,000,000)\n차임은 매월 25일에 지불한다.", width=1000, height=2000, lines=[
        OcrLine(text="제1조 보증금 금 오백만원정(W5,000,000)", confidence=0.99, bbox=[100, 200, 600, 240]),
        OcrLine(text="차임은 매월 25일에 지불한다.", confidence=0.99, bbox=[100, 300, 500, 340]),
    ]),
    DocumentPage(page=2, text="[특약사항]\n3.계약기간 내 중도 퇴실 시 임차인이 새 임차인을 구하고\n중개수수료를 부담한다.", width=1000, height=2000, lines=[
        OcrLine(text="[특약사항]", confidence=0.99, bbox=[100, 100, 300, 140]),
        OcrLine(text="3.계약기간 내 중도 퇴실 시 임차인이 새 임차인을 구하고", confidence=0.99, bbox=[100, 200, 900, 240]),
        OcrLine(text="중개수수료를 부담한다.", confidence=0.99, bbox=[100, 260, 400, 300]),
    ]),
]


def test_exact_quote_with_spacing_difference_gets_original_text_and_bbox():
    ev = locate("제1조 보증금 금 오백만원정 (₩5,000,000)", 1, "제1조", PAGES)
    # ₩ vs W 차이는 한 글자라 정확 일치는 실패하지만 줄 유사도로 찾는다
    assert ev is not None and ev.page == 1
    assert ev.text == "제1조 보증금 금 오백만원정(W5,000,000)"
    assert ev.bbox == [0.1, 0.1, 0.6, 0.12]


def test_quote_spanning_two_lines_unions_bbox():
    ev = locate("계약기간 내 중도 퇴실 시 임차인이 새 임차인을 구하고 중개수수료를 부담한다.", 2, "특약 3항", PAGES)
    assert ev.text == "3.계약기간 내 중도 퇴실 시 임차인이 새 임차인을 구하고 중개수수료를 부담한다."
    assert ev.bbox == [0.1, 0.1, 0.9, 0.15]
    assert ev.clause_label == "특약 3항"


def test_wrong_page_hint_is_corrected():
    ev = locate("차임은 매월 25일에 지불한다.", 2, None, PAGES)
    assert ev.page == 1


def test_made_up_quote_is_rejected():
    assert locate("임대인은 보증금을 퇴실 당일 즉시 반환한다.", 1, None, PAGES) is None


def test_text_only_pages_have_no_bbox():
    pages = [DocumentPage(page=1, text="반려동물은 키울 수 없다.")]
    ev = locate("반려동물은 키울 수 없다", 1, "특약 5항", pages)
    assert ev.text == "반려동물은 키울 수 없다." and ev.bbox is None


# ---------- 리뷰 반영: 페이지 힌트가 틀려도 정확한 문장 우선, 숫자 다른 유사 문장 제외 ----------

FEE_PAGES = [
    DocumentPage(page=1, text="퇴실 시 청소비 15만원은 보증금에서 공제한다.", lines=[
        OcrLine(text="퇴실 시 청소비 15만원은 보증금에서 공제한다.", confidence=0.99, bbox=[0, 0, 10, 10]),
    ]),
    DocumentPage(page=2, text="퇴실 시 청소비 5만원은 보증금에서 공제한다.", lines=[
        OcrLine(text="퇴실 시 청소비 5만원은 보증금에서 공제한다.", confidence=0.99, bbox=[0, 0, 10, 10]),
    ]),
]


def test_exact_match_on_other_page_beats_similar_line_on_hint_page():
    ev = locate("퇴실 시 청소비 5만원은 보증금에서 공제한다.", 1, None, FEE_PAGES)  # 힌트는 틀린 1쪽
    assert ev.page == 2 and "5만원" in ev.text and "15만원" not in ev.text


def test_similar_line_with_different_number_is_rejected():
    only_page1 = FEE_PAGES[:1]
    assert locate("퇴실 시 청소비 5만원은 보증금에서 공제한다.", 1, None, only_page1) is None


def test_similar_line_with_same_numbers_is_accepted():
    # ₩→W 같은 OCR 오타는 숫자가 같으니 근거로 인정
    ev = locate("보증금 금 오백만원정 (₩5,000,000)", 1, None, PAGES)
    assert ev is not None and ev.page == 1


def test_quote_number_missing_from_line_is_rejected_even_if_line_has_more():
    pages = [DocumentPage(page=1, text="x", lines=[
        OcrLine(text="제2조 계약기간은 2027년 1월 1일부터 2028년 12월 31일까지로 한다.", confidence=0.99, bbox=[0, 0, 1, 1]),
    ])]
    # 2029년은 원문에 없는 날짜 → 비슷해도 근거 아님
    assert locate("계약기간은 2027년 1월 1일부터 2029년 12월 31일까지로 한다.", 1, None, pages) is None


# ---------- 리뷰 반영 2: 숫자 중간에서 시작하는 일치, 금액 단위가 다른 유사 일치 ----------

UNIT_PAGES = [DocumentPage(page=1, text="x", lines=[
    OcrLine(text="15만원은 퇴실 시 보증금에서 공제한다.", confidence=0.99, bbox=[0, 0, 1, 1]),
    OcrLine(text="관리비는 매월 5천원으로 한다.", confidence=0.99, bbox=[0, 0, 1, 1]),
])]


def test_exact_match_cannot_start_in_the_middle_of_a_number():
    # "5만원은…"이 "15만원은…"의 뒷부분과 일치하면 안 됨
    assert locate("5만원은 퇴실 시 보증금에서 공제한다.", 1, None, UNIT_PAGES) is None


def test_exact_match_cannot_end_in_the_middle_of_a_number():
    pages = [DocumentPage(page=1, text="x", lines=[OcrLine(text="보증금은 150만원이다.", confidence=0.99, bbox=[0, 0, 1, 1])])]
    assert locate("보증금은 15", 1, None, pages) is None


def test_similar_match_checks_amount_unit():
    # 숫자(5)는 같지만 단위가 천 ≠ 만 → 근거 아님
    assert locate("관리비는 매월 5만원으로 한다.", 1, None, UNIT_PAGES) is None


def test_similar_match_still_works_when_units_match():
    ev = locate("관리비는 매월 5천 원으로 한다", 1, None, UNIT_PAGES)  # 띄어쓰기·마침표만 다름
    assert ev is not None and ev.text == "관리비는 매월 5천원으로 한다."


def test_separate_numbers_with_space_are_not_mid_number():
    pages = [DocumentPage(page=1, text="x", lines=[OcrLine(text="소재지: 가상로 123, 101동 202호", confidence=0.99, bbox=[0, 0, 1, 1])])]
    ev = locate("101동 202호", 1, None, pages)
    assert ev is not None


def test_comma_inside_number_still_counts_as_mid_number():
    pages = [DocumentPage(page=1, text="x", lines=[OcrLine(text="보증금 1,500만원", confidence=0.99, bbox=[0, 0, 1, 1])])]
    assert locate("500만원", 1, None, pages) is None
    assert locate("1,500만원", 1, None, pages) is not None


# ---------- 리뷰 반영 3: 글자는 비슷해도 뜻이 다르면 근거 아님 ----------

def _one_line(text: str) -> list[DocumentPage]:
    return [DocumentPage(page=1, text=text, lines=[OcrLine(text=text, confidence=0.99, bbox=[0, 0, 1, 1])])]


@pytest.mark.parametrize("quote, original", [
    ("퇴실 시 청소비 1.5만원은 보증금에서 공제한다.", "퇴실 시 청소비 15만원은 보증금에서 공제한다."),
    ("퇴실 시 청소비 15만원은 보증금에서 공제한다.", "퇴실 시 청소비 1.5만원은 보증금에서 공제한다."),
    ("잔금은 2027.1.12에 지급한다.", "잔금은 2027.11.2에 지급한다."),
    ("잔금은 2027.11.2에 지급한다.", "잔금은 2027.1.12에 지급한다."),
    ("퇴실 시 청소비 5만원은 보증금에서 공제한다.", "퇴실 시 청소비 5만원은 보증금에서 공제하지 않는다."),
    ("퇴실 시 청소비 5만원은 보증금에서 공제하지 않는다.", "퇴실 시 청소비 5만원은 보증금에서 공제한다."),
    ("퇴실 시 청소비 5만원은 보증금에서 공제", "퇴실 시 청소비 5만원은 보증금에서 공제하지 않는다."),  # 잘린 인용 뒤에 부정
    ("반려동물은 키울 수", "반려동물은 키울 수 없다."),
    ("도배·장판 교체 비용은 임차인 부담으로 한다.", "도배·장판 교체 비용은 임대인 부담으로 한다."),
    ("도배·장판 교체 비용은 임대인 부담으로 한다.", "도배·장판 교체 비용은 임차인 부담으로 한다."),
])
def test_quote_with_different_meaning_is_rejected(quote, original):
    assert locate(quote, 1, None, _one_line(original)) is None


@pytest.mark.parametrize("quote, original", [
    ("보증금 1500만원", "보증금 1,500만원"),  # 천 단위 쉼표만 다름
    ("보증금 1,500만원", "보증금 1500만원"),
    ("보증금 금 5,000,000원정", "보증금 금 5000000원정"),
    ("잔금은 2027.1.12에 지급한다", "잔금은 2027. 1. 12.에 지급한다."),  # 띄어쓰기·마침표만 다름
    ("청소비 1.5만원은 보증금에서 공제한다.", "청소비 1.5 만원은 보증금에서 공제한다."),
    ("도배 비용은 임차인 부담으로 한다", "도배 비용은 임차인  부담으로 한다."),
    ("반려동물은 키울 수 없다", "반려동물은 키울 수 없다."),
    ("계약기간은 2027년 1월 1일부터 2028년 12월 31일까지", "제2조 계약기간은 2027년 1월 1일부터 2028년 12월 31일까지로 한다."),
])
def test_quote_differing_only_in_spacing_or_thousands_comma_is_accepted(quote, original):
    ev = locate(quote, 1, None, _one_line(original))
    assert ev is not None and ev.text == original


def test_similar_line_with_typo_but_same_meaning_is_accepted():
    # OCR 오타(훼손 → 웨손)는 뜻 표현이 같으니 비슷한 줄로 인정
    ev = locate("임차인의 과실로 훼손된 부분은 임차인이 수리한다.", 1, None, _one_line("임차인의 과실로 웨손된 부분은 임차인이 수리한다."))
    assert ev is not None


def test_similar_line_with_opposite_negation_is_rejected_even_with_typo():
    original = "임차인의 과실로 웨손된 부분은 임차인이 수리하지 않는다."
    assert locate("임차인의 과실로 훼손된 부분은 임차인이 수리한다.", 1, None, _one_line(original)) is None
