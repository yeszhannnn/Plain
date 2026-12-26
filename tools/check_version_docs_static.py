"""Verify staged documentation against local Git objects, without launching a browser."""
import argparse
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import version_docs


class Document(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.links = []
        self.ids = set()
        self.search_terms = []
        self.search_entries = []
        self._search_term = None
        self.feed(path.read_text(encoding="utf-8"))

    def handle_endtag(self, tag):
        if tag == "li":
            self._search_term = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li" and "data-doc-search" in attrs:
            self._search_term = attrs["data-doc-search"]
            self.search_terms.append(self._search_term)
        if tag == "a" and self._search_term is not None and "href" in attrs:
            self.search_entries.append((attrs["href"], self._search_term))
            self._search_term = None
        if "id" in attrs:
            self.ids.add(attrs["id"])
        for key in ("href", "src"):
            if key in attrs:
                self.links.append((attrs[key], attrs.get("id"), attrs.get("aria-current")))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(docs, repository, snapshots):
    versions, topics = version_docs.selected_versions(repository, snapshots)
    for version in versions:
        ident = version["id"]
        folder = docs / ident
        report = json.loads((folder / "verification.json").read_text(encoding="utf-8"))
        require(report["id"] == ident and report["edition"] == "2026" and report["revision"] == version["revision"] and report["label"] == version["label"], f"{ident}: wrong report")
        require(isinstance(report["compilers"], list) and len(report["compilers"]) == 2 and
                report["compilers"][0] == "Python reference from the pinned source" and
                isinstance(report["compilers"][1], str) and bool(re.fullmatch(r"plain [^\s]+ \(edition 2026\)", report["compilers"][1])),
                f"{ident}: missing compiler evidence")
        require([e["topic"] for e in report["examples"]] == [t["id"] for t in topics],
                f"{ident}: wrong example matrix")
        index = Document(folder / "index.html")
        for topic, record in zip(topics, report["examples"]):
            key, rel = topic["id"], topic["source"]
            require((key + ".html", None, None) in index.links,
                    f"{ident}/{key}: missing search entry")
            source = folder / "source" / rel
            page = Document(folder / (key + ".html"))
            require(record["source"] == rel, f"{ident}/{key}: wrong source path")
            result = version_docs.git(repository, "show", version["revision"] + ":" + rel)
            available = result.returncode == 0
            expected_search = version_docs.topic_search_text(topic, result.stdout.decode("utf-8") if available else None)
            require([terms for href, terms in index.search_entries if href == key + ".html"] == [expected_search],
                    f"{ident}/{key}: search entry does not match this version's checked source")
            link = [(href, marker) for href, marker, _ in page.links if marker == "example-source"]
            limitation = topic.get("runtime_limitations", {}).get(ident)
            if available:
                require(source.read_bytes() == result.stdout, f"{ident}/{key}: source differs from Git")
                require(record["sha256"] == sha256(result.stdout).hexdigest(),
                        f"{ident}/{key}: incorrect report digest")
                require(record["result"] == "checked with both compilers" and link == [("source/" + rel, "example-source")],
                        f"{ident}/{key}: wrong source link or compiler result")
                require(record.get("runtime_limitation") == limitation and
                        ("runtime-limitation" in page.ids) == bool(limitation),
                        f"{ident}/{key}: missing or misplaced limitation")
                if limitation:
                    require(escape(limitation) in (folder / (key + ".html")).read_text(encoding="utf-8"),
                            f"{ident}/{key}: incorrect limitation text")
            else:
                require(record["result"] == "source absent" and not source.exists() and not link and
                        "This example is not available" in (folder / (key + ".html")).read_text(encoding="utf-8") and
                        "sha256" not in record, f"{ident}/{key}: unavailable example has source")
            for target in versions:
                expected = "../" + target["id"] + "/" + key + ".html"
                require((expected, None, "page" if target["id"] == ident else None) in page.links,
                        f"{ident}/{key}: wrong version selector")
            print(f"{ident}/{key}: {'exact Git bytes and digest' if available else 'source absent'}")
    # Resolve every generated local HTML link at a nested deployment prefix.
    # Skip the one link back to the existing site, outside the generated docs tree.
    prefix = "/project/site/docs/"
    for file in docs.rglob("*.html"):
        relative = file.relative_to(docs).as_posix()
        page = Document(file)
        for href, _, _ in page.links:
            if href == "../../index.html":
                continue
            path = urlsplit(urljoin(prefix + relative, href))
            require(not path.scheme and not path.netloc and path.path.startswith(prefix),
                    f"{relative}: link escapes docs: {href}")
            target = docs / path.path[len(prefix):]
            require(target.is_file(), f"{relative}: broken link: {href}")
            if path.fragment:
                require(path.fragment in Document(target).ids, f"{relative}: broken fragment: {href}")
    print("Static version/source/report/link matrix passed (no browser or runtime acceptance).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docs", type=Path)
    version_docs.snapshot_args(parser)
    opts = parser.parse_args()
    verify(opts.docs.resolve(), opts.repository.resolve(), opts.snapshot)


if __name__ == "__main__":
    main()
