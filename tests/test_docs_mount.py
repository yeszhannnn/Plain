"""Navigation from a site mounted at the domain root or a project prefix."""
from html.parser import HTMLParser
from pathlib import Path
import unittest
from urllib.parse import urljoin


class DocsLink(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href", "")
        if tag == "a" and href.endswith("docs/development/index.html"):
            self.hrefs.append(href)


class DocsMount(unittest.TestCase):
    def test_versioned_docs_link_stays_under_site_mount(self):
        site = Path(__file__).resolve().parents[1] / "site"
        for name, routes in (("index", ("", "index.html")), ("page", ("guide", "spec")),
                             ("playground", ("playground", "playground.html"))):
            links = DocsLink()
            links.feed((site / (name + ".html")).read_text(encoding="utf-8"))
            self.assertEqual(len(links.hrefs), 1)
            for prefix in ("/", "/Plain/", "/preview/Plain/"):
                base = "https://example.test" + prefix
                for route in routes:
                    with self.subTest(prefix=prefix, route=route):
                        self.assertEqual(urljoin(base + route, links.hrefs[0]),
                                         base + "docs/development/index.html")
