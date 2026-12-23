"""실제 개인 정보를 포함하지 않는 등기 표 회귀 테스트."""
from datetime import date
from unittest import TestCase

from app import registry as parser
from engine import registry as engine
from tests.registry_demo import BASE

HEADER = ["순위번호", "등 기 목 적", "접 수", "등기원인", "권리자"]
DAY = "2020년1월1일"
OWNER = ["1", "소유권보존", DAY, "", ""]
EMPTY = ["기록사항 없음", None, None, None, None]
LOAN = ["1", "근저당권설정", DAY, "", "채권최고액 금100,000원"]


def parse(*eul, gap=(), tail=None):
    text = BASE + "순위번호 등기목적 접수\n【을구】\n순위번호 등기목적 접수"
    sheets = [(text, [
        [["【갑구】"], HEADER, OWNER, *gap],
        [["【을구】"], HEADER, *eul],
    ])]
    if tail:
        sheets.append(("순위번호 등기목적 접수", [[HEADER, tail]]))
    return parser._parse_grid(sheets)


def check(doc):
    req = engine.CheckRequest(address="검수", contract_date=date(2026, 1, 1),
                              deposit=1, monthly_rent=0)
    return engine.evaluate(req, doc, recent_days=90)


class GridTests(TestCase):
    def test_page_split_and_debtor_only(self):
        doc = parse(LOAN, ["1-1", "1번근저당권변경", DAY, DAY + "계약인", "채무자"],
                    tail=["", "", "", "수", "가상인물\n123 가상주소"])
        self.assertNotIn("가상", str(doc))
        self.assertEqual(check(doc)[1].senior_debt_total, 100000)

    def test_amount_required(self):
        for cause in ("", DAY + "변경"):
            with self.assertRaises(ValueError):
                parse(LOAN, ["1-1", "1번근저당권변경", DAY, cause, "채무자"])

    def test_empty_and_missing(self):
        self.assertEqual(parse(EMPTY)["eul"], [])
        with self.assertRaises(ValueError):
            parse()
        with self.assertRaises(ValueError):
            parse(LOAN, EMPTY)

    def test_grouped_cancellation(self):
        one = ["1", "(1)근저당권설정", DAY, "", "채권최고액100원"]
        two = ["1", "(2)근저당권설정", DAY, "", "채권최고액200원"]
        doc = parse(one, two, ["2", "1번(1)근저당권설정등기말소", DAY, "", ""])
        self.assertEqual(check(doc)[1].senior_debt_total, 200)

    def test_mixed_cancellation(self):
        doc = parse(LOAN, ["2", "주택임차권", DAY, "", "보증금100원"],
                    ["3", "1번근저당권설정,2번주택임차권말소", DAY, "", ""])
        items, facts = check(doc)
        self.assertTrue(items[1].passed)
        self.assertEqual(facts.senior_debt_total, 0)

    def test_inconsistent_or_unknown(self):
        for name, day in [("1번주택임차권말소", DAY), ("2번근저당권설정말소", DAY),
                          ("근저당권설정일부말소", DAY), ("주택임차권", ""),
                          ("주택임차권", DAY + DAY), ("미지원목적", DAY)]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse(LOAN, ["2", name, day, "", ""])

    def test_trust_only_cancelled_after_cutoff(self):
        gap = [["2", "소유권이전신탁", DAY, "", ""],
               ["3", "소유권이전2번신탁등기말소", "2022년1월1일", "", ""]]
        rows = parse(EMPTY, gap=gap)["gap"]
        self.assertTrue(engine._active(rows, date(2021, 1, 1))[1]["trust"])
        active = engine._active(rows, date(2022, 1, 1))
        self.assertFalse(active[1]["trust"])
        self.assertEqual(active[1]["purpose"], "소유권이전")

    def test_provisional_restriction_only_while_active(self):
        claim = ["2", "소유권이전청구권가등기", DAY, "", ""]
        for ending in (["3", "2번가등기말소", "2022년1월1일", "", ""],
                       ["", "소유권이전", "2022년1월1일", "", ""]):
            doc = parse(EMPTY, gap=[claim, ending])
            for year, passed in [(2020, False), (2021, False), (2022, True)]:
                req = engine.CheckRequest(address="검수", contract_date=date(year, 1, 1),
                                          deposit=1, monthly_rent=0)
                item = engine.evaluate(req, doc)[0][1]
                self.assertEqual(item.status, "checked")
                self.assertIs(item.passed, passed)
                if passed and ending[1] == "2번가등기말소":
                    self.assertIn("2번 소유권이전청구권가등기 2022-01-01 말소", item.evidence)
                    self.assertIn("잔금일 등기에서 다시 확인 필요", item.evidence)
                else:
                    self.assertEqual("소유권이전청구권가등기" in item.evidence, not passed)
                    self.assertNotIn("계약일 당일 말소", item.evidence)

    def test_same_day_mixed_cancellation_names_only_the_claim(self):
        gap = [["2", "소유권이전청구권가등기", DAY, "", ""],
               ["3", "가압류", DAY, "", ""],
               ["4", "2번가등기,3번가압류말소", "2022년1월1일", "", ""]]
        req = engine.CheckRequest(address="검수", contract_date=date(2022, 1, 1),
                                  deposit=1, monthly_rent=0)
        item = engine.evaluate(req, parse(EMPTY, gap=gap))[0][1]
        self.assertIs(item.passed, True)
        self.assertIn("갑구 2번 소유권이전청구권가등기 2022-01-01 말소", item.evidence)
        self.assertNotIn("3번", item.evidence)

    def test_unclear_restrictions_still_need_review(self):
        for purpose in ("금지사항등기", "파산선고"):
            item = check(parse(EMPTY, gap=[["2", purpose, DAY, "", ""]]))[0][1]
            self.assertEqual(item.status, "unreadable")
            self.assertIsNone(item.passed)

    def test_joint_collateral_evidence_per_loan(self):
        joint = [*LOAN[:4], "채권최고액 금3,480,000,000원 공동담보목록 가상번호"]
        other = ["2", *LOAN[1:]]
        items, facts = check(parse(joint, other))
        self.assertEqual(facts.senior_debt_total, 3480100000)
        first, second = items[0].evidence.split(" / ")
        self.assertIn("공동담보", first)
        self.assertNotIn("가상번호", first)
        self.assertNotIn("공동담보", second)
        changed = ["1-1", "1번근저당권변경", "2021년1월1일", "", "채권최고액 금80,000원"]
        items, facts = check(parse(joint, changed))
        self.assertIn("공동담보", items[0].evidence)
        self.assertEqual(facts.senior_debt_total, 80000)
        cancelled = ["2", "1번근저당권설정등기말소", "2022년1월1일", "", ""]
        items, facts = check(parse(joint, changed, cancelled))
        self.assertNotIn("공동담보", items[0].evidence)
        self.assertEqual(facts.senior_debt_total, 0)

    def test_provisional_date(self):
        gap = [["2", "소유권이전청구권가등기", DAY, "", ""],
               ["", "소유권이전", "2022년1월1일", "", ""]]
        doc = parse(EMPTY, gap=gap)
        self.assertEqual(engine._active(doc["gap"], date(2021, 1, 1))[1]["purpose"],
                         "소유권이전청구권가등기")
        self.assertEqual(check(doc)[1].last_transfer_date, date(2022, 1, 1))

    def test_ambiguous_deposit(self):
        doc = parse(LOAN, ["2", "주택임차권", DAY, "", "보증금100원(보증금200원 중 일부)"])
        items, facts = check(doc)
        self.assertIsNone(facts.tenant_deposit_total)
        self.assertFalse(items[1].passed)
        self.assertIn("보증금 미확인", items[1].evidence)
        self.assertEqual(facts.senior_debt_total, 100000)

    def test_separate_review(self):
        items, facts = check(parse(LOAN, ["2", "전세권설정", DAY, "", ""]))
        self.assertEqual(items[1].status, engine.ItemStatus.UNREADABLE)
        self.assertEqual(facts.senior_debt_total, 100000)

    def test_cancelled_parent_keeps_history(self):
        doc = parse(LOAN, ["1-1", "1번근저당권변경", "2021년1월1일", "", "채권최고액200원"],
                    ["2", "1번근저당권설정등기말소", "2022년1월1일", "", ""])
        rows = doc["eul"]
        self.assertEqual([r["cancelled"] for r in rows], [True, True, False])
        prior = engine._active(rows, date(2021, 12, 31))
        self.assertEqual(engine._mortgages(prior)[1], 200)
        self.assertEqual(check(doc)[1].senior_debt_total, 0)

    def test_numbered_parent_does_not_cancel_other_change(self):
        doc = parse(["1", "(1)근저당권설정", DAY, "", "채권최고액100원"],
                    ["1", "(2)근저당권설정", DAY, "", "채권최고액200원"],
                    ["1-1", "1번(1)근저당권변경", DAY, "", "채권최고액110원"],
                    ["1-2", "1번(2)근저당권변경", DAY, "", "채권최고액220원"],
                    ["2", "1번(1)근저당권설정등기말소", DAY, "", ""])
        self.assertEqual([r["cancelled"] for r in doc["eul"]], [True, False, True, False, False])
        self.assertEqual(check(doc)[1].senior_debt_total, 220)

    def test_explicit_unreturned_balance(self):
        for amount, expected in [(800, 800), (1200, None)]:
            details = f"임차보증금금{amount}원(임차보증금1,000원중반환되지아니한금액)범위전유부분"
            doc = parse(["1", "주택임차권", DAY, "", details])
            self.assertEqual(check(doc)[1].tenant_deposit_total, expected)


def test_viewed_date_only_from_explicit_label():
    label = "열 람 일 시 : 2024년 2월 29일 16시05분"
    assert parser._viewed_on([label, label]) == "2024-02-29"
    assert parser._viewed_on([label, "열람일자：2024년3월1일"]) is None
    assert parser._viewed_on(["접수 2024년1월1일", "열람용", "열람일시:2023년2월29일"]) is None
    doc = parser.parse_pages([label + "\n" + BASE + "【을구】\n기록사항 없음"])
    assert doc["viewed_on"] == "2024-02-29"
    assert check(doc)[1].viewed_on == date(2024, 2, 29)
    assert check(parse(EMPTY))[1].viewed_on is None
