"""Run parser unit, integration, and tool-level tests from a checkout."""

from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine/src"), str(ROOT)]


def main() -> int:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for relative in ("engine/tests/unit", "engine/tests/integration", "tests/e2e"):
        folder = ROOT / relative
        suite.addTests(loader.discover(str(folder), pattern="test_*.py", top_level_dir=str(folder)))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
