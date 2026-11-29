# Contributing

Use Python 3.10 or later and uv. Test with synthetic data and keep test profiles, vaults, archives and output outside the source tree.

~~~text
uv sync --locked --extra drive
uv run --no-sync python -B -m unittest discover -v
uv run --no-sync python -B payload/mcp/tests_p1_fixes.py
~~~

Write public comments, docstrings, CLI help, templates and documentation in English. Keep multilingual search terms and intentional test fixtures in their original languages. Use reusable examples and short English commit subjects. Add files intended for distribution to `release-files.txt`.

Document changes and their compatibility impact in the Unreleased section. Update the migration and rollback instructions if vault layout, maintenance state, backups or configuration change. [Changelog](CHANGELOG.md) ? [Upgrade guide](UPGRADING.md) ? [Release checklist](RELEASING.md)
