import json
import unittest
from datetime import date
from unittest.mock import patch

from app.registry import parse_pages
from engine import registry
from engine.schema import CheckRequest, RegistryFacts
from tests.registry_demo import BASE, LOAN, ROOT, SECTIONS, sample


class RegistryChecks(unittest.TestCase):
    def setUp(self):
        self.req = CheckRequest(address="가상주소", deposit=1, monthly_rent=0,
                                contract_date=date(2026, 12, 20))

    def check(self, gap="", eul="기록사항 없음", **kwargs):
        doc = parse_pages([BASE + gap + "\n【을구】\n" + eul])
        return registry.evaluate(self.req, doc, **kwargs)

    def test_masked_text_claim_as_of_contract(self):
        claim = "3 소유권이전청구권가등기 2026년12월20일"
        for ending, passed in (
            ("", False),
            ("\n4 3번소유권이전청구권가등기말소 2026년12월20일", True),
            ("\n4 3번가등기말소 2026년12월21일", False),
            ("\n4 3번가등기말소 2026년12월20일", True),
        ):
            with self.subTest(ending=ending):
                items, facts = self.check(claim + ending)
                restriction = next(i for i in items if i.id == "title_restriction")
                self.assertIs(restriction.passed, passed)
                self.assertEqual(facts.last_transfer_date, date(2019, 5, 14))
                if passed:
                    self.assertIn("3번 소유권이전청구권가등기 2026-12-20 말소", restriction.evidence)
                    self.assertIn("잔금일 등기에서 다시 확인 필요", restriction.evidence)
                else:
                    self.assertIn("3번 소유권이전청구권가등기", restriction.evidence)
                    self.assertNotIn("계약일 당일 말소", restriction.evidence)

    def test_same_day_claim_notice_preserves_other_restrictions(self):
        claim = "3 소유권이전청구권가등기 2025년1월1일\n"
        for day in (19, 20, 21):
            with self.subTest(day=day):
                gap = claim + f"4 3번가등기말소 2026년12월{day}일\n5 가압류 2026년12월1일"
                items, _ = self.check(gap)
                item = next(i for i in items if i.id == "title_restriction")
                self.assertIs(item.passed, False)
                self.assertIn("5번 가압류", item.evidence)
                self.assertEqual("잔금일 등기에서 다시 확인 필요" in item.evidence, day == 20)

    def test_later_claim_does_not_restrict(self):
        items, _ = self.check("3 소유권이전청구권가등기 2026년12월21일")
        self.assertIs(next(i for i in items if i.id == "title_restriction").passed, True)

    def test_invalid_claim_is_not_silently_cancelled(self):
        claim = "3 소유권이전청구권가등기 2025년1월1일"
        for row in ("4 2번가등기말소", "4 9번가등기말소", "4 3번소유권이전말소",
                    "4 3번가등기말소회복", "4 3번소유권이전청구권가등기일부말소"):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.check(claim + "\n" + row + " 2026년1월1일")
        with self.assertRaises(ValueError):
            self.check(claim + "\n4 3번가등기말소 2024년1월1일")
        with self.assertRaises(ValueError):
            self.check(eul=claim)

    def test_fixture_outputs(self):
        for case in SECTIONS:
            with self.subTest(case=case):
                path = ROOT / case
                req = CheckRequest.model_validate_json((path / "request.json").read_bytes())
                items, facts = sample(req)
                expected = json.loads((path / "registry_items.json").read_bytes())
                self.assertEqual([(i.id, i.status, i.passed) for i in items],
                                 [(i["id"], i["status"], i["passed"]) for i in expected])
                expected_facts = json.loads((path / "registry_facts.json").read_bytes())
                expected_facts["tenant_deposit_total"] = None if case == "05_no_registry" else 0
                self.assertEqual(facts.model_dump(mode="json"), expected_facts)

    def test_joint_text_loan(self):
        items, facts = self.check(eul=LOAN + " 공동 담보 목록 가상번호")
        self.assertIn("공동담보", items[0].evidence)
        self.assertNotIn("가상번호", items[0].evidence)
        self.assertEqual(facts.senior_debt_total, 120000000)

    def test_contract_snapshot(self):
        eul = LOAN + "\n1-1 1번근저당권변경 2025년1월1일 채권최고액 금80,000,000원\n2 1번근저당권설정등기말소 2026년12월20일"
        for day, amount in [("2024-03-01", 0), ("2024-03-02", 120000000),
                            ("2026-12-19", 80000000), ("2026-12-20", 0)]:
            self.req.contract_date = date.fromisoformat(day)
            items, facts = self.check(eul=eul)
            self.assertEqual(facts.senior_debt_total, amount)
            self.assertEqual(facts.mortgage_dates, [date(2024, 3, 2)] if amount else [])
            self.assertEqual(items[0].passed, amount == 0)

    def test_restrictions(self):
        for name in ("가압류", "압류", "신탁", "가처분", "강제경매개시결정", "임의경매개시결정"):
            line = f"3 {name} 2026년1월1일"
            self.assertFalse(self.check(line)[0][1].passed)
            self.assertTrue(self.check(line + f"\n4 3번{name}등기말소 2026년2월1일")[0][1].passed)
            self.assertFalse(self.check(line + f"\n4 3번{name}등기말소 2027년2월1일")[0][1].passed)

    def test_transfer_threshold(self):
        line = "3 소유권이전 2026년12월10일\n4 소유권이전 2027년1월1일"
        for days, result in [(None, None), (10, False), (9, True)]:
            items, facts = self.check(line, recent_days=days)
            self.assertIs(items[2].passed, result)
            self.assertEqual(facts.last_transfer_date, date(2026, 12, 10))

    def test_building_independent(self):
        for violation, home, result in [(True, True, False), (False, False, False),
                                        (None, True, None), ("N", True, None), (False, True, True)]:
            items, facts = registry.run(self.req, building=registry.BuildingFacts(violation, home))
            self.assertIs(items[3].passed, result)
            self.assertTrue(all(i.status == "missing" for i in items[:3]))
            self.assertEqual(facts, RegistryFacts())

    def test_unreadable(self):
        for doc in [{"status": "partial"}, {"status": "unreadable"},
                    {"status": "parsed", "title": {"page": 1}, "gap": [], "eul": []}]:
            items, facts = registry.evaluate(self.req, doc)
            self.assertTrue(all(i.status == "unreadable" and i.passed is None for i in items[:3]))
            self.assertEqual(facts, RegistryFacts())

    def test_no_stub_or_personal_data(self):
        req = CheckRequest.model_validate_json((ROOT / "01_all_pass/request.json").read_bytes())
        doc = parse_pages([BASE + "3 소유권이전 2026년12월1일 홍길동\n【을구】\n" + LOAN])
        with patch.object(registry, "_download", return_value=doc) as download:
            items, facts = registry.run(req, recent_days=30)
            download.assert_called_once_with(req.registry_s3_key)
        self.assertFalse(items[0].passed)
        self.assertFalse(items[2].passed)
        self.assertNotIn("홍길동", str((items, facts)))

    def test_invalid_target(self):
        with self.assertRaises(ValueError):
            self.check(eul="1-1 9번근저당권변경 2023년2월1일 채권최고액 금100원")

    def test_transfer_and_trust_share_one_rank(self):
        for body in ("소유권이전및신탁 2026년12월10일", "소유권이전 2026년12월10일 신탁 신탁원부 제42호"):
            with self.subTest(body=body):
                items, facts = self.check("3 " + body, recent_days=30)
                self.assertFalse(items[1].passed)
                self.assertIn("신탁", items[1].evidence)
                self.assertIn("3번", items[1].evidence)
                self.assertFalse(items[2].passed)
                self.assertEqual(facts.last_transfer_date, date(2026, 12, 10))
                self.assertNotIn("제42호", str(items))

    def test_supplementary_entries_do_not_reorder_main_entries(self):
        text = BASE.replace("2 소유권이전 2019년5월14일",
                            "1-1 1번등기명의인표시변경 2023년1월1일\n2 소유권이전 2021년1월1일")
        doc = parse_pages([text + """【을구】
1 근저당권설정 2021년2월3일 채권최고액 금100,000,000원
1-1 1번근저당권변경 2024년1월1일 채권최고액 금80,000,000원
2 근저당권설정 2022년5월1일 채권최고액 금50,000,000원"""])
        for year, total in ((2023, 150000000), (2024, 130000000)):
            self.req.contract_date = date(year, 1, 1)
            items, facts = registry.evaluate(self.req, doc, recent_days=90)
            self.assertEqual([i.passed for i in items[:3]], [False, True, True])
            self.assertEqual(facts.senior_debt_total, total)
            self.assertEqual(facts.mortgage_dates, [date(2021, 2, 3), date(2022, 5, 1)])
            self.assertEqual(facts.last_transfer_date, date(2021, 1, 1))

    def test_no_title_no_pass(self):
        doc = parse_pages(["【갑구】\n1 소유권보존 2019년5월14일\n【을구】\n기록사항 없음"])
        items, facts = registry.evaluate(self.req, doc)
        self.assertTrue(all(i.passed is None for i in items))
        self.assertIsNone(facts.senior_debt_total)

    def test_cancelled_change_restores_amount(self):
        eul = LOAN + "\n1-1 1번근저당권변경 2025년1월1일 채권최고액 금80,000,000원\n2 1-1번근저당권변경등기말소 2026년12월20일"
        self.assertEqual(self.check(eul=eul)[1].senior_debt_total, 120000000)

    def test_env_threshold_and_evidence(self):
        doc = parse_pages([BASE + "3 소유권이전 2026년12월19일\n【을구】\n기록사항 없음"])
        self.req.registry_s3_key = "masked/example.pdf"
        with patch.object(registry, "_download", return_value=doc), patch.dict(
            "os.environ", {"REGISTRY_RECENT_TRANSFER_DAYS": "1"}
        ):
            items, _ = registry.run(self.req)
        self.assertFalse(items[2].passed)
        self.assertIn("1쪽 3번", items[2].evidence)

    def test_private_rental_and_building_note(self):
        for year in ("2025", "열람20용25"):
            with self.subTest(year=year):
                doc = parse_pages([BASE + "2-2 민간임대주택등기 2024년1월1일\n"
                                   "【을구】\n5 주택임차권 2025년1월1일\n"
                                   f"5-1 5번 등기는 건물만에 관한 것임 {year}년2월3일 부기"])
                self.assertEqual(doc["gap"][-1]["purpose"], "민간임대주택등기")
                note = doc["eul"][-1]
                self.assertEqual(note["targets"], ["5"])
                self.assertEqual(note["registration_date"], "2025-02-03")
                items, facts = registry.evaluate(self.req, doc, recent_days=90)
                self.assertTrue(items[0].passed)
                self.assertEqual(facts.senior_debt_total, 0)
                self.assertIsNone(facts.tenant_deposit_total)
                self.assertFalse(items[1].passed)
                self.assertIn("보증금 미확인", items[1].evidence)
                self.assertEqual([i.status for i in items[1:3]], ["checked", "checked"])

    def test_debtor_only_keeps_latest_amount(self):
        eul = (LOAN + "\n1-1 1번근저당권변경 2024년5월1일 채권최고액 금80,000,000원"
               "\n1-2 1번근저당권변경 2025년1월1일 채무자 가상인\n제123호 계약인수")
        items, facts = self.check(eul=eul)
        self.assertEqual(facts.senior_debt_total, 80000000)
        self.assertFalse(items[0].passed)

    def test_invalid_debtor_changes_are_not_ignored(self):
        for detail in ("채무자", "계약인수", "계약인수 채무자 채권최고액 금***원", "변경계약"):
            with self.subTest(detail=detail), self.assertRaises(ValueError):
                self.check(eul=LOAN + "\n1-1 1번근저당권변경 2025년1월1일 " + detail)

    def test_split_cancellation_after_two_dates(self):
        _, facts = self.check(eul=LOAN + "\n3 1번근저당권설정등 2025년1월2일 2025년1월1일\n기말소 제123호 해지")
        self.assertEqual(facts.senior_debt_total, 0)

    def test_unmatched_or_invalid_note_fails(self):
        for note in ("2번등기는건물만에관한것임 2025년1월1일 부기",
                     "1번등기는건물만에관한것임 열람20용25년2월30일 부기",
                     "1번등기는건물만에관한것임 2025년1월1일 부기말소"):
            with self.subTest(note=note), self.assertRaises(ValueError):
                self.check(eul=LOAN + "\n1-1 " + note)

    def test_lease_and_mortgage_are_separate(self):
        eul = LOAN + "\n5 주택임차권 2025년3월2일 2025년2월1일 임차보증금 금70,000,000원 증액 금500,000원"
        items, facts = self.check(gap="3 가압류 2024년5월1일", eul=eul, recent_days=90)
        self.assertEqual(len(items), 4)
        self.assertEqual(facts.senior_debt_total, 120000000)
        self.assertEqual(facts.mortgage_dates, [date(2024, 3, 2)])
        self.assertEqual(facts.tenant_deposit_total, 70000000)
        self.assertEqual(items[0].value, 120000000)
        self.assertEqual(items[1].status, "checked")
        self.assertFalse(items[1].passed)
        for part in ("갑구", "가압류", "을구", "5번 주택임차권", "2025-03-02 접수", "보증금 70,000,000원"):
            self.assertIn(part, items[1].evidence)

    def test_multiple_leases_at_contract_date(self):
        eul = ("1 주택임차권 2024년3월1일 보증금 10000000원\n"
               "2 주택임차권 2024년4월1일 임대차보증금 금20,000,000원\n"
               "3 1번주택임차권등기말소 2024년5월1일\n"
               "4 2번주택임차권등기말소 2024년6월1일")
        for month, expected in [(2, 0), (3, 10000000), (4, 30000000), (5, 20000000), (6, 0)]:
            with self.subTest(month=month):
                self.req.contract_date = date(2024, month, 1)
                items, facts = self.check(eul=eul)
                self.assertTrue(items[0].passed)
                self.assertEqual(facts.tenant_deposit_total, expected)
                self.assertEqual(items[1].passed, expected == 0)
                self.assertEqual("1번 주택임차권" in items[1].evidence, month in (3, 4))

    def test_incomplete_deposit_is_not_a_partial_sum(self):
        for text in ("보증금 금12,34원", "보증금 ***원", "보증금 100원 보증금 200원"):
            with self.subTest(text=text):
                items, facts = self.check(eul=LOAN + "\n2 주택임차권 2024년6월1일 보증금 100원"
                                          + "\n3 주택임차권 2024년7월1일 " + text)
                self.assertIsNone(facts.tenant_deposit_total)
                self.assertEqual(facts.senior_debt_total, 120000000)
                self.assertFalse(items[1].passed)
                self.assertIn("보증금 미확인", items[1].evidence)
