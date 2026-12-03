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

        # Java: SDL3 sources + PokiBridge + PokiActivity subclass
        java_src = td / "java"
        shutil.copytree(args.sdl_java, java_src)
        bridge_dir = java_src / "org" / "pokinative" / "bridge"
        bridge_dir.mkdir(parents=True, exist_ok=True)
        (bridge_dir / "PokiBridge.java").write_text('''package org.pokinative.bridge;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Build;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.system.Os;
import android.view.WindowManager;
import android.widget.Toast;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
import java.util.zip.ZipOutputStream;

public final class PokiBridge {
    private static final int REQ_LOSSLESS = 0x4c53;
    private static final int REQ_EXPORT_SAVE = 0x5345;
    private static final int REQ_IMPORT_SAVE = 0x5349;
    private static final int REQ_DRIVER = 0x4452;
    private static final int MAX_DLL_BYTES = 32 * 1024 * 1024;
    private static final int MAX_DRV_BYTES = 64 * 1024 * 1024;

    public static native boolean validLossless(byte[] data);
    public static native void losslessImported();
    public static native void driverImported(String path);

    private final Activity activity;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private volatile boolean busy;

    public PokiBridge(Activity activity) {
        this.activity = activity;
    }

    public void openLossless() {
        activity.runOnUiThread(() -> {
            if (busy || activity.isFinishing() || activity.isDestroyed()) return;
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
            try {
                busy = true;
                activity.startActivityForResult(intent, REQ_LOSSLESS);
            } catch (RuntimeException e) {
                busy = false;
                toast("No document picker is available.");
            }
        });
    }

    public void openDriver() {
        activity.runOnUiThread(() -> {
            if (busy || activity.isFinishing() || activity.isDestroyed()) return;
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
            try {
                busy = true;
                activity.startActivityForResult(intent, REQ_DRIVER);
            } catch (RuntimeException e) {
                busy = false;
                toast("No document picker is available.");
            }
        });
    }

    public void exportSave() {
        activity.runOnUiThread(() -> {
            if (busy || activity.isFinishing() || activity.isDestroyed()) return;
            Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("application/zip");
            intent.putExtra(Intent.EXTRA_TITLE, "PokiNative-save.zip");
            try {
                busy = true;
                activity.startActivityForResult(intent, REQ_EXPORT_SAVE);
            } catch (RuntimeException e) {
                busy = false;
                toast("No document picker is available.");
            }
        });
    }

    public void importSave() {
        activity.runOnUiThread(() -> {
            if (busy || activity.isFinishing() || activity.isDestroyed()) return;
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
            try {
                busy = true;
                activity.startActivityForResult(intent, REQ_IMPORT_SAVE);
            } catch (RuntimeException e) {
                busy = false;
                toast("No document picker is available.");
            }
        });
    }

    public void openAudioOutput() {
        activity.runOnUiThread(() -> {
            if (activity.isFinishing() || activity.isDestroyed()) return;
            AudioManager am = (AudioManager) activity.getSystemService(Context.AUDIO_SERVICE);
            if (am == null) { toast("Audio service unavailable."); return; }
            AudioDeviceInfo[] devs = am.getDevices(AudioManager.GET_DEVICES_OUTPUTS);
            List<AudioDeviceInfo> list = new ArrayList<>();
            List<String> labels = new ArrayList<>();
            for (AudioDeviceInfo d : devs) {
                if (d.getType() == AudioDeviceInfo.TYPE_BUILTIN_EARPIECE) continue;
                list.add(d);
                CharSequence pn = d.getProductName();
                labels.add((pn != null ? pn.toString() : "Output") + " (" + deviceTypeName(d.getType()) + ")");
            }
            if (list.isEmpty()) { toast("No audio output devices found."); return; }
            new AlertDialog.Builder(activity)
                .setTitle("Audio Output")
                .setItems(labels.toArray(new String[0]), (dlg, which) -> {
                    AudioDeviceInfo chosen = list.get(which);
                    if (Build.VERSION.SDK_INT >= 31) {
                        try {
                            java.lang.reflect.Method m = AudioManager.class.getMethod("setCommunicationDevice", AudioDeviceInfo.class);
                            boolean ok = Boolean.TRUE.equals(m.invoke(am, chosen));
                            toast(ok ? ("Audio: " + labels.get(which)) : "Selected: " + labels.get(which));
                        } catch (Throwable ignored) {
                            toast("Audio: " + labels.get(which));
                        }
                    } else {
                        toast("Audio: " + labels.get(which));
                    }
                })
                .setNegativeButton("Cancel", null)
                .show();
        });
    }

    private static String deviceTypeName(int type) {
        switch (type) {
            case AudioDeviceInfo.TYPE_BUILTIN_SPEAKER: return "Speaker";
            case AudioDeviceInfo.TYPE_WIRED_HEADSET:
            case AudioDeviceInfo.TYPE_WIRED_HEADPHONES: return "Wired";
            case AudioDeviceInfo.TYPE_BLUETOOTH_A2DP:
            case AudioDeviceInfo.TYPE_BLUETOOTH_SCO: return "Bluetooth";
            case AudioDeviceInfo.TYPE_USB_DEVICE:
            case AudioDeviceInfo.TYPE_USB_HEADSET: return "USB";
            case AudioDeviceInfo.TYPE_HDMI: return "HDMI";
            default: return "Audio";
        }
    }

    public void setGpuTurbo(final boolean on) {
        activity.runOnUiThread(() -> {
            if (activity.isFinishing() || activity.isDestroyed()) return;
            try {
                activity.getWindow().setSustainedPerformanceMode(on);
            } catch (Throwable ignored) {}
        });
    }

    public void tapHaptic() {
        try {
            Vibrator v = (Vibrator) activity.getSystemService(Context.VIBRATOR_SERVICE);
            if (v != null && v.hasVibrator()) {
                v.vibrate(VibrationEffect.createOneShot(12, VibrationEffect.DEFAULT_AMPLITUDE));
            }
        } catch (Throwable ignored) {}
    }

    public int getBatteryPct() {
        try {
            BatteryManager bm = (BatteryManager) activity.getSystemService(Context.BATTERY_SERVICE);
            if (bm != null) return bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
        } catch (Throwable ignored) {}
        return -1;
    }

    public boolean onActivityResult(int request, int code, Intent data) {
        if (request != REQ_LOSSLESS && request != REQ_EXPORT_SAVE && request != REQ_IMPORT_SAVE && request != REQ_DRIVER) return false;
        Uri uri = (code == Activity.RESULT_OK && data != null) ? data.getData() : null;
        if (uri == null) { busy = false; return true; }
        if (request == REQ_LOSSLESS) worker.execute(() -> doImportLossless(uri));
        else if (request == REQ_DRIVER) worker.execute(() -> doImportDriver(uri));
        else if (request == REQ_EXPORT_SAVE) worker.execute(() -> doExportSave(uri));
        else worker.execute(() -> doImportSave(uri));
        return true;
    }

    private void doImportDriver(Uri uri) {
        File tmp = null;
        String message = "Unable to import Vulkan driver.";
        try {
            File dir = activity.getExternalFilesDir(null);
            if (dir == null) throw new IOException("no game files folder");
            tmp = File.createTempFile(".driver-", ".tmp", dir);
            try (InputStream in = activity.getContentResolver().openInputStream(uri);
                 FileOutputStream out = new FileOutputStream(tmp)) {
                if (in == null) throw new IOException("unreadable document");
                byte[] buf = new byte[65536];
                int total = 0, count;
                while ((count = in.read(buf)) != -1) {
                    if (count > MAX_DRV_BYTES - total) throw new IOException("Driver exceeds 64 MiB limit");
                    out.write(buf, 0, count);
                    total += count;
                }
                out.getFD().sync();
            }
            byte[] head = new byte[4];
            try (FileInputStream fis = new FileInputStream(tmp)) {
                if (fis.read(head) != 4) throw new IOException("empty file");
            }
            File dst = new File(dir, "custom_vk_driver.so");
            if (head[0] == 0x7f && head[1] == 'E' && head[2] == 'L' && head[3] == 'F') {
                Os.rename(tmp.getAbsolutePath(), dst.getAbsolutePath());
                driverImported(dst.getAbsolutePath());
                message = "Vulkan driver imported! Restart game to apply.";
            } else if (head[0] == 'P' && head[1] == 'K') {
                boolean found = false;
                File extracted = File.createTempFile(".driver-so-", ".tmp", dir);
                try (ZipInputStream zis = new ZipInputStream(new FileInputStream(tmp))) {
                    ZipEntry ze;
                    byte[] buf = new byte[65536];
                    while ((ze = zis.getNextEntry()) != null) {
                        if (ze.isDirectory()) continue;
                        String n = ze.getName().toLowerCase();
                        if (n.endsWith(".so")) {
                            try (FileOutputStream fos = new FileOutputStream(extracted)) {
                                int r;
                                while ((r = zis.read(buf)) != -1) fos.write(buf, 0, r);
                            }
                            found = true;
                            break;
                        }
                    }
                }
                if (!found) { extracted.delete(); throw new IOException("no .so inside zip"); }
                Os.rename(extracted.getAbsolutePath(), dst.getAbsolutePath());
                driverImported(dst.getAbsolutePath());
                message = "Turnip/Vulkan driver extracted! Restart game to apply.";
            } else {
                message = "Unsupported file (select a .so or Turnip .zip).";
            }
        } catch (Exception e) {
            android.util.Log.w("poki-bridge", "Driver import failed", e);
        } finally {
            if (tmp != null) tmp.delete();
            busy = false;
            toast(message);
        }
    }

    private void doImportLossless(Uri uri) {
        File tmp = null;
        String message = "Unable to import Lossless.dll.";
        try {
            File dir = activity.getExternalFilesDir(null);
            if (dir == null) throw new IOException("no game files folder");
            tmp = File.createTempFile(".lossless-", ".tmp", dir);
            try (InputStream in = activity.getContentResolver().openInputStream(uri);
                 FileOutputStream out = new FileOutputStream(tmp)) {
                if (in == null) throw new IOException("unreadable document");
                byte[] buf = new byte[65536];
                int total = 0, count;
                while ((count = in.read(buf)) != -1) {
                    if (count > MAX_DLL_BYTES - total) throw new IOException("DLL exceeds 32 MiB limit");
                    out.write(buf, 0, count);
                    total += count;
                }
                out.getFD().sync();
            }
            if (!validLossless(Files.readAllBytes(tmp.toPath()))) {
                message = "This file is not a supported Lossless.dll.";
                throw new IOException("unsupported shader resources");
            }
            Os.rename(tmp.getAbsolutePath(), new File(dir, "Lossless.dll").getAbsolutePath());
            losslessImported();
            message = "Lossless.dll imported!";
        } catch (Exception e) {
            android.util.Log.w("poki-bridge", "Lossless.dll import failed", e);
        } finally {
            if (tmp != null) tmp.delete();
            busy = false;
            toast(message);
        }
    }

    private File resolveSaveRoot(File base) {
        File pSave = new File(base, "profile/save");
        if (pSave.isDirectory()) return pSave;
        File p = new File(base, "profile");
        if (p.isDirectory()) return p;
        return new File(base, "profile/save");
    }

    private void doExportSave(Uri uri) {
        String message = "Unable to export save.";
        try {
            File dir = activity.getExternalFilesDir(null);
            if (dir == null) throw new IOException("no game files folder");
            File saveDir = resolveSaveRoot(dir);
            if (!saveDir.isDirectory()) throw new IOException("no save folder yet");
            int count = 0;
            try (ZipOutputStream zos = new ZipOutputStream(activity.getContentResolver().openOutputStream(uri))) {
                count = zipDir(saveDir, saveDir, zos);
            }
            message = count > 0 ? ("Exported " + count + " save files.") : "Save folder is empty.";
        } catch (Exception e) {
            android.util.Log.w("poki-bridge", "Save export failed", e);
        } finally {
            busy = false;
            toast(message);
        }
    }

    private int zipDir(File root, File cur, ZipOutputStream zos) throws IOException {
        File[] files = cur.listFiles();
        if (files == null) return 0;
        int n = 0;
        byte[] buf = new byte[32768];
        for (File f : files) {
            if (f.isDirectory()) {
                n += zipDir(root, f, zos);
            } else if (f.isFile()) {
                String rel = root.toPath().relativize(f.toPath()).toString().replace(File.separatorChar, '/');
                zos.putNextEntry(new ZipEntry(rel));
                try (FileInputStream fis = new FileInputStream(f)) {
                    int r;
                    while ((r = fis.read(buf)) != -1) zos.write(buf, 0, r);
                }
                zos.closeEntry();
                n++;
            }
        }
        return n;
    }

    private void doImportSave(Uri uri) {
        String message = "Unable to import save.";
        try {
            File dir = activity.getExternalFilesDir(null);
            if (dir == null) throw new IOException("no game files folder");
            File saveDir = resolveSaveRoot(dir);
            saveDir.mkdirs();
            String canonicalRoot = saveDir.getCanonicalPath() + File.separator;
            int count = 0;
            try (InputStream in = activity.getContentResolver().openInputStream(uri);
                 ZipInputStream zis = new ZipInputStream(in)) {
                ZipEntry ze;
                byte[] buf = new byte[32768];
                while ((ze = zis.getNextEntry()) != null) {
                    if (ze.isDirectory()) continue;
                    File out = new File(saveDir, ze.getName());
                    if (!out.getCanonicalPath().startsWith(canonicalRoot)) continue;
                    File parent = out.getParentFile();
                    if (parent != null) parent.mkdirs();
                    try (FileOutputStream fos = new FileOutputStream(out)) {
                        int r;
                        while ((r = zis.read(buf)) != -1) fos.write(buf, 0, r);
                    }
                    count++;
                }
            }
            message = count > 0 ? ("Imported " + count + " save files. Restart to load.") : "No save files in archive.";
        } catch (Exception e) {
            android.util.Log.w("poki-bridge", "Save import failed", e);
        } finally {
            busy = false;
            toast(message);
        }
    }

    private void toast(String text) {
        activity.runOnUiThread(() -> {
            if (!activity.isFinishing() && !activity.isDestroyed())
                Toast.makeText(activity, text, Toast.LENGTH_LONG).show();
        });
    }

    public void close() {
        worker.shutdownNow();
    }
}
''', encoding="utf-8")
        pkg_dir = java_src / Path(*args.package.split("."))
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "PokiActivity.java").write_text(f'''package {args.package};

import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.view.WindowManager;
import org.libsdl.app.SDLActivity;
import org.pokinative.bridge.PokiBridge;

public class PokiActivity extends SDLActivity {{
    private PokiBridge bridge;

    @Override
    protected String[] getLibraries() {{
        return new String[] {{ "SDL3", "main" }};
    }}

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        bridge = new PokiBridge(this);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        hideSystemUi();
    }}

    @Override
    protected void onDestroy() {{
        if (bridge != null) bridge.close();
        super.onDestroy();
    }}

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {{
        if (bridge != null && bridge.onActivityResult(requestCode, resultCode, data)) return;
        super.onActivityResult(requestCode, resultCode, data);
    }}

    public void openLossless() {{ if (bridge != null) bridge.openLossless(); }}
    public void openDriver() {{ if (bridge != null) bridge.openDriver(); }}
    public void exportSave() {{ if (bridge != null) bridge.exportSave(); }}
    public void importSave() {{ if (bridge != null) bridge.importSave(); }}
    public void openAudioOutput() {{ if (bridge != null) bridge.openAudioOutput(); }}
    public void setGpuTurbo(boolean on) {{ if (bridge != null) bridge.setGpuTurbo(on); }}
    public void tapHaptic() {{ if (bridge != null) bridge.tapHaptic(); }}
    public int getBatteryPct() {{ return bridge != null ? bridge.getBatteryPct() : -1; }}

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
        javac_bin = "/usr/lib/jvm/java-17-openjdk-amd64/bin/javac"
        if not Path(javac_bin).is_file():
            javac_bin = "javac"
        run([javac_bin, "-source", "11", "-target", "11", "-classpath", android_jar, "-d", classes, *jfiles])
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
