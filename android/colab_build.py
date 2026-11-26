#@title 🎮 PokiNative -> Android APK Builder (Google Colab Form Options)
#@markdown Fill in your file paths or leave blank to auto-detect from `/content` (or Google Drive):

BASE_GAME           = "/content/Pokemon Violet.xci" #@param {type:"string"}
UPDATE_NSP          = "/content/Pokemon Violet [Update 4.0.0].nsp" #@param {type:"string"}
DLC_NSPS            = "" #@param {type:"string"}
KEYS_FILE           = "/content/prod.keys" #@param {type:"string"}
FIRMWARE_PATH       = "" #@param {type:"string"}
OUTPUT_DIR          = "/content" #@param {type:"string"}

#@markdown **Source Repository (leave REPO_DIR if already uploaded to `/content/PokiNative`)**
REPO_DIR            = "/content/PokiNative" #@param {type:"string"}
REPO_URL            = "https://github.com/wizzwuz/PokiNative-Android.git" #@param {type:"string"}
REPO_BRANCH         = "main" #@param {type:"string"}

#@markdown **Engine, Performance & Gameplay Options**
FPS_60              = True #@param {type:"boolean"}
OPERATION_MODE      = "handheld" #@param ["handheld", "docked"]
RENDER_SCALE        = "game" #@param ["game", "50", "67", "75", "100"]
TOUCH_OVERLAY       = True #@param {type:"boolean"}
SPAWN_LEVEL         = "switch" #@param ["switch", "switch2", "enhanced", "extreme"]
NO_EXCLUSIVES       = False #@param {type:"boolean"}
NO_TRADE_EVO        = False #@param {type:"boolean"}
LANGUAGE            = "" #@param ["", "en-US", "ja", "fr", "de", "it", "es", "zh-CN", "ko", "pt", "ru", "zh-TW", "en-GB"]
PREBUILD_SHADERS    = True #@param {type:"boolean"}
SOFTFLOAT64_SHADERS = True #@param {type:"boolean"}
CUSTOM_VK_DRIVER    = "" #@param {type:"string"}

#@markdown **APK Packaging & Output Options**
PACKAGE_NAME        = "com.pokinative.android" #@param {type:"string"}
APP_LABEL           = "PokiNative" #@param {type:"string"}
USE_DRIVE           = False #@param {type:"boolean"}
EXPORT_TO_RELEASE   = False #@param {type:"boolean"}
GITHUB_REPO         = "" #@param {type:"string"}
RELEASE_TAG         = "android-build" #@param {type:"string"}
GITHUB_TOKEN        = "" #@param {type:"string"}

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

if "--config" in sys.argv:
    _cfg_idx = sys.argv.index("--config")
    _cfg_data = json.loads(Path(sys.argv[_cfg_idx + 1]).read_text(encoding="utf-8"))
    globals().update(_cfg_data)

TOOLS_DIR = Path("/content/poki_tools")
NDK_VER   = "r27c"
NDK_DIR   = TOOLS_DIR / f"android-ndk-{NDK_VER}"
SDK_DIR   = TOOLS_DIR / "android-sdk"
DEPS_DIR  = TOOLS_DIR / "deps-android"
SDL3_VER  = "3.2.8"
SDL3_SRC  = TOOLS_DIR / f"SDL3-{SDL3_VER}"
ZSTD_VER  = "1.5.7"
OPUS_VER  = "1.5.2"
VPX_VER   = "1.15.0"
API_LEVEL = 29


def banner(msg: str) -> None:
    print(f"\n{'=' * 72}\n  {msg}\n{'=' * 72}", flush=True)


def run_cmd(cmd, cwd=None, env=None, check=True) -> int:
    print("$ " + " ".join(str(c) for c in cmd), flush=True)
    p = subprocess.Popen(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        errors="replace",
    )
    lines = []
    assert p.stdout is not None
    for line in p.stdout:
        print(line, end="", flush=True)
        lines.append(line)
    p.stdout.close()
    rc = p.wait()
    if check and rc != 0:
        tail = "".join(lines[-40:])
        raise RuntimeError(f"Command failed (exit {rc}):\n{tail}")
    return rc


def download(url: str, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 0:
        return dst
    print(f"Downloading {url} -> {dst.name}...", flush=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(dst)
    return dst


def find_file(spec: str, search_dirs, exts=()):
    if spec:
        p = Path(spec).expanduser()
        if p.exists():
            return p.resolve()
        for d in search_dirs:
            if not d.exists():
                continue
            cand = d / spec
            if cand.exists():
                return cand.resolve()
            for f in d.rglob(Path(spec).name):
                if f.is_file():
                    return f.resolve()
    if exts:
        for d in search_dirs:
            if not d.exists():
                continue
            cands = sorted(
                (f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in exts and "poki_" not in str(f)),
                key=lambda x: x.stat().st_size,
                reverse=True,
            )
            if cands:
                return cands[0].resolve()
    return None


def find_all_files(specs: str, search_dirs):
    if not specs.strip():
        return []
    out = []
    for s in (x.strip() for x in specs.split(",") if x.strip()):
        f = find_file(s, search_dirs)
        if f and f.is_file():
            out.append(f)
    return out


# ------------------------------------------------------------------------------
# 1/6 Environment, Drive & Input Detection
# ------------------------------------------------------------------------------
banner("1/6 Checking Environment & Game Inputs")

if USE_DRIVE or any("/content/drive" in str(x) for x in (BASE_GAME, UPDATE_NSP, DLC_NSPS, KEYS_FILE, FIRMWARE_PATH, OUTPUT_DIR, CUSTOM_VK_DRIVER)):
    if not Path("/content/drive/MyDrive").exists():
        print("Mounting Google Drive...", flush=True)
        from google.colab import drive
        drive.mount("/content/drive")

search_dirs = [Path("/content"), Path("/content/drive/MyDrive")]

base_file = find_file(BASE_GAME, search_dirs, exts=(".xci", ".nsp"))
if not base_file or not base_file.is_file():
    raise FileNotFoundError(f"Base game (.xci or .nsp) not found. Check BASE_GAME={BASE_GAME!r}")

update_file = find_file(UPDATE_NSP, search_dirs)
if not update_file:
    nsps = sorted(
        (f for f in Path("/content").rglob("*.[nN][sS][pP]") if f.resolve() != base_file and "dlc" not in f.name.lower()),
        key=lambda x: x.stat().st_size,
        reverse=True,
    )
    if nsps:
        update_file = nsps[0].resolve()
if not update_file or not update_file.is_file():
    raise FileNotFoundError(f"Update 4.0.0 NSP not found. Check UPDATE_NSP={UPDATE_NSP!r}")

keys_file = find_file(KEYS_FILE, search_dirs, exts=(".keys",))
if not keys_file or not keys_file.is_file():
    raise FileNotFoundError(f"prod.keys not found. Check KEYS_FILE={KEYS_FILE!r}")

dlc_files = find_all_files(DLC_NSPS, [base_file.parent, *search_dirs])

fw_arg = None
fw_path = find_file(FIRMWARE_PATH, search_dirs) if FIRMWARE_PATH.strip() else None
if fw_path:
    if fw_path.is_dir():
        fw_arg = fw_path
    elif fw_path.suffix.lower() == ".zip":
        fw_ext = TOOLS_DIR / "firmware_extracted"
        shutil.rmtree(fw_ext, ignore_errors=True)
        fw_ext.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(fw_path, "r") as zf:
            zf.extractall(fw_ext)
        ncas = list(fw_ext.rglob("*.nca"))
        fw_arg = ncas[0].parent if ncas else fw_ext

print(f"Base Game     : {base_file.name} ({base_file.stat().st_size / 2**30:.2f} GB)")
print(f"Update NSP    : {update_file.name} ({update_file.stat().st_size / 2**30:.2f} GB)")
print(f"DLC NSPs      : {[f.name for f in dlc_files]}")
print(f"Keys          : {keys_file}")
print(f"Firmware      : {fw_arg if fw_arg else 'None (using XCI update partition)'}")

# ------------------------------------------------------------------------------
# 2/6 Repo & Colab System Packages
# ------------------------------------------------------------------------------
banner("2/6 Setting Up PokiNative & System Packages")

repo = Path(REPO_DIR).resolve()
if not (repo / ".git").exists():
    run_cmd(["git", "clone", "--depth", "1", "--branch", REPO_BRANCH, REPO_URL, str(repo)])
elif REPO_URL:
    run_cmd(["git", "-C", str(repo), "remote", "set-url", "origin", REPO_URL])
    run_cmd(["git", "-C", str(repo), "fetch", "--depth", "1", "origin", REPO_BRANCH])
    run_cmd(["git", "-C", str(repo), "reset", "--hard", f"origin/{REPO_BRANCH}"])

apt_pkgs = [
    "clang", "lld", "ninja-build", "cmake", "pkg-config",
    "openjdk-17-jdk-headless", "yasm", "nasm", "autoconf", "automake", "libtool", "unzip",
]
run_cmd(["apt-get", "update", "-qq"])
run_cmd(["apt-get", "install", "-y", "-qq", *apt_pkgs])

py_pkgs = ["cryptography", "lz4", "numpy", "pillow", "pyooz"]
run_cmd([sys.executable, "-m", "pip", "install", "-q", *py_pkgs])

if PREBUILD_SHADERS and not shutil.which("dotnet"):
    print("Installing .NET 10 SDK for shader translation...", flush=True)
    install_sh = TOOLS_DIR / "dotnet-install.sh"
    download("https://dot.net/v1/dotnet-install.sh", install_sh)
    os.chmod(install_sh, 0o755)
    run_cmd(["bash", str(install_sh), "--channel", "10.0", "--install-dir", str(TOOLS_DIR / "dotnet")])
    os.environ["PATH"] = f"{TOOLS_DIR / 'dotnet'}:{os.environ['PATH']}"
    os.environ["DOTNET_ROOT"] = str(TOOLS_DIR / "dotnet")

# ------------------------------------------------------------------------------
# 3/6 Android NDK, SDK & Arm64 Native Dependencies (Cached in /content/poki_tools)
# ------------------------------------------------------------------------------
banner("3/6 Preparing Android NDK, SDK & arm64-v8a Libraries")

TOOLS_DIR.mkdir(parents=True, exist_ok=True)
if not NDK_DIR.is_dir():
    ndk_zip = download(
        f"https://dl.google.com/android/repository/android-ndk-{NDK_VER}-linux.zip",
        TOOLS_DIR / f"android-ndk-{NDK_VER}-linux.zip",
    )
    run_cmd(["unzip", "-q", str(ndk_zip), "-d", str(TOOLS_DIR)])
    ndk_zip.unlink(missing_ok=True)

if not list((SDK_DIR / "platforms").glob("android-*/android.jar")):
    cmd_zip = download(
        "https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip",
        TOOLS_DIR / "cmdline-tools.zip",
    )
    ct_tmp = TOOLS_DIR / "ct_tmp"
    shutil.rmtree(ct_tmp, ignore_errors=True)
    run_cmd(["unzip", "-q", str(cmd_zip), "-d", str(ct_tmp)])
    (SDK_DIR / "cmdline-tools").mkdir(parents=True, exist_ok=True)
    latest = SDK_DIR / "cmdline-tools" / "latest"
    if latest.exists():
        shutil.rmtree(latest)
    shutil.move(str(ct_tmp / "cmdline-tools"), str(latest))
    shutil.rmtree(ct_tmp, ignore_errors=True)
    cmd_zip.unlink(missing_ok=True)
    sdkman = latest / "bin" / "sdkmanager"
    os.chmod(sdkman, 0o755)
    p = subprocess.Popen(
        [str(sdkman), f"--sdk_root={SDK_DIR}", "platform-tools", "platforms;android-35", "build-tools;35.0.0"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    out, _ = p.communicate("y\n" * 20)
    print(out, flush=True)
    if p.returncode:
        raise RuntimeError(f"sdkmanager failed ({p.returncode})")

toolchain_cmake = NDK_DIR / "build" / "cmake" / "android.toolchain.cmake"
ndk_bin = NDK_DIR / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64" / "bin"
cc_arm64 = ndk_bin / f"aarch64-linux-android{API_LEVEL}-clang"
ar_arm64 = ndk_bin / "llvm-ar"
ranlib_arm64 = ndk_bin / "llvm-ranlib"

DEPS_DIR.mkdir(parents=True, exist_ok=True)
(DEPS_DIR / "include").mkdir(exist_ok=True)
(DEPS_DIR / "lib").mkdir(exist_ok=True)

# 3a. SDL3 (shared libSDL3.so + Java activity sources)
if not (DEPS_DIR / "lib" / "libSDL3.so").is_file() or not (SDL3_SRC / "android-project").is_dir():
    sdl_tgz = download(
        f"https://github.com/libsdl-org/SDL/releases/download/release-{SDL3_VER}/SDL3-{SDL3_VER}.tar.gz",
        TOOLS_DIR / f"SDL3-{SDL3_VER}.tar.gz",
    )
    if not SDL3_SRC.is_dir():
        with tarfile.open(sdl_tgz, "r:gz") as tf:
            tf.extractall(TOOLS_DIR)
    sdl_bld = TOOLS_DIR / "sdl3_build"
    shutil.rmtree(sdl_bld, ignore_errors=True)
    run_cmd([
        "cmake", "-S", str(SDL3_SRC), "-B", str(sdl_bld), "-G", "Ninja",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain_cmake}",
        "-DANDROID_ABI=arm64-v8a", f"-DANDROID_PLATFORM=android-{API_LEVEL}",
        "-DCMAKE_BUILD_TYPE=Release", "-DSDL_SHARED=ON", "-DSDL_STATIC=OFF",
        "-DSDL_TEST_LIBRARY=OFF", "-DSDL_TESTS=OFF",
        f"-DCMAKE_INSTALL_PREFIX={DEPS_DIR}",
    ])
    run_cmd(["cmake", "--build", str(sdl_bld), "-j", str(os.cpu_count() or 4)])
    run_cmd(["cmake", "--install", str(sdl_bld)])

# 3b. zstd static
if not (DEPS_DIR / "lib" / "libzstd.a").is_file():
    z_tgz = download(
        f"https://github.com/facebook/zstd/releases/download/v{ZSTD_VER}/zstd-{ZSTD_VER}.tar.gz",
        TOOLS_DIR / f"zstd-{ZSTD_VER}.tar.gz",
    )
    z_src = TOOLS_DIR / f"zstd-{ZSTD_VER}"
    if not z_src.is_dir():
        with tarfile.open(z_tgz, "r:gz") as tf:
            tf.extractall(TOOLS_DIR)
    z_bld = TOOLS_DIR / "zstd_build"
    shutil.rmtree(z_bld, ignore_errors=True)
    run_cmd([
        "cmake", "-S", str(z_src / "build" / "cmake"), "-B", str(z_bld), "-G", "Ninja",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain_cmake}",
        "-DANDROID_ABI=arm64-v8a", f"-DANDROID_PLATFORM=android-{API_LEVEL}",
        "-DCMAKE_BUILD_TYPE=Release", "-DZSTD_BUILD_PROGRAMS=OFF",
        "-DZSTD_BUILD_SHARED=OFF", "-DZSTD_BUILD_STATIC=ON", "-DZSTD_BUILD_TESTS=OFF",
        f"-DCMAKE_INSTALL_PREFIX={DEPS_DIR}",
    ])
    run_cmd(["cmake", "--build", str(z_bld), "-j", str(os.cpu_count() or 4)])
    run_cmd(["cmake", "--install", str(z_bld)])

# 3c. opus static
if not (DEPS_DIR / "lib" / "libopus.a").is_file():
    o_tgz = download(
        f"https://downloads.xiph.org/releases/opus/opus-{OPUS_VER}.tar.gz",
        TOOLS_DIR / f"opus-{OPUS_VER}.tar.gz",
    )
    o_src = TOOLS_DIR / f"opus-{OPUS_VER}"
    if not o_src.is_dir():
        with tarfile.open(o_tgz, "r:gz") as tf:
            tf.extractall(TOOLS_DIR)
    o_bld = TOOLS_DIR / "opus_build"
    shutil.rmtree(o_bld, ignore_errors=True)
    run_cmd([
        "cmake", "-S", str(o_src), "-B", str(o_bld), "-G", "Ninja",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain_cmake}",
        "-DANDROID_ABI=arm64-v8a", f"-DANDROID_PLATFORM=android-{API_LEVEL}",
        "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF",
        "-DOPUS_BUILD_PROGRAMS=OFF", "-DOPUS_BUILD_TESTING=OFF",
        f"-DCMAKE_INSTALL_PREFIX={DEPS_DIR}",
    ])
    run_cmd(["cmake", "--build", str(o_bld), "-j", str(os.cpu_count() or 4)])
    run_cmd(["cmake", "--install", str(o_bld)])

# 3d. libvpx static (VP9 movie decoder)
if not (DEPS_DIR / "lib" / "libvpx.a").is_file():
    v_tgz = download(
        f"https://github.com/webmproject/libvpx/archive/refs/tags/v{VPX_VER}.tar.gz",
        TOOLS_DIR / f"libvpx-{VPX_VER}.tar.gz",
    )
    v_src = TOOLS_DIR / f"libvpx-{VPX_VER}"
    if not v_src.is_dir():
        with tarfile.open(v_tgz, "r:gz") as tf:
            tf.extractall(TOOLS_DIR)
    v_bld = TOOLS_DIR / "vpx_build"
    shutil.rmtree(v_bld, ignore_errors=True)
    v_bld.mkdir(parents=True)
    v_env = dict(os.environ, CC=str(cc_arm64), CXX=str(ndk_bin / f"aarch64-linux-android{API_LEVEL}-clang++"),
                 AR=str(ar_arm64), RANLIB=str(ranlib_arm64), LD=str(cc_arm64), AS=str(cc_arm64),
                 CFLAGS="-O2 -fPIC", CXXFLAGS="-O2 -fPIC")
    run_cmd([
        str(v_src / "configure"), "--target=arm64-android-gcc", f"--prefix={DEPS_DIR}",
        "--disable-examples", "--disable-tools", "--disable-docs", "--disable-unit-tests",
        "--enable-vp9", "--disable-vp8", "--disable-vp9-encoder", "--disable-vp8-encoder",
        "--enable-pic", "--disable-shared", "--enable-static",
    ], cwd=v_bld, env=v_env)
    run_cmd(["make", f"-j{os.cpu_count() or 4}"], cwd=v_bld, env=v_env)
    run_cmd(["make", "install"], cwd=v_bld, env=v_env)

# ------------------------------------------------------------------------------
# 4/6 Extract Game, Lift to C, Build arm64-v8a libmain.so & Shaders
# ------------------------------------------------------------------------------
banner("4/6 Extracting Game & Building arm64-v8a Native Core")

py = sys.executable
env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")

if not (repo / "toolchain" / "hactool" / "hactool").is_file():
    run_cmd([py, "tools/build_hactool.py"], cwd=repo, env=env)

q = lambda p: json.dumps(str(p.resolve()), ensure_ascii=False)
dlc_toml = ", ".join(q(d) for d in dlc_files)
(repo / "config.local.toml").write_text(
    f"# Generated by colab_build.py\n[game]\nbase = {q(base_file)}\nupdate = {q(update_file)}\ndlc = [{dlc_toml}]\n\n"
    f"[keys]\nprod = {q(keys_file)}\n",
    encoding="utf-8",
)

run_cmd([py, "tools/extract.py"], cwd=repo, env=env)
fonts_cmd = [py, "tools/extract_fonts.py"] + (["--firmware", str(fw_arg)] if fw_arg else [])
run_cmd(fonts_cmd, cwd=repo, env=env)
run_cmd([py, "tools/extract_romfs.py"], cwd=repo, env=env)
run_cmd([py, "tools/extract_dlc.py"], cwd=repo, env=env)

ui_dst = repo / "game" / "ui_patch.txt"
if not ui_dst.is_file():
    shutil.copy2(repo / "tools" / "data" / "ui_patch_violet_4.0.0.txt", ui_dst)

run_cmd([py, "tools/fps_patches.py"], cwd=repo, env=env)
run_cmd([py, "tools/sv_host_targets.py"], cwd=repo, env=env)
run_cmd([py, "tools/lift.py", "--patches", "build/sv_host_targets.txt", "--gen-only"], cwd=repo, env=env)

android_out = repo / "build" / "android"
jobs = os.cpu_count() or 4
run_cmd([
    py, "tools/build_game.py",
    "--android-ndk", str(NDK_DIR),
    "--android-api", str(API_LEVEL),
    "--android-deps", str(DEPS_DIR),
    "--out", str(android_out),
    "--jobs", str(jobs),
], cwd=repo, env=env)

extra_sos = []
shader_cache_dir = android_out / "shader-cache"
xlate_id_val = ""
if PREBUILD_SHADERS:
    banner("4b/6 Pre-translating Shaders for Zero-Stutter Mobile Play")
    run_cmd([py, "tools/build_xlate.py"], cwd=repo, env=env)
    xlate_host = repo / "build" / "xlate" / "totk_xlate"
    xlate_id_val = (repo / "build" / "xlate" / "totk_xlate.id").read_text(encoding="ascii").strip()
    sh_cmd = [
        py, "tools/android_prebuild_shaders.py",
        "--romfs", str(repo / "game" / "romfs"),
        "--xlate", str(xlate_host),
        "--out", str(shader_cache_dir),
        "--jobs", str(jobs),
    ]
    if SOFTFLOAT64_SHADERS:
        sh_cmd.append("--softfloat64")
    run_cmd(sh_cmd, cwd=repo, env=env)
    # Best-effort native on-device translator for any unseeded dynamic shader variant
    try:
        android_xlate_dir = repo / "build" / "xlate-android"
        run_cmd([py, "tools/build_xlate.py", "--android-ndk", str(NDK_DIR), "--android-api", str(API_LEVEL),
                 "--out", str(android_xlate_dir)], cwd=repo, env=env)
        if (android_xlate_dir / "libtotk_xlate.so").is_file():
            extra_sos.append(android_xlate_dir / "libtotk_xlate.so")
    except Exception as exc:
        print(f"note: on-device libtotk_xlate.so skipped ({exc}); using pre-translated shader-cache.pack", flush=True)

# ------------------------------------------------------------------------------
# 5/6 Packaging APK & Data Pack
# ------------------------------------------------------------------------------
banner("5/6 Building Signed APK & Data Pack")

out_dir = Path(OUTPUT_DIR).expanduser().resolve()
out_dir.mkdir(parents=True, exist_ok=True)
apk_path = out_dir / f"{APP_LABEL}.apk"
data_zip = out_dir / f"{APP_LABEL}-data.zip"

driver_file = find_file(CUSTOM_VK_DRIVER, search_dirs) if CUSTOM_VK_DRIVER.strip() else None
if driver_file and driver_file.is_file():
    extra_sos.append(driver_file)

icon_path = repo / "docs" / "images" / "pokinative-logo.png"
apk_cmd = [
    py, "tools/make_android_apk.py",
    "--libmain", str(android_out / "libmain.so"),
    "--libsdl3", str(DEPS_DIR / "lib" / "libSDL3.so"),
    "--sdl-java", str(SDL3_SRC / "android-project" / "app" / "src" / "main" / "java"),
    "--sdk", str(SDK_DIR),
    "--out", str(apk_path),
    "--package", PACKAGE_NAME,
    "--label", APP_LABEL,
    "--icon", str(icon_path),
]
for so in extra_sos:
    apk_cmd += ["--extra-so", str(so)]
run_cmd(apk_cmd, cwd=repo, env=env)

# Generate karpur.ini & env.txt from Colab form options
ini_lines = [
    "[frame rate]",
    f"FPS60 = {1 if FPS_60 else 0}",
    f"FPS_LIMIT = {60 if FPS_60 else 30}",
    "",
    "[display]",
    f"RENDER_SCALE = {RENDER_SCALE}",
    f"POPULATION = {SPAWN_LEVEL}",
    f"NO_EXCLUSIVES = {1 if NO_EXCLUSIVES else 0}",
    f"NO_TRADE_EVO = {1 if NO_TRADE_EVO else 0}",
    "PERF_OVERLAY = off",
    "",
    "[language]",
    f"OPERATION_MODE = {OPERATION_MODE}",
]
if LANGUAGE:
    ini_lines.append(f"LANG = {LANGUAGE}")
ini_lines += [
    "",
    "[input]",
    f"TOUCH_OVERLAY = {1 if TOUCH_OVERLAY else 0}",
    "",
    "[performance]",
    "SHADER_MEMO = 1",
    "PIPE_MEMO = 1",
]
ini_text = "\n".join(ini_lines) + "\n"

env_lines = [
    "TOTK_SHADOW=1",
    f"TOTK_TOUCH_OVERLAY={1 if TOUCH_OVERLAY else 0}",
]
if xlate_id_val:
    env_lines.append(f"TOTK_XLATE_ID={xlate_id_val}")
if driver_file and driver_file.is_file():
    env_lines.append(f"TOTK_VK_DRIVER={driver_file.name}")
env_text = "\n".join(env_lines) + "\n"

# Package Data Zip (ZIP_STORED for fast extraction on Android)
print(f"Writing {data_zip} (ZIP_STORED)...", flush=True)
with zipfile.ZipFile(data_zip, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
    def add_tree(src_dir: Path, arc_prefix: str):
        if not src_dir.is_dir():
            return
        for f in sorted(src_dir.rglob("*")):
            if f.is_file():
                zf.write(f, f"{arc_prefix}/{f.relative_to(src_dir).as_posix()}")

    add_tree(repo / "game" / "extracted" / "update" / "exefs", "exefs")
    add_tree(repo / "game" / "romfs", "romfs")
    add_tree(repo / "game" / "firmware" / "shared-fonts", "firmware/shared-fonts")
    add_tree(repo / "game" / "dlc", "dlc")
    add_tree(shader_cache_dir, "shader-cache")
    if (android_out / "romfs-index.bin").is_file():
        zf.write(android_out / "romfs-index.bin", "romfs-index.bin")
    if (repo / "game" / "ui_patch.txt").is_file():
        zf.write(repo / "game" / "ui_patch.txt", "ui_patch.txt")
    zf.writestr("karpur.ini", ini_text)
    zf.writestr("env.txt", env_text)

# ------------------------------------------------------------------------------
# 6/6 Optional GitHub Release Upload & Install Guide
# ------------------------------------------------------------------------------
if EXPORT_TO_RELEASE and GITHUB_TOKEN.strip() and GITHUB_REPO.strip():
    banner("6/6 Uploading APK to GitHub Release")
    def _gh(url, method="GET", data=None, ctype="application/json"):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"token {GITHUB_TOKEN.strip()}")
        req.add_header("Accept", "application/vnd.github+json")
        if ctype:
            req.add_header("Content-Type", ctype)
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = resp.read()
            return json.loads(body.decode("utf-8")) if body else {}

    api = f"https://api.github.com/repos/{GITHUB_REPO.strip()}"
    try:
        rel = _gh(f"{api}/releases/tags/{RELEASE_TAG}")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        rel = _gh(f"{api}/releases", "POST", json.dumps({
            "tag_name": RELEASE_TAG,
            "name": f"{APP_LABEL} Android ({RELEASE_TAG})",
            "body": "Colab Android arm64-v8a build",
        }).encode())
    for a in rel.get("assets", []):
        if a["name"] == apk_path.name:
            _gh(f"{api}/releases/assets/{a['id']}", "DELETE", ctype=None)
    up_url = rel["upload_url"].split("{", 1)[0] + "?" + urllib.parse.urlencode({"name": apk_path.name})
    uploaded = _gh(up_url, "POST", apk_path.read_bytes(), ctype="application/vnd.android.application")
    print(f"Release APK URL  : {uploaded['browser_download_url']}", flush=True)

banner("DONE! Android Install Instructions")
print(f"""
  1. APK       : {apk_path} ({apk_path.stat().st_size / 2**20:.1f} MiB)
  2. Data Pack : {data_zip} ({data_zip.stat().st_size / 2**30:.2f} GiB)

  Install on Android:
    1) Install {apk_path.name}.
    2) Launch it once so Android creates:
         /sdcard/Android/data/{PACKAGE_NAME}/files/
    3) Extract ALL contents of {data_zip.name} directly into:
         /sdcard/Android/data/{PACKAGE_NAME}/files/
       (using ZArchiver with Shizuku, MT Manager, or `adb push`).
    4) Launch {APP_LABEL}! Tap MENU at the top-center to open Settings/Controls.
""")
