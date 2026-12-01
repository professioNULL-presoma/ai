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
