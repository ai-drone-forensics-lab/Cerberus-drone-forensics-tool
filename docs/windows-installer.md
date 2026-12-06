# Windows installer

DAFT uses a per-user Inno Setup installer for Windows 10 version 2004 or later
on x64 hardware. It installs under `%LOCALAPPDATA%\Programs\DAFT` by default,
adds a Start menu shortcut, optionally adds a desktop shortcut, and registers
an uninstaller. No administrator permission is requested by DAFT setup.

## Included components

- Self-contained .NET 10 WPF desktop application, assets, fonts and report template.
- Isolated CPython 3.14.10 embedded runtime; no system Python or pip is needed.
- Dependencies exported from `engine/uv.lock`, installed with hash validation.
  Native packages must have Windows wheels; pure-Python dtfabric is built from
  its locked source archive on the build machine.
- Tracked engine, plugins, contracts and database migrations. Plugin tests,
  fixtures, developer configuration, local evidence and case outputs are excluded.
- Microsoft-signed Evergreen WebView2 x64 offline installer, run only when
  WebView2 is absent. The shared runtime remains installed after DAFT removal.

Python is configured with an isolated `python314._pth`. Installed engine paths
are relative to the application directory; Desktop sets that directory as the
engine working directory. Developer `.local/desktop-engine.json` and explicit
environment overrides retain precedence for source checkouts.

## Build locally

Prerequisites on the build machine: Windows x64, .NET SDK 10, uv 0.11.32,
Git and Inno Setup 6.7.4. Network access is required during the build.

```powershell
./eng/build-installer.ps1 -Version 0.1.0 -Iscc 'C:/Program Files (x86)/Inno Setup 6/ISCC.exe'
```

Each build uses a fresh `.local/installer/<version>-<unique-id>/` directory.
The output directory contains `DAFT-<version>-windows-x64-setup.exe` and
`SHA256SUMS.txt`. The payload also records the source commit, Python version,
WebView2 installer hash and exported dependency versions. Python and wheel
license files remain in the payload.

```powershell
./eng/installer/test-install.ps1 -Installer '<absolute path to setup.exe>'
```

The test installs into a unique path containing Korean text and spaces, removes
developer tools from PATH, checks .NET self-contained metadata, invokes the
installed application dependency check, launches the desktop, and uninstalls.
The dependency check imports public plugin entry points, loads native readers,
registers a generated FAT image and verifies its file hash. The application also
checks native SQLite and WebView2 availability. Logs remain in the temporary
test directory. This does not replace testing on a clean Windows VM with no
preinstalled .NET, Python or WebView2, including the missing-WebView2 branch.

## GitHub Releases

Run **Actions → Windows installer → Run workflow**, selecting the reviewed
commit/branch and a three-part version. After all checks pass, download the
`DAFT-<version>-windows-x64-installer` workflow artifact, extract it, and attach
the setup EXE and `SHA256SUMS.txt` to a GitHub Release for the same commit.
Review the release notes and publish it explicitly. The workflow has read-only
repository permissions and does not create tags, releases or PRs.

Users download the setup EXE from the release **Assets** section, rather than
the automatically generated source archives. They then install and launch DAFT
from the Start menu. .NET and Python installation is not required. Installation
is offline-capable; online map tiles still require a network connection.

Signing the DAFT setup EXE requires a project code-signing certificate. Until
signed, Windows may show an unknown-publisher or SmartScreen warning. Do not
describe the package as signed merely because its WebView2 prerequisite is signed.
Uninstall removes application files, not case folders stored separately by users.
