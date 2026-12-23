"""Version-specific positioning rules and object-bound WAAPI verification."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.core.waapi_compat.procedures import adapt_call
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.webui.page_adapter import apply_params_to_tool


class Positions:
    def __init__(self, positions=(0,), overrides=None, version="2019.2"):
        self.tool = CheckPositioningTool()
        self.tool._context = SimpleNamespace(wwise_version=version, translator=None,
                                             get_property_name=lambda name: name)
        self.context = SimpleNamespace(permission_policy=Mock())
        self.field = "PositioningType" if version.startswith("2017") else "3DSpatialization"
        self.objects = [{"id": f"{{A0000000-0000-0000-0000-{i:012d}}}", "name": f"fx{i}_3D",
                         "type": "Sound"} for i in range(len(positions))]
        self.values = {o["id"]: {"@OverridePositioning": overrides[i] if overrides else False,
                                 "@" + self.field: positions[i]} for i, o in enumerate(self.objects)}
        self.tool._resolve_target_objects = Mock(return_value=self.objects)
        self.tool.safe_call_waapi = self.read
        self.tool.call_waapi = self.write
        self.tool.begin_undo_group = Mock()
        self.tool.log = self.tool.update_progress = Mock()
        self.reads = []
        self.writes = []

    def read(self, uri, args):
        assert uri.endswith("object.get")
        if "transform" in args:
            return {"return": []}
        wire = adapt_call(self.tool._context.wwise_version, uri, args)
        assert wire.args["options"]["return"] == ["id", "@OverridePositioning", "@" + self.field]
        ids = args["from"]["id"]
        self.reads.append(ids)
        return {"return": [{"id": key.strip("{}").lower(), **self.values[key]} for key in reversed(ids)]}

    def write(self, uri, args):
        assert uri.endswith("setProperty")
        args = adapt_call(self.tool._context.wwise_version, uri, args).args
        key, field, value = args["object"], args["property"], args["value"]
        self.writes.append((key, field, value))
        self.values[key]["@" + field] = value
        return {}

    def run(self, expected="3D", *, apply=True, check_override=True, **behavior):
        return self.tool.run({
            "target": {"mode": "ids", "ids": list(self.values)},
            "tool_params": {"match": "_3D", "expected": expected, "check_override": check_override},
            "behavior": {"apply_fix": apply, **behavior},
        }, self.context)


@pytest.mark.parametrize("version,rule,start,target", [
    ("2017.1", "3D", 0, 1),
    ("2017.2", "2D", 1, 0),
    ("2018.1.11", "3D_ORIENTATION", 0, 2),
    ("2019.2", "3D", 2, 1),
    ("2022.1", "3D_POSITION", 2, 1),
    ("2023.1", "3D_ORIENTATION", 1, 2),
    ("2019.1", "3D_ANY", 0, 1),
    ("2024.1", "3D_ANY", 2, 2),  # only the override needs enabling
    ("2022.1", "2D", 2, 0),
])
def test_wire_fields_verified_per_version(version, rule, start, target):
    p = Positions((start,), version=version)
    key, = p.values
    preview = p.run(rule, apply=False)
    assert preview.success and preview.can_fix and not p.writes
    assert preview.items[0]["target"] == target
    assert preview.headers[-2:] == [p.field, "Target"]
    result = p.run(rule)
    assert result.success and not result.can_fix
    assert p.writes == [(key, "OverridePositioning", True), (key, p.field, target)]
    assert result.plan["verification"]["verified"] == 1
    assert result.plan["verification"]["changes_verified"] == 2
    assert len(result.row_func(result.items[0])) == len(result.headers)
    assert result.row_func(result.items[0])[-2] == f"OverridePositioning=True, {p.field}={target}"
    assert not p.run(rule, apply=False).items


@pytest.mark.parametrize("label", ["2d", "3d", "3d_position", "3d_orientation", "3d_any"])
def test_gui_localized_labels_keep_their_rules(label):
    p = Positions()
    p.tool._context.translator = lambda key, *args: "翻译-" + key
    apply_params_to_tool(p.tool, {"pos": label, "content": "_3D"})
    assert p.tool.build_params_from_gui()["tool_params"]["expected"] == label.upper()


def test_any_accepts_both_kinds_of_3d_and_preserves_orientation():
    p = Positions((1, 2, 0, 2), (True, True, False, False))
    a, b, c, d = p.values
    assert [r["obj"]["id"] for r in p.run("3D_ANY", apply=False, check_override=False).items] == [c]
    result = p.run("3D_ANY")
    assert result.success
    assert [r["obj"]["id"] for r in result.items] == [c, d]
    assert [r["target"] for r in result.items] == [1, 2]
    assert p.reads[-1] == [c, d]
    assert all(key not in (a, b) for key, _, _ in p.writes)


@pytest.mark.parametrize("rule", ["3D_POSITION", "3D_ORIENTATION", "3D_ANY"])
def test_modern_rules_cannot_silently_downgrade_old_projects(tmp_path, rule):
    p = Positions(version="2017.1")
    result = p.run(rule)
    assert not result.success and "2018" in result.message
    p.context.permission_policy.require_write.assert_not_called()
    p.tool._resolve_target_objects.assert_not_called()
    project = tmp_path / "demo.wproj"
    project.touch()
    ok, error = p.tool.validate_params({
        "target": {"mode": "ids", "ids": list(p.values)}, "behavior": {"backend": "wwu"},
        "tool_params": {"project_file": str(project), "match": "_3D", "expected": rule},
    })
    assert not ok and "WWU" in error and "expected" in error


@pytest.mark.parametrize("bad", ["abc", [], ["x"], None])
def test_positioning_never_interprets_unsupported_selection_as_full_fix(bad):
    p = Positions()
    result = p.run(selected_ids=bad)
    assert not result.success and "selected_ids" in result.message
    p.context.permission_policy.require_write.assert_not_called()
    assert not p.writes


@pytest.mark.parametrize("field,value", [
    ("@OverridePositioning", None), ("@OverridePositioning", 2), ("@OverridePositioning", 1.0),
    ("@3DSpatialization", False), ("@3DSpatialization", "0"), ("@3DSpatialization", 3),
])
def test_incomplete_or_invalid_positioning_blocks_all_writes(field, value):
    p = Positions((0, 0))
    item = p.values[p.objects[-1]["id"]]
    if value is None:
        item.pop(field)
    else:
        item[field] = value
    result = p.run()
    assert not result.success and not result.can_fix and field[1:] in result.message
    assert not p.writes


def test_silent_noop_missing_readback_and_partial_failure_are_counted_once():
    p = Positions((0, 0, 0, 0, 0))
    a, b, c, d, e = p.values

    def write(uri, args):
        key = args["object"]
        if key == b and args["property"] == "OverridePositioning":
            return {}
        if key == c and args["property"] == p.field:
            return {"error": "denied"}
        if key == d:
            assert args["property"] == "OverridePositioning"
            raise RuntimeError("blocked")
        return p.write(uri, args)

    def read(uri, args):
        result = p.read(uri, args)
        if p.writes:
            result["return"][0].pop("@" + p.field)
        return result

    p.tool.call_waapi, p.tool.safe_call_waapi = write, read
    result = p.run()
    assert not result.success and not result.can_fix
    assert p.reads[-1] == [a, b, c, d, e]
    report = result.plan["verification"]
    assert [report[k] for k in ("verified", "failed", "unverified", "cancelled")] == [1, 3, 1, 0]
    assert report["changes_verified"] == 5
    details = report["details"]
    assert [d["status"] for d in details] == [
        "verified", "verified", "failed", "verified", "verified", "failed",
        "failed", "failed", "verified", "unverified",
    ]
    assert details[2]["reason"] == "readback_mismatch" and details[2]["actual_value"] is False
    assert "denied" in details[5]["write_error"] and details[5]["reason"] == "readback_mismatch"
    assert "blocked" in details[6]["write_error"] and details[6]["actual_value"] is False
    assert details[7]["reason"] == "prior_write_failed"
    assert "missing_property" in details[9]["reason"]


@pytest.mark.parametrize("can_verify", [True, False])
def test_lost_override_reply_never_authorizes_dependent_position_write(can_verify):
    p = Positions((0,), version="2017.1")
    guid, = p.values

    def write(uri, args):
        p.write(uri, args)
        raise TimeoutError("lost override reply")

    def read(uri, args):
        if not p.writes:
            return p.read(uri, args)
        assert args["options"]["return"] == ["id", "@OverridePositioning"]
        return {"return": [{"id": guid, "@OverridePositioning": True}]} if can_verify else None

    p.tool.call_waapi, p.tool.safe_call_waapi = write, read
    result = p.run()
    assert not result.success and p.writes == [(guid, "OverridePositioning", True)]
    report = result.plan["verification"]
    assert report["failed" if can_verify else "unverified"] == 1
    assert report["changes_verified"] == int(can_verify)
    override, position = report["details"]
    assert "lost override reply" in override["write_error"]
    assert override["status"] == ("verified" if can_verify else "unverified")
    assert position["reason"] == "prior_write_failed" and position["actual_value"] is None


def test_batched_by_guid_and_cancel_between_the_two_writes():
    p = Positions([0] * 205)
    p.tool.is_cancelled = lambda: len(p.writes) == 401
    result = p.run()
    assert not result.success and len(p.writes) == 401
    assert [len(batch) for batch in p.reads] == [200, 5, 200]
    report = result.plan["verification"]
    assert report["verified"] == 200 and report["changes_verified"] == 400
    assert report["unverified"] == 1 and report["cancelled"] == 4 and report["failed"] == 0
    assert [r["status"] for r in result.items[200]["verification"]] == ["unverified", "cancelled"]
    p.tool.begin_undo_group.return_value.end_group.assert_called_once()


def test_bad_target_or_descendants_cannot_report_an_empty_success():
    p = Positions()
    p.tool._resolve_target_objects.return_value = []
    assert not p.run().success
    p.tool._resolve_target_objects.return_value = [dict(row, type="ActorMixer") for row in p.objects]
    p.tool.safe_call_waapi = Mock(return_value=None)
    result = p.run()
    assert not result.success and "descendants" in result.message and not p.writes
