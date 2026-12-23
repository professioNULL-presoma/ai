import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.registry import analyze, parse_pages

BASE = """【 표 제 부 】 (전유부분의 건물의 표시)
1 2020년1월1일 제3층 제0301호
【 갑 구 】
순위번호 등기목적 접수
1 소유권보존 2020년1월1일 소유자 홍길동
【 을 구 】
"""
LOAN = "1 근저당권설정 2021년2월3일 채권최고액 금100,000,000원"


class RegistryTest(unittest.TestCase):
    def test_title_and_privacy(self):
        result = parse_pages([BASE + LOAN])
        self.assertEqual(result["status"], "parsed")
        self.assertEqual(result["title"]["unit"], "0301")
        self.assertEqual(result["title"]["floor"], 3)
        self.assertNotIn("홍길동", str(result))
        self.assertEqual(result["gap"][0]["registration_date"], "2020-01-01")
        self.assertEqual(result["eul"][0]["amount"], 100000000)

    def test_explicit_empty(self):
        self.assertEqual(parse_pages([BASE + "기록사항 없음"])["eul"], [])

    def test_missing_title(self):
        self.assertEqual(parse_pages(["【갑구】\n기록사항 없음\n【을구】\n기록사항 없음"])["status"], "partial")

    def test_cancellation_across_pages(self):
        result = parse_pages([BASE + LOAN, "【을구】\n2 1번근저당권설정등 2022년1월1일\n기말소"])
        self.assertTrue(result["eul"][0]["cancelled"])
        self.assertEqual(result["eul"][1]["page"], 2)
        self.assertFalse(result["gap"][0]["cancelled"])

    def test_multiple_targets(self):
        rows = parse_pages([BASE + LOAN + "\n2 " + LOAN[2:] +
                            "\n3 1번근저당권설정, 2023년1월1일\n2번근저당권설정등기말소"])["eul"]
        self.assertEqual([r["cancelled"] for r in rows], [True, True, False])

    def test_change_keeps_history(self):
        rows = parse_pages([BASE + LOAN + "\n1-1 1번근저당권변경 2023년1월1일 채권최고액 금80000000원"])["eul"]
        self.assertEqual([r["amount"] for r in rows], [100000000, 80000000])
        self.assertEqual(rows[1]["targets"], ["1"])

    def test_bad_data_never_means_empty(self):
        for text in ("", "기록사항 없음\n" + LOAN, LOAN.replace("100", "***"),
                     LOAN.replace("2월", "13월"), LOAN + "\n" + LOAN,
                     "1 9번근저당권설정등기말소 2023년1월1일", LOAN + "일부말소"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_pages([BASE + text])

    def test_missing_and_corrupt_pdf(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "test.pdf"
            self.assertEqual(analyze(path)["status"], "missing")
            path.write_bytes(b"broken")
            result = analyze(path)
            self.assertEqual(result["status"], "unreadable")
            self.assertIsNone(result["eul"])

    def test_unknown_transfer_suffix_is_not_an_ownership_transfer(self):
        for purpose in ("소유권이전청구권가등기기타", "소유권이전기타", "소유권이전청구권가등기말소"):
            text = BASE.replace("【 을 구 】", f"2 {purpose} 2025년3월1일\n【 을 구 】")
            with self.subTest(purpose=purpose), self.assertRaises(ValueError):
                parse_pages([text + "기록사항 없음"])
