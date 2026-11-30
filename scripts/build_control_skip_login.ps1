$ErrorActionPreference = "Stop"
$ws = "C:\Users\Ay\.t3\scratch\2026-11-30-use-the-rea-reverse-engineer-ad11231f"
$javaHome   = "C:\Users\Ay\AppData\Local\Programs\jdk-21.0.12.1+1"
$buildTools = "C:\Users\Ay\.t3\tools\android-sdk\build-tools\35.0.0"
$apktoolJar = "$ws\tools\apktool_3.0.3.jar"
$ks         = "$ws\work\egg-opt.keystore"

$env:JAVA_HOME = $javaHome
$env:PATH = "$javaHome\bin;$buildTools;$env:PATH"

Add-Type -AssemblyName System.IO.Compression.FileSystem

$baseIn = "$ws\out\control-no-license\com.egged.egg.apk"
$armIn  = "$ws\out\control-no-license\config.arm64_v8a.apk"
$xxIn   = "$ws\out\control-no-license\config.xxhdpi.apk"

$outDir = "$ws\out\control-skip-login"
$tmpDir = "$ws\work\control-skip-login-tmp"
$dexDir = "$ws\work\control-skip-login-dex"
foreach ($d in @($outDir, $tmpDir, $dexDir)) {
  if (Test-Path -LiteralPath $d) { Remove-Item -LiteralPath $d -Recurse -Force }
  New-Item -ItemType Directory -Path $d | Out-Null
}

Write-Host "=== Decoding control-no-license DEX ==="
& "$javaHome\bin\java.exe" -Xmx2g -jar $apktoolJar d -r -f -o $dexDir $baseIn 2>&1 | Select-Object -Last 4
if ($LASTEXITCODE -ne 0) { throw "apktool decode failed" }

# Patch ONLY RPMainActivity.onCreate to skip login and open busnearby_sdk.MainActivity
# Everything else (RavPassApp.onCreate, plain JS bundle, Level.BODY logging, all providers) stays 100% original!
$rpmSmali = Join-Path $dexDir "smali\co\hopon\activity\RPMainActivity.smali"
$text = [System.IO.File]::ReadAllText($rpmSmali)
$anchor = 'invoke-super/range {p0 .. p1}, Landroidx/fragment/app/r;->onCreate(Landroid/os/Bundle;)V'
$idx = $text.IndexOf($anchor, [System.StringComparison]::Ordinal)
if ($idx -lt 0) { throw "Anchor not found in RPMainActivity.smali" }
$lineEnd = $text.IndexOf("`n", $idx)
$insert = @'

    new-instance v0, Landroid/content/Intent;

    invoke-virtual {p0}, Landroid/content/Context;->getApplicationContext()Landroid/content/Context;

    move-result-object v1

    const-class v2, Lco/hopon/busnearby_sdk/MainActivity;

    invoke-direct {v0, v1, v2}, Landroid/content/Intent;-><init>(Landroid/content/Context;Ljava/lang/Class;)V

    invoke-virtual {p0, v0}, Landroid/app/Activity;->startActivity(Landroid/content/Intent;)V

    invoke-virtual {p0}, Landroid/app/Activity;->finish()V

    return-void
'@
$patched = $text.Substring(0, $lineEnd + 1) + $insert + $text.Substring($lineEnd + 1)
[System.IO.File]::WriteAllText($rpmSmali, $patched, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "  patched RPMainActivity.onCreate (login-skip trampoline only)"

$rebuiltApk = Join-Path $tmpDir "dex-rebuilt.apk"
& "$javaHome\bin\java.exe" -Xmx2g -jar $apktoolJar b -o $rebuiltApk $dexDir 2>&1 | Select-Object -Last 5
if ($LASTEXITCODE -ne 0) { throw "apktool build failed" }

$newDex = Join-Path $tmpDir "classes.dex"
$z = [System.IO.Compression.ZipFile]::OpenRead($rebuiltApk)
try {
  [System.IO.Compression.ZipFileExtensions]::ExtractToFile($z.GetEntry("classes.dex"), $newDex, $true)
} finally { $z.Dispose() }

# Repack base with ONLY classes.dex updated (keep original DEFLATED plain JS bundle & compressed classes2/3.dex)
$unsigned = Join-Path $tmpDir "com.egged.egg.unsigned.apk"
& "$javaHome\bin\java.exe" "$ws\scripts\RepackApk.java" $baseIn $unsigned ("classes.dex={0}:STORED" -f $newDex)
if ($LASTEXITCODE -ne 0) { throw "RepackApk failed" }

$aligned = Join-Path $tmpDir "com.egged.egg.aligned.apk"
$baseOut = Join-Path $outDir "com.egged.egg.apk"
& "$buildTools\zipalign.exe" -f -p 4 $unsigned $aligned
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }
& cmd /d /c "`"$buildTools\apksigner.bat`" sign --ks `"$ks`" --ks-pass pass:android --key-pass pass:android --ks-key-alias eggopt --out `"$baseOut`" `"$aligned`""
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }
Copy-Item -LiteralPath $armIn -Destination (Join-Path $outDir "config.arm64_v8a.apk") -Force
Copy-Item -LiteralPath $xxIn  -Destination (Join-Path $outDir "config.xxhdpi.apk") -Force
Write-Host "=== Built control-skip-login split set in $outDir ==="
