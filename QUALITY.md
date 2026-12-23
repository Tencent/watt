# Local quality checks

Run these commands from the repository root with the Python environment used for WATT.
The checks use local files. They do not start Wwise, apply a plan, or submit a remote scan.

## Check Python changes

```powershell
python -B -X utf8 scripts/check_quality.py
python -B -X utf8 -m pytest -q tests/test_quality_checks.py
```

The first command needs only Python and, in a checkout, Git. It checks tracked Python files
and non-ignored new files. In a source archive it walks the source tree. You can also pass
specific Python files as arguments. A nonzero exit code means that a check failed or there
were no input files.

The checks flag syntax errors, lines over 120 characters, empty broad exception handlers,
common mutable defaults and duplicate definitions in the same scope. The GUI worker and P4
scan coordinator each have a local branch budget of 15. The estimate counts branches, loops,
handlers, comprehensions and short-circuit operators. A remote scanner may count differently.

For an additional import and style pass, the following command uses Ruff 0.13.1 in a development
environment with Git. The same rule selection can be used on individual files.

```powershell
$files = git ls-files --cached --others --exclude-standard -- '*.py'
ruff check --isolated --no-cache --preview --target-version py311 --line-length 120 --select F401,F403,F811,F821,F841,E225,E231,E261,E302,E501,E711,E712,E731 $files
```

Keep platform callback names and explicit XML child counts intact. Test fixtures must remain
registered even when a test only consumes them indirectly. Catch a specific exception where
possible. If a plugin or service boundary needs a broad catch, preserve the failure reason
and report incomplete operations to the caller.

## Check the desktop and build interfaces

The UI check uses Node.js with ESLint 8.57.1 and Stylelint 14.16.1. These versions implement
the formatting rules used here. Keep development dependencies outside the application bundle.
For example, in PowerShell you can prepare a separate directory and run the checks with

```powershell
$dev = Join-Path $env:LOCALAPPDATA 'WATT-UI-Checks'
npm install --prefix $dev --ignore-scripts --no-save eslint@8.57.1 stylelint@14.16.1
$env:NODE_PATH = Join-Path $dev 'node_modules'
node scripts/check_ui.cjs
```

The check prints file and line details. Syntax, binding, complexity and formatting errors
fail the command. Vendor prefixes and `!important` are reported as warnings because the UI
uses WebView fallbacks, hidden controls and reduced-motion overrides. Review each new warning.
Use `node scripts/check_ui.cjs --strict` to also fail on those warnings.

## Verify the behavior

Start with the affected tests. Run `python -B -X utf8 -m pytest -q tests` for changes to
shared code or before release. This default suite excludes the opt-in frozen executable tests.
Check the skip summary for unavailable browser or native dependencies.

For writes, use a disposable project copy with real media. Review the preview, apply the
approved plan, save or reopen in the matching Wwise build, and compare the WAAPI result
with the expected values and saved work units. Include both sides of any version boundary
that changes a field name or schema. Never point a write test at a working production project.
