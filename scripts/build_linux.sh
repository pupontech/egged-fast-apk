#!/usr/bin/env bash
set -euo pipefail

# Build guest-fast standalone ARM64 APKs from an input .xapk or .apk on Linux (GitHub Actions)
# Required env vars:
#   INPUT_FILE    - path to downloaded com.egged.egg.xapk or .apk
#   KEYSTORE_PATH - path to signing .keystore
#   KEYSTORE_PASS - keystore password
#   KEY_ALIAS     - key alias
#   KEY_PASS      - key password
#   APKTOOL_JAR   - path to apktool.jar
#   APKEDITOR_JAR - path to APKEditor.jar
#   HERMESC_BIN   - optional path to hermesc binary (compiled if plain JS bundle detected)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK_DIR="${WORK_DIR:-$(pwd)/build-work}"
DIST_DIR="${DIST_DIR:-$(pwd)/dist}"
rm -rf "$WORK_DIR" "$DIST_DIR"
mkdir -p "$WORK_DIR/splits" "$DIST_DIR"

echo "=== 1. Extracting APK / XAPK ==="
if [[ "$INPUT_FILE" == *.xapk ]] || unzip -l "$INPUT_FILE" | grep -q 'com\.egged\.egg\.apk'; then
  unzip -o -q "$INPUT_FILE" -d "$WORK_DIR/xapk"
  echo "  XAPK contents:"
  find "$WORK_DIR/xapk" -maxdepth 2 -name '*.apk' -print
  BASE_APK="$(find "$WORK_DIR/xapk" -name 'com.egged.egg.apk' -o -name 'base.apk' | head -n 1)"
  ARM64_APK="$(find "$WORK_DIR/xapk" -iname '*arm64*.apk' | head -n 1 || true)"
  DENSITY_APK="$(find "$WORK_DIR/xapk" -iname '*xxhdpi*.apk' | head -n 1 || true)"
  if [[ -z "$DENSITY_APK" ]]; then
    DENSITY_APK="$(find "$WORK_DIR/xapk" -iname '*xxxhdpi*.apk' -o -iname '*xhdpi*.apk' | head -n 1 || true)"
  fi
  [[ -n "$BASE_APK" ]] || { echo "Base APK not found in XAPK"; exit 1; }
  cp "$BASE_APK" "$WORK_DIR/splits/com.egged.egg.apk"
  if [[ -n "$ARM64_APK" ]]; then
    cp "$ARM64_APK" "$WORK_DIR/splits/config.arm64_v8a.apk"
  else
    # Copy any other non-base splits if APKPure bundled universal/other splits
    for extra in "$WORK_DIR"/xapk/*.apk; do
      [[ "$(basename "$extra")" == "$(basename "$BASE_APK")" ]] && continue
      cp "$extra" "$WORK_DIR/splits/$(basename "$extra")"
    done
  fi
  if [[ -n "$DENSITY_APK" ]]; then
    cp "$DENSITY_APK" "$WORK_DIR/splits/$(basename "$DENSITY_APK")"
  fi
  BASE_IN="$WORK_DIR/splits/com.egged.egg.apk"
else
  BASE_IN="$INPUT_FILE"
fi

BADGING="$(aapt2 dump badging "$BASE_IN")"
VERSION_NAME="$(echo "$BADGING" | sed -n "s/.*versionName='\([^']*\)'.*/\1/p" | head -n 1)"
VERSION_CODE="$(echo "$BADGING" | sed -n "s/.*versionCode='\([^']*\)'.*/\1/p" | head -n 1)"
echo "Detected versionName=$VERSION_NAME versionCode=$VERSION_CODE"

echo "=== 2. Checking / Compiling Hermes JS bundle ==="
unzip -o -q -j "$BASE_IN" "assets/index.android.bundle" -d "$WORK_DIR"
BUNDLE_RAW="$WORK_DIR/index.android.bundle"
BUNDLE_FINAL="$BUNDLE_RAW"
MAGIC="$(xxd -p -l 8 "$BUNDLE_RAW")"
if [[ "$MAGIC" == "c61fbc03c103191f" ]]; then
  echo "  Bundle is already Hermes HBC bytecode"
else
  echo "  Bundle is plain JS ($(stat -c%s "$BUNDLE_RAW") bytes); compiling with hermesc..."
  if [[ -n "${HERMESC_BIN:-}" && -x "$HERMESC_BIN" ]]; then
    "$HERMESC_BIN" -emit-binary -O -w -out "$WORK_DIR/index.android.bundle.hbc" "$BUNDLE_RAW"
    BUNDLE_FINAL="$WORK_DIR/index.android.bundle.hbc"
    echo "  Compiled HBC: $(stat -c%s "$BUNDLE_FINAL") bytes"
  else
    echo "  WARNING: HERMESC_BIN not available; keeping plain JS STORED"
  fi
fi

echo "=== 3. Patching DEX (apktool + patch_guest.py) ==="
java -Xmx2g -jar "$APKTOOL_JAR" d -r -f -o "$WORK_DIR/dex" "$BASE_IN"
python3 "$SCRIPT_DIR/patch_guest.py" "$WORK_DIR/dex"
java -Xmx2g -jar "$APKTOOL_JAR" b -o "$WORK_DIR/dex-rebuilt.apk" "$WORK_DIR/dex"

# Extract ALL classes*.dex (patched classes.dex + original classes2..N.dex)
mkdir -p "$WORK_DIR/dex-files"
unzip -o -q -j "$WORK_DIR/dex-rebuilt.apk" "classes*.dex" -d "$WORK_DIR/dex-files"

DEX_ARGS=()
for df in "$WORK_DIR"/dex-files/classes*.dex; do
  DEX_ARGS+=("$(basename "$df")=$df:STORED")
done

echo "=== 4. Repacking base split ==="
java "$SCRIPT_DIR/RepackApk.java" "$BASE_IN" "$WORK_DIR/base-patched.apk" \
  "${DEX_ARGS[@]}" \
  "assets/index.android.bundle=$BUNDLE_FINAL:STORED"

if [[ -d "$WORK_DIR/splits" && -f "$WORK_DIR/splits/config.arm64_v8a.apk" ]]; then
  cp "$WORK_DIR/base-patched.apk" "$WORK_DIR/splits/com.egged.egg.apk"
  MERGE_MODE="splits"
else
  MERGE_MODE="single"
fi

build_variant() {
  local label="$1"
  local extract_mode="$2"
  local page_kb="$3"
  local out_apk="$4"

  echo "=== 5. Building variant: $label (extractNativeLibs=$extract_mode) ==="
  local merged="$WORK_DIR/merged-$label.apk"
  if [[ "$MERGE_MODE" == "splits" ]]; then
    java -Xmx2g -jar "$APKEDITOR_JAR" m -i "$WORK_DIR/splits" -o "$merged" -extractNativeLibs "$extract_mode" -clean-meta -f
  else
    cp "$WORK_DIR/base-patched.apk" "$merged"
  fi

  local xml_dir="$WORK_DIR/xml-$label"
  java -Xmx2g -jar "$APKEDITOR_JAR" d -t xml -dex -keep-res-path -f -i "$merged" -o "$xml_dir"
  python3 "$SCRIPT_DIR/patch_manifest.py" "$xml_dir/AndroidManifest.xml"

  local xml_built="$WORK_DIR/xml-built-$label.apk"
  java -Xmx2g -jar "$APKEDITOR_JAR" b -f -i "$xml_dir" -o "$xml_built"
  unzip -o -q -j "$xml_built" "AndroidManifest.xml" -d "$WORK_DIR/manifest-$label"

  local repacked="$WORK_DIR/repacked-$label.apk"
  java "$SCRIPT_DIR/RepackApk.java" "$merged" "$repacked" \
    "AndroidManifest.xml=$WORK_DIR/manifest-$label/AndroidManifest.xml:DEFLATED" \
    "${DEX_ARGS[@]}" \
    "assets/index.android.bundle=$BUNDLE_FINAL:STORED"

  local aligned="$WORK_DIR/aligned-$label.apk"
  if [[ "$page_kb" -gt 0 ]]; then
    zipalign -f -P "$page_kb" 4 "$repacked" "$aligned"
  else
    zipalign -f -p 4 "$repacked" "$aligned"
  fi

  apksigner sign \
    --ks "$KEYSTORE_PATH" \
    --ks-pass "pass:$KEYSTORE_PASS" \
    --key-pass "pass:$KEY_PASS" \
    --ks-key-alias "$KEY_ALIAS" \
    --out "$out_apk" \
    "$aligned"

  apksigner verify "$out_apk"
  if [[ "$page_kb" -gt 0 ]]; then
    zipalign -c -P "$page_kb" 4 "$out_apk"
  else
    zipalign -c -p 4 "$out_apk"
  fi
  echo "  Verified: $out_apk ($(stat -c%s "$out_apk") bytes)"
}

DEV_APK="$DIST_DIR/egg-guest-v${VERSION_NAME}-arm64-device.apk"
EMU_APK="$DIST_DIR/egg-guest-v${VERSION_NAME}-arm64.apk"

build_variant "device" "false" 16 "$DEV_APK"
build_variant "emulator" "true" 0 "$EMU_APK"

(cd "$DIST_DIR" && sha256sum *.apk > SHA256SUMS.txt)
cat "$DIST_DIR/SHA256SUMS.txt"

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo "version_name=$VERSION_NAME" >> "$GITHUB_OUTPUT"
  echo "version_code=$VERSION_CODE" >> "$GITHUB_OUTPUT"
  echo "device_apk=$DEV_APK" >> "$GITHUB_OUTPUT"
  echo "emulator_apk=$EMU_APK" >> "$GITHUB_OUTPUT"
fi
