# Egged Fast Guest Route Planner

A standalone ARM64 build of Egged / Bus Nearby (`com.egged.egg`) that opens directly to the guest planner. It supports station search, transit routes, live arrival estimates, and informational fares.

## Downloads and updates

The automated `v10.2.30` release omitted the native libraries required to launch. Use the assets from [`v10.2.30-guest-v4`](https://github.com/pupontech/egged-fast-apk/releases/tag/v10.2.30-guest-v4) until a corrected release is promoted.

- `egg-guest-v4-arm64-device.apk` is the physical ARM64 phone build.
- `egg-guest-v4-arm64.apk` extracts its native libraries. Use it with an ARM64 emulator or an emulator with working ARM translation.

Android 9 or later is required. The official Play app uses a different signing certificate. Android requires removing that installation before installing this variant under the same package name. Removing the official app can erase its local data.

Once a corrected release is promoted, add `https://github.com/pupontech/egged-fast-apk` in Obtainium and enter `arm64-device\.apk$` under **Filter APKs by Regular Expression**, or import [`obtainium-config.json`](obtainium-config.json). Updates require a matching signing certificate and a higher Android version code.

## What the benchmark measured

These results describe four launches per build on an Android 14 emulator with ARM translation. The control retained the original SDK initialization and JavaScript bundle, with a planner trampoline and test packaging.

| Median startup milestone | Control | Local Guest v4 | Time saved |
| --- | ---: | ---: | ---: |
| Planner activity `Displayed` | 1,171 ms (second activity) | 510 ms | 661 ms |
| Process to JavaScript startup log | 3,623 ms | 1,238 ms | 2,385 ms |
| Process to map-ready callback | 5,196 ms | 2,238 ms | 2,958 ms |

The map callback marks initialization. The 11 recorded interaction settle times totaled 10.84 s for the control and 10.85 s for Guest v4. The data do not isolate the gain from removing sign-in or establish phone performance. See the [Guest v4 data](benchmarks/full-guest-v4.json) and [control data](benchmarks/full-control-skip-login.json).

Guest v4 opens the planner directly, precompiles the Hermes bundle, stores aligned DEX and bytecode, and starts the React host early. It skips account, payment, and selected analytics initialization. Fare information remains visible. Physical-phone performance, reminders, and other longer-term behavior are unverified.

## Build a candidate

Windows and Linux use the same [build pipeline](scripts/build_apks.py). Use a complete, publisher-signed ARM64 APK or XAPK. The builder checks the input certificate and actual native payload, matches Hermes bytecode to the native runtime, and checks both output APKs for their expected package, launcher, signing certificate, ABI, and alignment.

- Use Python 3.11+, Java 21, Android SDK Build-Tools 35.0.0, Apktool 3.0.3, APKEditor 1.4.9, and the Hermes compiler pinned in the candidate workflow. Set `APKTOOL_JAR`, `APKEDITOR_JAR`, and `HERMESC_BIN` to the installed files. Put `aapt2`, `apksigner`, and `zipalign` on PATH or set `AAPT2`, `APKSIGNER`, and `ZIPALIGN` to their full paths.
- Set `KEYSTORE_PATH`, `KEYSTORE_PASS`, `KEY_PASS`, `KEY_ALIAS`, and the public fingerprint `EXPECTED_RELEASE_SIGNER_SHA256`. Use a disposable key for local verification and the persistent release key for update candidates.
- On Linux set `INPUT_FILE` and run `bash scripts/build_linux.sh`. On Windows run `scripts\build_guest_v4.ps1 -InputApk <path> -OutputDirectory <directory>`. Each build needs a fresh output directory. The default is `dist`. Set `WORK_DIR` to an accessible workspace directory if the Hermes compiler cannot write to the system temp folder.

Run the offline checks with:

```text
python -B -m unittest discover -s scripts/tests -p "test_*.py"
powershell -NoProfile -File scripts/tests/test_benchmark_parser.ps1
```

## Test and promote

The [candidate workflow](.github/workflows/build-release.yml) checks upstream every 12 hours and prepares an artifact when a new build is needed. Set the repository variable `RELEASE_SIGNER_SHA256` to the existing release certificate fingerprint. A download with the wrong ABI fails before building.

For a repair of upstream `10.2.30`, dispatch **Build Release Candidate** with a verified ARM64 download, `release_version_name=10.2.30.1`, and `release_version_code=400001137` if it is still greater than the codes already promoted.

Download the candidate artifact. Install or update its exact phone APK on a physical ARM64 device, open the planner, search for a station, and render a transit route. Record the phone, Android version, and results. Dispatch **Promote Runtime-Smoked Release Candidate** with the candidate run ID, the SHA-256 from `candidate.sha256`, and evidence in the form `device=...; android=...; install=...; launch=...; route=...`. The [promotion workflow](.github/workflows/publish-release.yml) verifies provenance and both APKs before creating a new release.

To measure the emulator variant, install the APK on an emulator opened in the T3 Device panel and pass the session’s `agent-device` command to the benchmark:

```powershell
.\scripts\run_full_benchmark.ps1 -Label guest-v4 -DeviceSerial emulator-5554 -AgentDevice <command-path> -ApkPath <apk-path>
```

The runner checks the installed APK hash and records cold launches and same-process reopens separately. `-Smoke` checks startup and entry to search. The full run also verifies station results and a rendered route.
