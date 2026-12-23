"""Guard byte-level promotions and narrow Action rewrites independently of disk I/O."""
import xml.etree.ElementTree as ET

import pytest

from watt.tools.unwrap_single_child.offline import (
    UnwrapError, rewrite_events, rewrite_work_unit, verify_candidate,
)


VOLUME = '<Property Name="Volume" Type="Real64"><ValueList><Value>-6</Value></ValueList></Property>'
PITCH = (
    '<Property Name="Pitch" Type="int32"><ModifierList><ModifierInfo><Modifier Name="" ID="{Mod}">'
    '<PropertyList><Property Name="Enabled" Type="bool" Value="True"/>'
    '<Property Name="Max" Type="Real64" Value="50"/></PropertyList>'
    '</Modifier></ModifierInfo></ModifierList></Property>'
)
CUSTOM = (
    '<Reference Name="Attenuation"><Custom CreatedFrom="{Source}">'
    '<Attenuation Name="Custom" ID="{A}" ShortID="12"><PropertyList>'
    '<Property Name="RadiusMax" Type="Real64" Value="3000"/>'
    '</PropertyList><CurveUsageInfoList/></Attenuation></Custom></Reference>'
)
POSITION = '<PositioningInfo><Position Name="" ID="{Pos}"/></PositioningInfo>'
COMMENT = '<Comment>第一行 &amp; &lt;文字&gt;\n\t\t原样保留\n\t\t</Comment>'
NAME = r'abc\1 &amp; &quot;中文&quot;'


def _actor(*, parent="", local="", position="", newline="\n"):
    body = f"""<AudioObjects>
<WorkUnit ID="{{WU}}" Name="Music">
    <ChildrenList>
        <!-- untouched -->
        <RandomSequenceContainer Name="{NAME}" ID="{{Old}}" ShortID="1">
            {parent}
            <ChildrenList>
                <Sound Name='original' ID="{{Sound}}" ShortID="2">
                    {local}
                    <ChildrenList>
                        <AudioFileSource Name="a" ID="{{Source}}">
                            <Language>SFX</Language>
                            <AudioFile>a.wav</AudioFile>
                        </AudioFileSource>
                    </ChildrenList>
                    <ActiveSourceList>
                        <ActiveSource Name="a" ID="{{Source}}" Platform="Linked"/>
                    </ActiveSourceList>
                </Sound>
            </ChildrenList>
            {position}
        </RandomSequenceContainer>
        <Sound Name="untouched" ID="{{other}}" />
    </ChildrenList>
</WorkUnit>
</AudioObjects>"""
    return body.replace("    ", "\t").replace("\n", newline).encode("utf-8-sig")


def _ref(name, guid):
    return f'<Reference Name="{name}"><ObjectRef Name="ref" ID="{guid}" WorkUnitID="{{WU}}"/></Reference>'


@pytest.mark.parametrize("newline,rename", [("\n", False), ("\r\n", True)])
@pytest.mark.parametrize("override", ["", '<Property Name="OverridePositioning" Type="bool" Value="True"/>'])
def test_preserves_randomizers_position_custom_references_and_source_text(newline, rename, override):
    parent = f"<PropertyList>{override}{PITCH}{VOLUME}</PropertyList><ReferenceList>{CUSTOM}</ReferenceList>"
    data = _actor(parent=parent, local=COMMENT, position=POSITION, newline=newline)
    output, plans, skipped = rewrite_work_unit(data, ["{OLD}"], rename)
    assert not skipped and len(plans) == 1
    assert plans[0].reference_names == ["Attenuation"]
    assert output.startswith(data.split(b"<RandomSequenceContainer")[0] + b"<Sound")
    assert output.endswith(data.split(b"</RandomSequenceContainer>")[1])
    assert output.count(b"\r\n") == (output.count(b"\n") if newline == "\r\n" else 0)
    assert COMMENT.replace("\n", newline).encode() in output
    for raw in (PITCH, VOLUME, CUSTOM, POSITION):
        assert output.count(raw.encode()) == 1
    sound = ET.fromstring(output).find(".//Sound")
    assert sound.attrib == {"Name": r'abc\1 & "中文"' if rename else "original", "ID": "{Sound}", "ShortID": "2"}
    assert [e.tag for e in sound] == ["Comment", "PropertyList", "ReferenceList", "ChildrenList",
                                    "PositioningInfo", "ActiveSourceList"]
    assert sound.find("ChildrenList/AudioFileSource").get("ID") == sound.find("ActiveSourceList/ActiveSource").get("ID")
    assert sound.findtext("ChildrenList/AudioFileSource/AudioFile") == "a.wav"


@pytest.mark.parametrize("override,expected", [("True", "{bus}"), ("False", "{local}")])
def test_active_override_replaces_inert_reference_and_reports_the_choice(override, expected):
    parent = (
        COMMENT + f'<PropertyList><Property Name="OverrideOutput" Type="bool" Value="{override}"/></PropertyList>'
        f'<ReferenceList>{_ref("OutputBus", "{bus}")}</ReferenceList>'
    )
    output, plans, skipped = rewrite_work_unit(
        _actor(parent=parent, local=f'<ReferenceList>{_ref("OutputBus", "{local}")}</ReferenceList>'),
        ["{Old}"], False,
    )
    assert not skipped and plans[0].dropped and COMMENT.encode() in output
    assert ET.fromstring(output).find(".//Reference/ObjectRef").get("ID") == expected


@pytest.mark.parametrize("parent,local", [
    ("<Unknown/>", ""), ("<!--discarded-->", ""), ("<PropertyList/><PropertyList/>", ""),
    (f"<PropertyList>{VOLUME}{VOLUME}</PropertyList>", ""), (COMMENT, COMMENT),
    ('<PropertyList><Property Name="PlayMechanismLoop" Value="True"/></PropertyList>', ""),
    ('<PropertyList><Property Name="OverrideOutput" Value="bad"/></PropertyList>', ""),
    ('<PropertyList><Property Name="OverrideOutput" Value="True"/></PropertyList>',
     f'<ReferenceList>{_ref("OutputBus", "{child}")}</ReferenceList>'),
    ("<PropertyList>" + VOLUME.replace("<Value>", '<Value Platform="Android">') + "</PropertyList>", ""),
    ('<PropertyList><Property Name="Pitch" Value="1"><RTPCList/></Property></PropertyList>', ""),
    ('<PropertyList><Property Name="Pitch" Value="NaN"/></PropertyList>', ""),
    ('<PropertyList><Property Name="Pitch"><ModifierList/></Property></PropertyList>', ""),
    ('<PropertyList><Property Name="Other" Value="3"/></PropertyList>', ""),
    ('<ReferenceList><Reference Name="Attenuation"><Other/></Reference></ReferenceList>', ""),
    (f'<ReferenceList>{CUSTOM}</ReferenceList>', f'<ReferenceList>{CUSTOM}</ReferenceList>'),
    ("", "<StateInfo/>"), ("", "<PropertyList/>"), ("", POSITION), ("", "<Unknown/>"),
    ("", f'<ReferenceList>{_ref("OutputBus", "1")}{_ref("OutputBus", "2")}</ReferenceList>'),
])
def test_unsupported_or_conflicting_settings_leave_the_entire_unit_unchanged(parent, local):
    data = _actor(parent=parent, local=local)
    output, plans, skipped = rewrite_work_unit(data, ["{Old}"], True)
    assert output == data and plans == [] and len(skipped) == 1 and skipped[0]["reason"]


def test_invalid_child_layout_and_duplicate_container_cannot_produce_a_patch():
    data = _actor()
    for invalid in (data.replace(b"Linked", b"Android"),
                    data.replace(b'ID="{Source}" Platform', b'ID="{Unknown}" Platform'),
                    data.replace(b"</Sound>", b"</Sound><Sound/>")):
        output, plans, skipped = rewrite_work_unit(invalid, ["{Old}"], False)
        assert output == invalid and not plans and skipped
    invalid = data.replace(b"</WorkUnit>", b'<RandomSequenceContainer ID="{OLD}"/></WorkUnit>')
    with pytest.raises(UnwrapError, match="duplicate_container"):
        rewrite_work_unit(invalid, ["{Old}"], False)
    with pytest.raises(UnwrapError, match="doctype"):
        rewrite_work_unit(b'<!DOCTYPE x><x/>', ["{Old}"], True)


@pytest.mark.parametrize("old,new", [(b"50", b"51"), (b"a.wav", b"b.wav"), (b"3000", b"4000")])
def test_verification_checks_subtree_values_not_just_names(old, new):
    parent = f"<PropertyList>{PITCH}</PropertyList><ReferenceList>{CUSTOM}</ReferenceList>"
    data = _actor(parent=parent)
    output, plans, _ = rewrite_work_unit(data, ["{Old}"], True)
    with pytest.raises(UnwrapError, match="changed_"):
        verify_candidate(data, output.replace(old, new), plans)


OBJECT = b"""<ObjectRef WorkUnitID='{WU}' Name = 'abc' ID = "{Old}" />"""
TARGET = b'<Reference Name="Target">' + OBJECT + b'</Reference>'
ACTION = b'<Action ID="x"><ReferenceList>' + TARGET + b'</ReferenceList></Action>'
EVENT = b'<Event ID="y"><ChildrenList>' + ACTION + b'</ChildrenList></Event>'
MAPPING = {"{OLD}": ("{Sound}", r'abc\1 & "中文"')}


def test_only_exact_action_target_is_changed_and_work_unit_attribute_is_untouched():
    elsewhere = (OBJECT + TARGET + ACTION + EVENT.replace(b"ChildrenList", b"Other")
                 + EVENT.replace(b"ReferenceList", b"Other") + EVENT.replace(b"Target", b"Bus")
                 + EVENT.replace(OBJECT, b"<Other>" + OBJECT + b"</Other>"))
    data = b"<Events>" + elsewhere + EVENT + b"</Events>"
    output, count = rewrite_events(data, MAPPING)
    assert count == 1 and output.startswith(b"<Events>" + elsewhere)
    assert output.count(b"WorkUnitID='{WU}'") == data.count(b"WorkUnitID='{WU}'")
    edited = ET.fromstring(output)[-1].find(".//ObjectRef")
    assert edited.attrib == {"Name": MAPPING["{OLD}"][1], "ID": "{Sound}", "WorkUnitID": "{WU}"}
    assert rewrite_events(output, MAPPING) == (output, 0)


def test_duplicate_or_partial_action_targets_cannot_be_reported_as_changed():
    for invalid in (EVENT.replace(TARGET, TARGET * 2), EVENT.replace(OBJECT, OBJECT * 2),
                    EVENT.replace(b" Name = 'abc'", b"")):
        with pytest.raises(UnwrapError):
            rewrite_events(invalid, MAPPING)
