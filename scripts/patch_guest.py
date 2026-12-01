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


if __name__ == "__main__":
    main()
