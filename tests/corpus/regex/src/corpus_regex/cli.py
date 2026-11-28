"""regex's own tests, from the sdist its extension was compiled from on this machine."""

import sys
import unittest
import warnings


def main() -> None:
    # test_regex.py has an invalid escape sequence: the venv's run warns as it compiles the
    # module on its first import; the executable's bytecode was compiled when it was built
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    tests = unittest.defaultTestLoader.loadTestsFromName("regex.tests.test_regex")
    result = unittest.TestResult()
    tests.run(result)
    for test, _ in result.failures + result.errors:
        print("failed", test.id())
    passed = result.testsRun > 0 and result.wasSuccessful() and not result.skipped
    print(f"regex tests {'passed' if passed else 'failed'}: {result.testsRun} run, "
          f"{len(result.failures)} failures, {len(result.errors)} errors, "
          f"{len(result.skipped)} skipped")
    sys.exit(0 if passed else 1)
