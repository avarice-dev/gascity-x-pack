#!/usr/bin/env -S uv run --no-project --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""Run the x-pack static contract and pure-logic test suite.

Usage: run.py [-v | -q] [-k PATTERN]...
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

TESTS_DIR = Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="x-pack contract and logic tests")
    volume = parser.add_mutually_exclusive_group()
    volume.add_argument("-v", "--verbose", action="store_true", help="one line per test")
    volume.add_argument("-q", "--quiet", action="store_true", help="summary only")
    parser.add_argument(
        "-k", dest="patterns", action="append", default=[], metavar="PATTERN",
        help="only run tests whose id matches (substring or fnmatch); repeatable",
    )
    args = parser.parse_args(argv)

    sys.path.insert(0, str(TESTS_DIR))
    loader = unittest.TestLoader()
    if args.patterns:
        loader.testNamePatterns = [p if "*" in p else f"*{p}*" for p in args.patterns]
    suite = loader.discover(str(TESTS_DIR), pattern="test_*.py", top_level_dir=str(TESTS_DIR))
    if not suite.countTestCases():
        print("run.py: no tests matched", file=sys.stderr)
        return 1
    verbosity = 2 if args.verbose else 0 if args.quiet else 1
    result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
