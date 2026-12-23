"""Distribution checks for a standalone WATT Community checkout."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_source_uses_this_checkout_even_next_to_another_watt(tmp_path):
    from watt import version

    assert Path(version.__file__).resolve() == ROOT / "version.py"
    # Expose a conflicting neighbor without relying on any user installation.
    neighbor = tmp_path / "watt"
    neighbor.mkdir()
    (neighbor / "__init__.py").write_text('raise RuntimeError("wrong checkout")', encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    for args in ([str(ROOT / "__main__.py")], ["-m", "watt"], [str(ROOT / "app_main.py")]):
        result = subprocess.run([sys.executable, "-B", *args, "--version"], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=30, check=True)
        assert result.stdout.strip() == version.VERSION


def test_readme_examples_and_banners_match():
    import json
    import re
    from xml.etree import ElementTree as ET

    from watt.version import VERSION

    examples = []
    for name in ("README.md", "README.zh-CN.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert VERSION in text and "install.ps1" in text
        for theme in ("light", "dark"):
            image = f"assets/banner-{theme}.svg"
            assert image in text
            assert ET.parse(ROOT / image).getroot().tag.endswith("}svg")
        for target in re.findall(r"\]\(([^ )]+)\)", text):
            path = target.partition("#")[0]
            if path and "://" not in path:
                assert (ROOT / path).is_file(), target
        snippets = [json.loads(body) for body in re.findall(r"```json\n(.*?)\n```", text, re.S)]
        assert len(snippets[0]["tool_params"]["steps"]) == 4
        assert snippets[1]["behavior"]["recover"] is True
        examples.append(snippets)
    assert examples[0] == examples[1]


def test_other_managed_skills_are_preserved(tmp_path):
    from watt.agent.integrate import integrate_install, integrate_remove

    other = tmp_path / ".agents" / "skills" / "watt" / "SKILL.md"
    other.parent.mkdir(parents=True)
    previous = b"<!-- watt-managed-skill: v1 -->\nOther installation\n"
    other.write_bytes(previous)
    assert integrate_install("Example", home=tmp_path)["skipped_unmanaged"]
    assert integrate_remove(home=tmp_path)["skipped_unmanaged"]
    assert other.read_bytes() == previous


@pytest.fixture(params=["powershell.exe", "pwsh.exe"])
def shell(request):
    binary = shutil.which(request.param)
    if not binary or os.name != "nt":
        pytest.skip(f"{request.param} not available")
    return binary


@pytest.mark.parametrize(("case", "message"), [
    ("missing", "Missing SHA256SUMS"),
    ("mismatch", "SHA-256 mismatch"),
    ("duplicate", "Duplicate checksum"),
    ("wrong-version", "Missing WATT"),
    ("source-only", "Missing WATT"),
    ("directory", "Portable installations require a new folder"),
    ("installer", "nonempty directory"),
    ("legacy", "legacy target"),
])
def test_local_install_fails_closed(shell, tmp_path, case, message):
    # No executable payloads, network requests or modifications to the user's profile.
    source = tmp_path / "Release files"
    source.mkdir()
    dest = tmp_path / "Existing installation"
    package = "WATT_v0.5_Installer.exe" if case == "installer" else "WATT_v0.5.zip"
    manifest = source / "WATT_v0.5_SHA256SUMS.txt"
    (source / "WATT_v0.5_Source.zip").write_bytes(b"not a runtime")
    if case != "source-only":
        (source / package).write_bytes(b"not an executable")
    if case != "missing":
        line = f"{hashlib.sha256(b'other').hexdigest()}  {package}\n"
        manifest.write_text(line * (2 if case == "duplicate" else 1), encoding="ascii")
    if case in {"directory", "installer", "legacy"}:
        dest.mkdir()
        (dest / "keep.txt").write_bytes(b"unchanged")
        if case == "legacy":
            (dest / "WATT_INSTALLER_MODE").touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith("WATT_")}
    env["TEMP"] = env["TMP"] = str(tmp_path)
    args = [shell, "-NoProfile", "-NonInteractive", "-File", str(ROOT / "install.ps1"),
            "-ReleaseDir", str(source), "-InstallDir", str(dest), "-NoPath", "-NoSkill",
            "-Version", "0.6" if case == "wrong-version" else "0.5"]
    result = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=45, env=env)
    output = (result.stderr + result.stdout).decode("utf8", errors="replace")
    assert result.returncode != 0 and message in output, output
    if case in {"directory", "installer", "legacy"}:
        assert (dest / "keep.txt").read_bytes() == b"unchanged"
    else:
        assert not dest.exists()
    assert not list(tmp_path.glob("watt-install-*"))


@pytest.mark.parametrize("case, expected", [
    ("cancel", "No confirmation"), ("same", "already installed"),
    ("unknown", "Unrecognized"), ("bad-channel", "manifest does not match"),
    ("changed", "Upgrade check differs"), ("installed", "updated in"),
    ("rollback", "Unable to verify installation"),
])
def test_upgrade_requires_confirmation_and_matching_results(tmp_path, shell, case, expected):
    source = tmp_path / "Local release"
    source.mkdir()
    target = tmp_path / "WATT community"
    (target / "_internal").mkdir(parents=True)
    content = b"test bytes only"
    receipt = {"build": "v0.5.1", "build_id": "202612231945", "build_time": "2026-12-23 19:45",
               "executable_sha256": hashlib.sha256(content).hexdigest()}
    previous = content if case == "same" else b"previous"
    (target / "WATT.exe").write_bytes(previous)
    if case == "same":
        (target / "tools.json").write_text(json.dumps(receipt), encoding="ascii")
    package = source / "WATT_v0.5.1.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("WATT/WATT.exe", content)
        archive.writestr("WATT/_internal/data.txt", b"sample")
        archive.writestr("WATT/tools.json", json.dumps(receipt))
    manifest = source / "latest.json"
    manifest.write_text(json.dumps({
        "schema": 1, "channel": "other" if case == "bad-channel" else "community", "version": "v0.5.1",
        "url": "https://github.com/Tencent/watt/releases/download/v0.5.1/WATT_v0.5.1.zip",
        "build_id": receipt["build_id"], "build_time": receipt["build_time"], "notes": "sample",
        "sha256": hashlib.sha256(package.read_bytes()).hexdigest(), "size": package.stat().st_size,
    }), encoding="ascii")
    (source / "WATT_v0.5.1_SHA256SUMS.txt").write_text(
        "".join(f"{hashlib.sha256(item.read_bytes()).hexdigest()}  {item.name}\n" for item in [package, manifest]),
        encoding="ascii")
    # Empty placeholder models an available installer. Existing installations
    # must use the ZIP's checked updater, never a silent installer.
    (source / "WATT_v0.5.1_Installer.exe").touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith("WATT_")}
    env.update(TEMP=str(tmp_path), TMP=str(tmp_path), TEST_FOLDER=str(target), TEST_SOURCE=str(source),
               TEST_CASE=case, TEST_SCRIPT=str(ROOT / "install.ps1"))
    script = r"""
. $env:TEST_SCRIPT
$script:HashCommand = (Get-Command Get-WattFileDigest).ScriptBlock
function Get-WattFileDigest {
    param($LiteralPath)
    if ($LiteralPath -eq (Join-Path $env:TEST_FOLDER 'WATT.exe') -and
        $env:TEST_CASE -notin @('same','unknown') -and [IO.File]::ReadAllText($LiteralPath) -eq 'previous') {
        return '7392b97703f5937ec2e3a84c42fe1f6ef65b1105559b9287ef8f37d04d6c3c9b'
    }
    & $script:HashCommand $LiteralPath
}
function Confirm-WattUpgrade {
    param($Folder, $Feed)
    if ($Folder -ne $env:TEST_FOLDER -or $Feed.build_id -ne '202612231945') { throw 'wrong confirmation' }
    if (Get-ChildItem -LiteralPath $env:TEMP -Recurse -Filter '*.zip' |
        Where-Object { $_.Directory.Name -like 'watt-install-*' }) { throw 'premature download' }
    Write-Host 'CONFIRM'
    return $env:TEST_CASE -ne 'cancel'
}
function Invoke-WattUpdateStep {
    param($Program, $OutputPath, $Arguments)
    $folder = $env:TEST_FOLDER
    $response = @{ ok=$true; status='available'; target_dir=$folder; current_version='v0.5';
       current_build='2026-12-20 15:54'; latest_version='v0.5.1'; latest_build='2026-12-23 19:45'; build_id='202612231945' }
    if (($Arguments -join '|') -eq "--check|--target-dir|$folder") {
        Write-Host 'CHECKED'
        if ($env:TEST_CASE -eq 'changed') { $response.build_id='202612231946' }
        return $response
    }
    if (($Arguments -join '|') -ne "--install|--target-dir|$folder|--yes|--build-id|202612231945") {
        throw 'unapproved arguments'
    }
    Write-Host 'INSTALLING'
    $response.status='installed'
    if ($env:TEST_CASE -eq 'rollback') { $response.status='rolled_back'; return $response }
    [IO.File]::Copy($Program, (Join-Path $folder 'WATT.exe'), $true)
    return $response
}
Install-Watt -Version 0.5.1 -ReleaseDir $env:TEST_SOURCE -InstallDir $env:TEST_FOLDER -NoPath -NoSkill
"""
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                            cwd=tmp_path, capture_output=True, timeout=45, env=env)
    output = (result.stdout + result.stderr).decode("utf8", errors="replace")
    assert expected in output, output
    assert (result.returncode == 0) == (case in {"same", "cancel", "installed"}), output
    assert ("CONFIRM" in output) == (case in {"cancel", "changed", "installed", "rollback"})
    assert ("CHECKED" in output) == (case in {"changed", "installed", "rollback"})
    assert ("INSTALLING" in output) == (case in {"installed", "rollback"})
    assert (target / "WATT.exe").read_bytes() == (content if case == "installed" else previous)
    assert not list(tmp_path.glob("watt-install-*"))
