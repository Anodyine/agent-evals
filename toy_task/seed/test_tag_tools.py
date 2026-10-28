from __future__ import annotations

import unittest

from tag_tools import normalize_tags


class NormalizeTagsTests(unittest.TestCase):
    def test_normalizes_spacing_case_and_duplicates(self) -> None:
        self.assertEqual(
            normalize_tags([" Python ", "INSPECT AI", "python"]),
            ["python", "inspect ai"],
        )

    def test_omits_empty_values(self) -> None:
        self.assertEqual(normalize_tags(["", "  ", "Smoke"]), ["smoke"])


if __name__ == "__main__":
    unittest.main()
