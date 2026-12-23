from watt.tools.check_streaming.wwu_writer import patch_work_unit


def test_authoring_bytes_preserved_around_direct_sound_changes():
    prefix = b'\xef\xbb\xbf<?xml version="1.0" encoding="utf-8"?>\n<WwiseDocument>\n\t<ChildrenList>\n'
    prefix += b'\t\t<Sound Name="Same" ID="A">\n\t\t\t<!-- leave me -->\n'
    props = b'\t\t\t<PropertyList>\n'
    false_value = (b'\t\t\t\t<Property Name="IsStreamingEnabled" Type="bool">\n'
                   b'\t\t\t\t\t<ValueList>\n\t\t\t\t\t\t<Value>False</Value>\n'
                   b'\t\t\t\t\t</ValueList>\n\t\t\t\t</Property>\n')
    unrelated = b'\t\t\t\t<Property Name="Volume" Type="Real64" Value="0" />\n'
    close = b'\t\t\t</PropertyList>\n'
    nested = (b'\t\t\t<ChildrenList><Sound Name="Same" ID="B"><PropertyList/></Sound></ChildrenList>\n'
              b'\t\t</Sound>\n\t</ChildrenList>\n</WwiseDocument>\n')
    before = prefix + props + false_value + unrelated + close + nested
    latency = false_value.replace(b'IsStreamingEnabled', b'IsZeroLantency').replace(b'False', b'True')
    expected = prefix + props + false_value.replace(b'False', b'True') + latency + unrelated + close + nested
    for newline in (b'\n', b'\r\n'):
        assert patch_work_unit(before.replace(b'\n', newline), {'A': ['IsStreamingEnabled', 'IsZeroLatency']}) == (
            expected.replace(b'\n', newline))


def test_insertion_without_property_list_and_expansion_of_empty_list():
    for existing in ("", "      <PropertyList/>\n"):
        start = '<Root>\n  <ChildrenList>\n    <Sound Name="A &gt; B" ID="S">\n      <Comment>keep</Comment>\n'
        end = '      <ChildrenList/>\n    </Sound>\n  </ChildrenList>\n</Root>'
        expected = """      <PropertyList>
        <Property Name="IsZeroLantency" Type="bool">
          <ValueList>
            <Value>True</Value>
          </ValueList>
        </Property>
      </PropertyList>
"""
        assert patch_work_unit((start + existing + end).encode(), {'S': ['IsZeroLatency']}) == (
            start + expected + end).encode()
