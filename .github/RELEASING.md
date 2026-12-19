# Preparing a release

1. Choose a SemVer version. Update `pyproject.toml`, refresh the lock with `uv lock` and add the version heading to `CHANGELOG.md`. Update the display and package names after the name is selected.
2. Maintain `distribution/release-files.txt` and regenerate `distribution/manifest.json`. Run the tests and upgrade rehearsal in a temporary vault and profile.
3. Create a clean export. Run the commands from the repository root. Record the file count, size and manifest digest.

~~~text
python -B -m tools.release_manifest --write
python -B -m tools.release_manifest --check
python -B -m tools.release_manifest --export "../release-candidate"
gitleaks dir --redact=100 --ignore-gitleaks-allow "../release-candidate"
python -B -m tools.privacy_check "../release-candidate"
~~~

Pass `--terms-file` for environment-specific terms. Use an external JSON object mapping categories to lists of terms. Scanner output reports categories and locations with values redacted.

Use PNG artwork without embedded metadata or trailing data in the export. Inspect visible image text before publishing.

4. For an initial repository, start from the clean export. Verify that the staged file set and bytes match the export. Scan the worktree, staged changes and any history intended for publication and check the author identity before the first commit.
5. When publishing an approved release, tag the verified commit as `vX.Y.Z`. Include the supported environments, upgrade details and verification evidence in the release notes.
6. Build `CM1B-Source.zip` with `python -B -m tools.release_manifest --source-zip ../CM1B-Source.zip`. Build and open the Windows ZIP using the [Windows package instructions](../docs/windows-exe.md). Run the [Desktop packages workflow](workflows/build-bundles.yml) on the tagged commit for Linux x64 and both macOS architectures. It opens each GUI bundle again after extraction. Publish the verified bundles and source ZIP with `SHA256SUMS.txt`. Compare the uploaded assets' GitHub digests with the local values.

## Release notes template

~~~text
## Changes
- User-facing behavior

## Compatibility
- Versions tested and upgrade steps
- Configuration or data changes and rollback steps

## Verification
- Test environments, outcomes, manifest SHA-256 and privacy scan results
~~~

Set the version title in GitHub's release title field and start the notes with the first section.
