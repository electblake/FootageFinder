---
name: release-this
description: Version, build, tag and publish a FootageFinder GitHub release when the user requests publication. For a local installer alone use $build-this.
---

# Release This

Work from the FootageFinder repository root in PowerShell. Use [$github](app://connector_76869538009648d5b282a4bb21c3d157) for repository and change context, `gh` for release operations, `$keepachangelog` for release notes, and [Build This](../build-this/SKILL.md) for the Windows installer.

## Prepare the version

1. Check `git status -sb`, `git remote -v`, `gh repo view`, `gh release list` and `git fetch origin --tags`. Confirm the target is `electblake/FootageFinder` and the release branch is `main`. Review the changes since the latest release alongside [CHANGELOG.md](../../../CHANGELOG.md). Preserve unrelated work.
2. Use the requested version or determine the next SemVer from the changes. Use patch for fixes, minor for compatible features and major for breaking changes. Check the proposed version against existing tags and releases. Never move a published tag or overwrite an existing release.
3. Set `$version` to the chosen numeric version without a leading `v`. Run `uv version $version --no-sync` to update [pyproject.toml](../../../pyproject.toml) and `uv.lock`. Update the versioned installer filename in [README.md](../../../README.md).
4. Apply `$keepachangelog`. Record missing user-facing changes, move the Unreleased entries into `## [X.Y.Z] - YYYY-MM-DD` immediately below the empty Unreleased section, and use today's local date. Preserve the existing introduction, categories and links.

## Prepare optional overlay packs

Keep new or changed ZIPs in the ignored `build/overlay-packs/` staging directory. Keep the filename stable for each pack. Stage all available packs on the first manifest release. On subsequent releases an empty staging directory is valid. Before tests and packaging, run:

```powershell
uv run --locked python packaging/overlay_packs.py prepare "v$version"
```

Review and stage the bundled manifest if it changed. Unchanged entries retain their previous tag. Leave historical release assets in place.

## Verify and build

Run the tests with the project's model prerequisites installed. Run each command separately and proceed only on success.

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run --locked python -m unittest discover -s tests -v
uv run --locked footagefinder --version
```

Verify the CLI version. Invoke `$build-this` for a production build using [packaging/build.py](../../../packaging/build.py). Confirm both versioned artifacts and their checksum. Write `build/release-notes.md` from the new changelog section, including installation instructions and material limitations. Keep build outputs out of Git.

## Publish and verify

Stage the intended release changes, including the version, lockfile, README and changelog. Review `git diff --cached` and `git diff --cached --check`. For an authorized release, complete publication through GitHub CLI.

```powershell
$version = uv version --short
$tag = "v$version"
$setup = "dist/FootageFinder-Windows-x64-Setup-$version.exe"
git commit -m "Release FootageFinder $version"
git tag -a $tag -m "FootageFinder $version"
git push --atomic origin main "refs/tags/$tag"
$packs = @(uv run --locked python packaging/overlay_packs.py assets $tag)
gh release create $tag $setup "$setup.sha256" @packs --verify-tag --draft --title "FootageFinder $version" --notes-file build/release-notes.md
uv run --locked python packaging/overlay_packs.py verify $tag
gh release view $tag --json url,tagName,isDraft,isPrerelease,assets
```

Verify the draft contains exactly the setup, its checksum and the ZIPs listed by `assets`. Compare every ZIP's GitHub asset size and SHA-256 digest with its bundled manifest entry. Verify both installer artifacts, then publish with `gh release edit $tag --draft=false --latest`. Verify a live download through the app.

Confirm the remote tag resolves to the release commit and the release is public. Check both uploaded filenames and compare GitHub's installer digest with the local SHA-256. Report the release link, installer and checksum links, tag, commit and verification results.
