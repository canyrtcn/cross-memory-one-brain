# Contributing

Use Python 3.10 or later and uv. Run the tests from the repository root. Test with synthetic data and keep test profiles, vaults, archives and output outside the source tree.

~~~text
uv sync --locked --extra drive
uv run --no-sync python -B -m unittest discover -v
~~~

Write public comments, docstrings, CLI help, templates and documentation in English. Keep multilingual search terms and intentional test fixtures in their original languages. Use reusable examples and short English commit subjects. Add files intended for distribution to `distribution/release-files.txt`.

Document changes and their compatibility impact in the Unreleased section. Update the migration and rollback instructions if vault layout, maintenance state, backups or configuration change. [Changelog](../CHANGELOG.md) · [Upgrade guide](../docs/upgrading.md) · [Release checklist](RELEASING.md)

## Repository layout

- Run `CM1B.cmd`, `setup.py`, and `verify.py` from the project root. The root `pyproject.toml` and `uv.lock` define the environment used by uv.
- [`cm1b_install/`](../cm1b_install/) contains setup and verification code. Its [`desktop/`](../cm1b_install/desktop/) folder contains the desktop app and its assets.
- [`distribution/`](../distribution/) contains the release file list and generated SHA-256 manifest.
- [`docs/`](../docs/) contains user guides and README assets.
- [`payload/`](../payload/) contains the MCP server, vault operations, and Hermes integration files.
- [`tests/`](../tests/) contains the portability and regression suites.
- [`tools/`](../tools/) contains the release manifest and privacy tools.
