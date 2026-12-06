# DocGuard

DocGuard is a small, offline Markdown link checker. It extracts inline Markdown links,
classifies their destinations, and reports local files that do not exist. HTTP and HTTPS
links are listed by the parser but are not requested.

Run the complete test suite from this directory:

```powershell
python -m pytest -q parser_check.py resolver_check.py checker_check.py
```

Check the bundled documentation:

```powershell
python -m docguard.cli docs
```

The implementation uses only the Python standard library. `pytest` is needed for tests.

Product notes live in [the guide](docs/guide.md#getting-started).
