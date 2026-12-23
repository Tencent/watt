"""Real dialog adapter and shell controls for multi-page fix and export."""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.webui.dialogs import WebDialogManager


WEBUI = Path(__file__).resolve().parents[1] / "webui"


def test_grouping_uses_real_filepaths_and_fills_missing_rows_in_verified_batches():
    client = Mock()
    def read(uri, args, options):
        assert uri.endswith("object.get") and options["return"] == ["id", "filePath"]
        return {"return": [{"id": key.lower(), "filePath": f"{key}/Main.wwu"}
                           for key in reversed(args["from"]["id"])]}
    client.call.side_effect = read
    runtime = SimpleNamespace(get_client=lambda: client, is_cancelled=lambda: False)
    items = [{"obj": {"id": f"A{i}"}} for i in range(201)]
    items.extend([SimpleNamespace(obj={"id": "A0"}),
                  {"obj": {"filePath": "Local/Main.wwu", "id": "B"}}])
    rows = WebDialogManager(runtime)._format_selectable_items(items, str, None)
    assert [len(call.args[1]["from"]["id"]) for call in client.call.call_args_list] == [200, 1]
    assert [r["work_unit"] for r in rows] == [f"A{i}/Main.wwu" for i in range(201)] + [
        "A0/Main.wwu", "Local/Main.wwu"]
    assert items[0] == {"obj": {"id": "A0"}}


@pytest.mark.parametrize("reply", [
    {"return": [{"id": "other", "filePath": "B.wwu"}]}, {"return": []},
    {"return": [{"id": "A", "filePath": "S.wav"}]},
    {"return": [{"id": "A", "filePath": "A.wwu"}], "error": "failed"},
])
def test_unconfirmed_wwu_paths_leave_rows_ungrouped(reply):
    client = Mock()
    client.call.return_value = reply
    runtime = SimpleNamespace(get_client=lambda: client, is_cancelled=lambda: False)
    rows = WebDialogManager(runtime)._format_selectable_items([{"obj": {"id": "A"}}], str, None)
    assert len(rows) == 1 and "work_unit" not in rows[0]


def test_report_only_export_keeps_the_full_preview_and_plain_choice():
    dialog = WebDialogManager(None)
    dialog._ask = Mock(return_value="export")
    choice = dialog.show_confirm_dialog(
        items=list(range(3007)), item_formatter=str, paged_report=True,
        buttons=[{"key": "export"}, {"key": "cancel"}],
    )
    payload = dialog._ask.call_args.args[0]
    assert choice == "export" and not payload.get("selectable") and payload["paged_report"]
    assert len(payload["items"]) == 3007 and payload["items"][-1]["label"] == "3006"


@pytest.mark.parametrize("choice", ["fix", "export"])
def test_full_preview_keeps_later_ids_and_available_wwu_metadata(choice):
    dialog = WebDialogManager(None)
    dialog._ask = Mock(return_value={"choice": choice, "selected_ids": ["v-1", "v-3006"]})
    items = [SimpleNamespace(id=f"v-{i}", obj={}) for i in range(3007)]
    items[1].obj["workUnit"] = {"filePath": "A/Main.wwu"}
    items[-1].work_unit = "B/Main.wwu"
    result = dialog.show_fix_or_export_dialog(
        items=items, selectable=True, item_id=lambda row: row.id, item_formatter=lambda row: row.id,
        item_disabled=lambda row: row.id == "v-500",
    )
    assert result == dialog._ask.return_value
    rows = dialog._ask.call_args.args[0]["items"]
    assert len(rows) == len(items) and rows[500]["disabled"]
    assert rows[1]["work_unit"] == "A/Main.wwu"
    assert rows[-1] == {"id": "v-3006", "label": "v-3006", "work_unit": "B/Main.wwu", "disabled": False}


@pytest.mark.parametrize("choice", ["fix", "export"])
@pytest.mark.parametrize("picked", [["601"], ["600"], ["599", "599"], [""], ["row-600"], [599], None])
def test_each_action_validates_all_ids_against_the_checked_preview(choice, picked):
    dialog = WebDialogManager(None)
    dialog._ask = Mock(return_value={"choice": choice, "selected_ids": picked})
    with pytest.raises(ValueError, match="valid checked rows"):
        dialog.show_fix_or_export_dialog(
            items=list(range(601)), selectable=True, item_id=str, item_disabled=lambda i: i == 600,
        )


@pytest.mark.parametrize("invalid", [None, True, " ", [], "0"])
def test_broken_or_ambiguous_id_across_pages_never_opens_approval(invalid):
    dialog = WebDialogManager(None)
    dialog._ask = Mock()
    with pytest.raises(ValueError, match="row ID"):
        dialog.show_fix_or_export_dialog(
            items=list(range(601)), selectable=True, item_id=lambda i: invalid if i == 600 else i,
            item_disabled=lambda i: i == 600,
        )
    dialog._ask.assert_not_called()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shell_pages_preserve_checks_skip_disabled_rows_and_limit_filtered_actions():
    source = (WEBUI / "static/shell.js").read_text(encoding="utf-8")
    strings = (WEBUI / "i18n/en.json").read_text(encoding="utf-8")
    other = json.loads((WEBUI / "i18n/zh.json").read_text(encoding="utf-8"))
    assert all(other.get(key) for key in json.loads(strings) if key.startswith("dialog_check_"))
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += "state.i18n = " + strings + ";\n"
    script += r"""
    const assert = require("node:assert/strict");
    function el(tag) {
      return {
        tag, children: [], value: "", classList: {toggle(){}, add(){}, remove(){}},
        appendChild(child) {this.children.push(child);},
        addEventListener(name, cb) {this[name] = cb;},
        setAttribute(name, value) {this[name] = value;},
        removeAttribute(name) {delete this[name];},
        getAttribute(name) {return this[name];},
        set innerHTML(html) {assert.equal(html, ""); this.children = [];}
      };
    }
    function all(node) {return [node, ...node.children.flatMap(all)];}
    const dom = {};
    $ = key => dom[key] || (dom[key] = el(key));
    $$ = (_, node) => all(node).filter(e => e["data-row-id"] != null);
    document.createElement = el;
    let answer;
    apiCall = (cmd, [id, reply]) => {assert.equal(cmd, "dialog_respond"); answer = reply;};
    const controls = () => all($("#dialog-items"));
    const find = name => controls().find(e => e.className === "dialog-check-" + name);
    const btn = key => controls().find(e => e.textContent === t("dialog_check_" + key));
    const boxes = () => $$("", $("#dialog-items"));
    const rows = Array.from({length:3007}, (_, i) => ({
      id: "v-" + i, label: i % 3 ? "One" : "Two", disabled: i % 11 === 0,
      work_unit: i % 2 ? "A/Main.wwu" : "B/Main.wwu"
    }));
    const buttons = [{key:"fix"}, {key:"export"}, {key:"cancel"}];
    showDialog({selectable:true, items: rows, buttons});
    const [fix, exp] = $("#dialog-actions").children;
    assert(fix.disabled && exp.disabled && boxes().length === 100);
    assert.equal(find("unit").textContent, "B/Main.wwu");
    assert.equal(find("count").textContent, "3007 rows · 2733 selectable · 274 skipped · 3007 matching");
    btn("page").click();
    assert(!fix.disabled && !exp.disabled && boxes().every(e => e.checked !== e.disabled));
    btn("next").click();
    assert(boxes().every(e => !e.checked));
    const added = boxes()[0];
    added.checked = true;
    added.change();
    btn("prev").click();
    assert(boxes().every(e => e.checked !== e.disabled));
    const search = controls().find(e => e.type === "text");
    search.value = "V-3005";
    search.input();
    assert.equal(boxes().length, 1);
    assert.equal(find("summary").textContent, "91 selected for fix or export, including 91 outside the filter");
    btn("matching").click();
    fix.click();
    assert.deepEqual(answer, {choice:"fix", selected_ids:["v-3005"]});
    showDialog({selectable:true, items:rows, buttons});
    btn("matching").click();
    assert(boxes().every(e => e.checked !== e.disabled));
    btn("none").click();
    assert($("#dialog-actions").children[0].disabled);
    const unit = controls().find(e => e.tag === "select");
    unit.value = "A/Main.wwu"; unit.selectedIndex = 2; unit.change();
    const query = controls().find(e => e.type === "text");
    query.value = "two"; query.input();
    btn("matching").click();
    $("#dialog-actions").children[1].click();
    const expected = rows.filter(r => !r.disabled && r.label === "Two" && r.work_unit === unit.value);
    assert(expected.length > 100);
    assert.deepEqual(answer, {choice:"export", selected_ids:expected.map(r => r.id)});
    showDialog({selectable:true, items:rows.slice(0, 8), buttons});
    assert(boxes().every(e => e.checked !== e.disabled));
    $("#dialog-actions").children[0].click();
    assert.deepEqual(answer.selected_ids, rows.slice(1, 8).map(row => row.id));
    showDialog({paged_report:true, items:rows, buttons:[{key:"export"},{key:"cancel"}]});
    assert.equal(boxes().length, 0);
    assert(btn("page").hidden && btn("none").hidden && find("summary").hidden);
    btn("next").click();
    const reportSearch = controls().find(e => e.type === "text");
    reportSearch.value = "V-3006";
    reportSearch.input();
    assert.equal(find("count").textContent, "1 matching · Export includes all 3007 rows");
    assert(!$("#dialog-actions").children[0].disabled);
    $("#dialog-actions").children[0].click();
    assert.equal(answer, "export");
    showDialog({items:["plain"], buttons});
    $("#dialog-actions").children[0].click();
    assert.equal(answer, "fix");
    })();
    """
    result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stderr
