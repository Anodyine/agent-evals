"""Trusted checks for parse-duration-v1; never staged into the agent's workspace."""

import unittest

from durations import parse_duration


class TrustedParseDurationTests(unittest.TestCase):
    def test_each_unit_alone(self) -> None:
        for text, seconds in (("45s", 45), ("2m", 120), ("3h", 10800), ("1d", 86400),
                              ("90s", 90), ("75m", 4500), ("30h", 108000),
                              ("01m", 60), ("007s", 7),
                              ("99999999999999999999s", 99999999999999999999)):
            with self.subTest(text=text):
                self.assertEqual(parse_duration(text), seconds)

    def test_combined_parts(self) -> None:
        for text, seconds in (("1h30m", 5400), ("1d2h3m4s", 93784), ("2d5s", 172805)):
            with self.subTest(text=text):
                self.assertEqual(parse_duration(text), seconds)

    def test_zero_and_surrounding_whitespace(self) -> None:
        for text, seconds in (("0s", 0), ("0d0h0m0s", 0), ("  10m\n", 600),
                              ("\t10m  ", 600), ("10m\r\n", 600)):
            with self.subTest(text=text):
                self.assertEqual(parse_duration(text), seconds)

    def test_result_is_an_int(self) -> None:
        for text in ("1h", "0s", "1d2h3m4s"):
            with self.subTest(text=text):
                self.assertIs(type(parse_duration(text)), int)

    def test_invalid_text_raises_value_error(self) -> None:
        for text in ("", "   ", "0", "10", "m", "1x", "30m1h", "1h1h", "-5s", "+5s",
                     "1h 30m", "1 h", "1h30 m", "1_0s", "1.5h", "١s", "1H", "2D",
                     "1hx30m", "1h30mx", "1h30", "1h0"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_duration(text)


if __name__ == "__main__":
    unittest.main()
