[CmdletBinding()]
param(
    [string]$InputApk,
    [string]$OutputDirectory,
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
$overrides = @{}
if ($InputApk) {
    $overrides.INPUT_FILE = (Resolve-Path -LiteralPath $InputApk).Path
}
if ($OutputDirectory) {
    $overrides.DIST_DIR = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
}
$previous = @{}
try {
    foreach ($name in $overrides.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $overrides[$name], 'Process')
    }
    & $Python (Join-Path $PSScriptRoot 'build_apks.py')
    if ($LASTEXITCODE -ne 0) { throw "APK build failed (exit $LASTEXITCODE)" }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
