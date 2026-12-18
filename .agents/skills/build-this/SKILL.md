---
name: build-this
description: Build and verify the FootageFinder Windows x64 installer locally. Use for a build request at the current project version. Use $release-this for publication.
---

# Build This

Run from the FootageFinder repository root in PowerShell with uv, Python 3.12 and Inno Setup 6.7.3. [The build script](../../../packaging/build.py) reads the version from [pyproject.toml](../../../pyproject.toml), builds the wheel, exports locked dependencies and compiles [installer.iss](../../../packaging/installer.iss).

```powershell
uv run --locked python packaging/build.py
$version = uv version --short
$setup = "dist/FootageFinder-Windows-x64-Setup-$version.exe"
$checksum = "$setup.sha256"
Get-FileHash -Algorithm SHA256 -LiteralPath $setup
Get-Content -LiteralPath $checksum
```

Compare the SHA-256 values and check the filename in the checksum. Report both artifact paths and the verified digest. A local build leaves the version, Git history, tags and releases unchanged.

The default compiler is `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe`. Pass `--iscc "C:\path\to\ISCC.exe"` for a different location. Use `--test` only for isolated installer testing. Its output has the `FootageFinderTest` prefix and must stay local.
