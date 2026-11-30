param(
  [string]$Workspace = "C:\Users\Ay\.t3\scratch\2026-11-30-use-the-rea-reverse-engineer-ad11231f",
  [switch]$SkipDeviceStandalone
)
$ErrorActionPreference = "Stop"

# ---------------------------------------------------------------------------
# guest-v4 build (startup & runtime performance pass on top of guest-v3)
#   1. Direct MAIN/LAUNCHER on co.hopon.busnearby_sdk.MainActivity (removes
#      RPMainActivity trampoline hop; keeps RPMainActivity for deep links).
#   2. Strip unused Firebase telemetry/crash/FIAM/sessions/analytics
#      ComponentRegistrars and dead ContentProviders (SMSProvider,
#      PicassoProvider, RNFB Crashlytics, WorkManagerInitializer) + disable
#      analytics/messaging auto-init meta-data.
#   3. Pre-warm BusNearBySdk.initApplication + ReactHost.start() in
#      RavPassApp.onCreate() so ReactInstance + Hermes JS bundle load
#      overlaps with MainActivity creation on the background thread.
#   4. Store ALL dex files (classes.dex, classes2.dex, classes3.dex) and
#      assets/index.android.bundle uncompressed (STORED) for zero-copy mmap.
# ---------------------------------------------------------------------------
$ws = [System.IO.Path]::GetFullPath($Workspace).TrimEnd('\')
$javaHome   = "C:\Users\Ay\AppData\Local\Programs\jdk-21.0.12.1+1"
$buildTools = "C:\Users\Ay\.t3\tools\android-sdk\build-tools\35.0.0"
$apktoolJar = "$ws\tools\apktool_3.0.3.jar"
$apkEditorJar = "$ws\tools\APKEditor-1.4.9.jar"
$ks         = "$ws\work\egg-opt.keystore"

$env:JAVA_HOME = $javaHome
$env:PATH = "$javaHome\bin;$buildTools;$env:PATH"

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Write-Step([string]$Message) { Write-Host "`n=== $Message ===" -ForegroundColor Cyan }
function Get-Sha256([string]$Path) { (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash }

function Reset-Dir([string]$Path) {
  if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force }
  New-Item -ItemType Directory -Path $Path | Out-Null
  return $Path
}

function Extract-ZipEntry([string]$Apk, [string]$EntryName, [string]$OutFile) {
  $z = [System.IO.Compression.ZipFile]::OpenRead($Apk)
  try {
    $e = $z.GetEntry($EntryName)
    if (-not $e) { throw "Entry '$EntryName' not found in $Apk" }
    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($e, $OutFile, $true)
  } finally { $z.Dispose() }
}

function Invoke-RepackApk([string]$InApk, [string]$OutApk, [string[]]$Replacements) {
  $repackArgs = @("$ws\scripts\RepackApk.java", $InApk, $OutApk) + $Replacements
  & "$javaHome\bin\java.exe" @repackArgs
  if ($LASTEXITCODE -ne 0) { throw "RepackApk.java failed for $InApk" }
}

function Invoke-SignAndAlign([string]$Unsigned, [string]$OutApk, [int]$PageSizeKb = 0) {
  $aligned = "$OutApk.aligned.apk"
  if ($PageSizeKb -gt 0) { & "$buildTools\zipalign.exe" -f -P $PageSizeKb 4 $Unsigned $aligned }
  else { & "$buildTools\zipalign.exe" -f -p 4 $Unsigned $aligned }
  if ($LASTEXITCODE -ne 0) { throw "zipalign failed for $Unsigned" }
  & cmd /d /c "`"$buildTools\apksigner.bat`" sign --ks `"$ks`" --ks-pass pass:android --key-pass pass:android --ks-key-alias eggopt --out `"$OutApk`" `"$aligned`""
  if ($LASTEXITCODE -ne 0) { throw "apksigner failed for $OutApk" }
  Remove-Item -LiteralPath $aligned -Force
  & cmd /d /c "`"$buildTools\apksigner.bat`" verify `"$OutApk`" 2>&1" | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "apksigner verify failed for $OutApk" }
  if ($PageSizeKb -gt 0) { & "$buildTools\zipalign.exe" -c -P $PageSizeKb 4 $OutApk | Out-Null }
  else { & "$buildTools\zipalign.exe" -c -p 4 $OutApk | Out-Null }
  if ($LASTEXITCODE -ne 0) { throw "zipalign -c failed for $OutApk" }
  Write-Host "  signed+aligned+verified: $OutApk"
}

$outDir = Reset-Dir "$ws\out\guest-v4"
$tmpDir = Reset-Dir "$ws\work\guest-v4-tmp"
$dexDir = Reset-Dir "$ws\work\guest-v4-dex"

$v3EmuIn = "$ws\out\guest-v3\egg-10.2.30-guest-v3-standalone-arm64.apk"
$v3DevIn = "$ws\out\guest-v3\egg-10.2.30-guest-v3-standalone-arm64-device.apk"
$hbcSource = "$ws\work\opt-tmp\index.android.bundle.hbc"

foreach ($f in @($v3EmuIn, $hbcSource)) {
  if (-not (Test-Path -LiteralPath $f)) { throw "Missing input: $f" }
}

# ---------------------------------------------------------------------------
# 1. Patch RavPassApp.onCreate to pre-warm BusNearBySdk + ReactHost.start()
# ---------------------------------------------------------------------------
Write-Step "Decoding guest-v3 DEX and patching RavPassApp.onCreate"
& "$javaHome\bin\java.exe" -Xmx2g -jar $apktoolJar d -r -f -o $dexDir $v3EmuIn 2>&1 | Select-Object -Last 4
if ($LASTEXITCODE -ne 0) { throw "apktool decode failed" }

$ravSmali = Join-Path $dexDir "smali\co\hopon\ravpass\RavPassApp.smali"
$text = [System.IO.File]::ReadAllText($ravSmali)
$pattern = '(?ms)^\.method public final onCreate\(\)V\r?\n.*?^\.end method'
$m = [regex]::Matches($text, $pattern)
if ($m.Count -ne 1) { throw "Expected 1 RavPassApp.onCreate, found $($m.Count)" }

$replacement = @'
.method public final onCreate()V
    .locals 3

    invoke-super {p0}, Landroid/app/Application;->onCreate()V

    invoke-static {p0}, Lco/hopon/ravpass/g;->c(Landroid/content/ContextWrapper;)Ljava/lang/String;

    move-result-object v0

    invoke-static {}, Lco/hopon/busnearby_sdk/BusNearBySdk;->getInstance()Lco/hopon/busnearby_sdk/BusNearBySdk;

    move-result-object v1

    invoke-virtual {p0}, Landroid/content/Context;->getApplicationContext()Landroid/content/Context;

    move-result-object v2

    invoke-virtual {v1, v2, v0}, Lco/hopon/busnearby_sdk/BusNearBySdk;->setLanguage(Landroid/content/Context;Ljava/lang/String;)V

    sget-object v0, Ljava/lang/Boolean;->FALSE:Ljava/lang/Boolean;

    invoke-virtual {v1, v0}, Lco/hopon/busnearby_sdk/BusNearBySdk;->setDebugEnv(Ljava/lang/Boolean;)V

    const-string v0, ""

    invoke-virtual {v1, v0}, Lco/hopon/busnearby_sdk/BusNearBySdk;->setUserKey(Ljava/lang/String;)V

    invoke-virtual {v1, p0}, Lco/hopon/busnearby_sdk/BusNearBySdk;->initApplication(Landroid/app/Application;)V

    invoke-virtual {v1}, Lco/hopon/busnearby_sdk/BusNearBySdk;->getReactHost()Lcom/facebook/react/ReactHost;

    move-result-object v0

    if-eqz v0, :cond_done

    invoke-interface {v0}, Lcom/facebook/react/ReactHost;->start()Lcom/facebook/react/interfaces/TaskInterface;

    :cond_done
    return-void
.end method
'@

$patched = [regex]::Replace($text, $pattern, $replacement.Replace('$', '$$'), 1)
[System.IO.File]::WriteAllText($ravSmali, $patched, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "  patched RavPassApp.onCreate (early initApplication + ReactHost.start)"

$rebuiltDexApk = Join-Path $tmpDir "dex-rebuilt.apk"
& "$javaHome\bin\java.exe" -Xmx2g -jar $apktoolJar b -o $rebuiltDexApk $dexDir 2>&1 | Select-Object -Last 6
if ($LASTEXITCODE -ne 0) { throw "apktool build failed" }

$dex1 = Join-Path $tmpDir "classes.dex"
$dex2 = Join-Path $tmpDir "classes2.dex"
$dex3 = Join-Path $tmpDir "classes3.dex"
Extract-ZipEntry $rebuiltDexApk "classes.dex" $dex1
Extract-ZipEntry $v3EmuIn "classes2.dex" $dex2
Extract-ZipEntry $v3EmuIn "classes3.dex" $dex3
Write-Host "  classes.dex=$(Get-Sha256 $dex1)"

# ---------------------------------------------------------------------------
# 2. Patch AndroidManifest.xml via APKEditor XML decode + build
# ---------------------------------------------------------------------------
function Patch-ManifestXml([string]$ManifestPath) {
  [xml]$xml = [System.IO.File]::ReadAllText($ManifestPath, [System.Text.Encoding]::UTF8)
  $ns = "http://schemas.android.com/apk/res/android"
  $app = $xml.manifest.application

  # 2a. Move MAIN/LAUNCHER from RPMainActivity to co.hopon.busnearby_sdk.MainActivity
  $rpAct = $app.activity | Where-Object { $_.GetAttribute("name", $ns) -eq "co.hopon.activity.RPMainActivity" }
  $bnbAct = $app.activity | Where-Object { $_.GetAttribute("name", $ns) -eq "co.hopon.busnearby_sdk.MainActivity" }
  if (-not $rpAct -or -not $bnbAct) { throw "Could not locate RPMainActivity or busnearby_sdk.MainActivity" }

  $mainFilter = $null
  foreach ($f in @($rpAct.'intent-filter')) {
    $hasMain = ($f.action | Where-Object { $_.GetAttribute("name", $ns) -eq "android.intent.action.MAIN" }) -ne $null
    $hasLauncher = ($f.category | Where-Object { $_.GetAttribute("name", $ns) -eq "android.intent.category.LAUNCHER" }) -ne $null
    if ($hasMain -and $hasLauncher) { $mainFilter = $f; break }
  }
  if (-not $mainFilter) { throw "MAIN/LAUNCHER intent-filter not found on RPMainActivity" }
  $rpAct.RemoveChild($mainFilter) | Out-Null
  $bnbAct.SetAttribute("exported", $ns, "true") | Out-Null
  $bnbAct.SetAttribute("label", $ns, "@string/app_name") | Out-Null
  $bnbAct.AppendChild($mainFilter) | Out-Null
  Write-Host "  moved MAIN/LAUNCHER to co.hopon.busnearby_sdk.MainActivity"

  # 2b. Remove dead ContentProviders (SMSProvider, PicassoProvider, RNFB Crashlytics)
  $removeProviders = @(
    "co.hopon.common.database.SMSProvider",
    "com.squareup.picasso.PicassoProvider",
    "io.invertase.firebase.crashlytics.ReactNativeFirebaseCrashlyticsInitProvider"
  )
  foreach ($p in @($app.provider)) {
    $name = $p.GetAttribute("name", $ns)
    if ($removeProviders -contains $name) {
      $app.RemoveChild($p) | Out-Null
      Write-Host "  removed provider: $name"
    }
    elseif ($name -eq "androidx.startup.InitializationProvider") {
      foreach ($md in @($p.'meta-data')) {
        $mdName = $md.GetAttribute("name", $ns)
        if ($mdName -eq "androidx.work.WorkManagerInitializer") {
          $p.RemoveChild($md) | Out-Null
          Write-Host "  removed androidx-startup initializer: $mdName"
        }
      }
    }
  }

  # 2c. Strip telemetry/FIAM/Crashlytics/Analytics/Sessions registrars from ComponentDiscoveryService
  $removeRegistrars = @(
    "com.google.firebase.components:com.google.firebase.inappmessaging.display.FirebaseInAppMessagingDisplayKtxRegistrar",
    "com.google.firebase.components:com.google.firebase.inappmessaging.display.FirebaseInAppMessagingDisplayRegistrar",
    "com.google.firebase.components:com.google.firebase.inappmessaging.FirebaseInAppMessagingKtxRegistrar",
    "com.google.firebase.components:com.google.firebase.inappmessaging.FirebaseInAppMessagingRegistrar",
    "com.google.firebase.components:com.google.firebase.crashlytics.ndk.CrashlyticsNdkRegistrar",
    "com.google.firebase.components:com.google.firebase.crashlytics.FirebaseCrashlyticsKtxRegistrar",
    "com.google.firebase.components:com.google.firebase.crashlytics.CrashlyticsRegistrar",
    "com.google.firebase.components:com.google.firebase.analytics.connector.internal.AnalyticsConnectorRegistrar",
    "com.google.firebase.components:com.google.firebase.sessions.FirebaseSessionsRegistrar",
    "com.google.firebase.components:com.google.firebase.abt.component.AbtRegistrar",
    "com.google.firebase.components:com.google.firebase.datatransport.TransportRegistrar"
  )
  $cds = $app.service | Where-Object { $_.GetAttribute("name", $ns) -eq "com.google.firebase.components.ComponentDiscoveryService" }
  if (-not $cds) { throw "ComponentDiscoveryService not found" }
  $removedRegs = 0
  foreach ($md in @($cds.'meta-data')) {
    $mdName = $md.GetAttribute("name", $ns)
    if ($removeRegistrars -contains $mdName) {
      $cds.RemoveChild($md) | Out-Null
      $removedRegs++
    }
  }
  Write-Host "  removed $removedRegs Firebase telemetry/crash/FIAM ComponentRegistrars"

  # 2d. Disable analytics & messaging auto-init meta-data flags
  $metaOverrides = @{
    "app_data_collection_default_enabled" = "false"
    "firebase_analytics_collection_enabled" = "false"
    "firebase_analytics_collection_deactivated" = "true"
    "google_analytics_ssaid_collection_enabled" = "false"
    "google_analytics_automatic_screen_reporting_enabled" = "false"
    "firebase_messaging_auto_init_enabled" = "false"
  }
  foreach ($md in @($app.'meta-data')) {
    $mdName = $md.GetAttribute("name", $ns)
    if ($metaOverrides.ContainsKey($mdName)) {
      $md.SetAttribute("value", $ns, $metaOverrides[$mdName]) | Out-Null
    }
  }
  Write-Host "  disabled analytics & messaging auto-init meta-data"

  $settings = New-Object System.Xml.XmlWriterSettings
  $settings.Encoding = New-Object System.Text.UTF8Encoding($false)
  $settings.Indent = $true
  $writer = [System.Xml.XmlWriter]::Create($ManifestPath, $settings)
  try { $xml.Save($writer) } finally { $writer.Close() }
}

function Build-Variant([string]$InApk, [string]$OutApk, [int]$PageSizeKb, [string]$Label) {
  Write-Step "Building guest-v4 ($Label)"
  $xmlDir = Reset-Dir (Join-Path $tmpDir "xml-$Label")
  $decLog = Join-Path $tmpDir "apkeditor-dec-$Label.log"
  & cmd /d /c "`"$javaHome\bin\java.exe`" -Xmx2g -jar `"$apkEditorJar`" d -t xml -dex -keep-res-path -f -i `"$InApk`" -o `"$xmlDir`" > `"$decLog`" 2>&1"
  if ($LASTEXITCODE -ne 0) { Get-Content $decLog -Tail 12; throw "APKEditor decode failed ($Label)" }

  Patch-ManifestXml (Join-Path $xmlDir "AndroidManifest.xml")

  $builtRaw = Join-Path $tmpDir "built-$Label-raw.apk"
  $bldLog = Join-Path $tmpDir "apkeditor-bld-$Label.log"
  & cmd /d /c "`"$javaHome\bin\java.exe`" -Xmx2g -jar `"$apkEditorJar`" b -f -i `"$xmlDir`" -o `"$builtRaw`" > `"$bldLog`" 2>&1"
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $builtRaw)) { Get-Content $bldLog -Tail 12; throw "APKEditor build failed ($Label)" }

  # Extract compiled AndroidManifest.xml and repack into the original v3 APK so all lib/res/alignment stay pristine
  $newManifest = Join-Path $tmpDir "AndroidManifest-$Label.bin"
  Extract-ZipEntry $builtRaw "AndroidManifest.xml" $newManifest

  $repacked = Join-Path $tmpDir "repacked-$Label.apk"
  Invoke-RepackApk $InApk $repacked @(
    ("AndroidManifest.xml={0}:DEFLATED" -f $newManifest),
    ("classes.dex={0}:STORED" -f $dex1),
    ("classes2.dex={0}:STORED" -f $dex2),
    ("classes3.dex={0}:STORED" -f $dex3),
    ("assets/index.android.bundle={0}:STORED" -f $hbcSource)
  )
  Invoke-SignAndAlign $repacked $OutApk $PageSizeKb
}

$emuOut = Join-Path $outDir "egg-10.2.30-guest-v4-standalone-arm64.apk"
Build-Variant $v3EmuIn $emuOut 0 "emulator"

if (-not $SkipDeviceStandalone -and (Test-Path -LiteralPath $v3DevIn)) {
  $devOut = Join-Path $outDir "egg-10.2.30-guest-v4-standalone-arm64-device.apk"
  Build-Variant $v3DevIn $devOut 16 "device"
}

Write-Step "Verifying guest-v4 outputs"
$aapt2 = "$buildTools\aapt2.exe"
foreach ($apk in (Get-ChildItem -LiteralPath $outDir -Filter *.apk)) {
  $badging = & $aapt2 dump badging $apk.FullName
  $launch = ($badging | Select-String "^launchable-activity:") -join ''
  Write-Host ("  {0} ({1:N0} bytes) SHA256={2}" -f $apk.Name, $apk.Length, (Get-Sha256 $apk.FullName))
  Write-Host ("    $launch")
  $z = [System.IO.Compression.ZipFile]::OpenRead($apk.FullName)
  try {
    foreach ($en in @("classes.dex", "classes2.dex", "classes3.dex", "assets/index.android.bundle")) {
      $e = $z.GetEntry($en)
      if (-not $e -or $e.Length -ne $e.CompressedLength) { throw "$en is not STORED in $($apk.Name)" }
    }
    Write-Host "    all 3 DEX files + HBC bundle verified STORED"
  } finally { $z.Dispose() }
}
Write-Host "`nDone."
