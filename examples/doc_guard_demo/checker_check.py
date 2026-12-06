from pathlib import Path

from docguard.checker import check_file, check_tree, markdown_files


def write(path: Path, text: str = "# Document\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_existing_root_level_target_passes(tmp_path):
    source = write(tmp_path / "README.md", "[Guide](guide.md)\n")
    write(tmp_path / "guide.md")
    assert check_file(source, tmp_path) == []


def test_missing_file_is_reported_with_structure(tmp_path):
    source = write(tmp_path / "README.md", "Intro\n[Missing](missing.md)\n")
    problem = check_file(source, tmp_path)[0]
    assert (problem.source, problem.line, problem.target, problem.reason) == (
        source.resolve(), 2, "missing.md", "missing-file"
    )


def test_external_link_is_skipped(tmp_path):
    source = write(tmp_path / "README.md", "[Site](https://example.com)\n")
    assert check_file(source, tmp_path) == []


def test_current_document_fragment_does_not_require_another_file(tmp_path):
    source = write(tmp_path / "guide.md", "# Guide\n\n[Top](#guide)\n")
    assert check_file(source, tmp_path) == []


def test_nested_document_can_link_to_parent_directory(tmp_path):
    write(tmp_path / "docs" / "install.md")
    source = write(tmp_path / "docs" / "tutorial" / "start.md", "[Install](../install.md)\n")
    assert check_file(source, tmp_path) == []


def test_file_target_with_fragment_checks_the_file(tmp_path):
    write(tmp_path / "docs" / "guide.md", "# Getting Started\n")
    source = write(tmp_path / "README.md", "[Guide](docs/guide.md#getting-started)\n")
    assert check_file(source, tmp_path) == []


def test_tree_finds_markdown_recursively_and_reports_only_missing(tmp_path):
    write(tmp_path / "README.md", "[Guide](guide.md)\n")
    write(tmp_path / "guide.md")
    nested = write(tmp_path / "notes" / "today.md", "[Absent](absent.md)\n")
    assert set(markdown_files(tmp_path)) == {tmp_path / "README.md", tmp_path / "guide.md", nested}
    problems = check_tree(tmp_path)
    assert [(item.source, item.target) for item in problems] == [(nested.resolve(), "absent.md")]
