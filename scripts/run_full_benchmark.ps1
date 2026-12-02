[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')][string]$Label,
  [ValidateRange(1,100)][int]$LaunchRuns = 4,
  [string]$DeviceSerial,
  [string]$AgentDevice,
  [string]$ApkPath,
  [string]$OutputPath,
  [switch]$Smoke,
  [switch]$ParseOnly,
  [string]$LogText
)
$ErrorActionPreference = 'Stop'
$PackageName = 'com.egged.egg'

function Get-LogTimestampMs([string]$Line) {
  if ($Line -match '(?:^|\s)(\d\d):(\d\d):(\d\d)\.(\d\d\d)(?:\s|$)') {
    return ((([int]$matches[1] * 60 + [int]$matches[2]) * 60 + [int]$matches[3]) * 1000 + [int]$matches[4])
  }
  return $null
}
function Get-DisplayedMs([string]$Line) {
  if ($Line -match '\+(?:(\d+)s)?(\d+)ms') { return ([int]$matches[1] * 1000 + [int]$matches[2]) }
  return $null
}
function Get-LastMatchingLine([string[]]$Lines, [string]$Pattern) {
  $m = $Lines | Select-String -Pattern $Pattern | Select-Object -Last 1
  if ($m) { return $m.Line }
  return $null
}
function Get-DeltaMs($Start, $End) {
  if ($null -eq $Start -or $null -eq $End) { return $null }
  $d = [int]$End - [int]$Start
  if ($d -lt -43200000) { $d += 86400000 }
  elseif ($d -gt 43200000) { $d -= 86400000 }
  return $d
}
function Parse-BenchmarkLog([string[]]$Lines, [string]$AppPid) {
  $appLines = $Lines
  if ($AppPid) {
    $appLines = @($Lines | Where-Object { $_ -match "^\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}\s+$AppPid\s+" })
  }
  $openLine = Get-LastMatchingLine $Lines 'Transition requested.*type = OPEN.*com\.egged\.egg'
  $procLine = Get-LastMatchingLine $appLines 'com\.egged\.egg: Using CollectorTypeCC GC'
  $displayLine = Get-LastMatchingLine $Lines 'ActivityTaskManager: Displayed com\.egged\.egg'
  $jsLine = Get-LastMatchingLine $appLines 'ReactNativeJS: Running "BusNearbySDK"'
  $mapLine = Get-LastMatchingLine $appLines 'AirMapViewLegacy onMapReady'
  $skipMax = 0
  foreach ($line in $appLines) { if ($line -match 'Choreographer: Skipped (\d+) frames' -and [int]$matches[1] -gt $skipMax) { $skipMax = [int]$matches[1] } }
  return [pscustomobject]@{
    OpenToProcessMs = Get-DeltaMs (Get-LogTimestampMs $openLine) (Get-LogTimestampMs $procLine)
    ProcessToJsMs = Get-DeltaMs (Get-LogTimestampMs $procLine) (Get-LogTimestampMs $jsLine)
    ProcessToMapReadyMs = Get-DeltaMs (Get-LogTimestampMs $procLine) (Get-LogTimestampMs $mapLine)
    OpenToMapReadyMs = Get-DeltaMs (Get-LogTimestampMs $openLine) (Get-LogTimestampMs $mapLine)
    FirstDisplayMs = Get-DisplayedMs $displayLine
    MapReadySeen = [bool]$mapLine
    MaxSkippedFrames = $skipMax
    DaveyCount = @($appLines | Select-String 'OpenGLRenderer: Davey!').Count
  }
}
function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
  $ErrorActionPreference = 'Continue'
  $out = & $Exe @Arguments 2>&1
  if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed ($LASTEXITCODE): $($out -join "`n")" }
  $out
}
function Get-Snapshot { return ((Invoke-Checked $AgentDevice @('snapshot','-i')) -join "`n") }
function Require-Ui([string]$Pattern, [string]$Description) {
  $deadline = [DateTime]::UtcNow.AddSeconds(15)
  do {
    $snap = Get-Snapshot
    $matched = $snap -split "`n" | Where-Object { $_ -match $Pattern } | Select-Object -First 1
    if ($matched -match '^(@e\d+(?:~s\d+)?)\b') { return $matches[1] }
    Start-Sleep -Milliseconds 250
  } while ([DateTime]::UtcNow -lt $deadline)
  throw "Required UI state missing: $Description (pattern: $Pattern)"
}
function Invoke-UiAction([string]$Name, [scriptblock]$Action, [string]$ExpectedPattern, [string]$ExpectedDescription) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  $out = & $Action
  if ($LASTEXITCODE -ne 0) { throw "Device action failed: $Name" }
  $null = Require-Ui $ExpectedPattern $ExpectedDescription
  $sw.Stop()
  $settle = $null
  $m = ($out | Select-String 'settled after (\d+)ms' | Select-Object -First 1)
  if ($m) { $settle = [int]$m.Matches[0].Groups[1].Value }
  Write-Host ("  [{0}] wall={1}ms, settle={2}ms, verified={3}" -f $Name,$sw.ElapsedMilliseconds,$settle,$ExpectedDescription)
  return [pscustomobject]@{ Step=$Name; WallMs=[int]$sw.ElapsedMilliseconds; AgentSettleMs=$settle; UiVerified=$true; ExpectedState=$ExpectedDescription }
}
function Get-InstalledApkEvidence {
  $paths = Invoke-Checked 'adb' @('-s',$DeviceSerial,'shell','pm','path',$PackageName)
  $remote = (($paths | Where-Object { $_ -match '^package:' } | Select-Object -First 1) -replace '^package:','').Trim()
  if (-not $remote) { throw "Package $PackageName is not installed on $DeviceSerial." }
  $local = Join-Path ([IO.Path]::GetTempPath()) ("benchmark-{0}.apk" -f [guid]::NewGuid())
  try {
    Invoke-Checked 'adb' @('-s',$DeviceSerial,'pull',$remote,$local) | Out-Null
    $hash = (Get-FileHash -LiteralPath $local -Algorithm SHA256).Hash
    $meta = Invoke-Checked 'adb' @('-s',$DeviceSerial,'shell','dumpsys','package',$PackageName)
    $version = (($meta | Select-String 'versionName=' | Select-Object -First 1).Line -replace '^.*versionName=','').Trim()
    $sdk = ((Invoke-Checked 'adb' @('-s',$DeviceSerial,'shell','getprop','ro.build.version.sdk')) -join '').Trim()
    $abi = ((Invoke-Checked 'adb' @('-s',$DeviceSerial,'shell','getprop','ro.product.cpu.abi')) -join '').Trim()
    return [pscustomobject]@{ Package=$PackageName; VersionName=$version; InstalledBaseApkSha256=$hash; DeviceSerial=$DeviceSerial; AndroidSdk=$sdk; DeviceAbi=$abi }
  } finally { Remove-Item -LiteralPath $local -Force -ErrorAction SilentlyContinue }
}
function Get-AppPid {
  $result = @(& adb -s $DeviceSerial shell pidof $PackageName 2>&1)
  if ($LASTEXITCODE -eq 1 -and $result.Count -eq 0) { return '' }
  if ($LASTEXITCODE -ne 0 -or ($result -join '') -notmatch '^\d+$') { throw "Unable to read a single app PID: $result" }
  return ($result -join '')
}
function Get-LogStart {
  $timestamp = (Invoke-Checked 'adb' @('-s',$DeviceSerial,'shell','date','+%m-%d_%H:%M:%S.%3N')).Trim()
  if ($timestamp -notmatch '^\d{2}-\d{2}_\d{2}:\d{2}:\d{2}\.\d{3}$') { throw "Unexpected device timestamp: $timestamp" }
  return ($timestamp -replace '_',' ')
}
function Invoke-LaunchSample([int]$Run, [bool]$Cold) {
  if (-not $Cold) { Invoke-Checked $AgentDevice @('home') | Out-Null }
  $before = Get-AppPid
  $start = Get-LogStart
  $openArgs = @('open',$PackageName)
  if ($Cold) { $openArgs += '--relaunch' }
  Invoke-Checked $AgentDevice $openArgs | Out-Null
  $null = Require-Ui '^@e\d+(?:~s\d+)?\s+\[text-field\].*Where are you going' 'planner search field'
  $after = Get-AppPid
  if (-not $after) { throw "Run $Run has no app process after launch." }
  $lines = Invoke-Checked 'adb' @('-s',$DeviceSerial,'logcat','-d','-T',$start,'-v','threadtime')
  $metrics = Parse-BenchmarkLog @($lines | ForEach-Object { [string]$_ }) $after
  $state = Invoke-Checked 'adb' @('-s',$DeviceSerial,'shell','dumpsys','activity','activities')
  $foreground = [bool](($state -join "`n") -match '(?:topResumedActivity|mResumedActivity)[^\r\n]*com\.egged\.egg/')
  $reused = ([bool]$before -and $before -eq $after)
  if ($Cold -and ($reused -or $null -eq $metrics.FirstDisplayMs)) { throw "Run $Run did not produce a cold first-display sample." }
  if (-not $Cold -and -not $reused) { throw "Reopen did not reuse the existing process (before=$before, after=$after)." }
  if (-not $foreground) { throw "Run $Run was not in foreground at capture time." }
  return [pscustomobject]@{ Run=$Run; Kind=$(if($Cold){'cold'}else{'same-process-reopen'}); PreLaunchPid=$before; PostLaunchPid=$after; ProcessReused=$reused; ForegroundAtCapture=$foreground; Metrics=$metrics }
}

if ($ParseOnly) {
  if (-not $LogText) { throw '-LogText is required with -ParseOnly.' }
  $parsed = Parse-BenchmarkLog @(Get-Content -LiteralPath $LogText)
  $parsed | ConvertTo-Json -Depth 4
  exit 0
}
if (-not $DeviceSerial -or -not $AgentDevice -or -not $ApkPath) { throw '-DeviceSerial, -AgentDevice, and -ApkPath are required for runtime checks.' }
if (-not (Test-Path -LiteralPath $AgentDevice -PathType Leaf)) { throw "agent-device executable not found: $AgentDevice" }
if (-not (Get-Command adb -ErrorAction SilentlyContinue)) { throw 'adb was not found on PATH.' }
$expectedHash=(Get-FileHash -LiteralPath $ApkPath -Algorithm SHA256).Hash
$identity = Get-InstalledApkEvidence
if ($identity.InstalledBaseApkSha256 -ne $expectedHash) { throw "Installed APK hash does not match -ApkPath. Installed=$($identity.InstalledBaseApkSha256), expected=$expectedHash" }
$benchmarkStart = Get-LogStart
$runs = if ($Smoke) { 1 } else { $LaunchRuns }
$launchRows = @()
Write-Host "`n$Label on $DeviceSerial ($($identity.VersionName), SHA256 $($identity.InstalledBaseApkSha256))" -ForegroundColor Cyan
for ($i=1; $i -le $runs; $i++) { $launchRows += Invoke-LaunchSample $i $true }
# Same-process reopen has a different lifecycle from cold launch.
$warm = Invoke-LaunchSample ($runs+1) $false
$launchRows += $warm

Write-Host "`nVerifying UI transitions and route rendering" -ForegroundColor Cyan
$transitionRows = @()
$r = Require-Ui '\[button\].*Where are you going' 'destination search entry point'
$transitionRows += Invoke-UiAction 'Open directions search' { & $AgentDevice press $r --settle } '\[group\].*DIRECTIONS' 'Directions search screen'
if (-not $Smoke) {
  $r = Require-Ui '\[button\].*Leave from your current location' 'origin input'
  $originInput = '\[text-field\].*Station, Location Name or Address'
  $transitionRows += Invoke-UiAction 'Open origin input' { & $AgentDevice press $r --settle } $originInput 'Origin text field'
  $r = Require-Ui $originInput 'Origin text field'
  $originResult = '\[button\].*Dizengoff Center/Tchernichovsky.*Stop ID'
  $transitionRows += Invoke-UiAction 'Search origin station' { & $AgentDevice fill $r 'Dizengoff Center' --settle } $originResult 'Origin station result'
  $r = Require-Ui $originResult 'origin station result'
  $transitionRows += Invoke-UiAction 'Select origin station' { & $AgentDevice press $r --settle } '\[button\].*From Dizengoff Center' 'Origin station selected'
  $r = Require-Ui '\[text-field\].*Where are you going' 'destination input'
  $destResult = '\[button\].*Savidor/Namir Road.*Stop ID'
  $transitionRows += Invoke-UiAction 'Search destination station' { & $AgentDevice fill $r 'Tel Aviv Savidor' --settle } $destResult 'Destination station result'
  $r = Require-Ui $destResult 'destination station result'
  $transitResult = '\[button\].*Total time.*(?:Bus|Train|Tram|Light Rail)'
  $transitionRows += Invoke-UiAction 'Select destination and show routes' { & $AgentDevice press $r --settle } $transitResult 'Rendered transit route'
  $r = Require-Ui $transitResult 'rendered transit route'
  $transitionRows += Invoke-UiAction 'Open route itinerary map' { & $AgentDevice press $r --settle } '\[button\].*Next step' 'Itinerary step controls'
}
$crash = (Invoke-Checked 'adb' @('-s',$DeviceSerial,'logcat','-d','-b','crash','-T',$benchmarkStart)) -join "`n"
if ($crash -match 'com\.egged\.egg') { throw 'App crash recorded during the benchmark.' }
$result = [pscustomobject]@{ Label=$Label; Identity=$identity; ExpectedApkSha256=$expectedHash; CaptureTimeUtc=[DateTime]::UtcNow.ToString('o'); Launches=$launchRows; Transitions=$transitionRows; SearchUiVerified=$true; RouteRendered=(-not [bool]$Smoke); CrashBufferEmpty=[string]::IsNullOrWhiteSpace($crash) }
if (-not $OutputPath) {
  $stamp = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmssfff')
  $OutputPath = Join-Path (Join-Path $PSScriptRoot '..\benchmarks') "full-$Label-$stamp.json"
}
$result | ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8 -LiteralPath $OutputPath
Write-Host "Saved $OutputPath (route rendered=$($result.RouteRendered), crash buffer empty=$($result.CrashBufferEmpty))" -ForegroundColor Green
