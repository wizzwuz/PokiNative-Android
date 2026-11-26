"""Pre-translate PokiNative BNSH shaders from RomFS (arc/data.trpfd + arc/data.trpfs) on a build host.

Unpacks Oodle-compressed packs with pyooz (ooz.decompress), extracts unique BNSH shader programs using the same
layout checks as runtime/shader_census.c, runs totk_xlate --serve workers in parallel, and writes:
  <out>/shader-cache.pack   (TKSPACK1: .spv, .res.json, .use, .in)
  <out>/shader-prepared.bin (TOTKSPRP)
  <out>/totk_xlate.id

Run in Google Colab (or any Linux x86-64 host) before packaging the Android data pack.
"""
import argparse
import hashlib
import json
import os
import queue
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

CONTROL_SIZE = 0x880
CODE_SKIP = 0x30
KEY_VERSION = 4
IN_VERSION = 1
USE_MAGIC = 0x4D554B54
USE_VERSION = 1
IN_MAGIC = 0x49534B54
PRP_VERSION = 1
PRP_REC = 36
PACK_SPV, PACK_RES, PACK_USE, PACK_IN = 1, 2, 3, 4
STAGE_NAMES = {0: "vs", 1: "tcs", 2: "tes", 3: "gs", 4: "ps", 5: "cs"}
# GfxShaderAnswers struct layout in runtime/gfx.h: 32+32+32+32+8 + 6 + 4 + 1 = 147 bytes (aligned to 4 = 152? check!)
# Note: in gfx.h, uint8_t arrays + uint16_t local[3] + uint32_t shared_bytes + uint8_t depth_minus_w;
# let's check sizeof(GfxShaderAnswers): 136 bytes + 6 (aligned 2) = 142 -> pad 2 -> 144 + 4 (shared) + 1 + 3 pad = 152 bytes.
ANS_PACKED = 147


def guess_stage(code: bytes) -> int:
    if len(code) < 0x80:
        return 5
    w = struct.unpack_from("<I", code, 0x30)[0]
    tp, ver, st = w & 0x1F, (w >> 5) & 0x1F, (w >> 10) & 0xF
    if ver == 0:
        return 5
    if tp == 1 and 1 <= st <= 4:
        return st - 1
    if tp == 2 and st == 5:
        return 4
    return 5


def spirv_io_masks(spv: bytes) -> tuple[int, int]:
    if len(spv) < 20 or struct.unpack_from("<I", spv, 0)[0] != 0x07230203:
        return 0, 0
    words = struct.unpack_from(f"<{len(spv) // 4}I", spv, 0)
    bound = min(words[3], 1 << 20)
    loc = {}
    in_mask = out_mask = 0
    i = 5
    while i < len(words):
        op = words[i] & 0xFFFF
        ln = words[i] >> 16
        if ln == 0 or i + ln > len(words):
            break
        if op == 71 and ln >= 4 and words[i + 2] == 30:  # OpDecorate Location
            loc[words[i + 1]] = words[i + 3] + 1
        elif op == 59 and ln >= 4:  # OpVariable
            var, sc = words[i + 2], words[i + 3]
            l = loc.get(var, 0)
            if 1 <= l <= 32:
                if sc == 1:
                    in_mask |= 1 << (l - 1)
                elif sc == 3:
                    out_mask |= 1 << (l - 1)
        i += ln
    return in_mask, out_mask


def extract_bnsh_programs(buf: bytes, seen: dict) -> None:
    n = len(buf)
    base = 0
    while base + 0x60 <= n:
        if buf[base:base + 4] == b"BNSH" and struct.unpack_from("<I", buf, base + 4)[0] == 0:
            if (struct.unpack_from("<I", buf, base + 0xC)[0] & 0xFFFF) == 0xFEFF:
                size = struct.unpack_from("<I", buf, base + 0x1C)[0]
                if 0x60 <= size <= n - base:
                    bn = buf[base:base + size]
                    j = 0x20
                    while j + 24 <= size:
                        co, xo, length = struct.unpack_from("<QQI", bn, j)
                        if (length and (xo & 0xFF) == 0 and (co & 7) == 0
                                and co + CONTROL_SIZE <= size and xo < size and length <= size - xo):
                            ctrl = bn[co:co + CONTROL_SIZE]
                            c1_off, ctrl_len = struct.unpack_from("<II", ctrl, 0x700)
                            if ctrl_len == length and c1_off <= length:
                                code = bn[xo:xo + length]
                                st = guess_stage(code)
                                ok = True
                                local = [1, 1, 1]
                                if st == 5:
                                    l0, l1, l2 = struct.unpack_from("<III", ctrl, 0x748)
                                    local = [l0 or 1, l1 or 1, l2 or 1]
                                    if local[0] * local[1] * local[2] > 1024:
                                        ok = False
                                if ok:
                                    c1 = code[c1_off:]
                                    h = hashlib.sha256(
                                        struct.pack("<I", st) + ctrl + struct.pack("<Q", length)
                                        + code + struct.pack("<I", len(c1)) + c1
                                    ).digest()
                                    if h not in seen:
                                        seen[h] = (st, ctrl, code, c1, local)
                        j += 8
                    base += size
                    continue
        base += 4


def collect_shaders(romfs_dir: Path) -> dict:
    import trpfs  # noqa: E402
    try:
        import ooz
    except ImportError as e:
        sys.exit(f"missing pyooz ({e}): pip install pyooz")

    index = json.loads((romfs_dir / "index.json").read_text(encoding="utf-8"))
    fd_off, fd_sz = trpfs.romfs_file(index, "arc/data.trpfd")
    fs_off, fs_sz = trpfs.romfs_file(index, "arc/data.trpfs")

    seen = {}
    t0 = time.monotonic()
    with open(romfs_dir / "romfs.bin", "rb") as f:
        f.seek(fd_off)
        fd = trpfs.Table.root(f.read(fd_sz))
        pack_names = fd.strings(1)
        f.seek(fs_off)
        hdr = f.read(16)
        root_at = struct.unpack_from("<Q", hdr, 8)[0]
        f.seek(fs_off + root_at)
        fs_root = trpfs.Table.root(f.read(fs_sz - root_at))
        ph, po = fs_root.u64s(0), fs_root.u64s(1)
        offsets = dict(zip(ph, po))

        for p_idx, name in enumerate(pack_names):
            poff = offsets.get(trpfs.fnv1a64(name))
            if poff is None:
                continue
            # Only shader/effect/model packs can hold BNSH; scanning every pack is fast too (~1-2 GB total)
            info_tbl = fd.tables(3)[p_idx] if p_idx < fd.vec_len(3) else None
            if info_tbl is None:
                continue
            psize = info_tbl.scalar(0, "Q")
            if not psize or psize > (256 << 20):
                continue
            f.seek(fs_off + poff)
            pk = f.read(psize)
            pt = trpfs.Table.root(pk)
            for entry in pt.tables(1):
                comp = entry.scalar(1, "b", -1)
                unpacked = entry.scalar(3, "Q", 0)
                start, ln = entry._vec(len(entry.slots) - 1)
                raw = pk[start:start + ln]
                if comp == -1:
                    if b"BNSH" in raw:
                        extract_bnsh_programs(raw, seen)
                elif unpacked:
                    try:
                        dec = ooz.decompress(raw, unpacked)
                        if b"BNSH" in dec:
                            extract_bnsh_programs(dec, seen)
                    except Exception:
                        pass
            if p_idx % 1000 == 0 and p_idx > 0:
                print(f"  scanned {p_idx}/{len(pack_names)} packs, {len(seen)} unique shaders ({time.monotonic() - t0:.1f}s)", flush=True)
    print(f"shader census: {len(seen)} unique BNSH programs in {time.monotonic() - t0:.1f}s", flush=True)
    return seen


def pack_answers(local: list[int]) -> bytes:
    return (b"\x00" * 136) + struct.pack("<HHHI B", local[0], local[1], local[2], 0, 0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--romfs", type=Path, required=True, help="game/romfs directory with romfs.bin and index.json")
    ap.add_argument("--xlate", type=Path, required=True, help="host totk_xlate executable")
    ap.add_argument("--xlate-id", type=Path, help="totk_xlate.id file (default <xlate>.id)")
    ap.add_argument("--out", type=Path, required=True, help="output shader-cache directory")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--softfloat64", action="store_true", help="translate with softfloat64=true (mobile GPUs without shaderFloat64)")
    ap.add_argument("--subgroup", type=int, default=32, help="subgroup size hint (default 32)")
    ap.add_argument("--sbuf-align", type=int, default=0, help="SSBO offset alignment hint (default 0)")
    args = ap.parse_args()

    xlate_id_path = args.xlate_id or args.xlate.with_suffix(".id")
    xlate_hex = xlate_id_path.read_text(encoding="ascii").strip()
    xlate_id = bytes.fromhex(xlate_hex)
    if args.softfloat64 or args.sbuf_align or args.subgroup != 32:
        f64 = 0 if args.softfloat64 else 1
        note = f"TKHO f64={f64} sbuf={args.sbuf_align} sg={args.subgroup},{args.subgroup},{args.subgroup}"
        xlate_id = hashlib.sha256(xlate_id + note.encode("ascii")).digest()

    programs = collect_shaders(args.romfs.resolve())
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "totk_xlate.id").write_text(xlate_hex + "\n", encoding="ascii")

    items = list(programs.items())
    q_in: queue.Queue = queue.Queue()
    for idx, item in enumerate(items):
        q_in.put((idx, item))

    results = {}
    lock = threading.Lock()
    done = [0]
    t0 = time.monotonic()

    def worker(wid: int) -> None:
        with tempfile.TemporaryDirectory(prefix=f"shx_{wid}_") as tmp_s:
            tmp = Path(tmp_s)
            proc = subprocess.Popen(
                [str(args.xlate), "--serve"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
            assert proc.stdin and proc.stdout
            try:
                while True:
                    try:
                        idx, (chash, (st, ctrl, code, c1, local)) = q_in.get_nowait()
                    except queue.Empty:
                        break
                    skip = 0 if st == 5 else CODE_SKIP
                    code_file = tmp / f"{idx}.bin"
                    code_file.write_bytes(code[skip:])
                    key_hex = f"j{idx}"
                    job = {
                        "key": key_hex,
                        "stage": STAGE_NAMES.get(st, "vs"),
                        "debug": False,
                        "code": str(code_file),
                        "c1": c1.hex(),
                    }
                    if st == 5:
                        job["local"] = local
                    if st == 4 and (ctrl[0x718] & 1):
                        job["early_fragment_tests"] = True
                    if args.softfloat64:
                        job["softfloat64"] = True
                    if args.sbuf_align:
                        job["sbuf_align"] = args.sbuf_align
                    if args.subgroup != 32:
                        job["subgroup"] = args.subgroup
                    req = json.dumps({"job": job, "out": str(tmp)}, separators=(",", ":"))
                    proc.stdin.write(req + "\n")
                    proc.stdin.flush()
                    reply = proc.stdout.readline().strip()
                    code_file.unlink(missing_ok=True)
                    spv_p, res_p = tmp / f"{key_hex}.spv", tmp / f"{key_hex}.res.json"
                    if reply.startswith("ok ") and spv_p.is_file() and res_p.is_file():
                        spv = spv_p.read_bytes()
                        res = res_p.read_bytes()
                        spv_p.unlink(missing_ok=True)
                        res_p.unlink(missing_ok=True)
                        with lock:
                            results[chash] = (st, ctrl, code, c1, local, spv, res)
                    else:
                        spv_p.unlink(missing_ok=True)
                        res_p.unlink(missing_ok=True)
                    with lock:
                        done[0] += 1
                        if done[0] % 2000 == 0:
                            print(f"  translated {done[0]}/{len(items)} ({len(results)} ok, {time.monotonic() - t0:.1f}s)", flush=True)
            finally:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()

    n_workers = max(1, min(args.jobs, len(items) or 1))
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_workers)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    # Build TKSPACK1 entries (sorted by (kind, name)) and shader-prepared.bin (TOTKSPRP)
    entries: dict[tuple[int, bytes], bytes] = {}
    prp_rows = []
    seen_iid = set()
    for chash, (st, ctrl, code, c1, local, spv, res) in results.items():
        try:
            rj = json.loads(res.decode("utf-8"))
        except Exception:
            continue
        slots = 0
        for field in ("tex_queried", "img_queried"):
            for v in rj.get(field, ()):
                if 0 <= int(v) < 32:
                    slots |= 1 << int(v)
        in_mask, out_mask = spirv_io_masks(spv)
        attrs = in_mask if st == 0 else 0
        fouts = (out_mask & 0xFF) if st == 4 else 0

        use_name = hashlib.sha256(b"TKSU" + xlate_id + chash).digest()
        use_blob = struct.pack("<5I", USE_MAGIC, USE_VERSION, slots, attrs, fouts)
        entries[(PACK_USE, use_name)] = use_blob

        ans_bytes = pack_answers(local)
        iid = hashlib.sha256(b"TKSI" + struct.pack("<I", IN_VERSION) + chash + ans_bytes).digest()
        key = hashlib.sha256(b"TKSK" + struct.pack("<I", KEY_VERSION) + xlate_id + iid).digest()

        entries[(PACK_SPV, key)] = spv
        entries[(PACK_RES, key)] = res
        # GfxShaderAnswers is 152 bytes in C (aligned to 4 for shared_bytes)
        c_ans = (b"\x00" * 136) + struct.pack("<HHH2xIB3x", local[0], local[1], local[2], 0, 0)
        in_hdr = struct.pack("<6I", IN_MAGIC, IN_VERSION, st, len(code), len(c1), len(c_ans))
        entries[(PACK_IN, iid)] = in_hdr + c_ans + ctrl + code + c1

        if iid not in seen_iid:
            seen_iid.add(iid)
            prp_rows.append(struct.pack("<BB2x", st if st < 6 else 0, 2) + iid)

    sorted_items = sorted(entries.items(), key=lambda kv: (kv[0][0], kv[0][1]))
    pack_path = args.out / "shader-cache.pack"
    header_sz = 16 + 48 * len(sorted_items)
    off = header_sz
    index_bytes = bytearray()
    for (kind, name), data in sorted_items:
        index_bytes += struct.pack("<32sIIQ", name, kind, len(data), off)
        off += len(data)

    with open(pack_path, "wb") as f:
        f.write(b"TKSPACK1" + struct.pack("<II", len(sorted_items), 0))
        f.write(index_bytes)
        for _, data in sorted_items:
            f.write(data)

    prp_path = args.out / "shader-prepared.bin"
    prp_hdr = struct.pack("<8sII", b"TOTKSPRP", PRP_VERSION, PRP_REC)
    prp_path.write_bytes(prp_hdr + b"".join(prp_rows))
    print(f"wrote {pack_path} ({len(sorted_items)} entries, {pack_path.stat().st_size / 2**20:.1f} MiB) "
          f"and {prp_path} ({len(prp_rows)} variants) in {time.monotonic() - t0:.1f}s")


if __name__ == "__main__":
    main()
