$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$runner = Join-Path $root 'scripts\run_full_benchmark.ps1'
$fixture = Join-Path $PSScriptRoot 'benchmark-log.sample.txt'
$tokens = $null; $parseErrors = $null
[System.Management.Automation.Language.Parser]::ParseFile($runner,[ref]$tokens,[ref]$parseErrors) | Out-Null
if ($parseErrors.Count) { throw "PowerShell parse errors: $($parseErrors -join '; ')" }
$json = & $runner -Label parser-test -ParseOnly -LogText $fixture | Out-String
if ($LASTEXITCODE -ne 0) { throw "ParseOnly failed: $json" }
$result = $json | ConvertFrom-Json
$expected = @{ FirstDisplayMs=510; OpenToProcessMs=250; ProcessToJsMs=1050; ProcessToMapReadyMs=1950; OpenToMapReadyMs=2200; MapReadySeen=$true; MaxSkippedFrames=14; DaveyCount=1 }
foreach ($key in $expected.Keys) {
  if ($result.$key -ne $expected[$key]) { throw "${key}: expected '$($expected[$key])', got '$($result.$key)'" }
}
Write-Output 'Benchmark parser and PowerShell syntax checks passed.'
