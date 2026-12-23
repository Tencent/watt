"""Read and commit Sound comments through the existing multi-file transaction."""
from xml.etree import ElementTree as ET

import pytest

from watt.tools.add_note.tool import AddNoteTool
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid
from .test_wwu_sound_properties import run

disk = wwu_sound_properties_fixtures.disk
project = check_streaming_wwu_fixtures.project


@pytest.mark.parametrize("prefix", [True, False])
def test_native_comment_new_and_existing_notes(disk, prefix):
    _, file = disk
    tree = ET.parse(file)
    node = tree.find(f".//Sound[@ID='{guid(2)}']")
    old = ET.Element("Comment")
    old.text = "old & text"
    node.insert(0, old)
    tree.write(file, encoding="utf-8")
    before = file.read_bytes()
    value = "前缀 <&> ]]>\n第三行 "
    options = dict(ids=(1, 2), content=value, is_prefix=prefix)
    tool = AddNoteTool()
    preview = run(disk, tool, **options)
    assert preview.success and preview.can_fix and len(preview.items) == 2
    assert before == file.read_bytes()
    result = run(disk, tool, plan_id=preview.plan["plan_id"], **options)
    assert result.success and result.plan["verification"]["changes_verified"] == 2
    updated = ET.parse(file)
    assert updated.find(f".//Sound[@ID='{guid(1)}']")[0].text == value
    expected = value + old.text if prefix else old.text + value
    assert updated.find(f".//Sound[@ID='{guid(2)}']/Comment").text == expected
    assert b"&lt;&amp;&gt; ]]&gt;" in file.read_bytes()
    assert not run(disk, tool, **options).items


def test_stale_notes_plan_and_unknown_guids_block_all_writes(disk):
    _, file = disk
    tool = AddNoteTool()
    preview = run(disk, tool, ids=(1,), content="approved")
    before = file.read_bytes()
    result = run(disk, tool, ids=(1,), content="other", plan_id=preview.plan["plan_id"])
    assert not result.success and "stale" in result.message
    assert not run(disk, tool, ids=(1, 9090), content="ok").success
    assert not run(disk, tool, content="no\x01").success
    assert not run(disk, tool, content="no", include_descendants=True).success
    assert file.read_bytes() == before


def test_lossy_xml_or_duplicate_note_is_not_rewritten(disk):
    _, file = disk
    data = file.read_bytes()
    for raw in (b"<Comment>x<!--extra-->y</Comment>", b"<Comment>x</Comment><Comment>y</Comment>"):
        start = data.index(b">", data.index(b'ID="' + guid(1).encode() + b'"')) + 1
        source = data[:start] + raw + data[start:]
        file.write_bytes(source)
        preview = run(disk, AddNoteTool(), ids=(1,), content="new")
        if preview.success:
            assert not run(disk, AddNoteTool(), ids=(1,), content="new", plan_id=preview.plan["plan_id"]).success
        assert file.read_bytes() == source
