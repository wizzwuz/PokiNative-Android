"""Package PokiNative arm64-v8a libraries + SDL3 Java activity into a signed Android APK."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(cmd, cwd=None):
    print("$ " + " ".join(str(c) for c in cmd), flush=True)
    r = subprocess.run([str(c) for c in cmd], cwd=cwd)
    if r.returncode:
        sys.exit(f"command failed ({r.returncode}): {cmd[0]}")


def ensure_keystore(ks: Path) -> None:
    if ks.is_file():
        return
    ks.parent.mkdir(parents=True, exist_ok=True)
    keytool = shutil.which("keytool")
    if not keytool:
        sys.exit("keytool not found (install JDK)")
    run([
        keytool, "-genkeypair", "-v",
        "-keystore", ks, "-storepass", "android", "-keypass", "android",
        "-alias", "pokinative", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
        "-dname", "CN=PokiNative,O=PokiNative,C=US",
    ])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--libmain", type=Path, required=True, help="compiled arm64-v8a libmain.so")
    ap.add_argument("--libsdl3", type=Path, required=True, help="compiled arm64-v8a libSDL3.so")
    ap.add_argument("--sdl-java", type=Path, required=True, help="SDL3/android-project/app/src/main/java directory")
    ap.add_argument("--sdk", type=Path, required=True, help="Android SDK root (with platforms/ and build-tools/)")
    ap.add_argument("--out", type=Path, required=True, help="output .apk path")
    ap.add_argument("--package", default="com.pokinative.android", help="Android package name")
    ap.add_argument("--label", default="PokiNative", help="App launcher label")
    ap.add_argument("--version-code", type=int, default=1)
    ap.add_argument("--version-name", default="0.4.6.5-android")
    ap.add_argument("--icon", type=Path, help="icon image (.jpg or .png)")
    ap.add_argument("--extra-so", type=Path, action="append", default=[], help="extra arm64-v8a .so (e.g. libtotk_xlate.so)")
    ap.add_argument("--keystore", type=Path, default=ROOT / "build" / "android-debug.keystore")
    args = ap.parse_args()

    sdk = args.sdk.resolve()
    android_jars = sorted((sdk / "platforms").glob("android-*/android.jar"))
    bt_dirs = sorted((sdk / "build-tools").iterdir()) if (sdk / "build-tools").is_dir() else []
    if not android_jars or not bt_dirs:
        sys.exit(f"Android SDK incomplete under {sdk} (need platforms/android-* and build-tools/*)")
    android_jar = android_jars[-1]
    bt = bt_dirs[-1]
    aapt2 = bt / "aapt2"
    d8 = bt / "d8"
    zipalign = bt / "zipalign"
    apksigner = bt / "apksigner"

    ensure_keystore(args.keystore.resolve())

    with tempfile.TemporaryDirectory(prefix="poki_apk_") as td_s:
        td = Path(td_s)
        res = td / "res"
        (res / "values").mkdir(parents=True)
        (res / "values" / "strings.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?>\n'
            f'<resources><string name="app_name">{args.label}</string></resources>\n',
            encoding="utf-8",
        )

        has_icon = False
        if args.icon and args.icon.is_file():
            try:
                from PIL import Image
                (res / "mipmap-xxxhdpi").mkdir(parents=True)
                Image.open(args.icon).convert("RGBA").resize((192, 192), Image.LANCZOS).save(
                    res / "mipmap-xxxhdpi" / "ic_launcher.png"
                )
                has_icon = True
            except Exception as e:
                print(f"warning: icon skipped ({e})", flush=True)

        icon_attr = ' android:icon="@mipmap/ic_launcher"' if has_icon else ""
        manifest = td / "AndroidManifest.xml"
        manifest.write_text(f'''<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{args.package}"
    android:versionCode="{args.version_code}"
    android:versionName="{args.version_name}">
    <uses-sdk android:minSdkVersion="29" android:targetSdkVersion="34" />
    <uses-feature android:glEsVersion="0x00030000" android:required="false" />
    <uses-feature android:name="android.hardware.vulkan.level" android:version="1" android:required="true" />
    <uses-permission android:name="android.permission.VIBRATE" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" android:maxSdkVersion="32" />
    <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" android:maxSdkVersion="32" />
    <uses-permission android:name="android.permission.MANAGE_EXTERNAL_STORAGE" />
    <application
        android:label="@string/app_name"{icon_attr}
        android:allowBackup="false"
        android:hasCode="true"
        android:extractNativeLibs="true"
        android:isGame="true"
        android:appCategory="game"
        android:theme="@android:style/Theme.NoTitleBar.Fullscreen">
        <activity
            android:name="{args.package}.PokiActivity"
            android:label="@string/app_name"
            android:exported="true"
            android:screenOrientation="sensorLandscape"
            android:configChanges="layoutDirection|locale|orientation|uiMode|screenLayout|screenSize|smallestScreenSize|keyboard|keyboardHidden|navigation">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
''', encoding="utf-8")

        # Java: SDL3 sources + PokiActivity subclass
        java_src = td / "java"
        shutil.copytree(args.sdl_java, java_src)
        pkg_dir = java_src / Path(*args.package.split("."))
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "PokiActivity.java").write_text(f'''package {args.package};

import android.os.Bundle;
import android.view.View;
import android.view.WindowManager;
import org.libsdl.app.SDLActivity;

public class PokiActivity extends SDLActivity {{
    @Override
    protected String[] getLibraries() {{
        return new String[] {{ "SDL3", "main" }};
    }}

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        hideSystemUi();
    }}

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {{
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemUi();
    }}

    private void hideSystemUi() {{
        View decor = getWindow().getDecorView();
        decor.setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
            | View.SYSTEM_UI_FLAG_FULLSCREEN
        );
    }}
}}
''', encoding="utf-8")

        # Compile resources -> base.apk
        res_zip = td / "res.zip"
        run([aapt2, "compile", "--dir", res, "-o", res_zip])
        base_apk = td / "base.apk"
        run([aapt2, "link", "-I", android_jar, "--manifest", manifest, "-o", base_apk, res_zip])

        # Compile Java -> classes.dex
        classes = td / "classes"
        classes.mkdir()
        jfiles = sorted(java_src.rglob("*.java"))
        run(["javac", "-source", "8", "-target", "8", "-classpath", android_jar, "-d", classes, *jfiles])
        dex_dir = td / "dex"
        dex_dir.mkdir()
        cfiles = sorted(classes.rglob("*.class"))
        run([d8, "--min-api", "29", "--lib", android_jar, "--output", dex_dir, *cfiles])

        # Merge dex + native libs into unsigned APK
        unaligned = td / "unaligned.apk"
        with zipfile.ZipFile(base_apk, "r") as zin, zipfile.ZipFile(unaligned, "w", allowZip64=True) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.write(dex_dir / "classes.dex", "classes.dex", compress_type=zipfile.ZIP_DEFLATED)
            sos = [args.libmain, args.libsdl3, *args.extra_so]
            for so in sos:
                if so and Path(so).is_file():
                    zout.write(so, f"lib/arm64-v8a/{Path(so).name}", compress_type=zipfile.ZIP_DEFLATED)

        aligned = td / "aligned.apk"
        run([zipalign, "-f", "-p", "4", unaligned, aligned])

        args.out.parent.mkdir(parents=True, exist_ok=True)
        run([
            apksigner, "sign",
            "--ks", args.keystore.resolve(),
            "--ks-pass", "pass:android",
            "--key-pass", "pass:android",
            "--out", args.out.resolve(),
            aligned,
        ])
        print(f"APK signed: {args.out} ({args.out.stat().st_size / 2**20:.1f} MiB)")


if __name__ == "__main__":
    main()
