param(
  [Parameter(Mandatory=$true)][string]$Label,
  [int]$LaunchRuns = 4
)
$ErrorActionPreference = "Stop"
$ad = 'C:\Users\Ay\.t3\userdata\device\targets\t3-17061b59fe50e3aa64307f93\agent-device.cmd'

function Parse-Ts([string]$s) {
  if ($s -and $s -match '(\d\d:\d\d:\d\d\.\d\d\d)') { return [TimeSpan]::Parse($matches[1]).TotalMilliseconds }
  return $null
}

function Find-Ref([string]$Pattern) {
  $snap = & $ad snapshot -i
  $m = $snap | Select-String -Pattern $Pattern | Select-Object -First 1
  if ($m -and $m.Line -match '(@e\d+)') { return $matches[1] }
  return $null
}

function Run-Action([string]$Name, [scriptblock]$Block) {
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $out = & $Block 2>&1
  $sw.Stop()
  $m = ($out | Select-String 'settled after (\d+)ms' | Select-Object -First 1)
  $settledMs = if ($m) { [int]$m.Matches[0].Groups[1].Value } else { $null }
  $dispSettled = if ($null -ne $settledMs) { $settledMs } else { -1 }
  Write-Host ("  [{0,-38}] settled={1,5}ms | wall={2,5}ms" -f $Name, $dispSettled, $sw.ElapsedMilliseconds)
  return [pscustomobject]@{
    Step = $Name
    SettledMs = $settledMs
    WallMs = [int]$sw.ElapsedMilliseconds
  }
}

Write-Host "`n================ $Label : COLD LAUNCH ($LaunchRuns runs) ================" -ForegroundColor Cyan
$launchRows = @()
for ($i = 1; $i -le $LaunchRuns; $i++) {
  adb -s emulator-5554 logcat -c
  & $ad open com.egged.egg --relaunch | Out-Null
  Start-Sleep -Seconds 9
  $lines = adb -s emulator-5554 logcat -d -v threadtime
  $openLine = ($lines | Select-String 'Transition requested.*type = OPEN.*com\.egged\.egg' | Select-Object -Last 1).Line
  $procLine = ($lines | Select-String 'com\.egged\.egg: Using CollectorTypeCC GC' | Select-Object -Last 1).Line
  $dispLine = ($lines | Select-String 'ActivityTaskManager: Displayed com\.egged\.egg' | Select-Object -Last 1).Line
  $jsLine   = ($lines | Select-String 'ReactNativeJS: Running "BusNearbySDK"' | Select-Object -Last 1).Line
  $mapLine  = ($lines | Select-String 'AirMapViewLegacy onMapReady' | Select-Object -Last 1).Line
  $daveyCnt = @($lines | Select-String 'OpenGLRenderer: Davey!').Count
  $skipMax  = 0
  foreach ($sl in ($lines | Select-String 'Choreographer: Skipped (\d+) frames')) {
    $n = [int]$sl.Matches[0].Groups[1].Value
    if ($n -gt $skipMax) { $skipMax = $n }
  }

  $tOpen = Parse-Ts $openLine
  $tProc = Parse-Ts $procLine
  $tJs   = Parse-Ts $jsLine
  $tMap  = Parse-Ts $mapLine
  $dispMs = $null
  if ($dispLine -match '\+(?:(\d+)s)?(\d+)ms') {
    $dispMs = ([int]$matches[1]) * 1000 + ([int]$matches[2])
  }
  $procToJs  = if ($tProc -and $tJs)  { [int]($tJs - $tProc) }  else { $null }
  $procToMap = if ($tProc -and $tMap) { [int]($tMap - $tProc) } else { $null }
  $openToMap = if ($tOpen -and $tMap) { [int]($tMap - $tOpen) } else { $null }

  Write-Host ("  Run {0}: Displayed={1}ms | Proc->JS={2}ms | Proc->Map={3}ms | Open->Map={4}ms | MaxSkipped={5} | Daveys={6}" -f $i, $dispMs, $procToJs, $procToMap, $openToMap, $skipMax, $daveyCnt)
  $launchRows += [pscustomobject]@{
    Run = $i
    DisplayedMs = $dispMs
    ProcToJsMs = $procToJs
    ProcToMapMs = $procToMap
    OpenToMapMs = $openToMap
    MaxSkippedFrames = $skipMax
    DaveyCount = $daveyCnt
  }
}

Write-Host "`n================ $Label : PAGE / AREA TRANSITIONS ================" -ForegroundColor Cyan
$transRows = @()

$r = Find-Ref 'NEARBY ROUTES'; if ($r) { $transRows += Run-Action "Home: FAVORITES -> NEARBY ROUTES" { & $ad press $r --settle } }
$r = Find-Ref 'FAVORITES';     if ($r) { $transRows += Run-Action "Home: NEARBY ROUTES -> FAVORITES" { & $ad press $r --settle } }
$r = Find-Ref '\[text-field\].*Where are you going'; if ($r) { $transRows += Run-Action "Home -> Search/Directions" { & $ad press $r --settle } }

$r = Find-Ref '\[group\] "LINES"';      if ($r) { $transRows += Run-Action "Search: DIRECTIONS -> LINES"    { & $ad press $r --settle } }
$r = Find-Ref '\[group\] "STATIONS"';   if ($r) { $transRows += Run-Action "Search: LINES -> STATIONS"      { & $ad press $r --settle } }
$r = Find-Ref '\[group\] "DIRECTIONS"'; if ($r) { $transRows += Run-Action "Search: STATIONS -> DIRECTIONS" { & $ad press $r --settle } }

# Origin: Dizengoff Center
$r = Find-Ref 'Leave from your current location'
if ($r) {
  $transRows += Run-Action "Directions: Open origin input" { & $ad press $r --settle }
  $r = Find-Ref '\[text-field\].*\[focused\]'
  if (-not $r) { $r = Find-Ref '\[text-field\].*\[editable\]' }
  if ($r) {
    $transRows += Run-Action "Autocomplete: Type 'Dizengoff'" { & $ad fill $r "Dizengoff Center" --settle }
    Start-Sleep -Seconds 1
    $r = Find-Ref 'Dizengoff Center/Tchernichovsky'
    if (-not $r) { $r = Find-Ref 'Dizengoff Center' }
    if ($r) { $transRows += Run-Action "Select origin station" { & $ad press $r --settle } }
  }
}

# Destination: Savidor -> Route planning results
$r = Find-Ref '\[text-field\].*Where are you going'
if ($r) {
  $transRows += Run-Action "Autocomplete: Type 'Savidor'" { & $ad fill $r "Savidor" --settle }
  Start-Sleep -Seconds 1
  $r = Find-Ref 'Tel Aviv-Savidor Train Stations/Platforms A'
  if (-not $r) { $r = Find-Ref 'Savidor.*Stop ID' }
  if ($r) {
    $transRows += Run-Action "Select dest -> Route results" { & $ad press $r --settle }
    Start-Sleep -Seconds 2
    $r = Find-Ref '(?:min|₪|NIS|Leave at|Line \d)'
    if ($r) {
      $transRows += Run-Action "Open route -> Live itinerary map" { & $ad press $r --settle }
      Start-Sleep -Seconds 1
      $r = Find-Ref '\[button\] "Back"'
      if ($r) { $transRows += Run-Action "Itinerary -> Back to results" { & $ad press $r --settle } }
    }
  }
}

$crash = (adb -s emulator-5554 logcat -d -b crash -t 20) -join "`n"
$result = [pscustomobject]@{
  Label = $Label
  Launches = $launchRows
  Transitions = $transRows
  CrashBufferEmpty = ([string]::IsNullOrWhiteSpace($crash))
}
$outPath = ".\benchmarks\full-$Label.json"
$result | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 $outPath
Write-Host "Saved $outPath (CrashBufferEmpty=$($result.CrashBufferEmpty))" -ForegroundColor Green
