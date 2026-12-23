# Audio workflows

The [CLI protocol](CLI_AGENT_PROTOCOL.md) explains the common request envelope. Run `tools describe <id>` to see the installed schema. Use a copy for write tests.

## Event to audio and back

For `event_audio_query`, submit up to 500 Event names or GUIDs, WAV names or paths, or asset names in a single request.

```json
{
  "behavior": {"backend": "wwu"},
  "tool_params": {
    "project_file": "D:/Audio/Example.wproj",
    "inputs": ["Play_Forest", "Forest_01.wav", "/Game/Audio/Play_Forest.Play_Forest"]
  }
}
```

Match each result to its input index. Asset names supply candidates. Verify ambiguous matches, unavailable curves, exclusions and truncation before drawing conclusions. Switch and random branches are possible playback paths.

## Measurements and Bank inspection

`check_loudness` defaults to RMS. Choose `loudness` for measured LUFS and sample peaks or `static` for additional gain estimates. Static estimates exclude dynamic mixing, effects and spatial attenuation. `render` captures local Wwise process audio and requires an explicit Play Event, playback confirmation and permission. The captured interval can include other sounds in that process.

`file_drop_detect` supports paged `bank_preview` and read-only `p4_where`. `p4_asset_diff` handles working-copy and revision comparisons. The native reader reports decoded fields where available. Unknown HIRC layouts retain structural and hash evidence. Verify the platform and Bank before interpreting a numeric ID.

## Reference packages

For saved `smart_reference_copy`, select one reference by GUID, inspect `scan` and `analyze`, then prepare a `wizard` request. Example parameters follow.

```json
{
  "behavior": {"backend": "wwu"},
  "target": {"mode": "ids", "ids": ["{11111111-1111-1111-1111-111111111111}"]},
  "tool_params": {
    "project_file": "D:/Audio/Example.wproj", "mode": "wizard",
    "name": "Forest", "event_policy": "per_group", "target_dir": "Ambience/Forest",
    "inputs": ["D:/Takes/Forest_01.wav", "D:/Takes/Forest_02.wav"]
  }
}
```

Replace the example identifiers, paths and names. To append to a manual Bank, use its GUID in `reuse_bank` and omit Bank destination options. Per-sound Events require matching Play evidence. Resolve template conflicts before writing. Actor, Event and Bank parents and nested units can be chosen separately.

For `generate`, export the wizard manifest, use its Actor GUIDs as targets and pass only `project_file`, `mode` and the absolute `manifest_file`. For `clone`, provide the existing Actor root, Event and Bank scopes and a name replacement. Each flow needs its own preview. Inspect all files, object and media changes and reuse decisions before binding the plan ID. Recheck the saved result after reopening the project.

## Offline builds

The saved-project reader supports 2017.1 schema 80. Other supported builds are 2018.1.11.6987, 2019.1.11.7296, 2019.2.15.7667, 2021.1.14.8108, 2022.1.18.8567, 2023.1.19.8928 2024.1.3.8749 and the newer builds in the [version matrix](../WATT_VERSION_MATRIX.md). Complete project migration in the matching editor before scanning. Individual operations can have stricter limits. Random templates from 2022.1 onward need an explicit output bus.
