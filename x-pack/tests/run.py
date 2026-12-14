#!/usr/bin/env -S uv run --no-project --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml", "jsonschema"]
# ///
"""Run the x-pack verification suite.

Usage: run.py [-v | -q] [-k PATTERN]...

Offline with respect to the live city: every test works in its own /tmp fixture.
Takes a minute or two. Exit codes: 0 all tests passed, 1 a test failed or
errored, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

# Never leave __pycache__ behind in the pack being verified.
sys.dont_write_bytecode = True

TESTS_DIR = Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="x-pack deterministic verification suite")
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
    # Last lines name the findings, for callers that only keep the tail.
    for test, trace in [*result.errors, *result.failures]:
        lines = trace.strip().splitlines()
        reason = next((ln for ln in lines if ln.startswith(("AssertionError", "RuntimeError"))), lines[-1])
        label = test.id().split(" ", 1)[0].split(".")[-1]
        print(f"- {label}: {reason[:260]}", file=sys.stderr)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
