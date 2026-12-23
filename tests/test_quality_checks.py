"""Positive and negative examples for the offline source checks."""
import pytest

from watt.scripts import check_quality as quality


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("try:\n    run()\nexcept Exception:\n    pass", "empty broad"),
        ("try:\n    run()\nexcept (KeyError, BaseException):\n    ...", "empty broad"),
        ("try:\n    run()\nexcept:\n    'ignored'", "empty broad"),
        ("def operation(fields=[]): pass", "mutable default"),
        ("def operation(*, flags=dict()): pass", "mutable default"),
        ("make = lambda cache=({},): cache", "mutable default"),
        ("FIELDS = ['name']\ndef operation(fields=FIELDS): pass", "shared mutable default"),
        ("class A:\n    def run(self): pass\n    async def run(self): pass", "duplicate definition"),
        ("# " + "x" * 119, "120 characters"),
    ],
)
def test_quality_errors(source, message):
    issue, = list(quality.issues(source, "example.py"))
    assert message in issue[1]


def test_constrained_recovery_and_distinct_callable_scopes_are_allowed():
    valid = """
class Settings:
    @property
    def enabled(self):
        return self._enabled

    @enabled.setter
    def enabled(self, value):
        self._enabled = value

@overload
def run(value: bool): ...
@overload
def run(value: str): ...
def run(value, fields=('name',)):
    try:
        execute()
    except KeyError:
        pass
    except Exception as exc:
        report(exc)
        raise

class Worker:
    def run(self): pass
"""
    assert not list(quality.issues(valid, "valid.py"))


@pytest.mark.parametrize(("file", "name"), quality.ENTRY_LIMITS)
def test_hot_entry_points_have_a_branch_budget(file, name):
    source = f"def {name}(x):\n" + "    if x: return x\n" * 30
    issue, = list(quality.issues(source, file))
    assert "branch count" in issue[1]
    assert not list(quality.issues(source, "other.py"))


def test_explicit_file_checks_report_every_error_without_running_code(tmp_path, capsys):
    source = tmp_path / "test.py"
    source.write_text("raise AssertionError('executed')\n", encoding="utf-8")
    assert quality.main([str(source)]) == 0
    broken = tmp_path / "invalid.py"
    broken.write_text("def bad(:\n", encoding="utf-8")
    assert quality.main([str(source), str(broken), str(tmp_path / "missing.py")]) == 1
    errors = capsys.readouterr().err
    assert "invalid.py:1" in errors and "missing.py:1" in errors


def test_archive_walk_ignores_local_artifacts(tmp_path):
    code = tmp_path / "tools" / "tool.py"
    for path in [code, tmp_path / ".local" / "case.py", tmp_path / "dist" / "copy.py"]:
        path.parent.mkdir()
        path.touch()
    assert quality.source_paths(tmp_path) == [code]
