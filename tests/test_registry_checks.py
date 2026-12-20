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

    def test_fixture_outputs(self):
        for case in SECTIONS:
            with self.subTest(case=case):
                path = ROOT / case
                req = CheckRequest.model_validate_json((path / "request.json").read_bytes())
                items, facts = sample(req)
                expected = json.loads((path / "registry_items.json").read_bytes())
                self.assertEqual([(i.id, i.status, i.passed) for i in items],
                                 [(i["id"], i["status"], i["passed"]) for i in expected])
                self.assertEqual(facts.model_dump(mode="json"), json.loads((path / "registry_facts.json").read_bytes()))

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
