#!/usr/bin/env python3
"""Version-resilient smali patcher for com.egged.egg guest-fast builds."""
import pathlib
import re
import sys


def find_smali(dex_root: pathlib.Path, rel_path: str) -> pathlib.Path | None:
    for smali_dir in sorted(dex_root.glob("smali*")):
        p = smali_dir / rel_path
        if p.is_file():
            return p
    return None


def patch_pairip_license(dex_root: pathlib.Path) -> None:
    p = find_smali(dex_root, "com/pairip/application/Application.smali")
    if not p:
        print("[skip] PairIP Application.smali not found")
        return
    text = p.read_text(encoding="utf-8")
    new_text, n = re.subn(
        r"^[ \t]*invoke-static \{[^}]+\}, Lcom/pairip/licensecheck/LicenseClient;->checkLicense\(Landroid/content/Context;\)V\r?\n",
        "",
        text,
        flags=re.MULTILINE,
    )
    if n:
        p.write_text(new_text, encoding="utf-8")
        print(f"[ok] PairIP: removed {n} startup LicenseClient.checkLicense call(s)")
    else:
        print("[skip] PairIP: no checkLicense call found")


def patch_ravpass_app(dex_root: pathlib.Path) -> None:
    p = find_smali(dex_root, "co/hopon/ravpass/RavPassApp.smali")
    if not p:
        raise RuntimeError("RavPassApp.smali not found")
    text = p.read_text(encoding="utf-8")
    m = re.search(
        r"(?ms)^\.method public (?:final )?onCreate\(\)V\r?\n.*?^\.end method",
        text,
    )
    if not m:
        raise RuntimeError("RavPassApp.onCreate() not found")

    # Dynamically extract the obfuscated language helper call, e.g.:
    #   invoke-static {p0}, Lco/hopon/ravpass/g;->c(Landroid/content/ContextWrapper;)Ljava/lang/String;
    lang_m = re.search(
        r"invoke-static \{[^}]+\}, (Lco/hopon/ravpass/[^;]+;->[^(]+\(Landroid/content/ContextWrapper;\)Ljava/lang/String;)",
        m.group(0),
    )
    lang_call = lang_m.group(1) if lang_m else "Lco/hopon/ravpass/g;->c(Landroid/content/ContextWrapper;)Ljava/lang/String;"

    replacement = f""".method public final onCreate()V
    .locals 3

    invoke-super {{p0}}, Landroid/app/Application;->onCreate()V

    invoke-static {{p0}}, {lang_call}

    move-result-object v0

    invoke-static {{}}, Lco/hopon/busnearby_sdk/BusNearBySdk;->getInstance()Lco/hopon/busnearby_sdk/BusNearBySdk;

    move-result-object v1

    invoke-virtual {{p0}}, Landroid/content/Context;->getApplicationContext()Landroid/content/Context;

    move-result-object v2

    invoke-virtual {{v1, v2, v0}}, Lco/hopon/busnearby_sdk/BusNearBySdk;->setLanguage(Landroid/content/Context;Ljava/lang/String;)V

    sget-object v0, Ljava/lang/Boolean;->FALSE:Ljava/lang/Boolean;

    invoke-virtual {{v1, v0}}, Lco/hopon/busnearby_sdk/BusNearBySdk;->setDebugEnv(Ljava/lang/Boolean;)V

    const-string v0, ""

    invoke-virtual {{v1, v0}}, Lco/hopon/busnearby_sdk/BusNearBySdk;->setUserKey(Ljava/lang/String;)V

    invoke-virtual {{v1, p0}}, Lco/hopon/busnearby_sdk/BusNearBySdk;->initApplication(Landroid/app/Application;)V

    invoke-virtual {{v1}}, Lco/hopon/busnearby_sdk/BusNearBySdk;->getReactHost()Lcom/facebook/react/ReactHost;

    move-result-object v0

    if-eqz v0, :cond_done

    invoke-interface {{v0}}, Lcom/facebook/react/ReactHost;->start()Lcom/facebook/react/interfaces/TaskInterface;

    :cond_done
    return-void
.end method"""

    new_text = text[: m.start()] + replacement + text[m.end() :]
    p.write_text(new_text, encoding="utf-8")
    print(f"[ok] RavPassApp.onCreate replaced (lang helper: {lang_call})")


def patch_rpmain_trampoline(dex_root: pathlib.Path) -> None:
    p = find_smali(dex_root, "co/hopon/activity/RPMainActivity.smali")
    if not p:
        print("[skip] RPMainActivity.smali not found")
        return
    text = p.read_text(encoding="utf-8")
    m = re.search(
        r"(?ms)^\.method [^\n]*\bonCreate\(Landroid/os/Bundle;\)V\r?\n.*?^\.end method",
        text,
    )
    if not m:
        raise RuntimeError("RPMainActivity.onCreate not found")
    method = m.group(0)
    sup = re.search(
        r"^[ \t]*invoke-super(?:/range)? \{[^}]+\}, L[^;]+;->onCreate\(Landroid/os/Bundle;\)V\r?\n",
        method,
        flags=re.MULTILINE,
    )
    if not sup:
        raise RuntimeError("RPMainActivity super.onCreate anchor not found")

    trampoline = """
    new-instance v0, Landroid/content/Intent;

    invoke-virtual {p0}, Landroid/content/Context;->getApplicationContext()Landroid/content/Context;

    move-result-object v1

    const-class v2, Lco/hopon/busnearby_sdk/MainActivity;

    invoke-direct {v0, v1, v2}, Landroid/content/Intent;-><init>(Landroid/content/Context;Ljava/lang/Class;)V

    invoke-virtual {p0, v0}, Landroid/app/Activity;->startActivity(Landroid/content/Intent;)V

    invoke-virtual {p0}, Landroid/app/Activity;->finish()V

    return-void
"""
    new_method = method[: sup.end()] + trampoline + method[sup.end() :]
    new_text = text[: m.start()] + new_method + text[m.end() :]
    p.write_text(new_text, encoding="utf-8")
    print("[ok] RPMainActivity.onCreate: inserted guest trampoline to busnearby_sdk.MainActivity")


def patch_bnb_launch_options(dex_root: pathlib.Path) -> None:
    # Dynamically locate NBReactActivityDelegate (ProGuard-resilient)
    candidates = []
    for smali_dir in sorted(dex_root.glob("smali*")):
        bnb_dir = smali_dir / "co" / "hopon" / "busnearby_sdk"
        if bnb_dir.is_dir():
            for f in sorted(bnb_dir.glob("*.smali")):
                t = f.read_text(encoding="utf-8", errors="ignore")
                if '"NBReactActivityDelegate.java"' in t or ('"userKey"' in t and '"debug"' in t and 'Landroid/os/Bundle;' in t):
                    candidates.append((f, t))

    for f, text in candidates:
        for m in re.finditer(r"(?ms)^\.method [^\n]*\(\)Landroid/os/Bundle;\r?\n.*?^\.end method", text):
            method = m.group(0)
            if '"userKey"' in method and '"debug"' in method:
                if '"hideQR"' in method and '"hideDrawer"' in method:
                    print(f"[skip] {f.name}: hideQR/hideDrawer already present")
                    return
                ret_m = list(re.finditer(r"^[ \t]*return-object (v\d+)\b", method, flags=re.MULTILINE))
                if not ret_m:
                    continue
                last_ret = ret_m[-1]
                ret_reg = last_ret.group(1)
                insert = f"""    const-string v1, "hideQR"

    const/4 v2, 0x1

    invoke-virtual {{{ret_reg}, v1, v2}}, Landroid/os/BaseBundle;->putBoolean(Ljava/lang/String;Z)V

    const-string v1, "hideDrawer"

    invoke-virtual {{{ret_reg}, v1, v2}}, Landroid/os/BaseBundle;->putBoolean(Ljava/lang/String;Z)V

"""
                new_method = method[: last_ret.start()] + insert + method[last_ret.start() :]
                new_text = text[: m.start()] + new_method + text[m.end() :]
                f.write_text(new_text, encoding="utf-8")
                print(f"[ok] {f.name}: added hideQR=true, hideDrawer=true to launch options")
                return
    raise RuntimeError("Could not find NBReactActivityDelegate launch-options Bundle method")


def patch_http_logging(dex_root: pathlib.Path) -> None:
    p = find_smali(dex_root, "co/hopon/ravpass/RavPass.smali")
    if not p:
        print("[skip] RavPass.smali not found")
        return
    text = p.read_text(encoding="utf-8")
    new_text, n = re.subn(
        r"HttpLoggingInterceptor\$Level;->BODY:",
        "HttpLoggingInterceptor$Level;->NONE:",
        text,
    )
    if n:
        p.write_text(new_text, encoding="utf-8")
        print(f"[ok] RavPass.smali: patched {n} HttpLoggingInterceptor.Level.BODY -> NONE")
    else:
        print("[skip] RavPass.smali: no Level.BODY found")


def patch_maps_prewarm(dex_root: pathlib.Path) -> None:
    """Schedule Google Maps Renderer.LATEST pre-warm right after first frame."""
    main_act = find_smali(dex_root, "co/hopon/busnearby_sdk/MainActivity.smali")
    if not main_act:
        print("[skip] busnearby_sdk/MainActivity.smali not found")
        return

    helper_dir = dex_root / "smali" / "co" / "hopon" / "startup"
    helper_dir.mkdir(parents=True, exist_ok=True)
    helper_smali = helper_dir / "MapsPrewarm.smali"
    helper_smali.write_text(
        """.class public final Lco/hopon/startup/MapsPrewarm;
.super Ljava/lang/Object;
.implements Ljava/lang/Runnable;

.field private static sScheduled:Z

.field private final ctx:Landroid/content/Context;

.method private constructor <init>(Landroid/content/Context;)V
    .locals 0

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V

    iput-object p1, p0, Lco/hopon/startup/MapsPrewarm;->ctx:Landroid/content/Context;

    return-void
.end method

.method public static schedule(Landroid/app/Activity;)V
    .locals 2

    sget-boolean v0, Lco/hopon/startup/MapsPrewarm;->sScheduled:Z

    if-eqz v0, :cond_go

    return-void

    :cond_go
    const/4 v0, 0x1

    sput-boolean v0, Lco/hopon/startup/MapsPrewarm;->sScheduled:Z

    if-nez p0, :cond_ok

    return-void

    :cond_ok
    invoke-virtual {p0}, Landroid/app/Activity;->getWindow()Landroid/view/Window;

    move-result-object v0

    if-eqz v0, :cond_end

    invoke-virtual {v0}, Landroid/view/Window;->getDecorView()Landroid/view/View;

    move-result-object v0

    if-eqz v0, :cond_end

    new-instance v1, Lco/hopon/startup/MapsPrewarm;

    invoke-virtual {p0}, Landroid/content/Context;->getApplicationContext()Landroid/content/Context;

    move-result-object p0

    invoke-direct {v1, p0}, Lco/hopon/startup/MapsPrewarm;-><init>(Landroid/content/Context;)V

    invoke-virtual {v0, v1}, Landroid/view/View;->post(Ljava/lang/Runnable;)Z

    :cond_end
    return-void
.end method

.method public final run()V
    .locals 3

    :try_start_0
    iget-object v0, p0, Lco/hopon/startup/MapsPrewarm;->ctx:Landroid/content/Context;

    sget-object v1, Lcom/google/android/gms/maps/MapsInitializer$Renderer;->LATEST:Lcom/google/android/gms/maps/MapsInitializer$Renderer;

    const/4 v2, 0x0

    invoke-static {v0, v1, v2}, Lcom/google/android/gms/maps/MapsInitializer;->initialize(Landroid/content/Context;Lcom/google/android/gms/maps/MapsInitializer$Renderer;Lcom/google/android/gms/maps/OnMapsSdkInitializedCallback;)I
    :try_end_0
    .catchall {:try_start_0 .. :try_end_0} :catchall_0

    :catchall_0
    return-void
.end method
""",
        encoding="utf-8",
    )

    text = main_act.read_text(encoding="utf-8")
    if "Lco/hopon/startup/MapsPrewarm;->schedule" in text:
        print("[skip] MainActivity.onCreate already calls MapsPrewarm.schedule")
        return
    anchor = "invoke-super {p0, p1}, Lco/hopon/busnearby_sdk/d;->onCreate(Landroid/os/Bundle;)V"
    idx = text.find(anchor)
    if idx < 0:
        print("[skip] MainActivity super.onCreate anchor not found")
        return
    end = text.find("\n", idx)
    insert = "\n    invoke-static {p0}, Lco/hopon/startup/MapsPrewarm;->schedule(Landroid/app/Activity;)V\n"
    main_act.write_text(text[: end + 1] + insert + text[end + 1 :], encoding="utf-8")
    print("[ok] MainActivity.onCreate: scheduled post-first-frame MapsInitializer(LATEST) pre-warm")


def patch_dedupe_map_style(dex_root: pathlib.Path) -> None:
    """Skip redundant GoogleMap.setMapStyle() calls when view + JSON style are unchanged."""
    p = find_smali(dex_root, "com/airbnb/android/react/maps/AirMapManagerLegacy.smali")
    if not p:
        print("[skip] AirMapManagerLegacy.smali not found")
        return
    text = p.read_text(encoding="utf-8")
    if "sLastStyleViewHash" in text:
        print("[skip] AirMapManagerLegacy.setMapStyle already deduplicated")
        return

    # Add two static fields right before # direct methods (or # virtual methods)
    fields = (
        "\n# static fields\n"
        ".field private static sLastStyle:Ljava/lang/String;\n\n"
        ".field private static sLastStyleViewHash:I\n\n"
    )
    anchor_hdr = "# direct methods"
    hdr_idx = text.find(anchor_hdr)
    if hdr_idx < 0:
        print("[skip] AirMapManagerLegacy header anchor not found")
        return
    text = text[:hdr_idx] + fields + text[hdr_idx:]

    m = re.search(
        r"(?ms)^\.method public setMapStyle\([^)]+\)V\r?\n.*?^\.end method",
        text,
    )
    if not m:
        print("[skip] AirMapManagerLegacy.setMapStyle not found")
        return
    method = m.group(0)
    try_idx = method.find(":try_start_0")
    if try_idx < 0:
        print("[skip] AirMapManagerLegacy.setMapStyle :try_start_0 not found")
        return
    dedupe = """    invoke-static {p1}, Ljava/lang/System;->identityHashCode(Ljava/lang/Object;)I

    move-result v3

    sget v4, Lcom/airbnb/android/react/maps/AirMapManagerLegacy;->sLastStyleViewHash:I

    if-ne v3, v4, :cond_apply_style

    sget-object v4, Lcom/airbnb/android/react/maps/AirMapManagerLegacy;->sLastStyle:Ljava/lang/String;

    invoke-virtual {p2, v4}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v4

    if-eqz v4, :cond_apply_style

    return-void

    :cond_apply_style
    sput v3, Lcom/airbnb/android/react/maps/AirMapManagerLegacy;->sLastStyleViewHash:I

    sput-object p2, Lcom/airbnb/android/react/maps/AirMapManagerLegacy;->sLastStyle:Ljava/lang/String;

"""
    new_method = method[:try_idx] + dedupe + method[try_idx:]
    new_text = text[: m.start()] + new_method + text[m.end() :]
    p.write_text(new_text, encoding="utf-8")
    print("[ok] AirMapManagerLegacy.setMapStyle: deduplicated repeated style applications")


def main() -> None:
    if len(sys.argv) != 2:
        print("Usage: patch_guest.py <apktool-dex-dir>", file=sys.stderr)
        sys.exit(2)
    dex_root = pathlib.Path(sys.argv[1])
    patch_pairip_license(dex_root)
    patch_ravpass_app(dex_root)
    patch_rpmain_trampoline(dex_root)
    patch_bnb_launch_options(dex_root)
    patch_http_logging(dex_root)
    patch_maps_prewarm(dex_root)
    patch_dedupe_map_style(dex_root)


if __name__ == "__main__":
    main()
