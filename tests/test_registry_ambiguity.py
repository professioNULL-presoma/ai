"""누락된 근저당 원설정과 모호한 채권최고액을 0원으로 처리하지 않는다."""
import unittest
from io import BytesIO

import pymupdf

from app.registry import parse_pages, read_document
from engine import registry
from engine.schema import CheckRequest, RegistryFacts
from tests.registry_demo import BASE, LOAN
from tests.test_registry_grid import DAY, LOAN as GRID_LOAN, parse as parse_grid

TRANSFER = "1-1 1번근저당권이전 2025년1월1일"
CANCEL = "2 1번근저당권설정등기말소 2025년2월1일"
CHANGE = "1-1 1번근저당권변경 2025년1월1일 채권최고액 금80,000,000원"


def read_sample(eul):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((25, 40), BASE + "【을구】\n" + eul, fontname="korea", fontsize=10)
        return read_document(BytesIO(doc.tobytes()))


class RegistryAmbiguity(unittest.TestCase):
    req = CheckRequest(address="가상로 1 301호", deposit=1, monthly_rent=0, contract_date="2026-12-20")

    def assert_unreadable(self, document):
        items, facts = registry.evaluate(self.req, document)
        self.assertEqual(items[0].status, "unreadable")
        self.assertIsNone(items[0].passed)
        self.assertIsNone(items[0].value)
        self.assertEqual(facts, RegistryFacts())

    def test_lost_or_ambiguous_source(self):
        for eul in (
            TRANSFER, LOAN + "\n" + TRANSFER.replace("1번", "9번"),
            LOAN + "\n" + TRANSFER.replace("1번", ""),
            LOAN + " 채권최고액 금12,000,000원", LOAN + " 금12,000,000원",
            LOAN.replace("120", "***") + " 채권최고액 금12,000,000원",
            LOAN + " 채권최고액 금***원", LOAN + " 금***원",
            LOAN + "\n" + CHANGE + " 채권최고액 금12원",
            LOAN + "\n1-1 1번근저당권변경 2025년1월1일 채무자 계약인수 금***원",
        ):
            with self.subTest(eul=eul):
                document = read_sample(eul)
                self.assertEqual(document["status"], "unreadable")
                self.assert_unreadable(document)

    def test_previous_parser_output_and_wrong_date_order(self):
        for entry in (TRANSFER, CHANGE):
            with self.subTest(entry=entry):
                parsed = parse_pages([BASE + "【을구】\n" + LOAN + "\n" + entry])
                parsed["eul"][0]["registration_date"] = "2025-02-01"
                self.assert_unreadable(parsed)
                parsed["eul"].pop(0)
                self.assert_unreadable(parsed)
                late = entry.replace("2025년1월", "2025년3월")
                self.assert_unreadable(read_sample(LOAN + "\n" + late + "\n" + CANCEL))

    def test_grid_rejects_unknown_transfers_and_ambiguous_amounts(self):
        no_target = ["1-1", "근저당권이전", DAY, "", ""]
        transfer = ["1-1", "1번근저당권이전", DAY, "", ""]
        lease = ["1", "주택임차권", DAY, "", "보증금100원"]
        for rows in (
            [no_target], [lease, transfer],
            [[*GRID_LOAN[:4], GRID_LOAN[4] + " 금20,000원"]],
            [[*GRID_LOAN[:4], GRID_LOAN[4] + " 채권최고액 금***원"]],
            [GRID_LOAN, ["1-1", "1번근저당권변경", DAY, "", "채권최고액 금20,000원 금***원"]],
            [GRID_LOAN, ["1-1", "1번근저당권변경", DAY, DAY + "계약인수", "채무자 금***원"]],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                parse_grid(*rows)

    def test_grid_checks_source_on_transfer_day_only(self):
        transfer = ["1-1", "1번근저당권이전", "2021년1월1일", "", ""]
        cancel = ["2", "1번근저당권설정등기말소", "2022년1월1일", "", ""]
        late = [*transfer[:2], "2023년1월1일", "", ""]
        self.assert_unreadable(parse_grid(GRID_LOAN, late, cancel))
        for rows, total in (([transfer], 100_000), ([transfer, cancel], 0)):
            with self.subTest(rows=rows):
                items, facts = registry.evaluate(self.req, parse_grid(GRID_LOAN, *rows))
                self.assertEqual(items[0].status, "checked")
                self.assertEqual(facts.senior_debt_total, total)

    def test_transfer_rejects_ambiguous_amounts_in_text_and_tables(self):
        for detail in (
            "채권최고액 금80,000원 채권최고액 금90,000원",
            "채권최고액 금100,000원 금100,000원",
            "채권최고액 금***원",
            "채권최고액 금100,000원 금***원",
        ):
            with self.subTest(source="pdf", detail=detail):
                self.assert_unreadable(read_sample(LOAN + "\n" + TRANSFER + " " + detail))
            with self.subTest(source="grid", detail=detail), self.assertRaises(ValueError):
                parse_grid(GRID_LOAN, ["1-1", "1번근저당권이전", DAY, "", detail])
        for receipt, cause in ((DAY, "채권최고액 금90,000원"), (DAY + "금90,000원", "")):
            with self.subTest(receipt=receipt, cause=cause), self.assertRaises(ValueError):
                parse_grid(GRID_LOAN, ["1-1", "1번근저당권이전", receipt, cause, "채권최고액 금100,000원"])

    def test_transfer_rejects_split_or_incomplete_second_amount(self):
        for first, rest in (("금90,000", "원"), ("금***", "원"), ("금90,000", ""),
                            ("₩90,000", ""), ("금일십만원", "")):
            with self.subTest(first=first, rest=rest), self.assertRaises(ValueError):
                parse_grid(GRID_LOAN, ["1-1", "1번근저당권이전", DAY, first, rest + "채권최고액 금100,000원"])
        base = LOAN + "\n" + TRANSFER + " 채권최고액 금120,000,000원"
        for extra in (" 금\n***원", " 금일십만원", " 금90,000", " ₩90,000"):
            with self.subTest(extra=extra):
                self.assert_unreadable(read_sample(base + extra))
        items, facts = registry.evaluate(self.req, read_sample(base + "\n* 참고 사항"))
        self.assertEqual(items[0].status, "checked")
        self.assertEqual(facts.senior_debt_total, 120_000_000)

    def test_transfer_checks_the_effective_amount_without_changing_it(self):
        changed = LOAN + "\n" + CHANGE
        moved = "1-2 1번근저당권이전 2025년1월2일"
        for detail in ("", " 채권최고액 금80,000,000원"):
            for ending, expected in (
                ("", 80_000_000),
                ("\n2 1-2번근저당권이전등기말소 2025년2월1일", 80_000_000),
                ("\n" + CANCEL, 0),
            ):
                with self.subTest(detail=detail, ending=ending):
                    doc = read_sample(changed + "\n" + moved + detail + ending)
                    items, facts = registry.evaluate(self.req, doc)
                    self.assertEqual(items[0].status, "checked")
                    self.assertEqual(facts.senior_debt_total, expected)
                    self.assertIs(items[0].passed, expected == 0)
        self.assert_unreadable(read_sample(changed + "\n" + moved + " 채권최고액 금120,000,000원"))

    def test_grid_transfer_does_not_set_a_new_limit(self):
        transfer = ["1-1", "1번근저당권이전", "2021년1월1일", ""]
        valid = [*transfer, "채권최고액 금100,000원"]
        items, facts = registry.evaluate(self.req, parse_grid(GRID_LOAN, valid))
        self.assertEqual(facts.senior_debt_total, 100_000)
        self.assertIs(items[0].passed, False)
        self.assert_unreadable(parse_grid(GRID_LOAN, [*transfer, "채권최고액 금70,000원"]))

    def test_preserve_confirmed_totals_and_cancellation(self):
        for eul, total in (
            ("기록사항 없음", 0), (LOAN + "\n" + TRANSFER, 120_000_000),
            (LOAN + "\n" + CHANGE, 80_000_000), (LOAN + "\n" + TRANSFER + "\n" + CANCEL, 0),
            (LOAN + "\n" + CHANGE + "\n" + CANCEL, 0),
        ):
            with self.subTest(eul=eul):
                items, facts = registry.evaluate(self.req, read_sample(eul))
                self.assertEqual(items[0].status, "checked")
                self.assertEqual(items[0].passed, total == 0)
                self.assertEqual(facts.senior_debt_total, total)
                self.assertEqual(len(facts.mortgage_dates), int(bool(total)))
