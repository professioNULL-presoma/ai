"""실거래 세부 필드는 가상 XML 응답으로 검증한다."""
from types import SimpleNamespace

import pytest

from engine.market.public_data import lookup
from tests.test_public_data import ADDRESS, DAY, PRICE, SALE, UNIT, responses, xml


@pytest.mark.parametrize("bonbun,bubun", [("7", "2"), ("0007", "0002"), ("", "")])
def test_auxiliary_lot_fields_use_numeric_codes(bonbun, bubun):
    row = dict(SALE, bonbun=bonbun, bubun=bubun, dealAmount="13,001")
    data = lookup(ADDRESS, DAY, fetch=responses(trades=xml(row)))
    assert (data.market_price, data.trade_count) == (130_010_000, 1)


def test_zero_subnumber_is_not_an_unknown_lot():
    address = SimpleNamespace(**{**vars(ADDRESS), "ji": "0000"})
    sale = dict(SALE, jibun="7", bonbun="0007", bubun="0000")
    fetch = responses(xml(dict(UNIT, ji="0")), xml(dict(PRICE, ji="0")), xml(sale))
    data = lookup(address, DAY, fetch=fetch)
    assert (data.market_price, data.trade_count) == (130_000_000, 1)


@pytest.mark.parametrize("change", [
    {"bonbun": "0099"}, {"bubun": "0000"}, {"bonbun": "7.0"}, {"bubun": "+2"},
])
def test_conflicting_lot_does_not_override_jibun(change):
    row = dict(SALE, **change)
    data = lookup(ADDRESS, DAY, fetch=responses(trades=xml(row)))
    assert data.market_status == "missing" and data.market_price is None
    assert data.public_price == 95_000_000


@pytest.mark.parametrize("use,expected,partial,other", [
    ("다세대주택", "다세대", "다세", "연립"),
    ("연립주택", "연립", "연", "다세대"),
])
def test_row_house_type_matches_only_complete_names(use, expected, partial, other):
    unit = dict(UNIT, mainPurpsCdNm=use)
    rows = [dict(SALE, mhouseNm="샘플빌", houseType=kind, dealAmount=amount)
            for kind, amount in [(use, "11,000"), (expected, "13,000"),
                                 (partial, "25,000"), (other, "30,000")]]
    data = lookup(ADDRESS, DAY, fetch=responses(units=xml(unit), trades=xml(*rows)))
    assert (data.trade_count, data.market_price) == (2, 120_000_000)


@pytest.mark.parametrize("conflict,status", [("apartment", "missing"), ("cancellation", "unreadable")])
def test_conflict_across_months_cannot_leave_a_partial_price(conflict, status):
    current = dict(SALE, aptSeq="sample-A")
    previous = dict(current, dealYear="2025", dealMonth="12", dealAmount="28,000")
    if conflict == "apartment":
        previous["aptSeq"] = "sample-B"
    else:
        del previous["cdealType"], previous["cdealDay"]

    def fetch(url, params):
        if params.get("DEAL_YMD") == "202512":
            return xml(previous)
        return responses(trades=xml(current))(url, params)

    data = lookup(ADDRESS, DAY, fetch=fetch)
    assert data.market_status == status
    assert (data.market_price, data.market_date, data.trade_count) == (None, None, 0)
    assert data.public_price == 95_000_000


def test_excluded_samples_do_not_cause_apartment_ambiguity():
    rows = [dict(SALE, aptSeq="sample-A", aptDong=""), dict(SALE, aptSeq="sample-A", aptDong="제101동")]
    rows += [dict(SALE, aptSeq="sample-B", dealAmount="35,000", **change) for change in (
        {"cdealType": "O"}, {"cdealDay": "26.01.18"}, {"dealDay": "19"}, {"aptDong": "102동"},
        {"bonbun": "0099"}, {"excluUseAr": "59.91"}, {"aptNm": "이웃빌"},
    )]
    rows.append({k: v for k, v in dict(SALE, dealDay="19").items() if not k.startswith("cdeal")})
    data = lookup(ADDRESS, DAY, fetch=responses(trades=xml(*rows)))
    assert (data.trade_count, data.market_price) == (2, 130_000_000)
