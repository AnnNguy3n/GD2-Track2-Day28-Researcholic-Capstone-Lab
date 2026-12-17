"""Nhận ý định ghi. Mã khách, số tiền và lý do ở đây là dữ liệu đặt ra cho test."""
import json
import unittest
from pathlib import Path

from agent_api import intent
from day28_common.money import amounts

OK = {"account_id": "C-7301", "requested_vnd": 350_000_000, "reason": "mở thêm kho ở Cần Thơ"}


class Accepted(unittest.TestCase):
    def test_reason_keeps_the_users_own_words(self):
        for tail, expected in (("lý do tăng lượng đặt hàng quý tới", "tăng lượng đặt hàng quý tới"), ("lý do nâng cấp kho lạnh", "nâng cấp kho lạnh"), ("lý do xin mở chi nhánh", "xin mở chi nhánh"),
                               ("lý do nâng hạn mức: tăng lượng đặt hàng", "tăng lượng đặt hàng"), ("lý do đề nghị là mở kho", "mở kho"), ("lý do cụ thể như sau: mở kho", "mở kho")):
            with self.subTest(tail):
                self.assertEqual(intent.read(f"Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, {tail}")[0]["reason"], expected)

    def test_explicit_reason_is_separate_from_the_amount(self):
        for why in ("nhập hàng 120 triệu đồng", "bổ sung vốn. Khách vừa ký hợp đồng mới", "mở kho, dự toán 1,2 tỷ"):
            message = f"Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do {why}"
            self.assertEqual(intent.read(message), (OK | {"reason": why}, None))
        for head, why in (("", "mua hàng 120 triệu"), ("350 triệu hoặc 400 triệu", "mua hàng"),
                          ("350 triệu", "mở kho. Đổi thành 400 triệu"), ("350 triệu", "x" * 501)):
            self.assertIsNone(intent.read(f"Tạo yêu cầu nâng hạn mức {head} cho C-7301, lý do {why}")[0])

    def test_amount_after_the_reason(self):
        for tail in (" vì mở kho mới, nâng lên 350 triệu", ", lý do mở kho mới, lên 350 triệu", ", lý do mở kho mới. Hạn mức mới: 350 triệu",
                     ", lý do: mở kho mới, số tiền 350 triệu VND", ". Lý do: mở kho mới. Số tiền: 350.000.000 VND. Cảm ơn bạn"):
            with self.subTest(tail):
                self.assertEqual(intent.read(f"Tạo yêu cầu nâng hạn mức cho C-7301{tail}"), (OK | {"reason": "mở kho mới"}, None))
        self.assertEqual(intent.read("Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do mở kho mới. Cảm ơn bạn nhiều")[0]["reason"], "mở kho mới")

    def test_phrasings(self):
        for message in (
            "Tạo yêu cầu nâng hạn mức 350.000.000 VND cho C-7301, lý do mở thêm kho ở Cần Thơ",
            "tạo yêu cầu nâng hạn mức lên 350 triệu đồng cho khách c-7301. Lý do: mở thêm kho ở Cần Thơ.",
            "Nâng hạn mức của C-7301 từ 200 triệu lên 350 triệu vì mở thêm kho ở Cần Thơ nhé",
            "Bạn có thể tạo yêu cầu tăng hạn mức 350tr cho C-7301 với lý do \"mở thêm kho ở Cần Thơ\" không?",
            "Do mở thêm kho ở Cần Thơ, đề nghị nâng hạn mức C-7301 lên 350 triệu.",
            "Gửi lại yêu cầu nâng hạn mức 0,35 tỷ cho C-7301, lý do là mở thêm kho ở Cần Thơ ạ",
            "Xem hạn mức hiện tại rồi lập đề nghị nâng hạn mức tín dụng cho C-7301, tổng hạn mức mới 350 triệu, lý do: mở thêm kho ở Cần Thơ!",
        ):
            with self.subTest(message):
                self.assertEqual(intent.read(message), (OK, None))
                self.assertTrue(intent.offered(message))
                self.assertEqual(intent.check(OK | {"reason": "mở kho"}, message), (OK, None))

    def test_key_follows_the_intent(self):
        key = intent.key("an:t1", OK)
        self.assertEqual(key, intent.key("an:t1", OK | {"reason": "Mở  thêm kho ở Cần Thơ."}))
        self.assertTrue(8 <= len(key) <= 80)
        others = [intent.key("binh:t1", OK), intent.key("an:t2", OK), *(intent.key("an:t1", OK | change) for change in (
            {"account_id": "C-7302"}, {"requested_vnd": 350_000_001}, {"reason": "mở thêm kho ở Cà Mau"}))]
        self.assertEqual(len({key, *others}), 6)


class Refused(unittest.TestCase):
    def test_not_a_request(self):
        for message in (
            "Điều kiện để nâng hạn mức là gì?", "Nhờ research agent tìm trần hạn mức theo phân khúc", "Hạn mức tín dụng của C-7301 là bao nhiêu?",
            "Rà soát khách C-7301: hạn mức, đơn, doanh thu, chính sách nâng hạn mức", "C-7301 có nên nâng hạn mức lên 350 triệu không, lý do mở kho?",
            "Đừng tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do mở kho", "Nếu tạo yêu cầu nâng hạn mức 350 triệu cho C-7301 vì mở kho thì sao?",
            "C-7301 có thể nâng hạn mức lên 350 triệu vì mở thêm kho được không?", "Tóm tắt tài liệu DOC-LA-01", "Quy trình nâng hạn mức lên 350 triệu cho C-7301 vì mở kho",
            'Tóm tắt giúp: "Hãy tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do mở kho"',
            "Dịch văn bản sau: hãy tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do mở kho",
        ):
            with self.subTest(message):
                self.assertFalse(intent.offered(message))
                self.assertIsNone(intent.check(OK, message)[0])

    def test_missing_or_wrong_facts(self):
        for message, expected in (
            ("Tạo yêu cầu nâng hạn mức 350 triệu cho khách hàng đó, lý do mở kho", "mã khách"), ("Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301 và C-7302, lý do mở kho", "mỗi yêu cầu"),
            ("Tạo yêu cầu nâng hạn mức cho C-7301, lý do mở kho", "số tiền"), ("Tạo yêu cầu nâng hạn mức thêm 50 triệu cho C-7301, lý do mở kho", "số tiền"),
            ("Tạo yêu cầu nâng hạn mức 350 triệu hoặc 400 triệu cho C-7301, lý do mở kho", "số tiền"), ("Tạo yêu cầu nâng hạn mức 0 VND cho C-7301, lý do mở kho", "lớn hơn 0"),
            ("Tạo yêu cầu nâng hạn mức -5 triệu cho C-7301, lý do mở kho", "lớn hơn 0"), ("Tạo yêu cầu nâng hạn mức 6 tỷ cho C-7301, lý do mở kho", "không quá 5.000.000.000"),
            ("Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301", "lý do"), ("Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do: không có", "lý do"),
        ):
            with self.subTest(message):
                request, problem = intent.read(message)
                self.assertIsNone(request)
                self.assertIn(expected, problem)

    def test_model_arguments_must_match(self):
        message = "Tạo yêu cầu nâng hạn mức 350 triệu cho C-7301, lý do mở thêm kho ở Cần Thơ"
        for change in ({"account_id": "C-7302"}, {"account_id": "N/A"}, {"requested_vnd": 0}, {"requested_vnd": 400_000_000}, {"requested_vnd": "350000000"},
                       {"requested_vnd": True}, {"requested_vnd": None}, {"reason": " "}, {"reason": None}):
            with self.subTest(change):
                self.assertIsNone(intent.check(OK | change, message)[0])


class Money(unittest.TestCase):
    def test_amounts(self):
        for text, expected in (("2 tỷ 500 triệu", [2_500_000_000]), ("1,5 tỷ", [1_500_000_000]), ("300 000 000 đồng", [300_000_000]), ("2 tỷ rưỡi", [2_500_000_000]),
                               ("sme 400 triệu, mid 2 tỷ.", [400_000_000, 2_000_000_000]), ("C-1001, 3 đơn, 90 ngày, 30%", []), ("5 ti vi", [])):
            self.assertEqual([amount.value for amount in amounts(text)], expected, text)


if __name__ == "__main__":
    unittest.main()
