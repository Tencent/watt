"""The historical missing-name heuristic must never suppress a true delivery problem."""
import hashlib

import pytest

from watt.tools.media_gaps import explain_media_gaps, inventory_media, verify_mirror_banks


def test_mirror_requires_a_real_identical_bank(tmp_path):
    for platform in ("Mirror", "Original"):
        (tmp_path / platform).mkdir()
    source = tmp_path / "Original/Game.bnk"
    copy = tmp_path / "Mirror/Game.bnk"
    args = (tmp_path, "Game.bnk", ["Original"], {"Mirror": "Original"})
    assert not verify_mirror_banks(*args)["Mirror"]["verified"]
    source.write_bytes(b"Bank")
    copy.write_bytes(b"bank")
    assert not verify_mirror_banks(*args)["Mirror"]["verified"]
    copy.write_bytes(source.read_bytes())
    assert verify_mirror_banks(*args)["Mirror"]["verified"]


def _media(key, source="A", **overrides):
    data = dict(id=key, source_guid=source, source_name="Wind", language="SFX", status="matched",
                storage="prefetch", source_path="SFX/Wind.wem", streamed=True, evidence="platform",
                prefetch_size=4, didx_sha256=hashlib.sha256(b"ABCD").hexdigest())
    return {**data, **overrides}


def _plan(platform, *items):
    return dict(platform=platform, project_file="Project.wproj", bank_guid="Bank", bank_id=1,
                bank_language="SFX", evidence_scope="bank_and_manifest", coverage=list(items))


@pytest.fixture
def plans():
    return {"Windows": _plan("Windows", _media(10)), "iOS": _plan("iOS", _media(20))}


def _requests(*platforms):
    return [dict(platform=p, wem_id="10") for p in platforms]


def test_require_explicit_mirror_and_never_explain_target_ids(plans):
    requests = _requests("Windows", "iOS", "Mirror", "iOS")
    result = explain_media_gaps(requests, plans)
    assert [r["mapping_status"] for r in result] == ["review", "platform_variant", "unresolved", "platform_variant"]
    assert result[1]["expected_id"] == 20 and result[1]["presence"] == "unverified"
    result = explain_media_gaps(requests, plans, mirrors={"Mirror": "iOS"})
    assert result[2]["mapping_status"] == "mirror_variant" and result[2]["manifest_platform"] == "iOS"


@pytest.mark.parametrize("case", ["origin", "target", "conflict", "language", "storage", "same_id"])
def test_ambiguous_sources_do_not_explain_warnings(plans, case):
    if case == "origin":
        plans["Mac"] = _plan("Mac", _media(10, "B"))
    if case == "target":
        plans["iOS"]["coverage"].append(_media(30))
    if case == "conflict":
        plans["Windows"]["coverage"][0]["status"] = "conflict"
    if case == "language":
        plans["Windows"]["coverage"][0]["language"] = "English"
    if case == "storage":
        plans["iOS"]["coverage"][0]["storage"] = "embedded"
    if case == "same_id":
        plans["iOS"]["coverage"].append(_media(10))
    result, = explain_media_gaps(_requests("iOS"), plans)
    assert result["mapping_status"] in {"review", "unresolved", "ambiguous"}


@pytest.mark.parametrize("field", ["project_file", "bank_guid", "bank_language", "evidence_scope", "platform"])
def test_mismatched_bank_is_not_comparable(plans, field):
    plans["Windows"][field] = "Other"
    with pytest.raises(ValueError):
        explain_media_gaps(_requests("iOS"), plans)


def test_disk_and_bank_are_independent_of_name_resolution(plans, tmp_path):
    cache = tmp_path / "cache"
    f = cache / "iOS/SFX/Wind.wem"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"ABCDE")
    baseline = tmp_path / "Base/20.wem"
    baseline.parent.mkdir()
    baseline.write_bytes(f.read_bytes())
    assert inventory_media(plans, tmp_path)[1]["presence"] == "missing_or_empty"
    options = {"dedup": {"iOS": "Base"}}
    assert inventory_media(plans, tmp_path, **options)[1]["presence"] == "baseline_unverified"
    rows = inventory_media(plans, tmp_path, cache_root=cache, **options)
    assert rows[1]["presence"] == "dedup_verified" and rows[1]["prefetch_check"] == "matched"
    assert rows[0]["presence"] == "missing_or_empty"  # not in the warning CSV
    local = tmp_path / "iOS/20.wem"
    local.parent.mkdir()
    local.write_bytes(b"ZZZZE")
    rows = inventory_media(plans, tmp_path, cache_root=cache, **options)
    assert rows[1]["presence"] == "content_mismatch" and rows[1]["prefetch_check"] == "mismatch"
    assert rows[1]["cache_prefix_sha256"] == rows[1]["didx_sha256"]
    assert rows[1]["baseline_check"] == "matches_cache_and_prefix" and rows[1]["file"] == str(local)
    assert rows[1]["baseline_sha256"] == rows[1]["cache_sha256"] and rows[1]["baseline_file"] == str(baseline)
    warning, = explain_media_gaps(_requests("iOS"), plans, inventory=rows)
    assert warning["mapping_status"] == "platform_variant" and warning["presence"] == "content_mismatch"
    assert not warning["verified"] and warning["reason"] == "content_mismatch"
    plans["iOS"]["coverage"][0]["didx_sha256"] = "wrong"
    assert inventory_media(plans, tmp_path, cache_root=cache, **options)[1]["baseline_check"] == "bank_prefix_mismatch"
    plans["iOS"]["coverage"][0].update(storage="streamed", prefetch_size=0, didx_sha256="")
    assert inventory_media(plans, tmp_path, cache_root=cache, **options)[1]["baseline_check"] == "matches_cache"
    baseline.write_bytes(b"other")
    assert inventory_media(plans, tmp_path, cache_root=cache, **options)[1]["baseline_check"] == "content_mismatch"
    plans["iOS"]["coverage"][0]["source_path"] = "../outside.wem"
    with pytest.raises(ValueError, match="path component"):
        inventory_media(plans, tmp_path, cache_root=cache)


def test_delivery_cannot_verify_itself(plans, tmp_path):
    media = plans["iOS"]["coverage"][0]
    media.update(source_path="20.wem", storage="streamed", prefetch_size=0, didx_sha256="")
    file = tmp_path / "iOS/20.wem"
    file.parent.mkdir()
    file.write_bytes(b"arbitrary")
    inventory = inventory_media(plans, tmp_path, cache_root=tmp_path)
    assert inventory[1]["presence"] == "same_file_unverified"


def test_warning_requires_evidence_from_same_platform_language_and_source(plans):
    evidence = dict(platform="iOS", manifest_platform="iOS", source_guid="A", expected_id=20,
                    language="SFX", presence="direct_verified")
    for edits in ({"language": "French"}, {"manifest_platform": "Windows"}, {"source_guid": "B"}, {}):
        row, = explain_media_gaps(_requests("iOS"), plans, inventory=[{**evidence, **edits}])
        assert row["verified"] == (not edits)


def test_replay_counts_warnings_and_distinct_verified_targets_separately(plans, tmp_path, monkeypatch):
    import csv
    from contextlib import nullcontext
    from types import SimpleNamespace
    from watt.scripts import replay_media_gaps as script

    cache = tmp_path / "cache"
    for path in (cache / "iOS/SFX/Wind.wem", tmp_path / "iOS/20.wem"):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"ABCDE")
    session = SimpleNamespace(map_bank_media=lambda _, p, **kw: dict(plans[p], summary={}, issues=[]))
    monkeypatch.setattr(script, "bank_media_session", lambda path: nullcontext(session))
    requests = tmp_path / "requests.csv"
    requests.write_text("platform,wem_id\niOS,10\niOS,10\nWindows,10\n", encoding="utf-8")
    args = SimpleNamespace(requests=requests, platform=list(plans), mirror=[], dedup=[], bank="Game.bnk",
                           project="Project.wproj", bank_root=tmp_path, manifest_root=tmp_path,
                           cache_root=cache, output=tmp_path / "results")
    summary = script.replay(args)
    assert summary["requests"] == 3 and summary["verified_requests"] == 2 and summary["verified_targets"] == 1
    assert summary["review_requests"] == 1 and summary["review_external"] == 1
    with (args.output / "pending.csv").open(encoding="utf-8-sig") as file:
        pending, = csv.DictReader(file)
        assert pending["platform"] == "Windows" and pending["reason"] == "id_present_in_target_bank"
