"""A history result must distinguish absent data from unreadable evidence."""
import shutil
import sqlite3
import subprocess
from unittest.mock import Mock

import pytest

from watt.agent import cli
from watt.core.vcs_revision import wwu_history as history


GUID = "{065360BC-018A-4B83-9292-C117EC9C031B}"
UNIT = "{B11B8355-1234-4BBB-8765-ABCDEF123456}"


def doc(name=None, props="", *, repeat=False):
    definition = "" if name is None else f'<Sound ID="{GUID}" Name="{name}">{props}</Sound>'
    reference = f'<ReferenceList><Reference Name="X"><ObjectRef ID="{GUID}" Name="Other"/></Reference></ReferenceList>'
    return (f'<WwiseDocument Type="WorkUnit"><AudioObjects><WorkUnit Name="Unit" ID="{UNIT}">'
            f'{reference}<ChildrenList>{definition * (2 if repeat else 1)}</ChildrenList>'
            '</WorkUnit></AudioObjects></WwiseDocument>').encode()


def value(name, raw):
    return f'<PropertyList><Property Name="{name}" Type="bool"><ValueList>{raw}</ValueList></Property></PropertyList>'


class Archive:
    def __init__(self):
        self.revisions = {1: doc(), 2: doc("Before"), 4: doc("Before", value("Inclusion", "<Value>False</Value>")),
                          5: doc("After", '<PropertyList><Property Name="Inclusion" Value="False"/></PropertyList>'),
                          6: doc("After"), 8: doc(), 9: doc("New")}
        self.uuid = "repository-A"
        self.cats = []
        self.broken = {}

    def __call__(self, command, **kwargs):
        operation = command[1]
        assert command[0] == "svn" and operation in {"info", "log", "cat"}
        assert kwargs["shell"] is False and "--non-interactive" in command and "--no-auth-cache" in command
        assert command[-2] == "--" and command[-1].endswith(".wwu@" + ("" if operation == "info" else "9"))
        if operation == "info":
            raw = (f'<info><entry kind="file" revision="9"><repository><uuid>{self.uuid}</uuid></repository>'
                   '<url>file:///unit.wwu</url></entry></info>').encode()
        elif operation == "log":
            raw = (
                '<log>' + ''.join(f'<logentry revision="{r}"/>' for r in reversed(self.revisions)) + '</log>'
            ).encode()
        else:
            rev = int(command[command.index("-r") + 1])
            self.cats.append(rev)
            raw = self.revisions[rev]
        raw = self.broken.get(operation, raw)
        return subprocess.CompletedProcess(command, 0 if raw else 1, raw, b"read failed")


@pytest.fixture
def saved(tmp_path, monkeypatch):
    path = tmp_path / "WWU @ audio.wwu"
    path.write_bytes(b"Local uncommitted data is ignored.")
    monkeypatch.setattr(history, "get_cache_dir", lambda: tmp_path)
    return path


def test_revision_range_baseline_is_previous_file_revision_and_cache_spans_fields(saved):
    svn = Archive()
    query = dict(file=saved, guid=GUID.lower(), runner=svn, from_rev=4, to_rev=6)
    answer = history.trace_history(**query, field="Inclusion")
    assert answer["complete"] and answer["base"] == 9 and answer["file_revisions"] == 3
    assert answer["baseline"]["revision"] == 2
    assert svn.cats == [2, 4, 5, 6]
    change, reset = answer["timeline"]
    assert (change["revision"], change["kind"]) == (4, "changed")
    assert change["before"]["state"] == "default_omitted"
    assert change["after"]["state"] == "explicit" and change["after"]["value"] == "False"
    assert reset["revision"] == 6 and reset["after"]["state"] == "default_omitted"
    assert answer["cache"] == {"enabled": True, "hits": 0, "fetches": 4}
    names = history.trace_history(**query)
    assert names["cache"]["hits"] == 4 and svn.cats == [2, 4, 5, 6]
    rename, = names["timeline"]
    assert (rename["kind"], rename["revision"], rename["before"]["value"], rename["after"]["value"]) == (
        "renamed", 5, "Before", "After")
    other = history.trace_history(**{**query, "guid": UNIT})
    assert other["cache"]["hits"] == 4 and not other["timeline"]
    assert saved.read_bytes() == b"Local uncommitted data is ignored."


def test_first_seen_removed_and_recreated_are_independent_of_object_refs(saved):
    result = history.trace_history(saved, GUID, runner=Archive())
    assert [(row["revision"], row["kind"]) for row in result["timeline"]] == [
        (1, "initial"), (2, "created"), (5, "renamed"), (8, "removed"), (9, "created")]
    assert result["timeline"][0]["after"] == {"state": "missing_object"}
    assert result["latest"]["snapshot"]["value"] == "New"


def test_empty_range_carries_only_the_baseline(saved):
    result = history.trace_history(saved, GUID, runner=Archive(), from_rev=3, to_rev=3)
    assert not result["timeline"] and not result["file_revisions"]
    assert result["baseline"] == result["latest"] and result["latest"]["revision"] == 2


def test_old_and_new_schema_spelling_compare_equal(saved):
    svn = Archive()
    svn.revisions = {2: doc("Sound", value("IsZeroLantency", "<Value>True</Value>")),
                     3: doc("Sound", value("IsZeroLatency", "<Value>True</Value>"))}
    result = history.trace_history(saved, GUID, "IsZeroLatency", runner=svn)
    assert result["baseline"] is None and len(result["timeline"]) == 1
    assert result["timeline"][0]["after"]["xml_name"] == "IsZeroLantency"
    assert result["latest"]["snapshot"]["xml_name"] == "IsZeroLatency"


@pytest.mark.parametrize("bad", [
    b"", b"<broken", b"<root/>", doc("X", repeat=True),
    b'<?xml version="1.0" encoding="unknown-encoding"?>' + doc("X"),
    doc("X", '<PropertyList><Unknown/></PropertyList>'),
    doc("X", value("Inclusion", 'garbage<Value>True</Value>')),
    doc("X", value("Inclusion", '<Value Platform="Windows">False</Value>')),
    doc("X", value("Inclusion", '<Value>False</Value><Value>True</Value>')),
    doc("X", value("Inclusion", '<Value/>')),
])
def test_bad_revision_never_turns_into_absence_or_bridges_a_change(saved, bad):
    svn = Archive()
    svn.revisions[4] = bad
    result = history.trace_history(saved, GUID, "Inclusion", runner=svn, from_rev=4, to_rev=5)
    assert not result["complete"] and result["errors"][0]["revision"] == 4
    assert [row["kind"] for row in result["timeline"]] == ["read_error", "resumed"]
    result = history.trace_history(saved, GUID, "Inclusion", runner=svn, from_rev=5, to_rev=5)
    assert not result["complete"] and result["baseline"]["snapshot"]["state"] == "read_error"
    assert [row["kind"] for row in result["timeline"]] == ["resumed"]


def test_cache_rejects_corruption_and_cross_repository_reuse(saved):
    svn = Archive()
    query = dict(file=saved, guid=GUID, runner=svn, to_rev=1)
    history.trace_history(**query)
    with sqlite3.connect(saved.parent / "wwu_history.sqlite3") as db:
        db.execute("UPDATE revisions SET payload=?", (b"damaged",))
    db.close()
    assert history.trace_history(**query)["cache"]["fetches"] == 1
    assert history.trace_history(**query)["cache"]["hits"] == 1
    svn.uuid = "another-repository"
    assert history.trace_history(**query)["cache"]["fetches"] == 1
    assert history.trace_history(**query, use_cache=False)["cache"]["fetches"] == 1
    assert svn.cats == [1, 1, 1, 1]


@pytest.mark.parametrize("options", [
    {"guid": "bad"}, {"field": "../Sound"}, {"from_rev": 0}, {"to_rev": 10}, {"from_rev": 3, "to_rev": 2},
])
def test_invalid_request(saved, options):
    with pytest.raises(ValueError):
        history.trace_history(**{"file": saved, "guid": GUID, "runner": Archive(), **options})


def _cli(saved, *flags):
    args = cli.build_parser().parse_args(["wwu-history", "--file", str(saved), "--guid", GUID, *flags])
    return cli._run(args)


def test_cli_vcs_permission_and_incomplete_history(saved, monkeypatch):
    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", Mock(side_effect=AssertionError("Touched WAAPI")))
    blocked = Mock(side_effect=AssertionError("Touched SVN without permission"))
    monkeypatch.setattr(history, "_run", blocked)
    for flags in ([], ["--yes"], ["--allow-vcs"]):
        code, result = _cli(saved, *flags)
        assert code == 7 and result["error"]["code"] == "PERMISSION_DENIED"
    blocked.assert_not_called()
    svn = Archive()
    monkeypatch.setattr(history, "_run", lambda cmd, **kwargs: svn(cmd, shell=False))
    flags = ["--allow-vcs", "--yes", "--no-cache"]
    assert _cli(saved, *flags)[0] == 0
    svn.revisions[4] = None
    code, result = _cli(saved, *flags)
    assert code == 1 and not result["ok"] and not result["complete"]
    assert result["error"]["code"] == "INCOMPLETE_HISTORY" and result["errors"][0]["revision"] == 4
    assert any(row["kind"] == "resumed" for row in result["timeline"])
    svn.broken["log"] = b"<broken/>"
    code, result = _cli(saved, *flags)
    assert code == 1 and result["error"]["code"] == "SVN_READ_ERROR"
    svn.broken["info"] = None
    code, result = _cli(saved, *flags)
    assert code == 1 and result["error"]["code"] == "SVN_READ_ERROR"


@pytest.mark.skipif(not shutil.which("svn") or not shutil.which("svnadmin"), reason="Requires local Subversion")
def test_local_svn_repository_follows_file_rename(tmp_path):
    repo, wc = tmp_path / "repository", tmp_path / "checkout"
    config = tmp_path / "config"
    config.mkdir()

    def invoke(*args, **kwargs):
        return subprocess.run([str(a) for a in args], check=True, **kwargs)

    def svn(*args):
        invoke("svn", "--config-dir", config, "--non-interactive", *args, capture_output=True)

    def local_runner(command, **kwargs):
        return invoke("svn", "--config-dir", config, *command[1:], **kwargs)

    invoke("svnadmin", "create", repo)
    svn("checkout", repo.as_uri(), wc)
    file = wc / "Events.wwu"
    file.write_bytes(doc())
    svn("add", file)
    svn("commit", wc, "-m", "Add work unit")
    file.write_bytes(doc("Old"))
    svn("commit", wc, "-m", "Create object")
    renamed = wc / "New Events.wwu"
    svn("move", file, renamed)
    svn("commit", wc, "-m", "Rename work unit")
    renamed.write_bytes(doc("New"))
    svn("commit", wc, "-m", "Rename object")
    report = history.trace_history(renamed, GUID, from_rev=2, runner=local_runner, cache_dir=tmp_path)
    assert report["complete"] and report["base"] == 4
    assert [(e["revision"], e["kind"]) for e in report["timeline"]] == [(2, "created"), (4, "renamed")]
