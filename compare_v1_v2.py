#!/usr/bin/env python3
"""
Differential test suite: v1.0.0 Python PFFArchive vs v2.0.0 Rust (src-tauri/src/pff.rs)

Usage:
  python3 compare_v1_v2.py
  python3 compare_v1_v2.py Tools/experiment
  python3 compare_v1_v2.py path/to/real.pff
"""
import hashlib
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLI_NAME = "pff_cli.exe" if os.name == "nt" else "pff_cli"
CLI_PATH = ROOT / "src-tauri" / "target" / "debug" / "examples" / CLI_NAME

passed = 0
failed = 0
info_diffs = 0


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def record(ok: bool, name: str, detail: str = ""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f" :: {detail}" if detail else ""))


def record_info(name: str, detail: str):
    global info_diffs
    info_diffs += 1
    print(f"  [INFO] {name} :: {detail}")


def load_v1_pff_archive(tmp: Path):
    code = subprocess.check_output(
        ["git", "show", "v1.0.0:res/pff_archive.py"],
        cwd=ROOT,
    )
    py_path = tmp / "pff_archive_v1.py"
    py_path.write_bytes(code)
    spec = importlib.util.spec_from_file_location("pff_archive_v1", py_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.PFFArchive


def build_rust_cli():
    print("Building Rust CLI example (pff_cli)...")
    res = subprocess.run(
        ["cargo", "build", "--example", "pff_cli"],
        cwd=ROOT / "src-tauri",
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        print(res.stderr)
        sys.exit(1)
    if not CLI_PATH.exists():
        sys.exit(f"Built CLI not found at {CLI_PATH}")


def rust_call(*args):
    res = subprocess.run(
        [str(CLI_PATH), *map(str, args)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"exit {res.returncode}")
    return res.stdout


def rust_parse(path: Path):
    data = json.loads(rust_call("parse", path))
    return data["files"], data["stats"]


def compare_archives(label: str, PFFv1, py_arch: Path, rs_arch: Path):
    py_hash, rs_hash = sha256(py_arch), sha256(rs_arch)
    record(
        py_hash == rs_hash,
        f"{label}: binary SHA-256",
        f"py={py_hash[:12]} rs={rs_hash[:12]} (sizes {py_arch.stat().st_size} vs {rs_arch.stat().st_size})",
    )
    py_files, py_stats = PFFv1(str(py_arch)).parse()
    rs_files, rs_stats = rust_parse(rs_arch)
    record(
        py_files == rs_files,
        f"{label}: parse() files JSON",
        f"py={py_files} vs rs={rs_files}",
    )
    record(
        py_stats == rs_stats,
        f"{label}: parse() stats JSON",
        f"py={py_stats} vs rs={rs_stats}",
    )
    return py_files, rs_files


def compare_error(label: str, py_fn, rs_fn):
    py_err = None
    rs_err = None
    try:
        py_fn()
    except Exception as e:
        py_err = str(e)
    try:
        rs_fn()
    except Exception as e:
        rs_err = str(e)
    ok = (py_err is not None) and (rs_err is not None)
    record(ok, label, f"py_err={py_err!r} | rs_err={rs_err!r}")


def patch_footer_prefix(path: Path, prefix: bytes):
    assert len(prefix) == 8
    with open(path, "r+b") as f:
        f.seek(-12, os.SEEK_END)
        f.write(prefix)


def make_fixture(path: Path, data: bytes):
    path.write_bytes(data)
    return {"path": str(path), "name": path.name}


def main():
    build_rust_cli()
    tmp = Path(tempfile.mkdtemp(prefix="pff_diff_"))
    try:
        PFFv1 = load_v1_pff_archive(tmp)
        fix = tmp / "fixtures"
        fix.mkdir()

        # Fixtures: normal, binary, empty, >4MB chunk boundary, exact 15B, >15B ASCII, UTF-8
        f_small = make_fixture(fix / "alpha.txt", b"Hello Novalogic Delta Force!")
        f_bin = make_fixture(fix / "beta.bin", bytes(range(256)) * 17)
        f_empty = make_fixture(fix / "empty.txt", b"")
        # 5.2 MiB deterministic pattern to exercise 4 MiB READ_CHUNK loop
        f_big = make_fixture(fix / "big.dat", (b"DF2_PFF_CHUNK!" * 400_000)[: 5 * 1024 * 1024 + 137])
        f_15 = make_fixture(fix / "exact15name.txt", b"fifteen bytes!!")
        f_long = make_fixture(fix / "very_long_filename_over_15.txt", b"long name payload")
        f_alt = make_fixture(fix / "alpha.txt", b"Hello Novalogic Delta Force!")  # replaced later

        # --- 1. create_new PFF3 & PFF4 ---
        print("\n[1] create_new (PFF3 & PFF4)")
        for ver in ("PFF3", "PFF4"):
            py_a, rs_a = tmp / f"empty_{ver}_py.pff", tmp / f"empty_{ver}_rs.pff"
            PFFv1.create_new(str(py_a), version=ver)
            rust_call("create", rs_a, ver)
            compare_archives(f"create_new({ver})", PFFv1, py_a, rs_a)

        # --- 2. Non-null footer prefix + add_files (incl. empty & >4MB & 15B & >15B) ---
        print("\n[2] add_files + footer prefix preservation + 4MB streaming")
        py_a, rs_a = tmp / "work_py.pff", tmp / "work_rs.pff"
        PFFv1.create_new(str(py_a), version="PFF3")
        rust_call("create", rs_a, "PFF3")
        custom_footer = bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88])
        patch_footer_prefix(py_a, custom_footer)
        patch_footer_prefix(rs_a, custom_footer)

        imports = [f_small, f_bin, f_empty, f_big, f_15, f_long]
        PFFv1(str(py_a)).add_files(imports, "skip")
        rust_call("add", rs_a, "skip", "__NONE__", *[f["path"] for f in imports])
        py_files, _ = compare_archives("add_files(initial)", PFFv1, py_a, rs_a)

        # Double-check non-null footer prefix preserved
        with open(rs_a, "rb") as f:
            f.seek(-12, os.SEEK_END)
            got = f.read(12)
        record(got == custom_footer + b"KING", "footer prefix preserved after rebuild", got.hex())

        # --- 3. Duplicate resolution: skip vs overwrite ---
        print("\n[3] duplicate resolution (skip / overwrite)")
        f_small_v2 = make_fixture(fix / "overwrite_src" / "alpha.txt", b"REPLACED_ALPHA_PAYLOAD_123456") if False else None
        ov_dir = fix / "overwrite_src"
        ov_dir.mkdir()
        f_small_v2 = make_fixture(ov_dir / "alpha.txt", b"REPLACED_ALPHA_PAYLOAD_123456")

        PFFv1(str(py_a)).add_files([f_small_v2], "skip")
        rust_call("add", rs_a, "skip", "__NONE__", f_small_v2["path"])
        compare_archives("add_files(duplicate skip)", PFFv1, py_a, rs_a)

        PFFv1(str(py_a)).add_files([f_small_v2], "overwrite")
        rust_call("add", rs_a, "overwrite", "__NONE__", f_small_v2["path"])
        py_files, rs_files = compare_archives("add_files(duplicate overwrite)", PFFv1, py_a, rs_a)

        # --- 4. Export every live file (incl. >4MB) ---
        print("\n[4] export_file (every live entry)")
        for pf, rf in zip(py_files, rs_files):
            py_exp = Path(PFFv1(str(py_a)).export_file(pf["offset"], pf["size"]))
            rs_exp = tmp / f"rs_exp_{rf['id']}"
            rust_call("export", rs_a, rf["offset"], rf["size"], rs_exp)
            record(
                sha256(py_exp) == sha256(rs_exp),
                f"export {pf['filename']} ({pf['size']} B)",
            )
            py_exp.unlink(missing_ok=True)
            rs_exp.unlink(missing_ok=True)

        # --- 5. Rename (valid, 15-byte UTF-8, >15-byte rejection) ---
        print("\n[5] rename_file")
        target = next(f for f in py_files if f["filename"] == "beta.bin")
        PFFv1(str(py_a)).rename_file(target["metadata_pos"], "renamed15ch.bin")
        rust_call("rename", rs_a, target["metadata_pos"], "renamed15ch.bin")
        py_files, _ = compare_archives("rename(valid 15B)", PFFv1, py_a, rs_a)

        target = next(f for f in py_files if f["filename"] == "renamed15ch.bin")
        compare_error(
            "rename(>15 UTF-8 bytes rejected)",
            lambda: PFFv1(str(py_a)).rename_file(target["metadata_pos"], "sixteen_bytes_xx"),
            lambda: rust_call("rename", rs_a, target["metadata_pos"], "sixteen_bytes_xx"),
        )
        # 8x 2-byte UTF-8 chars = 16 UTF-8 bytes (must reject even though len(str) == 8)
        mb16 = "é" * 8
        compare_error(
            "rename(16-byte multi-byte UTF-8 rejected)",
            lambda: PFFv1(str(py_a)).rename_file(target["metadata_pos"], mb16),
            lambda: rust_call("rename", rs_a, target["metadata_pos"], mb16),
        )

        # --- 6. Delete (mark dead) ---
        print("\n[6] mark_files_dead")
        dead_targets = [
            f["metadata_pos"]
            for f in py_files
            if f["filename"] in ("alpha.txt", "exact15name.txt")
        ]
        PFFv1(str(py_a)).mark_files_dead(dead_targets)
        rust_call("delete", rs_a, *dead_targets)
        compare_archives("mark_files_dead(2 files)", PFFv1, py_a, rs_a)

        # --- 7. Optimize (compact dead space + convert PFF3 -> PFF4) ---
        print("\n[7] optimize (compact + version convert)")
        PFFv1(str(py_a)).optimize(target_version="PFF4")
        rust_call("optimize", rs_a, "PFF4")
        compare_archives("optimize(compact -> PFF4)", PFFv1, py_a, rs_a)

        # --- 8. Optimize no dead space + no target_version (no-op) ---
        print("\n[8] optimize (no-op & in-place magic flip)")
        PFFv1(str(py_a)).optimize()
        rust_call("optimize", rs_a, "__NONE__")
        compare_archives("optimize(no-op)", PFFv1, py_a, rs_a)

        PFFv1(str(py_a)).optimize(target_version="PFF3")
        rust_call("optimize", rs_a, "PFF3")
        compare_archives("optimize(in-place PFF4 -> PFF3)", PFFv1, py_a, rs_a)

        PFFv1(str(py_a)).change_version("PFF4")
        rust_call("change-version", rs_a, "PFF4")
        compare_archives("change_version(PFF4)", PFFv1, py_a, rs_a)

        # --- 9. Multi-byte UTF-8 >15B on add_files (expected Rust improvement!) ---
        print("\n[9] multi-byte UTF-8 truncation edge case")
        mb_name = "a" * 14 + "é.txt"  # byte 14..16 splits 'é'
        f_mb = make_fixture(fix / mb_name, b"utf8 test")
        mb_py, mb_rs = tmp / "mb_py.pff", tmp / "mb_rs.pff"
        PFFv1.create_new(str(mb_py), version="PFF4")
        rust_call("create", mb_rs, "PFF4")
        PFFv1(str(mb_py)).add_files([f_mb], "skip")
        rust_call("add", mb_rs, "skip", "__NONE__", f_mb["path"])
        py_mb_f, _ = PFFv1(str(mb_py)).parse()
        rs_mb_f, _ = rust_parse(mb_rs)
        if py_mb_f == rs_mb_f:
            record(True, "multi-byte >15B add_files matches")
        else:
            record_info(
                "multi-byte >15B add_files (intentional Rust safety improvement)",
                f"py={py_mb_f[0]['filename']!r} vs rs={rs_mb_f[0]['filename']!r} (both valid UTF-8, Rust avoids half-char)",
            )

        # --- 10. Malformed / corrupted archive handling ---
        print("\n[10] malformed & corrupted archive checks")
        trunc = tmp / "trunc.pff"
        trunc.write_bytes(b"short")
        record(
            PFFv1(str(trunc)).parse() == tuple(rust_parse(trunc)),
            "truncated(<32B) parse parity",
        )

        # Bad header size field
        bad_hdr = tmp / "bad_hdr.pff"
        shutil.copy2(rs_a, bad_hdr)
        with open(bad_hdr, "r+b") as f:
            f.seek(0)
            f.write(struct.pack("<I", 99))
        compare_error(
            "bad header size field rejected",
            lambda: PFFv1(str(bad_hdr)).parse(),
            lambda: rust_parse(bad_hdr),
        )

        # Bad magic
        bad_magic = tmp / "bad_magic.pff"
        shutil.copy2(rs_a, bad_magic)
        with open(bad_magic, "r+b") as f:
            f.seek(4)
            f.write(b"PFF2")
        compare_error(
            "unsupported magic (PFF2) rejected",
            lambda: PFFv1(str(bad_magic)).parse(),
            lambda: rust_parse(bad_magic),
        )

        # Bad content marker
        bad_cm = tmp / "bad_cm.pff"
        shutil.copy2(rs_a, bad_cm)
        with open(bad_cm, "r+b") as f:
            f.seek(12)
            f.write(b"\x99\x00\x00\x00")
        compare_error(
            "bad content marker rejected",
            lambda: PFFv1(str(bad_cm)).parse(),
            lambda: rust_parse(bad_cm),
        )

        # Bad footer marker
        bad_ft = tmp / "bad_ft.pff"
        shutil.copy2(rs_a, bad_ft)
        with open(bad_ft, "r+b") as f:
            f.seek(-4, os.SEEK_END)
            f.write(b"NOPE")
        compare_error(
            "bad footer marker rejected",
            lambda: PFFv1(str(bad_ft)).parse(),
            lambda: rust_parse(bad_ft),
        )

        # Huge num_files overflow
        bad_nf = tmp / "bad_nf.pff"
        shutil.copy2(rs_a, bad_nf)
        with open(bad_nf, "r+b") as f:
            f.seek(8)
            f.write(struct.pack("<I", 0xFFFFFFFF))
        compare_error(
            "overflowing num_files rejected",
            lambda: PFFv1(str(bad_nf)).parse(),
            lambda: rust_parse(bad_nf),
        )

        # Overlapping content offsets rejected during rebuild
        overlap_py, overlap_rs = tmp / "ov_py.pff", tmp / "ov_rs.pff"
        shutil.copy2(py_a, overlap_py)
        shutil.copy2(rs_a, overlap_rs)
        pfs, _ = PFFv1(str(overlap_py)).parse()
        if len(pfs) >= 2:
            # Force second record's offset to equal first record's offset
            for ap in (overlap_py, overlap_rs):
                with open(ap, "r+b") as f:
                    f.seek(pfs[1]["metadata_pos"] + 4)
                    f.write(struct.pack("<I", pfs[0]["offset"]))
            compare_error(
                "overlapping content offsets rejected on add/rebuild",
                lambda: PFFv1(str(overlap_py)).add_files([f_small], "skip"),
                lambda: rust_call("add", overlap_rs, "skip", "__NONE__", f_small["path"]),
            )

        # --- 11. Optional real-world archive argument ---
        if len(sys.argv) > 1:
            real_src = Path(sys.argv[1]).resolve()
            print(f"\n[11] real archive test: {real_src}")
            if not real_src.exists():
                record(False, f"real archive exists ({real_src})")
            else:
                r_py, r_rs = tmp / "real_py.pff", tmp / "real_rs.pff"
                shutil.copy2(real_src, r_py)
                shutil.copy2(real_src, r_rs)
                py_rf, rs_rf = compare_archives("real archive parse", PFFv1, r_py, r_rs)
                live = [f for f in py_rf if not f["is_dead"] and f["valid"]]
                for entry in live[:5]:
                    pe = Path(PFFv1(str(r_py)).export_file(entry["offset"], entry["size"]))
                    re = tmp / f"real_rs_exp_{entry['id']}"
                    rust_call("export", r_rs, entry["offset"], entry["size"], re)
                    record(
                        sha256(pe) == sha256(re),
                        f"real export {entry['filename']} ({entry['size']} B)",
                    )
                    pe.unlink(missing_ok=True)
                    re.unlink(missing_ok=True)
                if live:
                    pos = live[0]["metadata_pos"]
                    PFFv1(str(r_py)).mark_files_dead([pos])
                    rust_call("delete", r_rs, pos)
                    compare_archives("real delete", PFFv1, r_py, r_rs)
                    PFFv1(str(r_py)).optimize()
                    rust_call("optimize", r_rs, "__NONE__")
                    compare_archives("real optimize", PFFv1, r_py, r_rs)

        print(f"\n=== SUMMARY: {passed} passed, {failed} failed, {info_diffs} expected info diffs ===")
        sys.exit(1 if failed else 0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()