"""Tests for unified WWU compose, CLI --compact output, and smart_reference_copy template_event disambiguation."""

from __future__ import annotations

from copy import deepcopy
import io
import json
import sys
from xml.etree import ElementTree as ET

import pytest
import soundfile as sf

from watt.agent import cli as cli_mod
from watt.agent.compose import run_compose
from watt.agent.errors import AgentError, ExitCode
from watt.agent.permissions import PermissionPolicy
from watt.tools import wwu_sound_schema as schema_defs
from watt.tools.smart_reference_copy.package import EVENTS, Package
from watt.tools.smart_reference_copy.voice_template import instantiate
from watt.tools.smart_reference_copy.wizard import prepare
from watt.tools.wwu_references import open_references
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid

disk = wwu_sound_properties_fixtures.disk
project = check_streaming_wwu_fixtures.project
ref_sample = smart_reference_offline_fixtures.sample


def _add_shared_defaults(project_file, names):
    doc = ET.parse(project_file)
    shared = doc.find(".//SharedPropertyList")
    props = shared.find("PropertyList")
    existing = {p.get("Name") for p in props.findall("Property")}
    for name in names:
        if name in existing:
            continue
        spec = schema_defs.SPECS_BY_NAME[name]
        node = ET.SubElement(props, "Property", Name=spec.name, Type=spec.xml_type)
        val = schema_defs.format_xml_value(spec, spec.default).decode("ascii")
        ET.SubElement(ET.SubElement(node, "ValueList"), "Value").text = val
    ET.indent(doc, space="\t")
    doc.write(project_file, encoding="utf-8")


def test_compose_single_atomic_transaction_across_volume_streaming_set_and_notes(
    disk, monkeypatch, tmp_path_factory
):
    cache = tmp_path_factory.mktemp("compose_cache")
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: cache)
    project_file, unit = disk
    _add_shared_defaults(project_file, ["Priority", "OverridePriority", "Lowpass"])

    # Sound1 has Volume=-3.25 and a 2.5s WAV (needs streaming & zero-latency)
    # Sound6 has default Volume=0.0; we set Priority/OverridePriority/Lowpass and add a note on both!
    req = {
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project_file),
            "steps": [
                {"tool_id": "check_volume", "target": {"mode": "ids", "ids": [guid(1)]}},
                {
                    "tool_id": "check_streaming",
                    "target": {"mode": "ids", "ids": [guid(1)]},
                    "tool_params": {"threshold": 2.0, "check_zerolatency": True},
                },
                {
                    "tool_id": "property_copy",
                    "target": {"mode": "ids", "ids": [guid(6)]},
                    "tool_params": {
                        "mode": "set",
                        "values": {
                            "property:Priority": 82,
                            "property:OverridePriority": True,
                            "property:Lowpass": 18,
                        },
                    },
                },
                {
                    "tool_id": "add_note",
                    "target": {"mode": "ids", "ids": [guid(1), guid(6)]},
                    "tool_params": {"content": "[COMPOSED]", "is_prefix": False},
                },
            ],
        },
    }

    original_bytes = unit.read_bytes()
    preview = run_compose(req, policy=PermissionPolicy(), apply_fix=False)
    assert preview["success"] is True and preview["dry_run"] is True
    plan = preview["plan"]
    assert "plan_id" in plan and len(plan["plan_id"]) == 64
    assert len(plan["steps"]) == 4
    # Sound1: Volume + IsZeroLantency + Notes (3; IsStreamingEnabled already True in fixture)
    # Sound6: Priority + OverridePriority + Lowpass + Notes (4)
    assert len(plan["changes"]) == 7
    assert unit.read_bytes() == original_bytes  # preview never mutates

    # Commit all 4 tools in ONE atomic transaction
    apply_req = {
        **req,
        "behavior": {"backend": "wwu", "apply_fix": True, "dry_run": False, "plan_id": plan["plan_id"]},
    }
    write_policy = PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
    committed = run_compose(apply_req, policy=write_policy, apply_fix=True)
    assert committed["success"] is True and committed["dry_run"] is False
    assert committed["plan"]["verification"] == {
        "changes_verified": 7,
        "remaining_changes": 0,
        "work_units_written": 1,
    }

    # Verify XML on disk
    root = ET.parse(unit).getroot()
    s1 = root.find(f".//Sound[@ID='{guid(1)}']")
    assert s1.find("PropertyList/Property[@Name='Volume']") is None  # reset to 0.0 default
    assert s1.findtext("PropertyList/Property[@Name='IsStreamingEnabled']/ValueList/Value") == "True"
    assert s1.findtext("PropertyList/Property[@Name='IsZeroLantency']/ValueList/Value") == "True"
    assert "[COMPOSED]" in (s1.findtext("Comment") or "")

    s6 = root.find(f".//Sound[@ID='{guid(6)}']")
    assert s6.findtext("PropertyList/Property[@Name='Priority']/ValueList/Value") == "82"
    assert s6.find("PropertyList/Property[@Name='OverridePriority']").get("Value") == "True"
    assert s6.findtext("PropertyList/Property[@Name='Lowpass']/ValueList/Value") == "18"
    assert "[COMPOSED]" in (s6.findtext("Comment") or "")


def test_compose_detects_cross_step_conflicts_and_deduplicates_identical_targets(
    disk, monkeypatch, tmp_path_factory
):
    cache = tmp_path_factory.mktemp("compose_conflict")
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: cache)
    project_file, _ = disk
    _add_shared_defaults(project_file, ["IsStreamingEnabled", "IsZeroLantency"])

    # 1. Direct conflicting target_values (check_volume wants 0.0, property_copy set wants -6.0)
    conflict_req = {
        "target": {"mode": "ids", "ids": [guid(1)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project_file),
            "steps": [
                {"tool_id": "check_volume"},
                {"tool_id": "property_copy", "tool_params": {"mode": "set", "values": {"property:Volume": -6.0}}},
            ],
        },
    }
    with pytest.raises(AgentError) as exc:
        run_compose(conflict_req, policy=PermissionPolicy(), apply_fix=False)
    assert exc.value.code == "CROSS_STEP_CONFLICT"
    assert "plan_id" not in (exc.value.result_data or {}).get("plan", {})

    # 2. Invariant conflict: Sound6 already has Volume=0.0 (check_volume sees 'correct'), step 1 tries to set
    #   Volume=-3.0
    inv_conflict_req = {
        "target": {"mode": "ids", "ids": [guid(6)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project_file),
            "steps": [
                {"tool_id": "check_volume"},
                {"tool_id": "property_copy", "tool_params": {"mode": "set", "values": {"property:Volume": -3.0}}},
            ],
        },
    }
    with pytest.raises(AgentError) as exc2:
        run_compose(inv_conflict_req, policy=PermissionPolicy(), apply_fix=False)
    assert exc2.value.code == "CROSS_STEP_CONFLICT"

    # 3. Idempotent deduplication: both check_streaming and property_copy set IsZeroLatency=True
    dedup_req = {
        "target": {"mode": "ids", "ids": [guid(1)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project_file),
            "steps": [
                {"tool_id": "check_streaming", "tool_params": {"threshold": 2.0, "check_zerolatency": True}},
                {
                    "tool_id": "property_copy",
                    "tool_params": {"mode": "set", "values": {"property:IsZeroLatency": True}},
                },
            ],
        },
    }
    prev = run_compose(dedup_req, policy=PermissionPolicy(), apply_fix=False)
    assert prev["success"] is True
    props = [c["property"] for c in prev["plan"]["changes"]]
    assert props == ["IsZeroLantency"]
    assert prev["plan"]["changes"][0]["step_indices"] == [0, 1]

    # 4. Harmless default WAAPI params copied from `tools describe` are accepted cleanly; non-default rejected
    noop_defaults_req = {
        "target": {"mode": "ids", "ids": [guid(1)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project_file),
            "steps": [
                {"tool_id": "check_volume", "tool_params": {"check_children": False, "output_all": True}},
                {
                    "tool_id": "check_streaming",
                    "tool_params": {
                        "threshold": 2.0,
                        "check_zerolatency": True,
                        "event_actions": "off",
                        "output_all": False,
                    },
                },
                {
                    "tool_id": "add_note",
                    "tool_params": {"content": "[OK]", "is_prefix": False, "include_descendants": False},
                },
            ],
        },
    }
    noop_prev = run_compose(noop_defaults_req, policy=PermissionPolicy(), apply_fix=False)
    assert noop_prev["success"] is True and len(noop_prev["plan"]["changes"]) == 3

    with pytest.raises(AgentError) as bad_child:
        run_compose(
            {
                "target": {"mode": "ids", "ids": [guid(1)]},
                "behavior": {"backend": "wwu"},
                "tool_params": {
                    "project_file": str(project_file),
                    "steps": [{"tool_id": "check_volume", "tool_params": {"check_children": True}}],
                },
            },
            policy=PermissionPolicy(),
            apply_fix=False,
        )
    assert bad_child.value.code == "PARAM_ERROR"


def test_cli_compact_list_and_describe_reduce_size_without_breaking_default(monkeypatch):
    def run_cli(argv):
        buf = io.StringIO()
        monkeypatch.setattr(sys, "__stdout__", buf)
        code = cli_mod.main(argv)
        raw = buf.getvalue()
        return code, raw, json.loads(raw)

    code_full, raw_full, full_list = run_cli(["tools", "list"])
    code_cmp, raw_cmp, cmp_list = run_cli(["tools", "list", "--compact"])
    assert code_full == int(ExitCode.SUCCESS) and code_cmp == int(ExitCode.SUCCESS)
    assert len(raw_cmp) < len(raw_full) * 0.45
    assert len(cmp_list["tools"]) == len(full_list["tools"])
    assert all("tool_id" in row and "backends" in row and "cli_capabilities" not in row for row in cmp_list["tools"])

    code_df, raw_df, full_desc = run_cli(["tools", "describe", "property_copy"])
    code_dc, raw_dc, cmp_desc = run_cli(["tools", "describe", "property_copy", "--compact"])
    assert code_df == int(ExitCode.SUCCESS) and code_dc == int(ExitCode.SUCCESS)
    assert len(raw_dc) < len(raw_df) * 0.5
    assert cmp_desc["tool_id"] == "property_copy"
    assert "mode" in cmp_desc["tool_params"]
    assert "set" in cmp_desc["tool_params"]["mode"]["enum"]
    assert "inspect" in cmp_desc["tool_params"]["mode"]["enum"]
    assert "param_schema" not in cmp_desc and "param_schema" in full_desc


def test_wizard_template_event_disambiguates_multiple_play_events(ref_sample):
    folder = ref_sample.parent / "Originals" / "SFX"
    folder.mkdir(parents=True)
    wav = ref_sample.parent / "Take_01.wav"
    sf.write(wav, [0.0, 0.1] * 300, 48000)

    # Duplicate the Play Event targeting Sound 111 inside the same Event Folder
    evt_path = ref_sample.parent / EVENTS / "Main.wwu"
    tree = ET.parse(evt_path)
    children = tree.find(".//Folder/ChildrenList")
    dup = deepcopy(children[0])
    dup.attrib.update(ID=guid(219), Name="Play_Voice_A_01_Alt")
    dup.find(".//Action").set("ID", guid(229))
    children.append(dup)
    tree.write(evt_path)

    base_cfg = {
        "mode": "wizard",
        "project_file": str(ref_sample),
        "inputs": [str(wav)],
        "name": "Scene_Disambig",
        "target_dir": "SFX/Gameplay",
    }

    # Without template_event -> fails closed with ambiguous_template
    with open_references(ref_sample) as refs:
        batch = Package(refs)
        manifest, report = prepare(batch, [guid(111)], base_cfg)
        assert not manifest["packages"]
        assert report["conflicts"][0]["code"] == "ambiguous_template"
        assert report["conflicts"][0]["field"] == "event"

    # With explicit template_event -> succeeds and instantiates cleanly
    with open_references(ref_sample) as refs:
        batch = Package(refs)
        manifest, report = prepare(batch, [guid(111)], {**base_cfg, "template_event": guid(210)})
        assert not report["conflicts"], report
        spec, = manifest["packages"]
        assert spec["template_event"] == guid(210)
        instantiate(batch, [spec["actor"]], manifest)
        batch.finish()
        assert batch.candidates
