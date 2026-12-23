# -*- coding: utf-8 -*-
"""Tests for Wwise version mapping and detection."""

from watt.core.wapi.connection_manager import WapiConnectionManager
from watt.core.waapi_compat import Capability, get_default_registry
from watt.core.wwise_version import get_property_name, get_version_properties


def test_2017_authoring_returns_sound_short_ids():
    for build in ("2017.1.3.6377", "2017.1.9.6501"):
        assert get_default_registry().for_version(build).supports(Capability.RETURN_SHORT_ID)


def test_2025_and_2026_builds_are_supported_and_share_the_modern_mapping():
    from watt.core.waapi_compat import compat_report, parse_version

    for build in ("2025.1.13.9318", "2026.1.5.9357"):
        report = compat_report(build)
        version = report["version"]
        assert version["is_supported"] and not version["is_future"]
        assert version["profile"] == "2022"
        assert version["capability_year"] == version["year"] == int(build[:4])
        assert report["supported_years"][-1] == 2026
        assert report["capabilities"]["type_property_container"]
        assert get_property_name(build, "IsZeroLatency") == "IsZeroLatency"
    upcoming = parse_version("2027.1")
    assert upcoming.is_future and not upcoming.is_supported and upcoming.capability_year == 2026


def test_parse_version_maps_2019_to_2019():
    manager = WapiConnectionManager()

    assert manager.parse_version("2019") == ("2019", "2019")


def test_parse_version_maps_2020_and_2021_to_2019_profile():
    manager = WapiConnectionManager()

    assert manager.parse_version("2020") == ("2019", "2020")
    assert manager.parse_version("2021") == ("2019", "2021")


def test_parse_version_maps_2022_to_2022():
    manager = WapiConnectionManager()

    assert manager.parse_version("2022") == ("2022", "2022")


def test_2019_uses_dedicated_mapping():
    props_2019 = get_version_properties("2019")
    props_2017 = get_version_properties("2017")

    assert props_2019 is not props_2017
    assert get_property_name("2019", "IsZeroLatency") == "IsZeroLantency"
    assert get_property_name("2019", "3DSpatialization") == "3DSpatialization"


def test_2022_uses_documented_modern_property_names():
    assert get_property_name("2022", "IsZeroLatency") == "IsZeroLatency"
    assert get_property_name("2022", "originalFilePath") == "originalFilePath"


def test_year_dropdowns_list_released_majors_without_2020():
    import json
    import re
    from pathlib import Path

    from watt.config import DEFAULT_SETTINGS, RELEASED_WWISE_YEARS, SUPPORTED_WWISE_YEARS

    assert SUPPORTED_WWISE_YEARS == RELEASED_WWISE_YEARS
    assert SUPPORTED_WWISE_YEARS[-2:] == ("2025", "2026")
    assert "2020" not in SUPPORTED_WWISE_YEARS
    assert DEFAULT_SETTINGS["wwise_version"] == "2022"

    html = Path("webui/static/index.html").read_text(encoding="utf-8")
    blocks = re.findall(
        r'<select id="(?:pop|conn)-version"[^>]*>(.*?)</select>',
        html,
        flags=re.S,
    )
    assert len(blocks) == 2
    expected = tuple(reversed(RELEASED_WWISE_YEARS))
    for block in blocks:
        options = tuple(re.findall(r"<option(?: selected)?>(\d{4})</option>", block))
        assert options == expected
        assert "2020" not in options
        assert "<option selected>2022</option>" in block

    root = Path("i18n")
    for lang in ("zh", "en"):
        data = json.loads((root / lang / "connection.json").read_text(encoding="utf-8"))
        assert "wwise_version_2020" not in data
        labels = [data[f"wwise_version_{year}"] for year in RELEASED_WWISE_YEARS]
        assert labels == list(RELEASED_WWISE_YEARS)


def test_future_versions_use_2022_profile():
    assert get_property_name("2023", "3DSpatialization") == "3DSpatialization"
    assert get_property_name("2023", "originalFilePath") == "originalFilePath"


def test_2018_uses_modern_positioning_with_legacy_streaming_and_source_names():
    from watt.core.waapi_compat import resolve_property

    for version in ("2018", "v2018.1.11.6987", {"year": 2018}):
        assert resolve_property(version, "PositioningType", positioning_mode="modern") == "3DSpatialization"
        assert resolve_property(version, "IsZeroLatency") == "IsZeroLantency"
        assert resolve_property(version, "originalFilePath") == "sound:originalWavFilePath"
    for version in ("", "2017.1.9"):
        assert resolve_property(version, "PositioningType", positioning_mode="modern") is None
