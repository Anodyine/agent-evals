import unittest

from durations import parse_duration


class ParseDurationTests(unittest.TestCase):
    def test_single_part(self) -> None:
        self.assertEqual(parse_duration("90s"), 90)

    def test_hours_and_minutes(self) -> None:
        self.assertEqual(parse_duration("1h30m"), 5400)


if __name__ == "__main__":
    unittest.main()
