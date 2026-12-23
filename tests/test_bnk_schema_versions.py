"""Version boundaries for Wwise property, RTPC and attenuation IDs."""

import pytest

from watt.core.bnk_unpack.schema import (
    AUX_BITS,
    action_type_table,
    attenuation_slot_names,
    format_bitflags,
    format_plugin_id,
    layout_version,
    prop_name,
    rtpc_param_table,
    state_prop_name,
)


def test_layout_version_strips_only_the_custom_engine_marker():
    assert layout_version(125) == 125
    assert layout_version(0x8000007D) == 125
    assert layout_version(0x8001007D) == 0x8001007D


@pytest.mark.parametrize("version", [172, 176])
def test_high_shelf_properties_shift_only_the_intervening_ids(version):
    expected = {
        0x0F: "OutputBusLPF",
        0x10: "OutputBusHSF",
        0x11: "UserAuxSendLPF0",
        0x1A: "GameAuxSendHPF",
        0x1B: "GameAuxSendHSF",
        0x1C: "ReflectionBusVolume",
        0x1E: "HDRBusRatio",
        0x23: "PlaybackSpeed",
        0x2B: "Positioning_CenterPercent",
        0x33: "BypassAllFX",
        0x34: "Available_0",
        0x35: "MaxNumInstances",
        0x38: "AttenuationDistanceScaling",
    }
    for pid, label in expected.items():
        assert prop_name(pid, version) == rtpc_param_table(version)[pid] == state_prop_name(pid, version) == label
    assert prop_name(0x39, version) == "PriorityDistanceOffset"
    assert 0x39 not in rtpc_param_table(version)
    assert prop_name(0x4B, version) == "AttenuationID"


@pytest.mark.parametrize("version", [150, 152, 154])
def test_before_high_shelf_filters(version):
    assert prop_name(0x10, version) == "UserAuxSendLPF0"
    assert rtpc_param_table(version)[0x21] == "PlaybackSpeed"
    assert state_prop_name(0x29, version) == "Positioning_CenterPercent"
    assert prop_name(0x2B, version) == "Positioning_EnableAttenuation"


@pytest.mark.parametrize("version", [150, 154, 172, 176])
def test_modulator_rtpc_targets_use_modulator_property_numbers_from_v150(version):
    old = rtpc_param_table(145, modulator=True)
    new = rtpc_param_table(version, modulator=True)
    assert new[2] == old[0] == "ModulatorLfoDepth"
    assert new[10] == old[8] == "ModulatorEnvelopeAttackTime"
    assert new[19] == old[14] == "ModulatorTimePlaybackSpeed"
    assert new[20] == old[15] == "ModulatorTimeInitialDelay"
    assert not {0, 1, 16, 17, 18}.intersection(new)


@pytest.mark.parametrize("version,count", [(62, 5), (63, 4), (72, 4), (73, 5), (89, 5)])
def test_legacy_attenuation_slots_keep_raw_values(version, count):
    assert attenuation_slot_names(version) == ("",) * count


def test_attenuation_slots_follow_the_serialized_curve_order():
    assert len(attenuation_slot_names(90)) == len(attenuation_slot_names(141)) == 7
    old = attenuation_slot_names(145)
    assert len(old) == 19
    assert old == attenuation_slot_names(154)
    assert old[7::3] == ("ObstructionVolume", "OcclusionVolume", "DiffractionVolume", "TransmissionVolume")
    new = attenuation_slot_names(172)
    assert len(new) == 24
    assert new == attenuation_slot_names(176)
    assert new[5:8] == ("HighShelf", "Spread", "Focus")
    assert new[11::4] == ("ObstructionHSF", "OcclusionHSF", "DiffractionHSF", "TransmissionHSF")


def test_versioned_action_and_aux_flags():
    assert 0x0D05 not in action_type_table(150)
    assert action_type_table(172)[0x0D05] == "ResetBusVolume_ALL_O"
    assert format_bitflags(3, AUX_BITS) == "3 | 0x03 [bOverrideGameAuxSends, bUseGameAuxSends]"


def test_memory_dump_has_a_distinct_codec_id():
    assert "[OPUS_WEM / Codec]" in format_plugin_id(0x00140001)
    assert "[MEMORYMGR_DUMP / Codec]" in format_plugin_id(0x00150001)
