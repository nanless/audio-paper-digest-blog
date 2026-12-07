"""Rebase portal inputs before Hugo/contract export; never edit signed output."""
import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

OLD = "https://nanless.github.io/audio-paper-digest-blog/"
NEW = "https://nanless.github.io/audio-research-portal/"
PREFIX = "/audio-paper-digest-blog/"
SOURCE_PREFIX = re.compile(rb'(?<![\w./-])/audio-research-portal(?=/|["\'])')
TEXT = {".js", ".json", ".html", ".xml", ".md", ".yaml", ".css", ".toml",
        ".txt", ".bib", ".ris"}


def rebase(source):
    paths = subprocess.check_output(
        ["git", "-C", str(source), "ls-files", "-z", "--", "hugo.yaml",
         "scripts", "layouts", "data", "static", "content", "assets"]
    )
    changed = 0
    for name in paths.decode().split("\0"):
        path = source / name
        if not name or path.suffix.lower() not in TEXT or path.is_symlink() or not path.is_file():
            continue
        raw = path.read_bytes()
        rewritten = SOURCE_PREFIX.sub(
            b"/audio-paper-digest-blog", raw.replace(NEW.encode(), OLD.encode())
        )
        if rewritten != raw:
            path.write_bytes(rewritten)
            changed += 1
    if OLD not in (source / "hugo.yaml").read_text(encoding="utf-8"):
        raise ValueError("Hugo does not declare the legacy base")
    print(f"Rebased {changed} tracked source files in the build checkout")


class ArticleHead(HTMLParser):
    """Locate actual canonical tags, not strings inside comments or scripts."""

    def __init__(self, markup):
        super().__init__()
        self.line_starts = [0, *(m.end() for m in re.finditer("\n", markup))]
        self.canonicals = []
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "canonical" in (attrs.get("rel") or "").lower().split():
            line, col = self.getpos()
            self.canonicals.append((self.line_starts[line - 1] + col,
                                    self.get_starttag_text(), attrs.get("href")))


def prefer_portal_articles(public):
    # Hugo's sitemap is generated before legacy assembly, from the exact
    # Portal source revision used for this build. Limit the mapping to its
    # single-segment article routes; never guess from loose files or aliases.
    sitemap = ET.parse(public / "sitemap.xml")
    sitemap_url = re.compile(re.escape(OLD) + r"(posts/[A-Za-z0-9._%~-]+/)")
    changed = 0
    for url in sitemap.findall("./{*}url/{*}loc"):
        match = sitemap_url.fullmatch(url.text or "")
        if not match or match[1] in {"posts/./", "posts/../"}:
            continue
        route = match[1]
        page = public / route / "index.html"
        if not page.is_file():
            raise ValueError(f"Article listed in sitemap without an HTML file: {route}")
        markup = page.read_bytes().decode("utf-8")
        head, end, body = markup.partition("</head>")
        if not end:
            raise ValueError(f"Missing HTML head for {route}")
        canonicals = ArticleHead(head).canonicals
        if len(canonicals) != 1:
            raise ValueError(f"Expected one article canonical for {route}")
        position, tag, href = canonicals[0]
        old_url = OLD + route
        if (href or "").strip() != old_url:
            # Preserve pre-existing explicit canonical destinations.
            continue
        if tag.count(old_url) != 1:
            raise ValueError(f"Could not safely replace canonical for {route}")
        fixed_tag = tag.replace(old_url, NEW + route, 1)
        fixed_head = head[:position] + fixed_tag + head[position + len(tag):]
        if [(tag_href or "").strip() for _, _, tag_href in ArticleHead(fixed_head).canonicals] != [NEW + route]:
            raise ValueError(f"Canonical verification failed for {route}")
        page.write_bytes((fixed_head + end + body).encode("utf-8"))
        changed += 1
    if not changed:
        raise ValueError("No legacy article canonicals were updated")
    print(f"Pointed {changed} legacy article canonicals to the Portal")



def verify(public):
    def local(route):
        url = urlsplit(route)
        if url.scheme or url.netloc or url.query or url.fragment or url.path.startswith("/"):
            raise ValueError(f"Expected a relative artifact URL: {route}")
        file = (public / url.path).resolve()
        if not file.is_relative_to(public.resolve()):
            raise ValueError(f"URL escaped output: {route}")
        return file

    def load(route):
        return json.loads(local(route).read_bytes())

    def checked(entry, directory=""):
        raw = local(directory + entry["url"]).read_bytes()
        if len(raw) != entry["bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError(f"Size or digest mismatch: {entry['url']}")
        return json.loads(raw)

    channel = ET.parse(public / "index.xml").find("channel")
    items = channel.findall("item")
    ids = [item.findtext("guid") for item in items]
    if not ids or len(set(ids)) != len(ids) or not all(
        guid and guid.startswith(OLD + "posts/") for guid in ids
    ):
        raise ValueError("Daily RSS must retain unique old-site item identifiers")
    for item, guid in zip(items, ids):
        if guid != item.findtext("link") or not local(guid.removeprefix(OLD) + "index.html").is_file():
            raise ValueError(f"Unresolvable legacy RSS permalink: {guid}")
    manifest = load("client/details/manifest.json")
    if manifest["contract"] != "paper-desktop-manifest" or manifest["basePath"] != PREFIX:
        raise ValueError("Native detail manifest is not scoped to the legacy base")
    snapshot = checked(manifest["snapshot"])
    if snapshot["contract"] != "paper-desktop-snapshot" or snapshot["recordCount"] < 1:
        raise ValueError("Empty or unsupported native detail snapshot")
    search = load("client/index.json")
    if search["contract"] != "paper-search-index-manifest" or search["recordCount"] < 1:
        raise ValueError("Empty or unsupported native search manifest")
    fallback = load("index.json")
    if fallback["recordCount"] < 1:
        raise ValueError("Empty legacy fallback search manifest")
    for group in (snapshot["catalogShards"], snapshot["tombstoneShards"],
                  snapshot["tagCatalogs"].values(), fallback["shards"]):
        for entry in group:
            checked(entry)
    for entry in search["shards"]:
        checked(entry, "client/")
    print(f"Verified {len(items)} daily RSS items, {snapshot['recordCount']} catalog records, "
          f"{search['recordCount']} search records, and their manifest references")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("rebase", "verify", "assemble"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.action == "rebase":
        rebase(args.path)
    else:
        if args.action == "assemble":
            prefer_portal_articles(args.path)
        verify(args.path)
        if args.action == "assemble":
            root = Path(__file__).resolve().parents[1]
            for name in (".nojekyll", "index.html", "404.html"):
                shutil.copyfile(root / name, args.path / name)
            (args.path / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
            sitemap = args.path / "sitemap.xml"
            if sitemap.exists():
                sitemap.unlink()


if __name__ == "__main__":
    main()
