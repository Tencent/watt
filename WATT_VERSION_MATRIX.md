# Wwise compatibility and verification

WATT Community v0.5 uses the saved project header to select the appropriate layout. These builds were checked with Sound properties and `tools compose`. Tool and object restrictions still apply.

| Wwise Authoring | WWU schema | Position property | Zero Latency property |
| --- | ---: | --- | --- |
| 2017.1.3.6377 | 80 | PositioningType | IsZeroLantency |
| 2017.1.9.6501 | 80 | PositioningType | IsZeroLantency |
| 2018.1.11.6987 | 89 | 3DSpatialization | IsZeroLantency |
| 2019.1.11.7296 | 94 | 3DSpatialization | IsZeroLantency |
| 2019.2.15.7667 | 97 | 3DSpatialization | IsZeroLantency |
| 2021.1.14.8108 | 103 | 3DSpatialization | IsZeroLantency |
| 2022.1.18.8567 | 110 | 3DSpatialization | IsZeroLatency |
| 2023.1.19.8928 | 119 | 3DSpatialization | IsZeroLatency |
| 2024.1.3.8749 | 123 | 3DSpatialization | IsZeroLatency |
| 2025.1.13.9318 | 133 | 3DSpatialization | IsZeroLatency |
| 2026.1.5.9357 | 139 | 3DSpatialization | IsZeroLatency |

Wwise 2017.1 uses schema 80. Later builds must match the [version, build and schema](tools/wwu_profiles.py). From 2025, the saved hierarchy uses `Containers` and `Busses`. The corrected spelling of Zero Latency starts with 2022.1. Let WATT map the property for the target version.

Save the project in the matching editor and finish any conversion before using the offline backend. Work on copies. Confirm the current action with `WATT tools describe <id>` before authorizing a change.

## Reproduce the checks

Run these commands from a disposable checkout using the virtual environment in [README](README.md). Use local Wwise installations and WebView2. Set `WATT_E2E_EXE` to the actual installed or extracted executable. Live Authoring checks need a disposable project copy. Close other sessions first.

```powershell
python -B -X utf8 -m pytest -q tests
$env:WATT_E2E_EXE = "$env:LOCALAPPDATA\Programs\WATT Community\WATT.exe"
python -B -X utf8 -m pytest -q tests/e2e -m e2e
```

Optional SDK documentation checks require local HTML files, which are excluded from this repository.
