from pathlib import Path

from docguard.model import LinkKind
from docguard.parser import parse_links


def test_parses_a_markdown_link():
    link = parse_links("Read [Guide](guide.md).", "README.md")[0]
    assert (link.label, link.target, link.path) == ("Guide", "guide.md", "guide.md")


def test_ignores_images_and_keeps_multiple_links():
    text = "![Logo](logo.png) [One](one.md) and [Two](two.md)"
    assert [link.target for link in parse_links(text, "README.md")] == ["one.md", "two.md"]


def test_records_one_based_source_line():
    links = parse_links("Heading\n\nSee [Install](install.md)\n", "docs/guide.md")
    assert links[0].line == 3


def test_classifies_external_https_link():
    link = parse_links("[Site](https://example.com/docs)", "README.md")[0]
    assert link.kind is LinkKind.EXTERNAL


def test_represents_current_document_fragment():
    link = parse_links("[Output](#output)", "docs/guide.md")[0]
    assert (link.kind, link.path, link.fragment) == (LinkKind.FRAGMENT, "", "output")


def test_preserves_path_and_fragment_separately():
    link = parse_links("[Start](guide.md#getting-started)", "README.md")[0]
    assert (link.path, link.fragment) == ("guide.md", "getting-started")
