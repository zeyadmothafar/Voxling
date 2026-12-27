# Pinned dependencies

`pyproject.toml` asks for lower bounds only (`pillow>=10.0`), so installing from
source keeps working as packages move on. The files here pin every package, its
dependencies included, at the exact version Voxling's tests last passed with, and
list the sha256 of every file PyPI publishes for that version:

| File | What it pins | Used by |
|---|---|---|
| `lock.txt` | what the installed app runs on: Voxling's dependencies and the `connections` extra (the MCP SDK, which the installer always ships) | `packaging/build.ps1`, so the release workflow |
| `lock-dev.txt` | everything in `lock.txt` and the test tools (the `dev` extra) | `.github/workflows/tests.yml` |

They are for 64-bit CPython 3.11 on Windows: platform markers were worked out
for that. Install from them with hash checking, then Voxling itself without its
dependencies, so nothing beyond the lock file is fetched:

```powershell
.venv\Scripts\python -m pip install --require-hashes -r requirements\lock-dev.txt
.venv\Scripts\python -m pip install --no-deps -e .
```

## Refreshing them

Do this on purpose (a security fix, a feature you need), never as a side effect:

1. Make a fresh environment and install the versions you want, for example the
   newest that `pyproject.toml` allows:

   ```powershell
   py -3.11 -m venv build\lock-venv
   build\lock-venv\Scripts\python -m pip install -e ".[dev,connections]"
   ```

   Raise a bound in `pyproject.toml` first if a new version needs it.
2. Run the whole test suite in it (CONTRIBUTING.md, "Run the tests"). Only a
   green run may be locked.
3. Write the files from that environment:

   ```powershell
   build\lock-venv\Scripts\python requirements\lock.py
   ```

   `lock.py` follows `pyproject.toml`'s requirements through the installed
   packages' own metadata, pins what is installed, and looks each version's file
   hashes up in PyPI's JSON API (`--no-hashes` skips that; nothing is downloaded
   or installed). It stops if a requirement is missing or not met.
4. Bring the notices along: change the versions in `NOTICE` (and look whether a
   package changed its licence, or a new one came in). If PySide6 changed, also run
   `python packaging\qt_notices.py`. `tests/test_licences.py` fails until both agree
   with `lock.txt`.
5. Review the diff (`git diff requirements`), then build and smoke-test the
   installer (`packaging\build.ps1`, `packaging\smoke_test.ps1`) before you
   commit.

The build tools themselves (PyInstaller) are pinned separately in
`packaging/requirements-build.txt`.
