[CmdletBinding()]
param(
    [string]$Python = (Join-Path $PSScriptRoot '.venv-exe\Scripts\python.exe')
)

$ErrorActionPreference = 'Stop'
$pythonExe = (Get-Item -LiteralPath $Python).FullName
& $pythonExe -c "import sys, sysconfig; sys.exit(not (sys.version_info[:2] == (3, 11) and sysconfig.get_platform() == 'win-amd64'))"
if ($LASTEXITCODE -ne 0) { throw 'Packaging requires Windows x64 Python 3.11.' }

$app = 'AgentDebuggerBridge'
$dist = Join-Path $PSScriptRoot 'dist'
if (Test-Path -LiteralPath $dist) { throw "Move the existing output directory before packaging: $dist" }

$assets = Join-Path $PSScriptRoot 'assets'
$notice = Join-Path $PSScriptRoot 'ThirdParty-Notices.txt'
$entry = Join-Path $PSScriptRoot 'serial_bridge.py'
$common = @(
    '--log-level', 'WARN', '--console', '--hide-console', 'hide-early', '--noupx',
    '--name', $app, '--icon', (Join-Path $assets 'serial_bridge.ico'), '--add-data', "${assets}:assets"
)

Add-Type -AssemblyName System.IO.Compression.FileSystem
Push-Location -LiteralPath $PSScriptRoot
try {
    foreach ($mode in @('onefile', 'onedir')) {
        $portable = $mode -eq 'onedir'
        $edition = if ($portable) { 'Portable' } else { 'Standalone' }
        $output = Join-Path $dist $edition
        $work = Join-Path $PSScriptRoot "build\$edition"
        & $pythonExe -m PyInstaller "--$mode" @common --distpath $output --workpath $work --specpath $work $entry
        if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed for $edition (exit $LASTEXITCODE)." }

        $bundle = if ($portable) { Join-Path $output $app } else { $output }
        Copy-Item -LiteralPath $notice -Destination (Join-Path $bundle 'ThirdParty-Notices.txt')
        $archive = Join-Path $dist "$app-$edition-Windows-x64.zip"
        [IO.Compression.ZipFile]::CreateFromDirectory($bundle, $archive, [IO.Compression.CompressionLevel]::Optimal, $portable)
        Get-Item -LiteralPath $archive
    }
}
finally {
    Pop-Location
}
