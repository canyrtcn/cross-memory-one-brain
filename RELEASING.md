# Preparing a release

1. Choose a SemVer version. Update `pyproject.toml`, refresh the lock with `uv lock` and add the version heading to `CHANGELOG.md`. Update the display and package names after the name is selected.
2. Maintain `release-files.txt`, regenerate the manifest and run the tests and upgrade rehearsal in a temporary vault and profile.
3. Create a clean export. Run the manifest check, Gitleaks and the project privacy scanner against that export. Record the file count, size and manifest digest.

~~~text
python -B release_manifest.py --write
python -B release_manifest.py --check
python -B release_manifest.py --export "../release-candidate"
gitleaks dir --redact=100 --ignore-gitleaks-allow "../release-candidate"
python -B privacy_check.py "../release-candidate"
~~~

Pass `--terms-file` for environment-specific terms. Use an external JSON object mapping categories to lists of terms. Scanner output reports categories and locations with values redacted.

4. For an initial repository, start from the clean export. Verify that the staged file set and bytes match the export. Scan the worktree, staged changes and any history intended for publication and check the author identity before the first commit.
5. When publishing an approved release, tag the verified commit as `vX.Y.Z`. Include the supported environments, upgrade details and verification evidence in the release notes.

## Release notes template

~~~text
vX.Y.Z

Changes
- User-facing behavior

Compatibility
- Versions tested and upgrade steps
- Configuration or data changes and rollback steps

Verification
- Test environments, outcomes, manifest SHA-256 and privacy scan results
~~~
