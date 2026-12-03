#!/usr/bin/env python3
"""Version-resilient AndroidManifest.xml patcher for APKEditor XML output."""
import sys
import xml.etree.ElementTree as ET

ANDROID_NS = "http://schemas.android.com/apk/res/android"
ET.register_namespace("android", ANDROID_NS)


def a(name: str) -> str:
    return f"{{{ANDROID_NS}}}{name}"


REMOVE_PROVIDERS = {
    "co.hopon.common.database.SMSProvider",
    "com.squareup.picasso.PicassoProvider",
    "io.invertase.firebase.crashlytics.ReactNativeFirebaseCrashlyticsInitProvider",
}

REMOVE_REGISTRARS = {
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
    "com.google.firebase.components:com.google.firebase.datatransport.TransportRegistrar",
}

META_OVERRIDES = {
    "app_data_collection_default_enabled": "false",
    "firebase_analytics_collection_enabled": "false",
    "firebase_analytics_collection_deactivated": "true",
    "google_analytics_ssaid_collection_enabled": "false",
    "google_analytics_automatic_screen_reporting_enabled": "false",
    "firebase_messaging_auto_init_enabled": "false",
}


def patch_manifest(manifest_path, *, extract_native_libs=None, version_name=None,
                   version_code=None, configure_only=False):
    tree = ET.parse(manifest_path)
    root = tree.getroot()
    app = root.find("application")
    if app is None:
        raise RuntimeError("<application> not found in AndroidManifest.xml")
    if extract_native_libs is not None:
        app.set(a("extractNativeLibs"), "true" if extract_native_libs else "false")
    if version_name is not None:
        root.set(a("versionName"), version_name)
    if version_code is not None:
        root.set(a("versionCode"), str(version_code))
    if configure_only:
        tree.write(manifest_path, encoding="utf-8", xml_declaration=True)
        return

    # 1. Move MAIN/LAUNCHER from RPMainActivity to co.hopon.busnearby_sdk.MainActivity
    rp_act = None
    bnb_act = None
    for act in app.findall("activity"):
        name = act.get(a("name"))
        if name == "co.hopon.activity.RPMainActivity":
            rp_act = act
        elif name == "co.hopon.busnearby_sdk.MainActivity":
            bnb_act = act
    if rp_act is None or bnb_act is None:
        raise RuntimeError("Could not find RPMainActivity or busnearby_sdk.MainActivity")

    main_filter = None
    for flt in list(rp_act.findall("intent-filter")):
        has_main = any(act.get(a("name")) == "android.intent.action.MAIN" for act in flt.findall("action"))
        has_launcher = any(cat.get(a("name")) == "android.intent.category.LAUNCHER" for cat in flt.findall("category"))
        if has_main and has_launcher:
            main_filter = flt
            break
    if main_filter is None:
        raise RuntimeError("MAIN/LAUNCHER intent-filter not found on RPMainActivity")

    rp_act.remove(main_filter)
    bnb_act.set(a("exported"), "true")
    bnb_act.set(a("label"), "@string/app_name")
    bnb_act.append(main_filter)
    print("[ok] Moved MAIN/LAUNCHER to co.hopon.busnearby_sdk.MainActivity")

    # 2. Remove dead ContentProviders + WorkManagerInitializer
    for prov in list(app.findall("provider")):
        name = prov.get(a("name"))
        if name in REMOVE_PROVIDERS:
            app.remove(prov)
            print(f"[ok] Removed provider: {name}")
        elif name == "androidx.startup.InitializationProvider":
            for md in list(prov.findall("meta-data")):
                if md.get(a("name")) == "androidx.work.WorkManagerInitializer":
                    prov.remove(md)
                    print("[ok] Removed androidx-startup initializer: androidx.work.WorkManagerInitializer")

    # 3. Strip heavy Firebase telemetry/crash/FIAM ComponentRegistrars
    removed_regs = 0
    for svc in app.findall("service"):
        if svc.get(a("name")) == "com.google.firebase.components.ComponentDiscoveryService":
            for md in list(svc.findall("meta-data")):
                if md.get(a("name")) in REMOVE_REGISTRARS:
                    svc.remove(md)
                    removed_regs += 1
    print(f"[ok] Removed {removed_regs} Firebase telemetry/crash/FIAM ComponentRegistrars")

    # 4. Disable analytics & messaging auto-init flags
    overrides = 0
    for md in app.findall("meta-data"):
        name = md.get(a("name"))
        if name in META_OVERRIDES:
            md.set(a("value"), META_OVERRIDES[name])
            overrides += 1
    print(f"[ok] Updated {overrides} analytics/messaging auto-init meta-data entries")

    # 5. Request largeHeap to reduce blocking NativeAlloc GC pauses during RN + Maps startup
    app.set(a("largeHeap"), "true")
    print("[ok] Enabled android:largeHeap=true on <application>")

    tree.write(manifest_path, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: patch_manifest.py <AndroidManifest.xml>")
    patch_manifest(sys.argv[1])
