import importlib.util
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from html.parser import HTMLParser

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("version_docs", ROOT / "tools/version_docs.py")
version_docs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(version_docs)


class VersionDocsSearch(unittest.TestCase):
    def test_late_prose_is_indexed_for_own_version_and_visible_in_linked_section(self):
        versions = [dict(id=v, label=v, revision=v) for v in ("development", "v0.5")]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "docs"
            for version, zone in zip(versions, ("America/New_York", "Europe/Berlin")):
                source = root / version["id"]
                spec = "# Dates and times\n" + "Early prose.\n" * 6
                version_docs.put(source / "SPEC.md", spec + "\n```\nFenced sample marker\n```\n\n" + zone + " & more\n")
                version_docs.put(source / "AGENTS.md", "# Guide\n")
                version_docs.render_version(output, version, versions, [], source, [], {}, [])

            current = output / "development"
            archive = output / "v0.5"
            index = (current / "index.html").read_text()
            archived_index = (archive / "index.html").read_text()
            self.assertRegex(index, r'data-doc-search="[^"]*america/new_york[^"]*">')
            self.assertNotIn("europe/berlin", index)
            self.assertIn("europe/berlin", archived_index)
            self.assertNotIn("america/new_york", archived_index)
            self.assertIn('href="reference.html#section-1">Dates and times</a>', index)
            reference = (current / "reference.html").read_text()
            self.assertIn('id="section-1"', reference)
            self.assertIn('../v0.5/reference.html', reference)
            self.assertNotIn("America/New_York", (current / "index.html").read_text())
            self.assertIn("<p>America/New_York &amp; more</p></section>", reference)
            self.assertNotIn("Fenced sample marker", reference)
            self.assertNotIn("fenced sample marker", index)
            self.assertNotIn("Europe/Berlin", reference)
            self.assertIn("<p>Europe/Berlin &amp; more</p>", (archive / "reference.html").read_text())
            self.assertIn("America/New_York", (current / "source/SPEC.md").read_text())

    def test_checked_source_terms_and_unavailable_version_do_not_mix(self):
        versions = [dict(id=v, label=v, revision=v) for v in ("development", "v0.5")]
        topics = [
            dict(id="api", title="App JSON API", category="API", tags="endpoint", source="examples/api.eng"),
            dict(id="new", title="New feature", category="Apps", tags="feature", source="examples/new.eng"),
        ]
        class Entries(HTMLParser):
            def __init__(self, path):
                super().__init__()
                self.items = {}
                self.terms = None
                self.feed(path.read_text(encoding="utf-8"))
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "li":
                    self.terms = attrs.get("data-doc-search")
                if tag == "a" and self.terms is not None:
                    self.items[attrs["href"]] = self.terms
                    self.terms = None
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            docs = root / "docs"
            for v, route in zip(versions, ("/api/shards-v2", "/api/shards-v1")):
                source = root / v["id"]
                version_docs.put(source / "SPEC.md", "# Reference\n")
                version_docs.put(source / "AGENTS.md", "# Guide\n")
                version_docs.put(source / "examples/api.eng", f'the app answers "{route}" with "<&>" as json.\n')
                if v["id"] == "development":
                    version_docs.put(source / "examples/new.eng", 'say "feature-v2-only".\n')
                with patch.object(version_docs.subprocess, "run", return_value=SimpleNamespace(stdout="ok", stderr="")):
                    version_docs.render_version(docs, v, versions, topics, source, [["python"], ["rust"]], {}, [])
            development = Entries(docs / "development/index.html").items
            archive = Entries(docs / "v0.5/index.html").items
            self.assertIn("/api/shards-v2", development["api.html"])
            self.assertIn("examples/api.eng", development["api.html"])
            self.assertIn('"<&>"', development["api.html"])
            self.assertNotIn("/api/shards-v1", development["api.html"])
            self.assertIn("/api/shards-v1", archive["api.html"])
            self.assertNotIn("/api/shards-v2", archive["api.html"])
            self.assertIn("feature-v2-only", development["new.html"])
            self.assertNotIn("feature-v2-only", archive["new.html"])
            self.assertNotIn("examples/new.eng", archive["new.html"])
            self.assertIn("new feature", archive["new.html"])

    def test_heading_version_navigation_uses_unique_titles_not_position(self):
        versions = [dict(id=v, label=v, revision=v) for v in ("development", "v0.5")]
        dev = "# New before\n# Tables\n# Only new\n# Duplicate\n# Duplicate\n"
        old = "# Tables\n# Duplicate\n"
        guide = "# Guide\n"
        maps = {"reference": {"development": version_docs.reference_locations(dev),
                              "v0.5": version_docs.reference_locations(old)},
                "guide": {v["id"]: version_docs.reference_locations(guide) for v in versions}}
        # A heading shifted from 2 to 1 in the older revision.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            docs = root / "docs"
            for v, spec in zip(versions, (dev, old)):
                source = root / v["id"]
                version_docs.put(source / "SPEC.md", spec.replace("\n", "\r\n").encode())
                version_docs.put(source / "AGENTS.md", guide)
                version_docs.render_version(docs, v, versions, [], source, [], {}, [], maps)
            current = (docs / "development/reference.html").read_text()
            archive = (docs / "v0.5/reference.html").read_text()
            self.assertEqual((docs / "development/source/SPEC.md").read_bytes(), dev.replace("\n", "\r\n").encode())
            self.assertIn('id="section-2"><h2>Tables</h2><nav class="section-versions"', current)
            self.assertIn('data-heading-match="true" href="../v0.5/reference.html#section-1"', current)
            self.assertIn('data-heading-match="true" href="../development/reference.html#section-2"', archive)
            self.assertIn('data-heading-match="false" href="../v0.5/reference.html"', current)
            self.assertIn('No unique matching heading in this version; check its full text.', current)
            self.assertNotIn('../v0.5/reference.html#section-4', current)
            self.assertNotIn('../development/reference.html#section-4', archive)
            self.assertIn('href="reference.html#section-2"', (docs / "development/index.html").read_text())
