"""Every script beside the unit tests is an acceptance check that CI runs."""
from fnmatch import fnmatch
from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import acceptance

ELSEWHERE = {
    "acceptance.py",                        # runs them
    "mock_telegram.py",                     # a server for trying bots by hand
    "windows_file_blocks.py", "windows_update_rendezvous.py",       # on Windows, by release.yml
    "verify_locked_cli_offline.py",         # compares with an older release
    "private-physical/paired_helpers.py",
}


class AcceptanceList(unittest.TestCase):
    def test_nothing_is_forgotten(self):
        scripts = {str(p.relative_to(TESTS).as_posix()) for p in [*TESTS.glob("*.py"), *TESTS.glob("*.mjs"),
                                                                  *TESTS.glob("private-physical/*.py")]
                   if not p.name.startswith("test_")}
        listed = {s for s in scripts if any(fnmatch(s, pattern) for pattern in acceptance.CHECKS)}
        self.assertEqual(scripts - listed - ELSEWHERE, set())
        self.assertEqual([p for p in acceptance.CHECKS if not list(TESTS.glob(p))], [])


if __name__ == "__main__":
    unittest.main()
