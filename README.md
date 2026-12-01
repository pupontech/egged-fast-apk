# Egged (`com.egged.egg` 10.2.30) — Fast Guest Route-Planner Build (`guest-v4`)

An optimized, login-free standalone ARM64 build of the Egged / Bus Nearby Android app (`com.egged.egg` v10.2.30) focused on cutting cold-start time by **~3.0 seconds (2.3× faster to interactive map, 2.9× faster to JS ready)** while preserving live transit route planning, station search, live vehicle arrivals, and informational fares.

---

## Auto-Updates with Obtainium (Recommended)

This repository automatically checks for new `com.egged.egg` versions every 12 hours via [GitHub Actions](.github/workflows/build-release.yml), patches & compiles the new release with the **same persistent signing key**, and publishes it to GitHub Releases so **Obtainium** can update it in place.

### Setup in Obtainium
1. Open **Obtainium** → **Add App**
2. Paste the repository URL:
   ```
   https://github.com/pupontech/egged-fast-apk
   ```
3. Under **Filter APKs by Regular Expression**, enter:
   ```
   arm64-device\.apk$
   ```
4. Tap **Add** (or import [`obtainium-config.json`](obtainium-config.json) via Obtainium → **Import/Export**).

*(First-time install only: uninstall the official Play Store version of `com.egged.egg` first because this build uses a different signing key. All future updates from this repo will install in place.)*

---

## Manual Download

Download from the **[Latest Release](https://github.com/pupontech/egged-fast-apk/releases/latest)**:

| APK | Target | Size | SHA-256 |
| :--- | :--- | ---: | :--- |
| **[`egg-guest-v4-arm64-device.apk`](https://github.com/pupontech/egged-fast-apk/releases/download/v10.2.30-guest-v4/egg-guest-v4-arm64-device.apk)** | **Real ARM64 Android phones** (`extractNativeLibs=false`, 16 KB page-aligned) | 62.9 MB | `1B2FAF49A60B9E290CB776C113FFAC8338B8BDD70A73E49A5208054373EB19DB` |
| **[`egg-guest-v4-arm64.apk`](https://github.com/pupontech/egged-fast-apk/releases/download/v10.2.30-guest-v4/egg-guest-v4-arm64.apk)** | **Android Emulators / fallback** (`extractNativeLibs=true`) | 49.3 MB | `FBD9E36856AB1E5948AE0BEC78F2DE023EC67554C9CA4912E16393537B301616` |

> **Install note:** Signed with a local test key. You must **uninstall the official Play Store version** of `com.egged.egg` first (it cannot update in place). Requires Android 9+ (`minSdk 28`, ARM64).

---

## Performance Benchmarks

All benchmarks were run back-to-back on an **Android 14 emulator (`emulator-5554`, ARM64 translation)** using [`scripts/run_full_benchmark.ps1`](scripts/run_full_benchmark.ps1). To measure an apples-to-apples baseline on the exact same planner screen, `control-skip-login` keeps **100% of the original unoptimized app** (plain compressed JS bundle, all original SDKs/providers, `Level.BODY` HTTP logging) and adds *only* a login-skip trampoline.

### 1. Cold Launch Comparison (4-Run Medians)

| Metric | Original Unoptimized (`control-skip-login`) | `guest-v3` | **`guest-v4`** | Improvement vs. Original |
| :--- | ---: | ---: | ---: | :--- |
| **First frame (`Displayed`)** | 1,171 ms *(2nd activity)* | 687 ms | **510 ms** | **-661 ms (-56.5% · 2.3× faster)** |
| **Process → JS (`BusNearbySDK`)** | 3,623 ms | 1,396 ms | **1,238 ms** | **-2,385 ms (-65.8% · 2.9× faster)** |
| **Process → Interactive Map Ready** | 5,196 ms | 2,598 ms | **2,238 ms** | **-2,958 ms (-56.9% · 2.3× faster)** |

*(For reference, the original native welcome/login screen `RPMainActivity` took **2,814 ms** just to reach first `Displayed` before login or Bus Nearby even started. Physical ARM64 phones will be faster than these ARM-translated emulator timings.)*

### 2. In-App Page & Area Transitions (`agent-device --settle`)

| Transition | Original (`control-skip-login`) | **`guest-v4`** | Delta |
| :--- | ---: | ---: | ---: |
| Home: `FAVORITES` → `NEARBY ROUTES` | 1,005 ms | **623 ms** | -382 ms (-38%) |
| Home: `NEARBY ROUTES` → `FAVORITES` | 1,055 ms | 1,150 ms | +95 ms |
| Home → Search / Directions | 579 ms | 1,396 ms | +817 ms *(first-mount jitter)* |
| Search: `DIRECTIONS` → `LINES` | 1,121 ms | **975 ms** | -146 ms (-13%) |
| Search: `LINES` → `STATIONS` | 1,574 ms | **1,316 ms** | -258 ms (-16%) |
| Search: `STATIONS` → `DIRECTIONS` | 1,120 ms | **1,068 ms** | -52 ms (-5%) |
| Directions: Open origin input | 1,061 ms | **1,038 ms** | -23 ms (-2%) |
| Autocomplete: Type `"Dizengoff Center"` | 658 ms | **653 ms** | -5 ms *(network)* |
| Select origin station | 999 ms | **968 ms** | -31 ms (-3%) |
| Autocomplete: Type `"Savidor"` | 760 ms | **748 ms** | -12 ms *(network)* |
| Select destination → Route results | 906 ms | 911 ms | +5 ms *(network)* |
| **Total (all 11 transitions)** | **10,838 ms** | **10,846 ms** | **~0%** |

**Takeaway:** Cold launch is dramatically faster (**~3.0 seconds saved every launch**). Once Hermes and the JS bundle are loaded into memory, in-app page navigation and network-bound searches perform similarly because both builds run the same Bus Nearby React Native views, Google Maps SDK, and live `app.busnearby.co.il` backend.

Raw logs: [`benchmarks/full-control-skip-login.json`](benchmarks/full-control-skip-login.json) · [`benchmarks/full-guest-v4.json`](benchmarks/full-guest-v4.json) · [`benchmarks/guest-v3-ab.json`](benchmarks/guest-v3-ab.json) · [`benchmarks/guest-v4-ab.json`](benchmarks/guest-v4-ab.json)

---

## Optimizations Applied

1. **Precompiled Hermes Bytecode (`STORED` + 4 KB aligned)**
   - The shipped app bundled **4.58 MB of plain minified JS** (`DEFLATED`) despite shipping Hermes VM (`libhermesvm.so`, HBC v98), forcing zlib decompression + runtime lexing/parsing/compilation on every cold start.
   - Precompiled `assets/index.android.bundle` with `hermes-compiler` to **HBC v98** (5.57 MB) and stored uncompressed (`STORED`) for direct `mmap`.
2. **Zero-Copy Uncompressed DEX (`STORED`)**
   - Stored all three DEX files (`classes.dex`, `classes2.dex`, `classes3.dex`) uncompressed and aligned so ART memory-maps them directly instead of decompressing 14.2 MB of React Native / Hermes / app bytecode into RAM on cold start.
3. **Direct Launcher (`AndroidManifest.xml`)**
   - Moved `MAIN`/`LAUNCHER` directly onto `co.hopon.busnearby_sdk.MainActivity`, eliminating the `RPMainActivity` trampoline hop (`RPMainActivity` is kept for deep links).
4. **Stripped Pre-Application Bloat & Telemetry**
   - Replaced `RavPassApp.onCreate()` to skip Braze, AppsFlyer, RavPass/IsraPass account/payment SDKs, FirebaseAnalytics, and the 2× throwaway `WebView` locale workaround.
   - Removed 11 unused Firebase `ComponentRegistrar`s from `ComponentDiscoveryService` (Crashlytics + `libcrashlytics.so`, Analytics, In-App Messaging + startup campaign fetch, Sessions, ABT, DataTransport).
   - Removed unused `ContentProvider`s (`SMSProvider`, `PicassoProvider`, `ReactNativeFirebaseCrashlyticsInitProvider`, and `WorkManagerInitializer`) and disabled analytics/messaging auto-init flags.
5. **Early React Native Pre-Warm**
   - Calls `BusNearBySdk.initApplication(this)` and `ReactHost.start()` in `RavPassApp.onCreate()` so `ReactInstance` creation and Hermes bundle loading overlap with `MainActivity` creation on the background thread.
6. **Production HTTP Logging Disabled**
   - Patched both `HttpLoggingInterceptor.Level.BODY` call sites in `RavPass.<init>` to `Level.NONE`.
7. **Guest Route-Planning UI Cleanup**
   - Passes `hideQR=true` and `hideDrawer=true` to the Bus Nearby launch options bundle and sets an empty `userKey` (the `app.busnearby.co.il/directions` endpoint returns full transit plans and fares without authentication).

---

## Known Limitations & Trade-offs

- **Route planning only:** Account sign-in, Rav-Pass/IsraPass payments, QR validation, ticketing, and the side drawer are bypassed/removed. Fare prices remain visible as informational only.
- **Verified features (emulator):** Direct cold launch to map/planner, station search autocomplete, transit route planning, route detail maps, and live vehicle arrival estimates (0 crashes).
- **Untested areas:** Physical phone performance, get-off reminders, favorites persistence across sessions, language switching, and long-term stability.
- **Standalone packaging:** Merged from the original 3-part XAPK split bundle (`base` + `arm64_v8a` + `xxhdpi`) using APKEditor 1.4.9 into a single standalone ARM64 APK.
