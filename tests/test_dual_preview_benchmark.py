import pytest

from watt.scripts.benchmark_dual_preview import normalize, compare
from watt.tests.test_volume_waapi_readback import Faders


def test_real_volume_report_exposes_guid_and_old_value_without_dropping_correct_rows():
    faders = Faders(2)
    a, b = faders.levels
    faders.levels[b] = 0
    live = faders.run(False).plan
    coverage, changes = normalize(live, [a, b])
    assert coverage == {a: ("needs_fix", ""), b: ("correct", "")}
    assert changes == {(a, "Volume"): (-6, 0)}
    with pytest.raises(ValueError, match="Duplicate"):
        normalize({**live, "coverage": live["coverage"] * 2}, [a, b])
    with pytest.raises(ValueError, match="Missing"):
        normalize(live, [b])
    with pytest.raises(ValueError, match="duplicate"):
        normalize({**live, "changes": live["changes"] * 2}, [a, b])


def test_comparison_separates_skips_from_real_changes_and_boolean_flags():
    a, b = Faders(2).levels
    live = ({a: ("needs_fix", ""), b: ("correct", "")}, {(a, "Volume"): (-6, 0)})
    saved = ({a: ("needs_fix", ""), b: ("skipped", "unsupported")}, {(a, "Volume"): (-6.000001, 0)})
    result = compare(live, saved)
    assert result["comparable_changes"] == 1 and result["change_differences"] == 0
    assert result["skip_reasons"] == {"unsupported": 1}
    saved[1][a, "Volume"] = (-6, False)
    assert compare(live, saved)["change_differences"] == 1
