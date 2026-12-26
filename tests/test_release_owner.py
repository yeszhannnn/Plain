import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReleaseOwner(unittest.TestCase):
    def test_public_release_locations_agree(self):
        owner = (ROOT / "release-repository").read_text().strip()
        self.assertRegex(owner, r"^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$")
        self.assertIn('REPO="${PLAIN_REPO:-' + owner + '}"', (ROOT / "install.sh").read_text())
        self.assertIn("else { '" + owner + "' }", (ROOT / "install.ps1").read_text())
        home = "https://github.com/" + owner
        self.assertIn('HOME = "' + home + '"', (ROOT / "tools/release_manifests.py").read_text())
        self.assertIn(home + "/blob/main/rfcs/template.md",
                      (ROOT / ".github/ISSUE_TEMPLATE/rfc.md").read_text())

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_tagged_release_guard_fails_closed(self):
        owner = (ROOT / "release-repository").read_text().strip()
        workflow = (ROOT / ".github/workflows/release.yml").read_text()
        guards = re.findall(r'if \[\[ "\$VERSION" == v\* && "\$\(cat release-repository\)" != "\$GITHUB_REPOSITORY" \]\]; then\n\s+echo "[^"]+"\n\s+exit 1\n\s+fi',
                            workflow)
        self.assertEqual(len(guards), 2)
        other = "example/other" if owner != "example/other" else "example/another"
        for guard in guards:
            for version, repository, code in (
                ("v1.0.1", owner, 0), ("v1.0.1", other, 1),
                ("v1.0.1", "", 1), ("dev", other, 0),
            ):
                with self.subTest(version=version, repository=repository, guard=guard[:20]):
                    process = subprocess.run(["bash", "-c", guard], cwd=ROOT, capture_output=True,
                                             env=dict(os.environ, VERSION=version, GITHUB_REPOSITORY=repository))
                    self.assertEqual(process.returncode, code, process.stderr)


if __name__ == "__main__":
    unittest.main()
