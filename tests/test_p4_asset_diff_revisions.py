"""Paired depot reads use guarded files and have no current workspace side."""
import struct
from types import SimpleNamespace

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.core.bnk_unpack.engine import P4AssetDiffAnalyzer, P4AssetDiffError, ScanCancelled
from watt.tools.p4_asset_diff import tool as module
from watt.tools.p4_asset_diff.semantics import explain
from .test_bnk_native_semantic import _build_event_body, _build_sound_body
from .test_p4_asset_diff import _chunk, _make_bnk


FILE = "//depot/Audio/Android/Scene.bnk"
PARAMS = dict(vcs="p4", compare_mode="revisions", depot_file=FILE, base_rev=7, target_rev=8)


class Revisions:
    def __init__(self):
        self.reads = []
        self.data = {7: _make_bnk(event_value=10, media=b"old"), 8: _make_bnk(event_value=20, media=b"new-wem")}

    def print_to(self, depot_file, revision, destination):
        self.reads.append((depot_file, revision))
        assert destination.exists()
        destination.write_bytes(self.data[revision])


def _bank(version, *objects):
    hirc = struct.pack("<I", len(objects))
    for kind, body in objects:
        hirc += struct.pack("<BI", kind, len(body)) + body
    return _chunk("BKHD", struct.pack("<III", version, 7, 0)) + _chunk("HIRC", hirc)


def _compare(tmp_path, left, right):
    p4 = Revisions()
    p4.data = {7: left, 8: right}
    rows, _ = P4AssetDiffAnalyzer(p4, temp_root=tmp_path).scan_revision_pair(FILE, 7, 8)
    return rows


def _sound(version, *curves):
    bindings = [(111, param, [(0.0, level, 4)]) for param, level in curves]
    return _bank(version, (2, _build_sound_body(version, rtpc_curves=bindings)))


def test_renumbered_rtpc_targets_align_even_when_wire_ids_overlap(tmp_path):
    # Pitch (2 -> 1) stays constant, LPF (3 -> 2) changes and moves to the first slot.
    rows = _compare(tmp_path, _sound(145, (2, 50), (3, 30)), _sound(150, (2, 70), (1, 50)))
    point, = [row for row in rows if "RTPC[" in row["property_path"]]
    assert "ParamID=2]" in point["property_path"] and point["property_path"].endswith(".To")
    assert "ParamID=3]" in point["base_property_path"]
    assert (point["base_value"], point["local_value"]) == ("30.0", "70.0")
    assert explain(point, "en")["details"]["parameter"] == "Low-pass filter"


def test_same_wire_number_is_not_the_same_rtpc_target(tmp_path):
    rows = _compare(tmp_path, _sound(145, (2, 50)), _sound(150, (2, 70)))
    points = {row["change_type"]: explain(row, "en")["details"]["parameter"]
              for row in rows if row["property_path"].endswith(".To")}
    assert points == {"removed": "Pitch", "added": "Low-pass filter"}


@pytest.mark.parametrize("old,new", [(2, 1), (18, 35), (23, 42), (24, 41), (25, 44), (47, 26)])
def test_unchanged_curve_has_no_rtpc_diff_after_renumbering(tmp_path, old, new):
    rows = _compare(tmp_path, _sound(145, (old, 50)), _sound(150, (new, 50)))
    assert not any("RTPC[" in r["property_path"] for r in rows)


def _fx(version, plugin, param, source_type=0):
    body = (struct.pack("<IIIBH", 1, plugin, 0, 0, 1)
            + struct.pack("<IBBBIBHffI", 42, source_type, 2, param, 7, 2, 1, 0.0, 50.0, 4)
            + bytes(4))
    return _bank(version, (17, body))


def test_rtpc_identity_includes_source_type_and_plugin_domain(tmp_path):
    eq = _fx(150, 0x00690003, 1)
    shifted = _fx(172, 0x00690003, 103)  # GainBand1
    assert not any("RTPC[" in r["property_path"] for r in _compare(tmp_path, eq, shifted))
    compressor = _fx(150, 0x006C0003, 1)
    for other, source in ((_fx(150, 0x006D0003, 1), "GameParameter"), (_fx(150, 0x006C0003, 1, 4), "Modulator")):
        rows = _compare(tmp_path, compressor, other)
        points = {r["change_type"]: r for r in rows if r["property_path"].endswith(".To")}
        assert set(points) == {"removed", "added"}
        assert "[GameParameter]" in points["removed"]["rtpc_type"]
        assert f"[{source}]" in points["added"]["rtpc_type"]


def test_modulator_source_renumbering_keeps_the_same_binding(tmp_path):
    old = _fx(140, 0x006C0003, 1, 2)
    new = _fx(145, 0x006C0003, 1, 4)
    assert not any("RTPC[" in r["property_path"] for r in _compare(tmp_path, old, new))


@pytest.mark.parametrize("reverse", [False, True])
def test_partial_fallback_preserves_object_identity_and_sibling_changes(tmp_path, reverse):
    sound = _build_sound_body(150)
    first = _bank(150, (2, sound), (4, _build_event_body(150, actions=[10])))
    second = _bank(150, (2, sound + b"!"), (4, _build_event_body(150, actions=[11])))
    rows = _compare(tmp_path, second, first) if reverse else _compare(tmp_path, first, second)
    assert all(row["change_type"] == "changed" for row in rows)
    assert any(row["property_path"].endswith(".ulActionID") for row in rows)
    affected = [r for r in rows if "026F4A2C" in r["object_path"]]
    assert len(affected) == 2 and len({r["object_path"] for r in affected}) == 1
    assert any(r["property_path"].endswith("BodySha256") for r in affected)
    assert any("structural fallback" in r["detail"] for r in affected)


def test_fallback_does_not_renumber_a_valid_duplicate(tmp_path):
    first = _build_sound_body(150)
    second = _build_sound_body(150, volume=3.0)
    rows = _compare(tmp_path, _bank(150, (2, first), (2, second)),
                    _bank(150, (2, first + b"!"), (2, second)))
    assert len(rows) == 2
    assert all(r["change_type"] == "changed" and "duplicate" not in r["object_path"] for r in rows)


def test_partial_fallback_remains_visible_in_normal_cli_output(monkeypatch):
    p4 = Revisions()
    event = (4, _build_event_body(150))
    sound = _build_sound_body(150)
    p4.data = {7: _bank(150, event, (2, sound)), 8: _bank(150, event, (2, sound + b"!"))}
    tool = module.P4AssetDiffTool()
    monkeypatch.setattr(tool, "_resolve_scan_client", lambda *args, **kwargs: p4)
    context = SimpleNamespace(interactive=False, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    result = tool.run({"tool_params": dict(PARAMS, technical=False)}, context)
    assert result.success, result.message
    row, = result.items
    assert "structural fallback" in row["detail"] and "026F4A2C" in row["detail"]
    assert row["change_type"] == "changed"


def test_structural_type_number_reused_across_versions_does_not_pair(tmp_path):
    body = struct.pack("<I", 77)
    rows = _compare(tmp_path, _bank(125, (16, body)), _bank(145, (16, body)))
    changes = {(row["change_type"], row["bank_version"]) for row in rows if row["object_path"]}
    assert changes == {("removed", 125), ("added", 145)}


def test_revision_rtpc_output_uses_version_of_the_side_that_contains_the_binding(tmp_path):
    def bank(version, rtpc_id):
        body = _build_sound_body(version, rtpc_curves=[(rtpc_id, 2, [(0.0, 50.0, 4)])])
        hirc = struct.pack("<IBI", 1, 2, len(body)) + body
        return _chunk("BKHD", struct.pack("<III", version, 7, 0)) + _chunk("HIRC", hirc)

    p4 = Revisions()
    p4.data = {7: bank(145, 111), 8: bank(150, 222)}
    rows, _ = P4AssetDiffAnalyzer(p4, temp_root=tmp_path).scan_revision_pair(FILE, 7, 8)
    points = {row["change_type"]: explain(row, "en")["details"]["parameter"]
              for row in rows if row["property_path"].endswith(".To")}
    assert points == {"removed": "Pitch", "added": "Low-pass filter"}


@pytest.mark.parametrize("plugin_id,expected", [(0x00940002, "OutputLevel"), (0x12340003, "Parameter 4")])
def test_revision_fx_curve_uses_plugin_local_parameter_name(tmp_path, plugin_id, expected):
    def bank(gain):
        # CAkFxCustom with a single modulation curve on plugin-local ParamID 4.
        body = (
            struct.pack("<IIIBH", 1, plugin_id, 0, 0, 1)
            + struct.pack("<IBBBIBHffI", 42, 4, 2, 4, 7, 2, 1, 0.0, gain, 4)
            + bytes(4)  # No state properties, groups or initial values.
        )
        hirc = struct.pack("<IBI", 1, 17, len(body)) + body
        return _chunk("BKHD", struct.pack("<III", 150, 7, 0)) + _chunk("HIRC", hirc)

    p4 = Revisions()
    p4.data = {7: bank(-1.0), 8: bank(-0.5)}
    rows, _ = P4AssetDiffAnalyzer(p4, temp_root=tmp_path).scan_revision_pair(FILE, 7, 8)
    point, = [row for row in rows if row["property_path"].endswith(".To")]
    assert explain(point, "en")["details"]["parameter"] == expected


@pytest.mark.parametrize("interactive", [False, True])
def test_pair_has_two_explicit_sides_and_no_current_object_names(monkeypatch, interactive):
    tool = module.P4AssetDiffTool()
    client = Revisions()
    def discover(fields, **kwargs):
        fields.update(p4_port="discovered:1666", p4_client="workspace")
        return client

    monkeypatch.setattr(tool, "_resolve_scan_client", discover)

    def unexpected(*args, **kwargs):
        pytest.fail("Historical revisions consulted current state")

    for name in ("_resolve_wwise_objects", "_apply_media_names", "_merge_connection_fields"):
        monkeypatch.setattr(tool, name, unexpected)
    context = SimpleNamespace(interactive=interactive, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    options = dict(PARAMS)
    if interactive:
        options.update(base_rev="7", target_rev="8")
    result = tool.run({"tool_params": options}, context)
    assert result.success, result.message
    assert client.reads == [(FILE, 7), (FILE, 8)]
    assert result.items and all(row["revision"] == "#7 → #8" for row in result.items)
    assert all(not row.get("wwise_name") and not row.get("local_file") for row in result.items)
    media = [row for row in result.items if row.get("media_id") == 0x01020304]
    assert media and all(row["media_reason"] == "historical_manifest_unavailable" for row in media)
    if interactive:
        assert result.headers[6:8] == ["#7", "#8"]
        assert result.headers[2] == tool.t("p4_asset_diff_history_pair")
        exports = []
        monkeypatch.setattr(tool, "show_csv_export_dialog", lambda **kw: exports.append(kw))
        export = dict(options, mode="export", technical=True)
        for edits in (dict(depot_file="//other/Scene.bnk"), dict(target_rev="9"), dict(base_rev=9),
                      dict(compare_mode="workspace"), dict(p4_port="other:1666"), dict(mode="locate")):
            assert not tool.run({"tool_params": {**export, **edits}}, context).success
        assert not exports
        assert tool.run({"tool_params": export}, context).success
        assert exports[0]["headers"] == result.headers
    else:
        assert "target_value" in result.headers and "local_value" not in result.headers
        assert dict(zip(result.headers, result.row_func(media[0])))["target_rev"] == 8


@pytest.mark.parametrize("change", [
    {"depot_file": "//root/....bnk"}, {"depot_file": "//root/*/X.bnk"}, {"depot_file": "//root/../X.bnk"},
    {"depot_file": "//root/Foo.bnk#5"}, {"depot_file": "C:/Audio/Foo.bnk"}, {"depot_file": "//depot/a.wem"},
    {"base_rev": 0}, {"base_rev": True}, {"target_rev": 7}, {"target_rev": 2**31}, {"vcs": "git"},
    {"compare_mode": "workspace"}, {"wwise_project": "Current.wproj"},
])
def test_invalid_pair_cannot_reach_depot(change):
    tool = module.P4AssetDiffTool()
    assert not tool.validate_params({"tool_params": {**PARAMS, **change}})[0]


def test_unchanged_requires_real_input_and_cancel_skips_second_download(tmp_path):
    p4 = Revisions()
    analyzer = P4AssetDiffAnalyzer(p4, temp_root=tmp_path)
    p4.data[7] = p4.data[8]
    rows, summary = analyzer.scan_revision_pair(FILE, 8, 7)
    assert rows[0]["status_code"] == "unchanged" and summary["unchanged_packages"] == 1
    p4.data[7] = p4.data[8] = b"not a bank"
    with pytest.raises(P4AssetDiffError):
        analyzer.scan_revision_pair(FILE, 7, 8)
    p4 = Revisions()
    analyzer = P4AssetDiffAnalyzer(p4, is_cancelled=lambda: bool(p4.reads), temp_root=tmp_path)
    with pytest.raises(ScanCancelled):
        analyzer.scan_revision_pair(FILE, 7, 8)
    assert p4.reads == [(FILE, 7)]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("invalid", [b"BKHD" + bytes(4), _make_bnk() + b"BKHD" + bytes(4)])
@pytest.mark.parametrize("affected", [(7,), (8,), (7, 8)])
def test_missing_or_duplicate_header_fails_even_for_identical_bytes(tmp_path, invalid, affected):
    p4 = Revisions()
    for rev in affected:
        p4.data[rev] = invalid
    with pytest.raises(P4AssetDiffError, match="header"):
        P4AssetDiffAnalyzer(p4, temp_root=tmp_path).scan_revision_pair(FILE, 7, 8)
    assert not list(tmp_path.iterdir())


def test_big_endian_revisions(tmp_path):
    p4 = Revisions()
    p4.data = {rev: _make_bnk(endian=">", event_value=rev) for rev in (7, 8)}
    _, summary = P4AssetDiffAnalyzer(p4, temp_root=tmp_path).scan_revision_pair(FILE, 7, 8)
    assert summary["changed_packages"] == 1
