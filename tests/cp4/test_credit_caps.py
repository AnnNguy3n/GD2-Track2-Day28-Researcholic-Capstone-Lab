import unittest

from credit_caps import check_caps

POLICY = "Phân khúc sme có trần 100 triệu đồng. Phân khúc mid có trần 1 tỷ đồng. Phân khúc enterprise có trần 3 tỷ đồng."


class CreditCaps(unittest.TestCase):
    def test_reordered(self):
        self.assertTrue(all(check_caps(POLICY, "MID 1 tỷ, Enterprise 3 tỷ, SME 100 triệu đồng. [DOC-TEST-01]").values()))

    def test_misplaced_amounts(self):
        result = check_caps(POLICY, "SME 3 tỷ, MID 100 triệu, Enterprise 1 tỷ, 3 tỷ.")
        self.assertFalse(any(result.values()))

    def test_incomplete_or_conflicting_answer(self):
        for answer in ("SME 100 triệu, MID 1 tỷ", "SME 100 triệu, MID 11 tỷ, Enterprise 3 tỷ",
                       "SME 100 triệu, MID 1 tỷ hoặc 2 tỷ, Enterprise 3 tỷ"):
            with self.subTest(answer=answer):
                self.assertFalse(all(check_caps(POLICY, answer).values()))

    def test_missing_or_duplicate_policy(self):
        for policy in ("", POLICY.replace("mid", "sme")):
            with self.assertRaises(ValueError):
                check_caps(policy, "")
