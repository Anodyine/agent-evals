"""Deterministic stand-in for a native coding CLI; makes no model calls."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--submission", choices=("correct", "unchanged"), required=True)
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parents[1] / "toy_task/fixtures" / args.submission / "tag_tools.py"
    shutil.copyfile(fixture, args.workspace / "tag_tools.py")


if __name__ == "__main__":
    main()
