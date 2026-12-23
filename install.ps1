<#
.SYNOPSIS
    Install WATT Community for the current Windows user.
.DESCRIPTION
    Use packages and checksums beside this script, or pass -ReleaseDir.
    Only an explicit -Repo Tencent/watt selects GitHub Releases.
    Upgrading an existing v0.5 requires the new ZIP, latest.json and checksums.
    Review the destination and build before approving the package download.
    Use -Portable for a ZIP install in a new folder and -NoPath -NoSkill
    to leave the user PATH and agent integrations unchanged.
.EXAMPLE
    .\install.ps1 -ReleaseDir .\release -Version v0.5.1
.EXAMPLE
    .\install.ps1 -Repo Tencent/watt -Version v0.5.1
.EXAMPLE
    .\install.ps1 -Portable -NoPath -NoSkill -InstallDir "$env:LOCALAPPDATA\WATT Portable"
#>
[CmdletBinding()]
param(
    [string]$ReleaseDir = "",
    [string]$ReleaseJsonPath = "",
    [string]$Repo = "",
    [string]$Version = "",
    [string]$InstallDir = "",
    [switch]$Portable,
    [switch]$NoPath,
    [switch]$NoSkill,
    [switch]$DesktopIcon
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$script:WattScriptDir = $PSScriptRoot

function Test-WattTruthy {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) {
        return $false
    }
    switch ($Value.Trim().ToLowerInvariant()) {
        "1"     { return $true }
        "true"  { return $true }
        "yes"   { return $true }
        "on"    { return $true }
        default { return $false }
    }
}

function Write-WattStep {
    param([string]$Message)
    Write-Host "[WATT] $Message" -ForegroundColor White
}

function Write-WattDim {
    param([string]$Message)
    Write-Host "       $Message" -ForegroundColor DarkGray
}

function Write-WattWarn {
    param([string]$Message)
    Write-Host "[WARN] $Message" -ForegroundColor Yellow
}

function Write-WattOk {
    param([string]$Message)
    Write-Host "[ OK ] $Message" -ForegroundColor Green
}

function Enable-WattTls12 {
    try {
        $tls12 = [Net.SecurityProtocolType]::Tls12
        if (([Net.ServicePointManager]::SecurityProtocol -band $tls12) -eq 0) {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor $tls12
        }
    } catch {
        # Modern .NET runtimes negotiate TLS 1.2/1.3 automatically.
    }
}

function Normalize-WattPathEntry {
    param([string]$Entry)
    if ([string]::IsNullOrWhiteSpace($Entry)) {
        return ""
    }
    $clean = $Entry.Trim().Trim('"')
    while (($clean.Length -gt 3) -and $clean.EndsWith("\")) {
        $clean = $clean.Substring(0, $clean.Length - 1)
    }
    return $clean.ToLowerInvariant()
}

function Test-WattFileLocked {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    $stream = $null
    try {
        $stream = [System.IO.File]::Open(
            $Path,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::ReadWrite,
            [System.IO.FileShare]::None
        )
        return $false
    } catch {
        return $true
    } finally {
        if ($null -ne $stream) {
            $stream.Dispose()
        }
    }
}

function Add-WattSessionPath {
    param([string]$Dir)
    $normTarget = Normalize-WattPathEntry $Dir
    if (-not $normTarget) { return }
    $entries = @()
    if (-not [string]::IsNullOrEmpty($env:Path)) {
        $entries = $env:Path -split ";"
    }
    foreach ($entry in $entries) {
        if ((Normalize-WattPathEntry $entry) -eq $normTarget) {
            return
        }
    }
    if ([string]::IsNullOrEmpty($env:Path)) {
        $env:Path = $Dir
    } elseif ($env:Path.EndsWith(";")) {
        $env:Path = "$env:Path$Dir"
    } else {
        $env:Path = "$env:Path;$Dir"
    }
}

function Broadcast-WattEnvironmentChange {
    try {
        if (-not ("WattNative.EnvBroadcast" -as [type])) {
            Add-Type -Namespace "WattNative" -Name "EnvBroadcast" -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true, CharSet = System.Runtime.InteropServices.CharSet.Auto)]
public static extern System.IntPtr SendMessageTimeout(
    System.IntPtr hWnd,
    uint Msg,
    System.UIntPtr wParam,
    string lParam,
    uint fuFlags,
    uint uTimeout,
    out System.UIntPtr lpdwResult
);
"@
        }
        $result = [System.UIntPtr]::Zero
        [void][WattNative.EnvBroadcast]::SendMessageTimeout(
            [System.IntPtr]0xffff,
            0x001A,
            [System.UIntPtr]::Zero,
            "Environment",
            0x0002,
            2000,
            [ref]$result
        )
    } catch {
        # Non-fatal: new shells still read HKCU\Environment\Path on startup.
    }
}

function Add-WattUserPath {
    param([string]$Dir)
    $normTarget = Normalize-WattPathEntry $Dir
    if (-not $normTarget) { return $false }

    $regPath = "HKCU:\Environment"
    if (-not (Test-Path -LiteralPath $regPath)) {
        New-Item -Path $regPath -Force | Out-Null
    }

    $regKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("Environment", $true)
    if ($null -eq $regKey) {
        throw "Failed to open HKCU\Environment for writing."
    }
    try {
        $current = $regKey.GetValue("Path", "", [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        if ($null -eq $current) { $current = "" }
        $parts = @()
        if ($current.Length -gt 0) {
            $parts = $current -split ";"
        }
        foreach ($part in $parts) {
            if ((Normalize-WattPathEntry $part) -eq $normTarget) {
                Add-WattSessionPath $Dir
                return $false
            }
        }
        $trimmed = $current.Trim()
        if ($trimmed.Length -eq 0) {
            $updated = $Dir
        } elseif ($trimmed.EndsWith(";")) {
            $updated = "$trimmed$Dir"
        } else {
            $updated = "$trimmed;$Dir"
        }
        $regKey.SetValue("Path", $updated, [Microsoft.Win32.RegistryValueKind]::ExpandString)
    } finally {
        $regKey.Close()
    }

    Add-WattSessionPath $Dir
    Broadcast-WattEnvironmentChange
    return $true
}

function Parse-WattSha256Sums {
    param([string]$Text)
    $map = @{}
    if ([string]::IsNullOrWhiteSpace($Text)) {
        return $map
    }
    $lines = $Text -split "`r?`n"
    foreach ($raw in $lines) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        if ($line -match "^([0-9a-fA-F]{64})\s+\*?(.+)$") {
            $hash = $Matches[1].ToLowerInvariant()
            $file = $Matches[2].Trim()
            if ($file.StartsWith("./") -or $file.StartsWith(".\")) {
                $file = $file.Substring(2)
            }
            $base = [System.IO.Path]::GetFileName($file)
            if ($map.ContainsKey($base)) { throw "Duplicate checksum for $base." }
            $map[$base.ToLowerInvariant()] = $hash
        }
    }
    return $map
}

function Get-WattTag {
    param([string]$Tag)
    if ($Tag -notmatch '^v?([0-9]+(?:\.[0-9]+){1,3}(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?)$') {
        throw "Expected a release version such as v0.5."
    }
    return "v$($Matches[1])"
}

function Get-WattRelease {
    param(
        [string]$RepoSlug,
        [string]$RequestedVersion,
        [string]$LocalJsonPath,
        [string]$Directory
    )
    if ($LocalJsonPath) {
        if ($Directory -or $RepoSlug) { throw "Select a single release source." }
        return (Get-Content -LiteralPath $LocalJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json)
    }
    if ($RepoSlug) {
        if ($Directory -or $RepoSlug -ne 'Tencent/watt') {
            throw "Use -Repo Tencent/watt or a local release directory."
        }
        Enable-WattTls12
        $suffix = if ($RequestedVersion) { "tags/$(Get-WattTag $RequestedVersion)" } else { "latest" }
        $uri = "https://api.github.com/repos/Tencent/watt/releases/$suffix"
        $headers = @{ "User-Agent" = "WATT-Community-Installer"; "Accept" = "application/vnd.github+json" }
        return Invoke-RestMethod -Uri $uri -Headers $headers -Method Get
    }

    if (-not $Directory) { $Directory = $script:WattScriptDir }
    if (-not $Directory) { throw "Specify the folder containing the release with -ReleaseDir." }
    $files = @(Get-ChildItem -LiteralPath $Directory -File)
    $versions = @($files | ForEach-Object {
        if ($_.Name -match '^WATT_(v[0-9][A-Za-z0-9.-]*?)(?:_ZIP)?_SHA256SUMS\.txt$') { $Matches[1] }
    } | Sort-Object -Unique)
    if ($RequestedVersion) {
        $tag = Get-WattTag $RequestedVersion
    } elseif ($versions.Count -eq 1) {
        $tag = Get-WattTag $versions[0]
    } elseif ($versions.Count -eq 0) {
        throw "No WATT checksum manifest in '$Directory'. Supply -ReleaseDir with a verified build."
    } else {
        throw "More than one release in '$Directory'. Select one using -Version."
    }
    $assets = @($files | ForEach-Object {
        [PSCustomObject]@{ name = $_.Name; path = $_.FullName }
    })
    return [PSCustomObject]@{ tag_name = $tag; assets = $assets }
}

function Find-WattAsset {
    param($Release, [string]$Name)
    $items = @($Release.assets | Where-Object { $_.name -eq $Name })
    if ($items.Count -gt 1) { throw "Ambiguous asset '$Name'." }
    if ($items.Count -eq 1) { return $items[0] }
}

function Select-WattReleaseAssets {
    param([Parameter(Mandatory = $true)]$Release, [bool]$PreferPortable)
    $tag = Get-WattTag $Release.tag_name
    $stem = "WATT_$tag"
    $mode = "installer"
    $primary = Find-WattAsset $Release "$($stem)_Installer.exe"
    $checksum = Find-WattAsset $Release "$($stem)_SHA256SUMS.txt"
    if ($PreferPortable -or $null -eq $primary) {
        $mode = "zip"
        $primary = Find-WattAsset $Release "$stem.zip"
        $zipChecksum = Find-WattAsset $Release "$($stem)_ZIP_SHA256SUMS.txt"
        if ($null -ne $zipChecksum) { $checksum = $zipChecksum }
    }
    if ($null -eq $primary) { throw "Missing WATT $tag $mode package." }
    if ($null -eq $checksum) { throw "Missing SHA256SUMS manifest for $tag." }
    return [PSCustomObject]@{ Mode = $mode; Asset = $primary; Checksum = $checksum }
}

function Get-WattAssetToFile {
    param($Asset, [string]$DestinationPath, [string]$SourceKind, [string]$Tag)
    if ($SourceKind -eq "directory") {
        Copy-Item -LiteralPath $Asset.path -Destination $DestinationPath
        return
    }
    $uri = [Uri]$Asset.browser_download_url
    if ($SourceKind -eq "manifest") {
        if (-not $uri.IsFile -or $uri.IsUnc) { throw "Local metadata requires local file URLs." }
        Copy-Item -LiteralPath $uri.LocalPath -Destination $DestinationPath
        return
    }
    if ($Asset.browser_download_url -cne "https://github.com/Tencent/watt/releases/download/$Tag/$($Asset.name)") {
        throw "Unexpected release download location."
    }
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -Uri $uri -OutFile $DestinationPath -UseBasicParsing
}

function Remove-WattScratch {
    param([string]$Path, [string]$Parent, [string]$Prefix)
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    $expected = [IO.Path]::GetFullPath($Parent).TrimEnd('\', '/')
    if ($item.Parent.FullName.TrimEnd('\', '/') -ne $expected -or
        $item.Name -notmatch ('^' + [regex]::Escape($Prefix) + '[a-f0-9]{32}$') -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected temporary directory. Cleanup stopped."
    }
    Remove-Item -LiteralPath $item.FullName -Force -Recurse
}

function Get-WattFileDigest {
    param([string]$FilePath)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($FilePath)
        try {
            return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace("-", "").ToLowerInvariant()
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha.Dispose()
    }
}

function Verify-WattChecksum {
    param(
        [string]$FilePath,
        [string]$AssetName,
        [string]$ChecksumFilePath
    )
    $text = Get-Content -LiteralPath $ChecksumFilePath -Raw -Encoding UTF8
    $sums = Parse-WattSha256Sums $text
    $key = $AssetName.ToLowerInvariant()
    if (-not $sums.ContainsKey($key)) {
        throw "Checksum manifest does not contain an entry for '$AssetName'."
    }
    $expected = $sums[$key]
    $actual = Get-WattFileDigest $FilePath
    if ($actual -ne $expected) {
        throw "SHA-256 mismatch for '$AssetName'! Expected $expected, got $actual."
    }
    return $actual
}

function Expand-WattZip {
    param([string]$ZipPath, [string]$StagingRoot)
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $extractDir = Join-Path $StagingRoot "extract"
    New-Item -ItemType Directory -Path $extractDir -Force | Out-Null
    [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $extractDir)

    $payloadDir = $null
    if (Test-Path -LiteralPath (Join-Path $extractDir "WATT\WATT.exe") -PathType Leaf) {
        $payloadDir = Join-Path $extractDir "WATT"
    } elseif (Test-Path -LiteralPath (Join-Path $extractDir "WATT.exe") -PathType Leaf) {
        $payloadDir = $extractDir
    } else {
        throw "Extracted archive does not contain WATT.exe."
    }

    if (-not (Test-Path -LiteralPath (Join-Path $payloadDir "_internal") -PathType Container)) {
        throw "Extracted archive is missing the required _internal runtime directory."
    }
    return $payloadDir
}

function Get-WattUpgradeManifest {
    param($Release, $Selection, [string]$Kind, [string]$ChecksumPath, [string]$Scratch)
    $tag = Get-WattTag $Release.tag_name
    $asset = Find-WattAsset $Release 'latest.json'
    if (!$asset) { throw "An upgrade requires latest.json from the same release." }
    $path = Join-Path $Scratch 'latest.json'
    Get-WattAssetToFile $asset $path $Kind $tag
    $null = Verify-WattChecksum $path 'latest.json' $ChecksumPath
    $feed = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    $sums = Parse-WattSha256Sums (Get-Content -LiteralPath $ChecksumPath -Raw -Encoding UTF8)
    $culture = [Globalization.CultureInfo]::InvariantCulture
    $stamp = [datetime]::ParseExact($feed.build_time, 'yyyy-MM-dd HH:mm', $culture)
    if ($tag -cne 'v0.5.1' -or $feed.schema -ne 1 -or $feed.channel -cne 'community' -or
        $feed.version -cne $tag -or $feed.build_id -isnot [string] -or
        $feed.build_id -cne $stamp.ToString('yyyyMMddHHmm', $culture) -or
        $feed.build_id -cle '202612201554' -or
        $feed.url -cne "https://github.com/Tencent/watt/releases/download/$tag/WATT_$tag.zip" -or
        $feed.sha256 -notmatch '^[a-f0-9]{64}$' -or $feed.sha256 -ne $sums[$Selection.Asset.name] -or
        ($feed.size -isnot [long] -and $feed.size -isnot [int]) -or $feed.size -le 0 -or $feed.size -gt 1GB) {
        throw 'Upgrade manifest does not match this release and its checksum list.'
    }
    return $feed
}

function Test-WattBuild {
    param([string]$Folder, $Feed, [string]$ExecutableHash)
    # A local receipt may only skip work. It cannot authorize an upgrade.
    $path = Join-Path $Folder 'tools.json'
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
    $receipt = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    return ($receipt.build -ceq $Feed.version -and $receipt.build_id -ceq $Feed.build_id -and
        $receipt.build_time -ceq $Feed.build_time -and $receipt.executable_sha256 -eq $ExecutableHash)
}

function Confirm-WattUpgrade {
    param([string]$Folder, $Feed)
    Write-WattStep "WATT Community v0.5 (2026-12-20 15:54) -> $($Feed.version) ($($Feed.build_time), build $($Feed.build_id))"
    Write-WattDim "Target: $Folder"
    Write-WattDim 'Save your work and close WATT. The updater keeps a backup.'
    if ([Console]::IsInputRedirected) { return $false }
    return ((Read-Host 'Download and install this build? [y/N]') -eq 'Y')
}

function Invoke-WattUpdateStep {
    param([string]$Program, [string]$OutputPath, [string[]]$Arguments)
    & $Program update @Arguments --result-file $OutputPath | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Update did not complete. Check the target and recovery status before retrying.' }
    return (Get-Content -LiteralPath $OutputPath -Raw -Encoding UTF8 | ConvertFrom-Json)
}

function Invoke-WattUpgrade {
    param([string]$ZipPath, [string]$Folder, [string]$Scratch, $Feed, [string]$PreviousHash)
    $payload = Expand-WattZip $ZipPath $Scratch
    $exe = Join-Path $payload 'WATT.exe'
    $targetExe = Join-Path $Folder 'WATT.exe'
    $hash = Get-WattFileDigest $exe
    if (!(Test-WattBuild $payload $Feed $hash) -or
        (Get-WattFileDigest $targetExe) -ne $PreviousHash) {
        throw 'The candidate or target changed. Check the build and retry.'
    }
    $check = Join-Path $Scratch 'check.json'
    $result = Join-Path $Scratch 'result.json'
    $offer = Invoke-WattUpdateStep $exe $check @('--check', '--target-dir', $Folder)
    if ($offer.ok -isnot [bool] -or !$offer.ok -or $offer.status -cne 'available' -or
        $offer.target_dir -ne $Folder -or $offer.current_version -cne 'v0.5' -or
        $offer.current_build -cne '2026-12-20 15:54' -or $offer.latest_version -cne $Feed.version -or
        $offer.latest_build -cne $Feed.build_time -or $offer.build_id -cne $Feed.build_id) {
        throw 'Upgrade check differs from the approved installation or build.'
    }
    $done = Invoke-WattUpdateStep $exe $result @('--install', '--target-dir', $Folder, '--yes', '--build-id', $Feed.build_id)
    if ($done.ok -isnot [bool] -or !$done.ok -or $done.status -cne 'installed' -or
        $done.target_dir -ne $Folder -or $done.latest_version -cne $Feed.version -or
        $done.latest_build -cne $Feed.build_time -or $done.build_id -cne $Feed.build_id -or
        (Get-WattFileDigest $targetExe) -ne $hash) {
        throw 'Unable to verify installation. Check the backup and update status.'
    }
}

function Install-WattFromZip {
    param(
        [string]$ZipPath,
        [string]$TargetDir,
        [string]$StagingRoot,
        [bool]$ConfigurePath,
        [bool]$ConfigureSkill
    )
    $payloadDir = Expand-WattZip $ZipPath $StagingRoot

    if (Test-Path -LiteralPath $TargetDir) {
        throw "Portable installations require a new folder. Keep any previous copy and select -InstallDir."
    }
    $parentDir = Split-Path -Parent $TargetDir
    [System.IO.Directory]::CreateDirectory($parentDir) | Out-Null
    $stageTarget = Join-Path $parentDir (".watt-stage-" + [Guid]::NewGuid().ToString("N"))
    try {
        Copy-Item -LiteralPath $payloadDir -Destination $stageTarget -Recurse -ErrorAction Stop
        # Directory.Move refuses to merge with a target created during extraction.
        [System.IO.Directory]::Move($stageTarget, $TargetDir)
    } finally {
        Remove-WattScratch $stageTarget $parentDir ".watt-stage-"
    }

    if ($ConfigurePath) {
        $added = Add-WattUserPath $TargetDir
        if ($added) {
            Write-WattDim "Added '$TargetDir' to user PATH."
        } else {
            Write-WattDim "User PATH already contains '$TargetDir'."
        }
    }

    if ($ConfigureSkill) {
        $exe = Join-Path $TargetDir "WATT.exe"
        Write-WattStep "Registering universal AI Agent SKILL.md ..."
        $proc = Start-Process -FilePath $exe -ArgumentList "integrate --install" -Wait -PassThru -WindowStyle Hidden
        if ($proc.ExitCode -ne 0) {
            Write-WattWarn "Agent SKILL.md registration returned exit code $($proc.ExitCode). You can re-run: WATT integrate --install"
        }
    }
}

function Install-WattFromInstaller {
    param(
        [string]$InstallerPath,
        [string]$TargetDir,
        [bool]$ConfigurePath,
        [bool]$ConfigureSkill,
        [bool]$CreateDesktopIcon
    )
    $tasks = @()
    if ($ConfigurePath) { $tasks += "addtopath" } else { $tasks += "!addtopath" }
    if ($ConfigureSkill) { $tasks += "agentskill" } else { $tasks += "!agentskill" }
    if ($CreateDesktopIcon) { $tasks += "desktopicon" } else { $tasks += "!desktopicon" }

    $argList = @(
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CURRENTUSER",
        ('/DIR="' + $TargetDir + '"')
    )
    $argList += ('/MERGETASKS="' + ($tasks -join ",") + '"')

    Write-WattStep "Running per-user installer (no admin required) ..."
    $proc = Start-Process -FilePath $InstallerPath -ArgumentList ($argList -join " ") -Wait -PassThru -WindowStyle Hidden
    if ($proc.ExitCode -ne 0) {
        throw "Installer exited with code $($proc.ExitCode). Make sure no WATT.exe process is running in '$TargetDir'."
    }

    if ($ConfigurePath) {
        Add-WattSessionPath $TargetDir
    }
}

function Install-Watt {
    param(
        [string]$ReleaseDir = "",
        [string]$ReleaseJsonPath = "",
        [string]$Repo = "",
        [string]$Version = "",
        [string]$InstallDir = "",
        [switch]$Portable,
        [switch]$NoPath,
        [switch]$NoSkill,
        [switch]$DesktopIcon
    )
    if (-not [Environment]::Is64BitOperatingSystem -or $env:OS -ne "Windows_NT") {
        throw "WATT Community requires Windows x64."
    }
    if (-not $Version) { $Version = $env:WATT_VERSION }
    if ($Version -eq "latest") { $Version = "" }
    if ($Version) { $Version = Get-WattTag $Version }
    if (-not $InstallDir) { $InstallDir = $env:WATT_INSTALL_DIR }
    if (-not $Portable)    { $Portable    = Test-WattTruthy $env:WATT_PORTABLE }
    if (-not $NoPath)      { $NoPath      = Test-WattTruthy $env:WATT_NO_PATH }
    if (-not $NoSkill)     { $NoSkill     = Test-WattTruthy $env:WATT_NO_SKILL }
    if (-not $DesktopIcon) { $DesktopIcon = Test-WattTruthy $env:WATT_DESKTOP_ICON }

    $release = Get-WattRelease -RepoSlug $Repo -RequestedVersion $Version -LocalJsonPath $ReleaseJsonPath -Directory $ReleaseDir
    $tag = Get-WattTag $release.tag_name
    if ($Version -and $Version -ne $tag) { throw "Release version does not match the requested version." }
    $selection = Select-WattReleaseAssets -Release $release -PreferPortable $Portable
    $kind = if ($Repo) { "remote" } elseif ($ReleaseJsonPath) { "manifest" } else { "directory" }
    if (-not $InstallDir) {
        $folder = if ($selection.Mode -eq "zip") { "WATT Community Portable $tag" } else { "WATT Community" }
        $InstallDir = Join-Path $env:LOCALAPPDATA "Programs\$folder"
        $portable05 = Join-Path $env:LOCALAPPDATA 'Programs\WATT Community Portable v0.5'
        if ($selection.Mode -eq 'zip' -and $tag -eq 'v0.5.1' -and
            !(Test-Path -LiteralPath $InstallDir) -and (Test-Path -LiteralPath $portable05)) {
            $InstallDir = $portable05
        }
    }
    $InstallDir = [IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir))
    if ($InstallDir -match '[;"\r\n]' -or $InstallDir.StartsWith('\\') -or $InstallDir -eq [IO.Path]::GetPathRoot($InstallDir)) {
        throw "Select a local installation folder."
    }
    $InstallDir = $InstallDir.TrimEnd('\', '/')
    $installedExe = Join-Path $InstallDir "WATT.exe"
    $upgrading = $false
    if (Test-Path -LiteralPath $InstallDir) {
        $target = Get-Item -LiteralPath $InstallDir -Force
        if (-not $target.PSIsContainer -or ($target.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            (Test-Path -LiteralPath (Join-Path $InstallDir "WATT_INSTALLER_MODE"))) {
            throw "Invalid or legacy target. Keep existing data and choose a new directory."
        }
        if ((Test-Path -LiteralPath $installedExe -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $InstallDir '_internal') -PathType Container)) {
            if ((Get-Item -LiteralPath $installedExe -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Select a local installation with a regular WATT.exe.'
            }
            $upgrading = $true
            $selection = Select-WattReleaseAssets -Release $release -PreferPortable $true
        } elseif ($selection.Mode -eq "zip") {
            throw "Portable installations require a new folder."
        } elseif (@(Get-ChildItem -LiteralPath $InstallDir -Force).Count -gt 0) {
            throw "Unrelated installation or nonempty directory. Select a new folder."
        }
    }

    $tempParent = [IO.Path]::GetTempPath()
    $tempRoot = Join-Path $tempParent ("watt-install-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tempRoot | Out-Null
    try {
        $assetName = $selection.Asset.name
        $assetPath = Join-Path $tempRoot $assetName
        $checksumPath = Join-Path $tempRoot $selection.Checksum.name
        Write-WattStep "Verifying WATT Community $tag from $kind ..."
        Get-WattAssetToFile $selection.Checksum $checksumPath $kind $tag
        if ($upgrading) {
            $feed = Get-WattUpgradeManifest $release $selection $kind $checksumPath $tempRoot
            $previousHash = Get-WattFileDigest $installedExe
            if ($previousHash -ne '7392b97703f5937ec2e3a84c42fe1f6ef65b1105559b9287ef8f37d04d6c3c9b') {
                if (Test-WattBuild $InstallDir $feed $previousHash) {
                    Write-WattOk "WATT Community $tag ($($feed.build_id)) already installed. Nothing changed."
                    return
                }
                throw 'Unrecognized or newer WATT build. Nothing changed.'
            }
            if (Test-WattFileLocked $installedExe) { throw "Close WATT before upgrading." }
            if (!(Confirm-WattUpgrade $InstallDir $feed)) {
                Write-WattDim 'No confirmation. No package downloaded or installed.'
                return
            }
        }
        Get-WattAssetToFile $selection.Asset $assetPath $kind $tag
        $hash = Verify-WattChecksum $assetPath $assetName $checksumPath
        Write-WattDim "SHA-256 $hash"

        if ($upgrading) {
            if ($feed.sha256 -ne $hash -or (Get-Item -LiteralPath $assetPath).Length -ne $feed.size) {
                throw 'ZIP does not match the approved release.'
            }
            Invoke-WattUpgrade $assetPath $InstallDir $tempRoot $feed $previousHash
            Write-WattOk "WATT Community $tag ($($feed.build_id)) updated in $InstallDir"
            return
        } elseif ($selection.Mode -eq "installer") {
            if ((Test-Path -LiteralPath $InstallDir) -and @(Get-ChildItem -LiteralPath $InstallDir -Force).Count) {
                throw "Target changed during download. Rerun the command to review an upgrade."
            }
            Install-WattFromInstaller $assetPath $InstallDir (-not $NoPath) (-not $NoSkill) $DesktopIcon
        } else {
            Install-WattFromZip $assetPath $InstallDir $tempRoot (-not $NoPath) (-not $NoSkill)
        }
        if (-not (Test-Path -LiteralPath $installedExe -PathType Leaf)) { throw "WATT.exe is missing after installation." }
        $reported = (& $installedExe --version | Out-String).Trim()
        if ($LASTEXITCODE -ne 0 -or $reported -ne $tag) { throw "Installed executable did not report $tag." }
        Write-WattOk "WATT Community $tag installed to $InstallDir"
        Write-WattDim "Launch WATT.exe or run WATT.exe tools list --compact."
    } finally {
        Remove-WattScratch $tempRoot $tempParent "watt-install-"
    }
}

if ($MyInvocation.InvocationName -ne ".") {
    Install-Watt @PSBoundParameters
}
