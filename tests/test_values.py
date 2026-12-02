from datetime import date

import pytest

from app.services.values import amounts, dates, days


@pytest.mark.parametrize("text, value", [
    ("보증금 금 오백만원정(W5,000,000)", 5_000_000),
    ("차임 금 사십오만원정", 450_000),
    ("월세는 45만원", 450_000),
    ("월세는 50만 원", 500_000),
    ("청소비 1.5만원", 15_000),
    ("보증금 1억 5천만원", 150_000_000),
    ("보증금 1,500만원", 15_000_000),
    ("W5,000,000", 5_000_000),
    ("관리비 5천원", 5_000),
])
def test_amounts_reads_common_formats(text, value):
    assert value in amounts(text)


def test_amounts_do_not_confuse_close_values():
    assert 500_000 not in amounts("월세는 금 5만원으로 한다.")
    assert 150_000 not in amounts("청소비 1.5만원")
    assert 10_000_000 not in amounts("보증금 5천만원")  # "천만"만 따로 읽지 않음


@pytest.mark.parametrize("text", ["2027년 1월 12일", "2027.1.12", "2027. 01. 12.", "2027-01-12", "27년 1월 12일"])
def test_dates_reads_common_formats(text):
    assert dates(text) == {date(2027, 1, 12)}


def test_dates_ignore_impossible_dates():
    assert dates("2027.13.40") == set()


def test_days():
    assert 25 in days("매월 25일에 지불한다")
