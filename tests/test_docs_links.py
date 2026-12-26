"""Every relative link in the documents leads to a file of the repository."""
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DocsLinks(unittest.TestCase):
    def test_links(self):
        listed = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
        broken = []
        for name in filter(None, listed):
            text = (ROOT / name).read_text(encoding="utf-8")
            text = re.sub(r"(?ms)^\s*```.*?^\s*```", "", text)
            for target in re.findall(r"\]\(([^)\s]+)\)", re.sub(r"`[^`\n]*`", "", text)):
                path = target.split("#")[0]
                if path and not re.match(r"[a-z]+:|/", target) and not ((ROOT / name).parent / path).exists():
                    broken.append(f"{name}: {target}")
        self.assertEqual(broken, [])


if __name__ == "__main__":
    unittest.main()
