"""가상 표제부만 사용해 다른 열의 숫자가 호실로 합쳐지는 오류를 검사한다."""
from unittest import TestCase

from app.registry import _parse_grid

HEADING = "【 표 제 부 】 ( 전유부분의 건물의 표시 )"
HEADER = ["표시번호", "접수", "건 물 번 호", "기타사항"]
RIGHTS = [[["【" + name + "】"], ["순위번호", "등기목적", "접수", "원인", "권리자"],
           ["기록사항 없음", None, None, None, None]] for name in ("갑구", "을구")]


def title(*units):
    text = "【표제부】 (1동의 건물의 표시)\n1 가상건물 7층 제812호"
    table = [[HEADING], HEADER]
    table.extend([f"{i}\n(전 {i})", "", unit, "제812호"] for i, unit in enumerate(units, 1))
    return _parse_grid([(text, []), (HEADING + "\n순위번호 등기목적 접수\n순위번호 등기목적 접수",
                                      [table, *RIGHTS])])["title"]


class RegistryTitleTest(TestCase):
    def test_only_exclusive_unit_column_supplies_floor_and_unit(self):
        result = title("제2층 제0203호")
        self.assertEqual((result["page"], result["floor"], result["unit"]), (2, 2, "0203"))

    def test_letters_and_line_breaks(self):
        for value, expected in [("제8층\n제가-803호", "가-803"), ("제8층 제803나호", "803나")]:
            with self.subTest(value=value):
                result = title(value)
                self.assertEqual((result["floor"], result["unit"]), (8, expected))

    def test_no_floor_inferred_from_room(self):
        result = title("제905호")
        self.assertEqual(result["unit"], "905")
        self.assertIsNone(result["floor"])

    def test_unreadable_or_conflicting_entries_do_not_use_whole_building(self):
        for units in [(), ("",), ("제2층 제203호", "제3층 제303호"), ("지하1층 제101호",)]:
            with self.subTest(units=units):
                result = title(*units)
                self.assertIsNone(result["unit"])
                self.assertIsNone(result["floor"])

    def test_identical_entries_agree(self):
        self.assertEqual(title("제2층 제203호", "제2층제203호")["unit"], "203")
