"""Non-live checks for the saved structure verification script."""
from types import SimpleNamespace

import pytest

from watt.scripts import verify_structure_wwu as saved


def test_reuse_accepts_only_migrated_direct_children(tmp_path):
    build = "2024.1.3.8749"
    folder = tmp_path / "saved-structure-abc" / build / "project"
    folder.mkdir(parents=True)
    assert saved.prepared_path(tmp_path, "saved-structure-abc", build) == folder
    for name in ("../saved-structure-abc", "saved-structure-x/../saved-structure-abc", "other"):
        with pytest.raises(RuntimeError):
            saved.prepared_path(tmp_path, name, build)


@pytest.mark.parametrize("fault", ["", "volume", "target", "sibling"])
def test_reopened_project_checks_actual_values_and_identity(monkeypatch, fault):
    from contextlib import nullcontext
    monkeypatch.setattr(saved.wm, "server", lambda *args, **kwargs: nullcontext())

    def get(guid, *_):
        if guid == saved.ACTION:
            return {"@Target": {"id": saved.WRAPPER if fault == "target" else saved.NESTED}}
        volume = -4 if guid == saved.NESTED else -6
        return {"@Volume": 0 if fault == "volume" else volume, "parent": {"id": "unit"}}

    def children(guid):
        if guid == saved.EMPTY:
            return []
        ids = ["source", saved.TARGET, saved.NESTED, saved.EMPTY]
        if fault == "sibling":
            ids.append(saved.WRAPPER)
        return [{"id": guid} for guid in ids]

    s = SimpleNamespace(exe="wwise", project="copy.wproj", year=2024, port=19301, env={}, pin=lambda: 123,
                        source_id="source", unit_id="unit", get=get, children=children)
    if fault:
        with pytest.raises(RuntimeError):
            saved.readback(s)
    else:
        assert saved.readback(s)["verified"]


def test_prepared_project_version_must_match_the_launcher(tmp_path):
    template = tmp_path / "input"
    template.mkdir()
    (template / "test.wproj").write_text('<WwiseDocument WwiseVersion="v2017.1.9" WwiseBuild="6501"/>')
    args = SimpleNamespace(source=template / "test.wproj", prepared="saved-structure-test")
    before = dict(saved.wm.PORTS)
    with pytest.raises(RuntimeError, match="Prepared project build mismatch"):
        saved.session(args, tmp_path / "out", template, "2017.1.3.6377", "Wwise", 19301)
    assert saved.wm.PORTS == before
