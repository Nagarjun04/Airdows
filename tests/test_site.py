"""Keep the static GitHub Pages site discoverable without JavaScript."""

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit
from xml.etree import ElementTree

DOCS = Path(__file__).resolve().parents[1] / "docs"
ROOT = "https://nagarjun04.github.io/Airdows/"


class Page(HTMLParser):
    def __init__(self, url: str, path: Path):
        super().__init__()
        self.url = url
        self.links = set()
        self.ids = set()
        self.images = set()
        self.canonicals = []
        self.meta = {}
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if "id" in attr:
            self.ids.add(attr["id"])
        if tag == "a" and "href" in attr:
            self.links.add(urljoin(self.url, attr["href"]))
        elif tag == "img" and "src" in attr:
            self.images.add(urljoin(self.url, attr["src"]))
        elif tag == "link" and attr.get("rel") == "canonical":
            self.canonicals.append(attr["href"])
        elif tag == "meta" and "name" in attr:
            self.meta[attr["name"]] = attr["content"]


def test_sitemap_matches_public_pages():
    ns = {
        "s": "http://www.sitemaps.org/schemas/sitemap/0.9",
        "image": "http://www.google.com/schemas/sitemap-image/1.1",
    }
    entries = ElementTree.parse(DOCS / "sitemap.xml").findall("s:url", ns)
    pages = {}
    for path in DOCS.rglob("index.html"):
        url = urljoin(ROOT, path.relative_to(DOCS).as_posix().removesuffix("index.html"))
        pages[url] = Page(url, path)

    assert sorted(entry.findtext("s:loc", namespaces=ns) for entry in entries) == sorted(pages)
    assert pages[ROOT].meta["google-site-verification"]
    assert pages.keys() - {ROOT} <= {urldefrag(link).url for link in pages[ROOT].links}
    for entry in entries:
        url = entry.findtext("s:loc", namespaces=ns)
        page = pages[url]
        assert page.canonicals == [url]
        assert page.meta["description"]
        assert "noindex" not in page.meta.get("robots", "").lower()
        for link in page.links:
            target, fragment = urldefrag(link)
            if target.startswith(ROOT) and target.endswith("/"):
                assert target in pages, (url, link)
                assert not fragment or fragment in pages[target].ids, (url, link)
        for loc in entry.findall("image:image/image:loc", ns):
            assert loc.text in page.images
            assert loc.text.startswith(ROOT)
            assert (DOCS / urlsplit(loc.text.removeprefix(ROOT)).path).is_file(), loc.text
