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
FPS_LIMIT           = "60" #@param ["30", "40", "60", "120", "display", "0"]
OPERATION_MODE      = "handheld" #@param ["handheld", "docked"]
RENDER_SCALE        = "game" #@param ["game", "50", "67", "75", "100"]
UPSCALER            = "fsr" #@param ["fsr", "bilinear"]
SHARPNESS           = 80 #@param {type:"slider", min:0, max:100, step:5}
ASPECT              = "fit" #@param ["fit", "stretch"]
FRAMEGEN            = False #@param {type:"boolean"}
FRAMEGEN_TARGET     = "60" #@param ["60", "0"]
LOSSLESS_DLL        = "" #@param {type:"string"}
GPU_TURBO           = False #@param {type:"boolean"}
PERF_OVERLAY        = "off" #@param ["off", "fps", "full"]
TOUCH_OVERLAY       = True #@param {type:"boolean"}
TOUCH_OPACITY       = 60 #@param {type:"slider", min:10, max:100, step:5}
TOUCH_STICK_ZONE    = "circles" #@param ["circles", "halves", "right_anywhere"]
PAD_LAYOUT          = "auto" #@param ["auto", "nintendo", "xbox", "xbox_prompts"]
MENU_LOCK           = False #@param {type:"boolean"}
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

import html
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


class BuildLayout:
    STAGES = [
        ("inputs", "1. Inputs & Storage", "Detect ROM, Update 4.0.0, prod.keys", 10),
        ("host", "2. Host Tools & .NET 10", "System packages, Python libs & .NET SDK", 15),
        ("ndk", "3. NDK & Native Deps", "Android NDK r27c, SDK & SDL3/zstd/vpx/opus", 20),
        ("extract", "4. Extraction & Lifting", "ExeFS, RomFS merge, fonts & C lifting", 25),
        ("compile", "5. Shaders & arm64 Build", "Compiling libmain.so & prebuilding shaders", 15),
        ("package", "6. APK & Data Packaging", "Signing APK, assembling PokiNative-data.zip", 15),
    ]

    def __init__(self):
        self.t0 = time.time()
        self.active_stage = "inputs"
        self.status = {k: "pending" for k, _, _, _ in self.STAGES}
        self.status["inputs"] = "running"
        self.subtask_text = "Starting PokiNative build environment..."
        self.subtask_pct = 0.0
        self.logs = []
        self._last_render = 0.0
        self._handle = None
        self._is_colab = False
        self._init_display()

    def _init_display(self):
        try:
            from IPython import get_ipython
            if get_ipython() is None:
                self._is_colab = False
                return
            from IPython.display import display, HTML
            self._handle = display(HTML(self._generate_html()), display_id="pokinative_progress_dashboard")
            self._is_colab = True
        except Exception:
            self._is_colab = False

    def start_stage(self, key: str, desc: str = ""):
        found = False
        for k, title, _, _ in self.STAGES:
            if k == key:
                self.status[k] = "running"
                self.active_stage = k
                found = True
            elif not found:
                self.status[k] = "done"
            else:
                self.status[k] = "pending"
        self.subtask_pct = 0.0
        if desc:
            self.subtask_text = desc
        self.log(f"=== STAGE: {key.upper()} ({desc or ''}) ===")
        self.update(force=True)

    def subtask(self, text: str, pct: float = None):
        self.subtask_text = text
        if pct is not None:
            self.subtask_pct = max(0.0, min(100.0, float(pct)))
        self.update()

    def log(self, line: str):
        if not line:
            return
        clean = re.sub(r'\x1b\[[0-9;]*[mGKF]', '', line).rstrip()
        if clean:
            self.logs.append(clean)
            if len(self.logs) > 30:
                self.logs = self.logs[-30:]
        if not self._is_colab:
            print(clean, flush=True)
        self.update()

    def finish(self, success: bool = True, message: str = ""):
        if success:
            for k in self.status:
                self.status[k] = "done"
            self.subtask_text = message or "Build completed successfully!"
            self.subtask_pct = 100.0
        else:
            self.status[self.active_stage] = "error"
            self.subtask_text = message or f"Build failed at {self.active_stage}!"
        self.update(force=True)

    def update(self, force: bool = False):
        now = time.time()
        if not force and (now - self._last_render) < 0.2:
            return
        self._last_render = now
        if self._is_colab and self._handle:
            try:
                from IPython.display import HTML
                self._handle.update(HTML(self._generate_html()))
            except Exception:
                pass

    def _generate_html(self) -> str:
        elapsed = int(time.time() - self.t0)
        elapsed_str = f"{elapsed // 60:02d}:{elapsed % 60:02d}"

        accum = 0.0
        for k, _, _, weight in self.STAGES:
            st = self.status[k]
            if st == "done":
                accum += weight
            elif st == "running":
                accum += weight * (self.subtask_pct / 100.0)
                break
        total_pct = min(100.0, max(0.0, accum))

        cards = []
        for k, title, desc, _ in self.STAGES:
            st = self.status[k]
            if st == "done":
                icon, bg, border, tc, badge = "✅", "#0d1912", "#238636", "#3fb950", '<span style="background:#238636;color:#fff;font-size:10px;padding:2px 6px;border-radius:4px;font-weight:700;">DONE</span>'
            elif st == "running":
                icon, bg, border, tc, badge = "🔄", "#0c1929", "#1f6feb", "#58a6ff", '<span style="background:#1f6feb;color:#fff;font-size:10px;padding:2px 6px;border-radius:4px;font-weight:700;">RUNNING</span>'
            elif st == "error":
                icon, bg, border, tc, badge = "❌", "#241215", "#da3633", "#f85149", '<span style="background:#da3633;color:#fff;font-size:10px;padding:2px 6px;border-radius:4px;font-weight:700;">FAILED</span>'
            else:
                icon, bg, border, tc, badge = "⏳", "#161b22", "#21262d", "#8b949e", '<span style="background:#21262d;color:#8b949e;font-size:10px;padding:2px 6px;border-radius:4px;">WAIT</span>'

            card = f"""<div style="background:{bg};border:1px solid {border};border-radius:6px;padding:8px 10px;display:flex;justify-content:space-between;align-items:center;">
  <div style="overflow:hidden;padding-right:8px;">
    <div style="font-weight:600;font-size:12px;color:{tc};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{icon} {html.escape(title)}</div>
    <div style="font-size:10px;color:#8b949e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{html.escape(desc)}</div>
  </div>
  <div>{badge}</div>
</div>"""
            cards.append(card)

        log_slice = "\n".join(self.logs[-12:]) if self.logs else "Initializing PokiNative build..."
        subtask_esc = html.escape(self.subtask_text)

        return f"""<div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0d1117;border:1px solid #30363d;border-radius:10px;padding:16px;max-width:820px;color:#c9d1d9;box-shadow:0 4px 12px rgba(0,0,0,0.5);">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
    <div style="font-size:16px;font-weight:700;color:#58a6ff;display:flex;align-items:center;gap:8px;">
      <span style="font-size:20px;">🎮</span> PokiNative Android Builder
    </div>
    <div style="font-size:12px;color:#8b949e;background:#161b22;padding:4px 10px;border-radius:6px;border:1px solid #30363d;">
      ⏱️ {elapsed_str} &nbsp;|&nbsp; 📊 {total_pct:.0f}%
    </div>
  </div>
  <div style="background:#21262d;border-radius:6px;height:12px;overflow:hidden;margin-bottom:12px;position:relative;">
    <div style="background:linear-gradient(90deg,#238636,#2ea043,#3fb950);height:100%;width:{total_pct:.1f}%;transition:width 0.2s ease;"></div>
  </div>
  <div style="background:#161b22;border-left:3px solid #58a6ff;padding:7px 12px;margin-bottom:12px;border-radius:4px;font-size:12px;color:#e6edf3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
    <span>⚡ {subtask_esc}</span>
  </div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:8px;margin-bottom:12px;">
    {''.join(cards)}
  </div>
  <div style="background:#010409;border:1px solid #21262d;border-radius:6px;padding:8px 12px;font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;font-size:11px;color:#7ee787;max-height:160px;overflow-y:auto;white-space:pre-wrap;line-height:1.4;">{html.escape(log_slice)}</div>
</div>"""


layout = BuildLayout()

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
    layout.log(f"\n{'=' * 72}\n  {msg}\n{'=' * 72}")


def run_cmd(cmd, cwd=None, env=None, check=True, desc: str = "") -> int:
    cmd_list = [str(c) for c in cmd]
    if desc:
        layout.subtask(desc)
    layout.log("$ " + " ".join(cmd_list))
    p = subprocess.Popen(
        cmd_list,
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
        layout.log(line)
        lines.append(line)
    p.stdout.close()
    rc = p.wait()
    if check and rc != 0:
        tail = "".join(lines[-40:])
        layout.finish(success=False, message=f"Command failed (exit {rc})")
        raise RuntimeError(f"Command failed (exit {rc}):\n{tail}")
    return rc


def download(url: str, dst: Path, desc: str = "") -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 0:
        layout.log(f"Cached: {dst.name} ({dst.stat().st_size / 2**20:.1f} MB)")
        return dst
    label = desc or dst.name
    layout.subtask(f"Downloading {label}...")
    layout.log(f"Downloading {url} -> {dst.name}...")
    tmp = dst.with_suffix(dst.suffix + ".part")
    if tmp.exists():
        tmp.unlink()
    req = urllib.request.Request(url, headers={"User-Agent": "PokiNative-Colab/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as f:
        total = int(resp.headers.get("Content-Length", 0))
        done = 0
        t0 = time.time()
        last_t = t0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            now = time.time()
            if now - last_t >= 0.2:
                speed = done / (now - t0 + 1e-6) / (1024 * 1024)
                if total > 0:
                    pct = (done / total) * 100.0
                    layout.subtask(f"Downloading {label}: {done / 2**20:.1f}/{total / 2**20:.1f} MB ({pct:.1f}%) @ {speed:.1f} MB/s", pct=pct)
                else:
                    layout.subtask(f"Downloading {label}: {done / 2**20:.1f} MB @ {speed:.1f} MB/s")
                last_t = now
    tmp.replace(dst)
    layout.log(f"Downloaded {dst.name} ({dst.stat().st_size / 2**20:.1f} MB)")
    return dst


def find_file(spec: str, search_dirs, exts=()):
    spec = (spec or "").strip()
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
        return None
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
layout.start_stage("inputs", "Checking Drive & Game Inputs")

if USE_DRIVE or any("/content/drive" in str(x) for x in (BASE_GAME, UPDATE_NSP, DLC_NSPS, KEYS_FILE, FIRMWARE_PATH, OUTPUT_DIR, CUSTOM_VK_DRIVER, LOSSLESS_DLL)):
    if not Path("/content/drive/MyDrive").exists():
        layout.subtask("Mounting Google Drive...")
        from google.colab import drive
        drive.mount("/content/drive")

search_dirs = [Path("/content"), Path("/content/drive/MyDrive")]

layout.subtask("Searching for Base Game (.xci or .nsp)...")
base_file = find_file(BASE_GAME, search_dirs, exts=(".xci", ".nsp"))
if not base_file or not base_file.is_file():
    layout.finish(success=False, message="Base game (.xci or .nsp) not found!")
    raise FileNotFoundError(f"Base game (.xci or .nsp) not found. Check BASE_GAME={BASE_GAME!r}")

layout.subtask("Searching for Update 4.0.0 NSP...")
update_file = find_file(UPDATE_NSP, search_dirs)
if not update_file and not (UPDATE_NSP or "").strip():
    base_sz = base_file.stat().st_size
    nsps = sorted(
        (
            f for f in Path("/content").rglob("*.[nN][sS][pP]")
            if f.is_file()
            and f.resolve() != base_file.resolve()
            and not (f.name == base_file.name and f.stat().st_size == base_sz)
            and "dlc" not in f.name.lower()
        ),
        key=lambda x: x.stat().st_size,
        reverse=True,
    )
    if nsps:
        update_file = nsps[0].resolve()
if not update_file or not update_file.is_file():
    avail = [f"{f} ({f.stat().st_size / 2**30:.2f} GiB)" for f in sorted(Path("/content").glob("*.[nNxX][sScC][pPiI]"))][:10]
    layout.finish(success=False, message="Update 4.0.0 NSP not found!")
    raise FileNotFoundError(
        f"Update 4.0.0 NSP not found. Check UPDATE_NSP={UPDATE_NSP!r}. Files in /content: {avail or 'none'}"
    )
if update_file.resolve() == base_file.resolve() or (
    update_file.name == base_file.name and update_file.stat().st_size == base_file.stat().st_size
):
    layout.finish(success=False, message="UPDATE_NSP points to Base Game!")
    raise FileNotFoundError(
        f"UPDATE_NSP ({update_file}) is the same file as BASE_GAME ({base_file}). Point UPDATE_NSP to your Update 4.0.0 NSP."
    )

layout.subtask("Searching for prod.keys...")
keys_file = find_file(KEYS_FILE, search_dirs, exts=(".keys",))
if not keys_file or not keys_file.is_file():
    layout.finish(success=False, message="prod.keys not found!")
    raise FileNotFoundError(f"prod.keys not found. Check KEYS_FILE={KEYS_FILE!r}")

dlc_files = find_all_files(DLC_NSPS, [base_file.parent, *search_dirs])

build_data_zip = bool(globals().get("BUILD_DATA_ZIP", True))

fw_arg = None
fw_path = find_file(FIRMWARE_PATH, search_dirs) if str(FIRMWARE_PATH).strip() else None
if not fw_path and not str(FIRMWARE_PATH).strip():
    fw_zips = sorted(Path("/content").glob("*[fF]irmware*.[zZ][iI][pP]"))
    if fw_zips:
        fw_path = fw_zips[0].resolve()
if fw_path:
    if fw_path.is_dir():
        fw_arg = fw_path
    elif fw_path.suffix.lower() == ".zip":
        layout.subtask("Extracting firmware zip...")
        fw_ext = TOOLS_DIR / "firmware_extracted"
        shutil.rmtree(fw_ext, ignore_errors=True)
        fw_ext.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(fw_path, "r") as zf:
            zf.extractall(fw_ext)
        ncas = list(fw_ext.rglob("*.nca"))
        fw_arg = ncas[0].parent if ncas else fw_ext

cached_fonts = (Path(REPO_DIR) / "game" / "firmware" / "shared-fonts" / "manifest.json").is_file()
if build_data_zip and base_file.suffix.lower() != ".xci" and not fw_arg and not cached_fonts:
    layout.finish(success=False, message="Base .nsp needs Firmware for data.zip (or set BUILD_DATA_ZIP=False)")
    raise FileNotFoundError(
        f"Base game {base_file.name} is an .nsp (only .xci gamecards include Switch system shared fonts). "
        "To build PokiNative-data.zip with an .nsp base game, provide a Switch firmware .zip/folder in FIRMWARE_PATH; "
        "or set BUILD_DATA_ZIP = False if you already have data.zip on your phone and only want PokiNative.apk."
    )

layout.log(f"Base Game     : {base_file.name} ({base_file.stat().st_size / 2**30:.2f} GB)")
layout.log(f"Update NSP    : {update_file.name} ({update_file.stat().st_size / 2**30:.2f} GB)")
layout.log(f"DLC NSPs      : {[f.name for f in dlc_files]}")
layout.log(f"Keys          : {keys_file}")
layout.log(f"Firmware      : {fw_arg if fw_arg else ('Skipped (APK-only)' if not build_data_zip else 'None (using XCI update partition)')}")
layout.subtask(f"Verified {base_file.name} + {update_file.name}")

# ------------------------------------------------------------------------------
# 2/6 Repo & Colab System Packages
# ------------------------------------------------------------------------------
layout.start_stage("host", "Setting up system packages & .NET SDK")

repo = Path(REPO_DIR).resolve()
if not (repo / ".git").exists():
    run_cmd(["git", "clone", "--depth", "1", "--branch", REPO_BRANCH, REPO_URL, str(repo)], desc="Cloning PokiNative-Android...")
elif REPO_URL:
    run_cmd(["git", "-C", str(repo), "remote", "set-url", "origin", REPO_URL], desc="Configuring git remote...")
    run_cmd(["git", "-C", str(repo), "fetch", "--depth", "1", "origin", REPO_BRANCH], desc="Fetching updates...")
    run_cmd(["git", "-C", str(repo), "reset", "--hard", f"origin/{REPO_BRANCH}"], desc="Resetting to branch head...")

apt_pkgs = [
    "clang", "lld", "ninja-build", "cmake", "pkg-config",
    "openjdk-17-jdk-headless", "yasm", "nasm", "autoconf", "automake", "libtool", "unzip",
]
run_cmd(["apt-get", "update", "-qq"], desc="Updating apt package database...")
run_cmd(["apt-get", "install", "-y", "-qq", *apt_pkgs], desc="Installing C++ build tools...")

py = sys.executable
pip_pkgs = ["pycryptodome", "zstandard", "pillow", "ninja", "pyooz", "lz4", "cryptography", "numpy"]
run_cmd([py, "-m", "pip", "install", "-q", *pip_pkgs], desc="Installing Python cryptography & compression libs...")

DOTNET_DIR = TOOLS_DIR / "dotnet"
dotnet_bin = DOTNET_DIR / "dotnet"
dotnet_ver_ok = False
if dotnet_bin.is_file():
    try:
        vout = subprocess.check_output([str(dotnet_bin), "--version"], text=True).strip()
        dotnet_ver_ok = vout.startswith("10.0.") and "preview.1" not in vout
    except Exception:
        dotnet_ver_ok = False
if not dotnet_ver_ok:
    installer = download("https://dot.net/v1/dotnet-install.sh", TOOLS_DIR / "dotnet-install.sh", desc=".NET 10 installer")
    installer.chmod(0o755)
    DOTNET_DIR.mkdir(parents=True, exist_ok=True)
    run_cmd(["bash", str(installer), "--channel", "10.0", "--install-dir", str(DOTNET_DIR)], desc="Installing .NET 10 SDK...")
layout.subtask("Host system packages and .NET 10 SDK ready")

# ------------------------------------------------------------------------------
# 3/6 Android NDK r27c, Command-Line Tools & Dependencies
# ------------------------------------------------------------------------------
layout.start_stage("ndk", "Downloading Android NDK r27c & Native Libs")

ndk_toolchain = NDK_DIR / "build" / "cmake" / "android.toolchain.cmake"
if not ndk_toolchain.is_file():
    shutil.rmtree(NDK_DIR, ignore_errors=True)
    ndk_zip = download(f"https://dl.google.com/android/repository/android-ndk-{NDK_VER}-linux.zip",
                       TOOLS_DIR / f"android-ndk-{NDK_VER}-linux.zip", desc=f"Android NDK {NDK_VER}")
    layout.subtask(f"Unpacking Android NDK {NDK_VER} (1.1 GB)...")
    run_cmd(["unzip", "-q", "-o", str(ndk_zip), "-d", str(TOOLS_DIR)], desc=f"Extracting NDK {NDK_VER}...")
    if not ndk_toolchain.is_file():
        raise FileNotFoundError(f"NDK extraction incomplete: missing {ndk_toolchain}")

if not (SDK_DIR / "cmdline-tools" / "latest" / "bin" / "sdkmanager").is_file():
    tools_zip = download("https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip",
                         TOOLS_DIR / "cmdline-tools.zip", desc="Android Command-Line Tools")
    clt_dir = TOOLS_DIR / "clt"
    shutil.rmtree(clt_dir, ignore_errors=True)
    clt_dir.mkdir(parents=True, exist_ok=True)
    layout.subtask("Unpacking command-line tools...")
    run_cmd(["unzip", "-q", "-o", str(tools_zip), "-d", str(clt_dir)], desc="Extracting cmdline-tools...")
    latest = SDK_DIR / "cmdline-tools" / "latest"
    latest.parent.mkdir(parents=True, exist_ok=True)
    if latest.exists():
        shutil.rmtree(latest)
    shutil.move(str(clt_dir / "cmdline-tools"), str(latest))

sdkmanager = SDK_DIR / "cmdline-tools" / "latest" / "bin" / "sdkmanager"
sdkmanager.chmod(0o755)

layout.subtask("Accepting Android SDK licenses...")
accept_proc = subprocess.Popen([str(sdkmanager), f"--sdk_root={SDK_DIR}", "--licenses"],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
accept_proc.communicate(input="y\n" * 20)

if not (SDK_DIR / "platforms" / "android-34").is_dir() or not (SDK_DIR / "build-tools" / "35.0.0").is_dir():
    run_cmd([str(sdkmanager), f"--sdk_root={SDK_DIR}", "platforms;android-34", "build-tools;35.0.0"],
            desc="Downloading Android 34 platform & build-tools 35.0.0...")

tc_bin = NDK_DIR / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64" / "bin"
cc = tc_bin / f"aarch64-linux-android{API_LEVEL}-clang"
cxx = tc_bin / f"aarch64-linux-android{API_LEVEL}-clang++"
ar = tc_bin / "llvm-ar"
ranlib = tc_bin / "llvm-ranlib"

prefix = DEPS_DIR
prefix.mkdir(parents=True, exist_ok=True)

# 1) SDL3
if not (prefix / "lib" / "libSDL3.so").is_file():
    sdl3_tar = download(f"https://github.com/libsdl-org/SDL/releases/download/release-{SDL3_VER}/SDL3-{SDL3_VER}.tar.gz",
                        TOOLS_DIR / f"SDL3-{SDL3_VER}.tar.gz", desc=f"SDL3 {SDL3_VER}")
    if not SDL3_SRC.is_dir():
        layout.subtask("Unpacking SDL3 source...")
        with tarfile.open(sdl3_tar, "r:gz") as tar:
            tar.extractall(TOOLS_DIR)
    sdl_bld = SDL3_SRC / "build-android"
    sdl_bld.mkdir(parents=True, exist_ok=True)
    cmake_gen = ["-GNinja"] if shutil.which("ninja") else []
    run_cmd([
        "cmake", "-S", str(SDL3_SRC), "-B", str(sdl_bld), *cmake_gen,
        f"-DCMAKE_TOOLCHAIN_FILE={NDK_DIR}/build/cmake/android.toolchain.cmake",
        "-DANDROID_ABI=arm64-v8a",
        f"-DANDROID_PLATFORM=android-{API_LEVEL}",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        "-DSDL_STATIC=OFF", "-DSDL_SHARED=ON", "-DSDL_TEST_LIBRARY=OFF",
    ], cwd=sdl_bld, desc="Configuring SDL3...")
    run_cmd(["cmake", "--build", str(sdl_bld), "--target", "install", "-j", str(os.cpu_count() or 4)],
            cwd=sdl_bld, desc="Compiling arm64 SDL3...")

# 2) zstd
if not (prefix / "lib" / "libzstd.a").is_file():
    zstd_tar = download(f"https://github.com/facebook/zstd/releases/download/v{ZSTD_VER}/zstd-{ZSTD_VER}.tar.gz",
                        TOOLS_DIR / f"zstd-{ZSTD_VER}.tar.gz", desc=f"zstd {ZSTD_VER}")
    zstd_src = TOOLS_DIR / f"zstd-{ZSTD_VER}"
    if not zstd_src.is_dir():
        layout.subtask("Unpacking zstd source...")
        with tarfile.open(zstd_tar, "r:gz") as tar:
            tar.extractall(TOOLS_DIR)
    zstd_bld = zstd_src / "build" / "cmake" / "bld-android"
    zstd_bld.mkdir(parents=True, exist_ok=True)
    cmake_gen = ["-GNinja"] if shutil.which("ninja") else []
    run_cmd([
        "cmake", "-S", str(zstd_src / "build" / "cmake"), "-B", str(zstd_bld), *cmake_gen,
        f"-DCMAKE_TOOLCHAIN_FILE={NDK_DIR}/build/cmake/android.toolchain.cmake",
        "-DANDROID_ABI=arm64-v8a",
        f"-DANDROID_PLATFORM=android-{API_LEVEL}",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        "-DZSTD_BUILD_PROGRAMS=OFF", "-DZSTD_BUILD_SHARED=OFF", "-DZSTD_BUILD_STATIC=ON",
    ], cwd=zstd_bld, desc="Configuring zstd...")
    run_cmd(["cmake", "--build", str(zstd_bld), "--target", "install", "-j", str(os.cpu_count() or 4)],
            cwd=zstd_bld, desc="Compiling arm64 zstd...")

# 3) opus
if not (prefix / "lib" / "libopus.a").is_file():
    opus_tar = download(f"https://downloads.xiph.org/releases/opus/opus-{OPUS_VER}.tar.gz",
                        TOOLS_DIR / f"opus-{OPUS_VER}.tar.gz", desc=f"opus {OPUS_VER}")
    opus_src = TOOLS_DIR / f"opus-{OPUS_VER}"
    if not opus_src.is_dir():
        layout.subtask("Unpacking opus source...")
        with tarfile.open(opus_tar, "r:gz") as tar:
            tar.extractall(TOOLS_DIR)
    opus_bld = opus_src / "bld-android"
    opus_bld.mkdir(parents=True, exist_ok=True)
    cmake_gen = ["-GNinja"] if shutil.which("ninja") else []
    run_cmd([
        "cmake", "-S", str(opus_src), "-B", str(opus_bld), *cmake_gen,
        f"-DCMAKE_TOOLCHAIN_FILE={NDK_DIR}/build/cmake/android.toolchain.cmake",
        "-DANDROID_ABI=arm64-v8a",
        f"-DANDROID_PLATFORM=android-{API_LEVEL}",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        "-DBUILD_SHARED_LIBS=OFF",
    ], cwd=opus_bld, desc="Configuring opus...")
    run_cmd(["cmake", "--build", str(opus_bld), "--target", "install", "-j", str(os.cpu_count() or 4)],
            cwd=opus_bld, desc="Compiling arm64 opus...")

# 4) libvpx
if not (prefix / "lib" / "libvpx.a").is_file():
    vpx_tar = download(f"https://github.com/webmproject/libvpx/archive/refs/tags/v{VPX_VER}.tar.gz",
                       TOOLS_DIR / f"libvpx-{VPX_VER}.tar.gz", desc=f"libvpx {VPX_VER}")
    vpx_src = TOOLS_DIR / f"libvpx-{VPX_VER}"
    if not vpx_src.is_dir():
        layout.subtask("Unpacking libvpx source...")
        with tarfile.open(vpx_tar, "r:gz") as tar:
            tar.extractall(TOOLS_DIR)
    vpx_bld = vpx_src / "bld-android"
    vpx_bld.mkdir(parents=True, exist_ok=True)
    vpx_env = os.environ.copy()
    vpx_env["CC"] = str(cc)
    vpx_env["CXX"] = str(cxx)
    vpx_env["AR"] = str(ar)
    vpx_env["RANLIB"] = str(ranlib)
    vpx_env["AS"] = str(tc_bin / "llvm-as")
    run_cmd([
        str(vpx_src / "configure"),
        f"--prefix={prefix}",
        "--target=arm64-android-gcc",
        "--disable-examples", "--disable-unit-tests", "--disable-docs",
        "--enable-static", "--disable-shared", "--enable-pic",
    ], cwd=vpx_bld, env=vpx_env, desc="Configuring libvpx...")
    run_cmd(["make", "-j", str(os.cpu_count() or 4)], cwd=vpx_bld, env=vpx_env, desc="Compiling arm64 libvpx...")
    run_cmd(["make", "install"], cwd=vpx_bld, env=vpx_env, desc="Installing libvpx...")

layout.subtask("All native dependencies compiled successfully")

# ------------------------------------------------------------------------------
# 4/6 Game Extraction & Recompilation
# ------------------------------------------------------------------------------
layout.start_stage("extract", "Extracting ExeFS/RomFS & C Lifting")

config_toml = repo / "config.local.toml"
dlc_toml = "[" + ", ".join(f'"{p.resolve()}"' for p in dlc_files) + "]"
toml_content = f"""[game]
base = "{base_file.resolve()}"
update = "{update_file.resolve()}"
dlc = {dlc_toml}

[keys]
prod = "{keys_file.resolve()}"
"""
config_toml.write_text(toml_content, encoding="utf-8")
layout.log(f"Wrote config.local.toml:\n{toml_content}")

env = os.environ.copy()
env["PATH"] = f"{DOTNET_DIR}:{env.get('PATH', '')}"
env["DOTNET_ROOT"] = str(DOTNET_DIR)
env["ANDROID_NDK_ROOT"] = str(NDK_DIR)

if not (repo / "toolchain" / "hactool" / "hactool").is_file():
    run_cmd([py, "tools/build_hactool.py"], cwd=repo, env=env, desc="Building hactool...")

if not (repo / "game" / "extracted" / "update" / "exefs" / "main").is_file() or not (repo / "game" / "extracted" / "update" / "exefs" / "main.npdm").is_file():
    run_cmd([py, "tools/extract.py"], cwd=repo, env=env, desc="Extracting Program NCA & ExeFS...")
else:
    layout.log("Cached: ExeFS already extracted (skipping extract.py)")

fonts_dir = repo / "game" / "firmware" / "shared-fonts"
if not build_data_zip:
    layout.log("BUILD_DATA_ZIP=False: skipping extract_fonts.py (only needed for data.zip)")
elif not fonts_dir.is_dir() or len(list(fonts_dir.glob("*"))) < 6:
    fonts_cmd = [py, "tools/extract_fonts.py"] + (["--firmware", str(fw_arg)] if fw_arg else [])
    run_cmd(fonts_cmd, cwd=repo, env=env, desc="Extracting shared system fonts...")
else:
    layout.log("Cached: shared-fonts already extracted (skipping extract_fonts.py)")

if not (repo / "game" / "romfs" / "romfs.bin").is_file() or not (repo / "game" / "romfs" / "index.json").is_file():
    run_cmd([py, "tools/extract_romfs.py"], cwd=repo, env=env, desc="Merging Base + Update 4.0.0 RomFS (this takes a few minutes)...")
else:
    layout.log("Cached: RomFS already merged (skipping extract_romfs.py)")

dlc_dir = repo / "game" / "dlc"
if not build_data_zip:
    layout.log("BUILD_DATA_ZIP=False: skipping extract_dlc.py (only needed for data.zip)")
elif dlc_files and (not dlc_dir.is_dir() or not any(dlc_dir.iterdir())):
    run_cmd([py, "tools/extract_dlc.py"], cwd=repo, env=env, desc="Extracting DLC RomFS...")
else:
    layout.log("Cached/Empty: skipping extract_dlc.py")

ui_dst = repo / "game" / "ui_patch.txt"
if not ui_dst.is_file():
    shutil.copy2(repo / "tools" / "data" / "ui_patch_violet_4.0.0.txt", ui_dst)

if not (repo / "generated" / "main" / "manifest.json").is_file() or not (repo / "build" / "sv_host_targets.txt").is_file():
    run_cmd([py, "tools/fps_patches.py"], cwd=repo, env=env, desc="Applying FPS & physics patches...")
    run_cmd([py, "tools/sv_host_targets.py"], cwd=repo, env=env, desc="Configuring render targets...")
    run_cmd([py, "tools/lift.py", "--patches", "build/sv_host_targets.txt", "--gen-only"], cwd=repo, env=env, desc="Lifting Switch AArch64 code to C...")
else:
    layout.log("Cached: lifted C files already exist (preserving timestamps so compiled .o files are reused)")

# ------------------------------------------------------------------------------
# 5/6 Compiling Native Binary & Prebuilding Shaders
# ------------------------------------------------------------------------------
layout.start_stage("compile", "Compiling libmain.so & prebuilding shaders")

android_out = repo / "build" / "android"
jobs = os.cpu_count() or 4
run_cmd([
    py, "tools/build_game.py",
    "--android-ndk", str(NDK_DIR),
    "--android-api", str(API_LEVEL),
    "--android-deps", str(DEPS_DIR),
    "--out", str(android_out),
    "--jobs", str(jobs),
], cwd=repo, env=env, desc="Compiling libmain.so via Clang...")

extra_sos = []
shader_cache_dir = android_out / "shader-cache"
xlate_id_val = ""
if PREBUILD_SHADERS and build_data_zip:
    xlate_host = repo / "build" / "xlate" / "totk_xlate"
    xlate_id_file = repo / "build" / "xlate" / "totk_xlate.id"
    if not xlate_host.is_file() or not xlate_id_file.is_file():
        run_cmd([py, "tools/build_xlate.py"], cwd=repo, env=env, desc="Building host shader translator...")
    xlate_id_val = xlate_id_file.read_text(encoding="ascii").strip()
    sf64_flag = "1" if SOFTFLOAT64_SHADERS else "0"
    cached_id = (shader_cache_dir / "totk_xlate.id").read_text(encoding="ascii").strip() if (shader_cache_dir / "totk_xlate.id").is_file() else ""
    cached_sf64 = (shader_cache_dir / ".softfloat64").read_text(encoding="ascii").strip() if (shader_cache_dir / ".softfloat64").is_file() else ""
    if (shader_cache_dir / "shader-cache.pack").is_file() and (shader_cache_dir / "shader-prepared.bin").is_file() and cached_id == xlate_id_val and cached_sf64 == sf64_flag:
        layout.log("Cached: shader-cache.pack already built (skipping android_prebuild_shaders.py)")
    else:
        sh_cmd = [
            py, "tools/android_prebuild_shaders.py",
            "--romfs", str(repo / "game" / "romfs"),
            "--xlate", str(xlate_host),
            "--out", str(shader_cache_dir),
            "--jobs", str(jobs),
        ]
        if SOFTFLOAT64_SHADERS:
            sh_cmd.append("--softfloat64")
        run_cmd(sh_cmd, cwd=repo, env=env, desc="Translating Switch BNSH shaders to Vulkan SPIR-V...")
        (shader_cache_dir / ".softfloat64").write_text(sf64_flag, encoding="ascii")
elif not build_data_zip:
    layout.log("BUILD_DATA_ZIP=False: skipping host shader prebuild (on-device translator bundled in APK)")

android_xlate_dir = repo / "build" / "xlate-android"
if not (android_xlate_dir / "libtotk_xlate.so").is_file():
    run_cmd([py, "tools/build_xlate.py", "--android-ndk", str(NDK_DIR), "--android-api", str(API_LEVEL),
             "--out", str(android_xlate_dir)], cwd=repo, env=env, desc="Building on-device libtotk_xlate.so...")
extra_sos.append(android_xlate_dir / "libtotk_xlate.so")
if not xlate_id_val and (android_xlate_dir / "totk_xlate.id").is_file():
    xlate_id_val = (android_xlate_dir / "totk_xlate.id").read_text(encoding="ascii").strip()

# ------------------------------------------------------------------------------
# 6/6 Packaging APK & Data Pack
# ------------------------------------------------------------------------------
layout.start_stage("package", "Packaging Signed APK & PokiNative-data.zip")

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
run_cmd(apk_cmd, cwd=repo, env=env, desc="Creating and signing PokiNative.apk...")

# Generate karpur.ini & env.txt from Colab form options
eff_fps_limit = FPS_LIMIT if str(FPS_LIMIT).strip() else ("60" if FPS_60 else "30")
if not FPS_60 and eff_fps_limit == "60":
    eff_fps_limit = "30"
lossless_file = find_file(LOSSLESS_DLL, search_dirs) if str(LOSSLESS_DLL).strip() else find_file("Lossless.dll", search_dirs)

ini_lines = [
    "[frame rate]",
    f"FPS60 = {1 if FPS_60 else 0}",
    f"FPS_LIMIT = {eff_fps_limit}",
    "",
    "[display]",
    f"RENDER_SCALE = {RENDER_SCALE}",
    f"UPSCALER = {UPSCALER}",
    f"SHARPNESS = {int(SHARPNESS)}",
    f"ASPECT = {ASPECT}",
    f"FRAMEGEN = {1 if FRAMEGEN else 0}",
    f"FRAMEGEN_TARGET = {FRAMEGEN_TARGET}",
    f"POPULATION = {SPAWN_LEVEL}",
    f"NO_EXCLUSIVES = {1 if NO_EXCLUSIVES else 0}",
    f"NO_TRADE_EVO = {1 if NO_TRADE_EVO else 0}",
    f"PERF_OVERLAY = {PERF_OVERLAY}",
]
if driver_file and driver_file.is_file():
    ini_lines.append(f"VK_DRIVER = {driver_file.name}")
ini_lines += [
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
    f"TOUCH_OPACITY = {int(TOUCH_OPACITY)}",
    f"TOUCH_STICK_ZONE = {TOUCH_STICK_ZONE}",
    f"PAD_LAYOUT = {PAD_LAYOUT}",
    "",
    "[performance]",
    f"GPU_TURBO = {1 if GPU_TURBO else 0}",
    "SHADER_MEMO = 1",
    "PIPE_MEMO = 1",
]
ini_text = "\n".join(ini_lines) + "\n"

env_lines = [
    "TOTK_SHADOW=1",
    f"TOTK_MENU_LOCK={1 if MENU_LOCK else 0}",
]
if xlate_id_val:
    env_lines.append(f"TOTK_XLATE_ID={xlate_id_val}")
env_text = "\n".join(env_lines) + "\n"

# Package Data Zip (ZIP_STORED for fast extraction on Android)
if build_data_zip:
    layout.subtask(f"Writing {data_zip.name} (ZIP_STORED)...")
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
        if lossless_file and lossless_file.is_file():
            layout.log(f"Bundling Lossless.dll: {lossless_file}")
            zf.write(lossless_file, "Lossless.dll")
        zf.writestr("karpur.ini", ini_text)
        zf.writestr("env.txt", env_text)
else:
    layout.log("BUILD_DATA_ZIP=False: skipping PokiNative-data.zip")

if EXPORT_TO_RELEASE and GITHUB_TOKEN.strip() and GITHUB_REPO.strip():
    layout.subtask("Uploading APK to GitHub Release...")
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
    layout.log(f"Release APK URL: {uploaded.get('browser_download_url', '')}")

if build_data_zip:
    layout.finish(success=True, message=f"Built {apk_path.name} & {data_zip.name} successfully!")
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
else:
    layout.finish(success=True, message=f"Built {apk_path.name} successfully!")
    banner("DONE! Android APK Built")
    print(f"""
  1. APK : {apk_path} ({apk_path.stat().st_size / 2**20:.1f} MiB)

  Install on Android:
    1) Install {apk_path.name} over your existing install (your existing data files stay intact).
    2) Launch {APP_LABEL}! Tap MENU at the top-center to open Settings/Controls.
""")
