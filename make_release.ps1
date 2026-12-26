# make_release.ps1 - Build SokuAdvisor.exe and pack it with readme.txt into a zip for distribution
#
#   .\make_release.ps1 -Version 1.5
#
# Output: release\SokuAdvisor_v1.5.zip
#   SokuAdvisor.exe + readme.txt
#   ffmpeg\ffmpeg.exe + its GPL license, README and source location (for recording and share clips; leave out with -NoFfmpeg)

param(
    [Parameter(Mandatory = $true)][string]$Version,
    [switch]$SkipBuild,
    [switch]$NoFfmpeg
)

# ffmpeg essentials build from gyan.dev, downloaded once into ffmpeg_bundle\ (git-ignored).
# The zip is checked against the SHA256 that gyan.dev publishes next to it.
$ffUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"

function Get-FfmpegBundle([string]$dir) {
    $exePath = Join-Path $dir "ffmpeg.exe"
    if (Test-Path $exePath) { return $true }
    New-Item -ItemType Directory -Force $dir | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $dl = Join-Path $dir "download.zip"
    Write-Host "Downloading ffmpeg: $ffUrl"
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -UseBasicParsing -Uri $ffUrl -OutFile $dl
    $expected = ((Invoke-WebRequest -UseBasicParsing -Uri "$ffUrl.sha256").Content.Trim() -split "\s+")[0]
    $actual = (Get-FileHash $dl -Algorithm SHA256).Hash
    if ($actual -ne $expected.ToUpper()) {
        Remove-Item $dl
        Write-Error "ffmpeg download SHA256 mismatch (expected $expected, got $actual)"
        return $false
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($dl)
    try {
        $want = @{ "bin/ffmpeg.exe" = "ffmpeg.exe"; "LICENSE" = "LICENSE.txt"; "README.txt" = "README.txt" }
        foreach ($entry in $archive.Entries) {
            $rel = ($entry.FullName -split "/", 2)[1]
            if ($want.ContainsKey($rel)) {
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $dir $want[$rel]), $true)
            }
        }
    } finally {
        $archive.Dispose()
    }
    Remove-Item $dl
    foreach ($f in "ffmpeg.exe", "LICENSE.txt", "README.txt") {
        if (-not (Test-Path (Join-Path $dir $f))) {
            Write-Error "ffmpeg download did not contain $f"
            return $false
        }
    }
    return $true
}

Set-Location $PSScriptRoot

# The version in readme.txt must match, so the zip never ships with a stale readme
$readme = Get-Content "readme.txt" -Encoding UTF8 -TotalCount 3 | Out-String
if ($readme -notmatch "v$([regex]::Escape($Version))\b") {
    Write-Error "readme.txt does not mention v$Version in its title. Update readme.txt first."
    exit 1
}

if (-not $SkipBuild) {
    if (Get-Process SokuAdvisor -ErrorAction SilentlyContinue) {
        Write-Error "SokuAdvisor is running. Close it before building."
        exit 1
    }
    & powershell -NoProfile -ExecutionPolicy Bypass -File ".\build_exe.ps1"
}

$exe = Join-Path $PSScriptRoot "dist\SokuAdvisor.exe"
if (-not (Test-Path $exe)) {
    Write-Error "dist\SokuAdvisor.exe not found"
    exit 1
}

$outDir = Join-Path $PSScriptRoot "release"
New-Item -ItemType Directory -Force $outDir | Out-Null
$zip = Join-Path $outDir "SokuAdvisor_v$Version.zip"
if (Test-Path $zip) { Remove-Item $zip }

# readme.txt goes out as UTF-8 with BOM so that Notepad on any Windows shows it correctly
$stage = Join-Path $outDir "_stage"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item $exe $stage
$text = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "readme.txt"), [Text.Encoding]::UTF8)
[IO.File]::WriteAllText((Join-Path $stage "readme.txt"), $text, (New-Object Text.UTF8Encoding($true)))

if (-not $NoFfmpeg) {
    $ffDir = Join-Path $PSScriptRoot "ffmpeg_bundle"
    if (-not (Get-FfmpegBundle $ffDir)) {
        Remove-Item -Recurse -Force $stage
        exit 1
    }
    $ffStage = Join-Path $stage "ffmpeg"
    New-Item -ItemType Directory -Force $ffStage | Out-Null
    foreach ($f in "ffmpeg.exe", "LICENSE.txt", "README.txt") { Copy-Item (Join-Path $ffDir $f) $ffStage }

    # Version and source location go into a Japanese notice next to the GPL text
    $ffVersion = (& (Join-Path $ffDir "ffmpeg.exe") -hide_banner -version | Select-Object -First 1) -replace '\s+Copyright.*$', ''
    $ffReadme = [IO.File]::ReadAllText((Join-Path $ffDir "README.txt"), [Text.Encoding]::UTF8)
    $ffSource = if ($ffReadme -match "Source Code:\s*(\S+)") { $Matches[1] } else { "https://ffmpeg.org/download.html" }
    $notice = [IO.File]::ReadAllText((Join-Path $PSScriptRoot "ffmpeg_notice.txt"), [Text.Encoding]::UTF8)
    $notice = $notice.Replace("{VERSION}", $ffVersion).Replace("{SOURCE}", $ffSource).Replace("{URL}", $ffUrl)
    [IO.File]::WriteAllText((Join-Path $ffStage "ffmpeg_notice.txt"), $notice, (New-Object Text.UTF8Encoding($true)))
}

# Written entry by entry with "/" separators: Compress-Archive on PowerShell 5.1 writes "ffmpeg\ffmpeg.exe",
# which some extractors turn into a flat file name instead of a folder
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$out = [IO.Compression.ZipFile]::Open($zip, [IO.Compression.ZipArchiveMode]::Create)
try {
    $root = (Resolve-Path $stage).Path.TrimEnd("\") + "\"
    foreach ($file in Get-ChildItem $stage -Recurse -File) {
        $name = $file.FullName.Substring($root.Length).Replace("\", "/")
        [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($out, $file.FullName, $name, [IO.Compression.CompressionLevel]::Optimal)
    }
} finally {
    $out.Dispose()
}
Remove-Item -Recurse -Force $stage

$item = Get-Item $zip
Write-Host "====================================="
Write-Host ("Release: {0} ({1:N1} MB)" -f $item.FullName, ($item.Length / 1MB))
Write-Host ("SHA256 : {0}" -f (Get-FileHash $zip -Algorithm SHA256).Hash)
Write-Host "====================================="
