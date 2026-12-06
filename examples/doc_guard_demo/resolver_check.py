from pathlib import Path

from docguard.model import Link, LinkKind
from docguard.parser import parse_links
from docguard.resolver import is_within_project, resolve_local


def test_resolves_root_level_relative_path(tmp_path):
    source = tmp_path / "README.md"
    link = parse_links("[Config](pyproject.toml)", source)[0]
    assert resolve_local(link, tmp_path) == tmp_path / "pyproject.toml"


def test_resolves_relative_path_from_nested_source(tmp_path):
    source = tmp_path / "docs" / "tutorial" / "start.md"
    link = parse_links("[Install](../install.md)", source)[0]
    assert resolve_local(link, tmp_path) == tmp_path / "docs" / "install.md"


def test_external_destination_has_no_filesystem_path(tmp_path):
    link = parse_links("[Site](http://example.com)", tmp_path / "README.md")[0]
    assert resolve_local(link, tmp_path) is None


def test_current_fragment_resolves_to_source_document(tmp_path):
    source = tmp_path / "guide.md"
    link = parse_links("[Output](#output)", source)[0]
    assert resolve_local(link, tmp_path) == source.resolve()


def test_detects_path_outside_project(tmp_path):
    assert not is_within_project(tmp_path.parent / "secret.md", tmp_path)
