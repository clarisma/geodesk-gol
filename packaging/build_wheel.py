#!/usr/bin/env python3
"""
Build the geodesk-gol Python wheel from an already-built gol executable.

The wheel contains nothing but the executable (in the wheel's scripts
directory, so pip installs it straight onto PATH) plus metadata. No build
backend and no recompilation: the wheel ships the same binary as the zip.

Steps:
  1. Pack the binary into a wheel (standard library only)
  2. Linux: verify the manylinux tag with auditwheel (fails if gol needs a
     newer glibc or CPU features than the tag allows). libssl/libcrypto
     stay system dependencies; nothing gets bundled into the wheel.
  3. Install the wheel into a temporary venv and run `gol --version`

Usage:
    python packaging/build_wheel.py --binary build/gol --version 2.5.5 \\
        --platform linux --out dist/wheel

--platform is one of the release platform names (linux, linux-arm, macos,
win), or pass an explicit wheel platform tag with --tag (on Linux, a
manylinux_X_Y_<arch> tag is checked with auditwheel). Step 2 needs
auditwheel (pip install auditwheel; uses patchelf).
"""

import argparse
import base64
import hashlib
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

NAME = "geodesk-gol"
DIST = "geodesk_gol"          # normalized name used in file names

# Platform tags must match how the binary is built (see release.yml):
#   Linux: built in manylinux_2_34 containers (glibc 2.34), linked against
#          the system's OpenSSL 3 (libssl.so.3 is a runtime dependency)
#   macOS: arm64, MACOSX_DEPLOYMENT_TARGET=11.0, static OpenSSL
PLATFORM_TAGS = {
    "linux":     "manylinux_2_34_x86_64",
    "linux-arm": "manylinux_2_34_aarch64",
    "macos":     "macosx_11_0_arm64",
    "win":       "win_amd64",
}

# Linked dynamically on purpose (system OpenSSL 3.x), never bundled
SYSTEM_LIBS = ["libssl.so.3", "libcrypto.so.3"]

ROOT = Path(__file__).resolve().parent.parent

# Fixed timestamp so the same binary always gives the same wheel
ZIP_DATE = (2020, 1, 1, 0, 0, 0)


# ---------------------------------------------------------------- packing

def metadata(version: str) -> str:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    return "\n".join([
        "Metadata-Version: 2.4",
        f"Name: {NAME}",
        f"Version: {version}",
        "Summary: Geo-Object Librarian: build, query and manage GeoDesk "
        "libraries of OpenStreetMap data",
        "Home-page: https://www.geodesk.com",
        "Project-URL: Documentation, https://docs.geodesk.com/gol",
        "Project-URL: Source, https://github.com/clarisma/geodesk-gol",
        "Author: Clarisma / GeoDesk",
        "License-Expression: AGPL-3.0-only",
        "License-File: LICENSE",
        "License-File: NOTICE",
        "Keywords: openstreetmap,osm,gis,geodesk,goql",
        "Classifier: Environment :: Console",
        "Classifier: Programming Language :: C++",
        "Classifier: Topic :: Scientific/Engineering :: GIS",
        "Requires-Python: >=3.8",
        "Description-Content-Type: text/markdown",
        "",
        readme,
    ])


def wheel_file(tag: str) -> str:
    return "\n".join([
        "Wheel-Version: 1.0",
        "Generator: geodesk-gol build_wheel.py",
        "Root-Is-Purelib: false",
        f"Tag: py3-none-{tag}",
        "",
    ])


def record_line(path: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
    return f"{path},sha256={digest.rstrip(b'=').decode()},{len(data)}"


def pack(binary: Path, version: str, tag: str, out: Path) -> Path:
    exe_name = "gol.exe" if tag.startswith("win") else "gol"
    data_dir = f"{DIST}-{version}.data"
    info_dir = f"{DIST}-{version}.dist-info"

    files = [
        (f"{data_dir}/scripts/{exe_name}", binary.read_bytes(), 0o755),
        (f"{info_dir}/licenses/LICENSE",
            (ROOT / "LICENSE").read_bytes(), 0o644),
        (f"{info_dir}/licenses/NOTICE",
            (ROOT / "NOTICE").read_bytes(), 0o644),
        (f"{info_dir}/METADATA", metadata(version).encode(), 0o644),
        (f"{info_dir}/WHEEL", wheel_file(tag).encode(), 0o644),
    ]
    record_path = f"{info_dir}/RECORD"
    record = "\n".join(
        [record_line(p, d) for p, d, _ in files] + [f"{record_path},,", ""])
    files.append((record_path, record.encode(), 0o644))

    out.mkdir(parents=True, exist_ok=True)
    wheel_path = out / f"{DIST}-{version}-py3-none-{tag}.whl"
    with zipfile.ZipFile(wheel_path, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data, mode in files:
            info = zipfile.ZipInfo(path, ZIP_DATE)
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return wheel_path


# ------------------------------------------------------------ verification

def run(cmd, **kwargs):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, check=True, **kwargs)


def x86_isa_needed(binary: Path) -> str:
    """The binary's 'x86 ISA needed' ELF note (as shown by readelf)"""
    notes = subprocess.run(["readelf", "-n", str(binary)], check=True,
                           capture_output=True, text=True).stdout
    m = re.search(r"x86 ISA needed:\s*(.+)", notes)
    return m.group(1).strip() if m else ""


def check_x86_isa(binary: Path):
    """
    Replaces auditwheel's ISA check for x86-64 executables (see below).
    Still catches binaries that need x86-64-v3/v4 (AVX2 etc.) -- e.g. gol
    2.5.4, built with a toolchain that targeted x86-64-v3.
    """
    needed = x86_isa_needed(binary)
    print(f"x86 ISA needed: {needed or '(no note)'}")
    if re.search(r"x86-64-v[34]", needed):
        sys.exit(f"{binary} requires {needed}; must run on any x86-64 CPU "
                 "(build with -march=x86-64)")


def check_manylinux(raw_wheel: Path, binary: Path, tag: str,
                    out: Path) -> Path:
    """
    Let auditwheel confirm the binary really qualifies for the manylinux
    tag (PyPI doesn't check). The wheel is packed as linux_<arch> first,
    so it only gets the manylinux tag once auditwheel has approved it.
    """
    cmd = [sys.executable, "-m", "auditwheel", "repair", str(raw_wheel),
           "--plat", tag, "-w", str(out)]
    for lib in SYSTEM_LIBS:
        cmd += ["--exclude", lib]
    if tag.endswith("_x86_64"):
        # auditwheel reads the CPU level an executable needs from its
        # "x86 ISA needed" ELF note. Compiled code doesn't set that note;
        # it comes from the C runtime's startup file (crt1.o), and in the
        # manylinux_2_34 image (AlmaLinux 9), crt1.o is tagged x86-64-v2.
        # So every executable built there is reported as needing v2,
        # whatever its code does (pypa/manylinux#1725). The real guarantee
        # is the -march=x86-64 in release.yml; check_x86_isa() keeps
        # guarding against v3/v4.
        cmd += ["--disable-isa-ext-check"]
        check_x86_isa(binary)
    run(cmd)
    # If the binary also qualifies for older manylinux versions, auditwheel
    # writes a compressed tag set, e.g. ...-manylinux_2_28_x86_64.manylinux_2_34_x86_64.whl
    wheels = [w for w in out.glob(f"{DIST}-*.whl")
              if tag in w.stem.rsplit("-", 1)[-1].split(".")]
    if len(wheels) != 1:
        sys.exit(f"Expected one {tag} wheel in {out}, found {wheels}")
    return wheels[0]


def smoke_test(wheel: Path, version: str):
    """Install the wheel into a fresh venv and run gol --version"""
    with tempfile.TemporaryDirectory() as tmp:
        venv = Path(tmp) / "venv"
        run([sys.executable, "-m", "venv", str(venv)])
        bindir = venv / ("Scripts" if sys.platform == "win32" else "bin")
        python = bindir / ("python.exe" if sys.platform == "win32" else "python")
        run([python, "-m", "pip", "install", "--quiet", "--no-index",
             "--no-deps", str(wheel)])
        gol = bindir / ("gol.exe" if sys.platform == "win32" else "gol")
        result = run([gol, "--version"], capture_output=True, text=True)
        output = (result.stdout + result.stderr).strip()
        print(output)
        if version not in output:
            sys.exit(f"Installed gol reports '{output}', expected {version}")


# -------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--binary", required=True, type=Path)
    ap.add_argument("--version", required=True)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--platform", choices=sorted(PLATFORM_TAGS))
    group.add_argument("--tag", help="explicit wheel platform tag")
    ap.add_argument("--out", default="dist/wheel", type=Path)
    ap.add_argument("--no-check", action="store_true",
        help="only pack the wheel; skip the auditwheel check and smoke test")
    args = ap.parse_args()

    if not args.binary.is_file():
        sys.exit(f"Binary not found: {args.binary}")
    tag = args.tag or PLATFORM_TAGS[args.platform]
    args.out.mkdir(parents=True, exist_ok=True)

    if tag.startswith("manylinux_") and not args.no_check:
        with tempfile.TemporaryDirectory() as tmp:
            raw = pack(args.binary, args.version,
                       f"linux_{platform.machine()}", Path(tmp))
            wheel = check_manylinux(raw, args.binary, tag, args.out)
    else:
        wheel = pack(args.binary, args.version, tag, args.out)

    if not args.no_check:
        smoke_test(wheel, args.version)
    print(f"Wheel: {wheel}")


if __name__ == "__main__":
    main()
