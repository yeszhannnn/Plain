from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
try:
    import check_version_docs_static as static
finally:
    sys.path.pop(0)


class StaticVersionDocs(unittest.TestCase):
    def test_version_matrix_rejects_corruption(self):
        versions = [dict(id=v, label=v, revision=v) for v in ("development", "v0.5")]
        topic = dict(id="assign-courier", title="Assign courier", category="Apps", tags="courier",
                     source="example.eng", runtime_limitations={"v0.5": "Known archive problem."})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            docs = root / "docs"
            expected = {}
            locations = {identity: {v["id"]: {identity.title(): ["section-1"]} for v in versions}
                         for filename, identity in static.version_docs.REFERENCE_FILES}
            for version in versions:
                source = root / version["id"]
                data = ("say " + version["id"] + "\n").encode()
                static.version_docs.put(source / "example.eng", data)
                static.version_docs.put(source / "SPEC.md", "# Reference\nSome prose.\n")
                static.version_docs.put(source / "AGENTS.md", "# Guide\nSome prose.\n")
                expected[version["revision"] + ":example.eng"] = data
                expected[version["revision"] + ":SPEC.md"] = (source / "SPEC.md").read_bytes()
                expected[version["revision"] + ":AGENTS.md"] = (source / "AGENTS.md").read_bytes()
                with patch.object(static.version_docs.subprocess, "run",
                                  return_value=SimpleNamespace(stdout="ok", stderr="")):
                    with redirect_stdout(StringIO()):
                        static.version_docs.render_version(docs, version, versions, [topic], source,
                                                           [["python"], ["rust"]], {}, ["Python reference from the pinned source", "plain 0.5.0 (edition 2026)"], locations)
            for name in ("version-docs.css", "version-docs.js"):
                static.version_docs.put(docs / name, "")
            def git(_repo, *_args):
                return SimpleNamespace(stdout=expected[_args[-1]], returncode=0)
            with patch.object(static.version_docs, "selected_versions", return_value=(versions, [topic])), \
                    patch.object(static.version_docs, "git", side_effect=git), redirect_stdout(StringIO()):
                static.verify(docs, root, [])
                for path, before, after, error in [
                    ("development/source/example.eng", "say", "show", "source differs"),
                    ("development/index.html", "example.eng say development", "example.eng say wrong-version",
                     "search entry does not match"),
                    ("v0.5/assign-courier.html", "runtime-limitation", "wrong", "limitation"),
                    ("development/assign-courier.html", "../v0.5/assign-courier.html",
                     "../v0.5/index.html", "version selector"),
                    ("development/index.html", "reference.html#section-1", "reference.html#missing", "broken fragment"),
                    ("development/reference.html", "../v0.5/reference.html#section-1", "../v0.5/reference.html",
                     "wrong version heading navigation"),
                    ("v0.5/source/SPEC.md", "Some prose.", "Wrong source.", "SPEC.md differs"),
                    ("development/verification.json", '"revision": "development"', '"revision": "other"', "wrong report"),
                    ("v0.5/verification.json", "plain 0.5.0", "fake 0.5.0", "missing compiler evidence"),
                ]:
                    with self.subTest(path=path, error=error):
                        file = docs / path
                        original = file.read_text()
                        self.assertIn(before, original)
                        file.write_text(original.replace(before, after))
                        try:
                            with self.assertRaisesRegex(ValueError, error):
                                static.verify(docs, root, [])
                        finally:
                            file.write_text(original)
