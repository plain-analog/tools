#!/usr/bin/env python3
"""Compile, stage, license-bundle, and smoke-test ngspice OSDI compact models.

Builds the 4 IHP SG13G2 open Verilog-A compact model plugins (psp103.osdi,
psp103_nqs.osdi, r3_cmc.osdi, mosvar.osdi) from pinned IHP-Open-PDK sources
using OpenVAF-Reloaded (-D__NGSPICE__ --target_cpu generic), packages them
into ngspice-osdi-v<ver>-<platform>.tar.gz with LICENSES-OSDI.txt and
OSDI-META.json, and verifies real ngspice-47 dlopen + 4-device DC simulation.

Uses Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

OSDI_MODELS: Tuple[Tuple[str, str, str], ...] = (
    ("psp103.osdi", "psp103", "psp103.va"),
    ("psp103_nqs.osdi", "psp103", "psp103_nqs.va"),
    ("r3_cmc.osdi", "r3_cmc", "r3_cmc.va"),
    ("mosvar.osdi", "mosvar", "mosvar.va"),
)

LICENSES_OSDI_TEXT = """\
# PlainAnalog ngspice OSDI Compact Model Plugins — Third-Party Licenses

This archive contains compiled OSDI 0.4 shared libraries (`psp103.osdi`,
`psp103_nqs.osdi`, `r3_cmc.osdi`, `mosvar.osdi`) built from publicly
redistributable Verilog-A compact model sources in IHP-GmbH/IHP-Open-PDK
({ihp_tag}, `ihp-sg13g2/libs.tech/verilog-a/`) using OpenVAF-Reloaded
({openvaf_tag}) with `-D__NGSPICE__ --target_cpu generic`.

Upstream Source Tarball: {source_url}
Upstream Source SHA-256: {source_sha256}

Each compact model retains its respective upstream copyright and license terms:

================================================================================
1. PSP103 & PSP103_NQS (`psp103.osdi`, `psp103_nqs.osdi`)
   Version: 103.8.2 (PSP), 200.6.2 (JUNCAP), June 2022
   License: Silicon Integration Initiative (Si2) Compact Model Coalition
            In-Code Statement
================================================================================

  Software is distributed as is, completely without warranty or service support.
  The Commissariat a l'energie atomique et aux energies alternatives (CEA), NXP
  Semiconductors, and Delft University of Technology, along with their employees
  are not liable for the condition or performance of the software.

  NXP Semiconductors, Delft University of Technology, and CEA own the copyright
  and grant users a perpetual, irrevocable, worldwide, non-exclusive,
  royalty-free license with respect to the software as set forth below.

  NXP Semiconductors, Delft University of Technology, and CEA hereby disclaim
  all implied warranties.

  NXP Semiconductors, Delft University of Technology, and CEA grant the users
  the right to modify, copy, and redistribute the software and documentation,
  both within the user's organization and externally, subject to the following
  restrictions:

    1. The users agree not to charge for the NXP Semiconductors, Delft
       University of Technology, and CEA-developed code itself but may charge
       for additions, extensions, or support.

    2. In any product based on the software, the users agree to acknowledge NXP
       Semiconductors, Delft University of Technology, and CEA that developed
       the software. This acknowledgement shall appear in the product
       documentation.

    3. Redistributions to others of source code and documentation must retain
       the copyright notice, disclaimer, and list of conditions.

    4. Redistributions to others in binary form must reproduce the copyright
       notice, disclaimer, and list of conditions in the documentation and/or
       other materials provided with the distribution.

================================================================================
2. R3_CMC (`r3_cmc.osdi`)
   Version: 1.1.2 (Si2 CMC Public Release) + IHP Open PDK Authors updates
   License: Apache License 2.0 (IHP modifications) & Educational Community
            License, Version 2.0 (ECL-2.0, Si2 CMC Original)
================================================================================

  Copyright 2025 IHP Open PDK Authors
  Licensed under the Apache License, Version 2.0 (the "License");
  you may not use this file except in compliance with the License.
  You may obtain a copy of the License at
      https://www.apache.org/licenses/LICENSE-2.0

  This file incorporates code from the original R3_CMC model:
  Copyright (c) 2023 Silicon Integration Initiative, Inc.
  Licensed under Educational Community License, Version 2.0 (the "License");
  you may not use this file except in compliance with the License.
  You may obtain a copy of the License at
      https://opensource.org/licenses/ECL-2.0

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
  WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

================================================================================
3. MOSVAR (`mosvar.osdi`)
   Version: 1.3.0, July 2015
   License: Silicon Integration Initiative (Si2) / ASU / Freescale In-Code
            Statement
================================================================================

  (c) Copyright 2008, All Rights Reserved, Arizona State University and
      Freescale Semiconductor
  (c) Copyright 2015, All Rights Reserved, Silicon Integration Initiative, Inc.

  Software is distributed as is, completely without expressed or implied
  warranty or service support. ASU, Si2, their members and employees are not
  liable for the condition or performance of the software.

  ASU and Si2 own the copyright and grants users a perpetual, irrevocable,
  worldwide, non-exclusive, royalty-free license with respect to the software
  as set forth below.

  ASU and Si2 hereby disclaims all implied warranties.

  ASU and Si2 grant the users the right to modify, copy, and redistribute the
  software and documentation, both within the user's organization and
  externally, subject to the following restrictions:

    1. The users agree not to charge for the code itself but may charge for
       additions, extensions, or support.

    2. In any product based on the software, the users agree to acknowledge
       developers of the software. This acknowledgment shall appear in the
       product documentation.

    3. The users agree to obey all government restrictions governing
       redistribution or export of the software.

    4. The users agree to reproduce any copyright notice which appears on the
       software and documentation on any copy or modification of such made
       available to others.
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def check_shared_deps(osdi_path: Path, platform_name: str) -> List[str]:
    """Verify compiled .osdi links only against system libraries (no Homebrew/LLVM deps)."""
    deps: List[str] = []
    if platform_name.startswith("linux-"):
        proc = subprocess.run(["ldd", str(osdi_path)], capture_output=True, text=True)
        out = proc.stdout + "\n" + proc.stderr
        for ln in out.splitlines():
            s = ln.strip()
            if not s or "statically linked" in s:
                continue
            deps.append(s)
            if "not found" in s.lower() or "llvm" in s.lower():
                raise RuntimeError(f"Unexpected shared dependency in {osdi_path.name}: {s}")
    elif platform_name.startswith("macos-"):
        proc = subprocess.run(["otool", "-L", str(osdi_path)], capture_output=True, text=True, check=True)
        for ln in proc.stdout.splitlines()[1:]:
            s = ln.strip()
            if not s:
                continue
            lib_path = s.split(" (", 1)[0].strip()
            deps.append(lib_path)
            if lib_path.startswith(("/opt/homebrew/", "/usr/local/")) or "llvm" in lib_path.lower():
                raise RuntimeError(f"Non-system shared dependency in {osdi_path.name}: {lib_path}")
    return deps


def write_deterministic_targz(stage_root: Path, out_path: Path, arc_root: str) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_path, "w:gz", compresslevel=9) as tf:
        for fpath in sorted(p for p in stage_root.rglob("*") if p.is_file()):
            rel = fpath.relative_to(stage_root).as_posix()
            ti = tf.gettarinfo(str(fpath), arcname=f"{arc_root}/{rel}")
            ti.uid = 0
            ti.gid = 0
            ti.uname = ""
            ti.gname = ""
            ti.mtime = 1700000000
            with fpath.open("rb") as fh:
                tf.addfile(ti, fh)


def cmd_build(args: argparse.Namespace) -> int:
    va_root = args.va_root.expanduser().resolve()
    out_dir = args.out.expanduser().resolve()
    openvaf_bin = str(args.openvaf)

    ver_proc = subprocess.run([openvaf_bin, "--version"], capture_output=True, text=True, check=True)
    compiler_ver = (ver_proc.stdout or ver_proc.stderr).strip().splitlines()[0]
    print(f"[osdi-build] compiler={openvaf_bin} ({compiler_ver}) platform={args.platform}", flush=True)

    with tempfile.TemporaryDirectory(prefix="pa-osdi-stage-") as td:
        stage = Path(td) / "stage"
        lib_out = stage / "lib" / "ngspice"
        lib_out.mkdir(parents=True, exist_ok=True)

        models_meta: Dict[str, Any] = {}
        for osdi_name, subdir, va_file in OSDI_MODELS:
            src_dir = va_root / subdir
            va_path = src_dir / va_file
            if not va_path.is_file():
                raise RuntimeError(f"Missing Verilog-A source file: {va_path}")
            out_osdi = lib_out / osdi_name
            cmd = [openvaf_bin, "-D__NGSPICE__", "--target_cpu", "generic", "-o", str(out_osdi), va_file]
            print(f"[osdi-build] compiling {subdir}/{va_file} -> {osdi_name}", flush=True)
            subprocess.run(cmd, cwd=src_dir, check=True)
            if not out_osdi.is_file() or out_osdi.stat().st_size == 0:
                raise RuntimeError(f"OpenVAF did not produce {out_osdi}")
            deps = check_shared_deps(out_osdi, args.platform)
            fsize = out_osdi.stat().st_size
            fsha = sha256_file(out_osdi)
            models_meta[osdi_name] = {
                "source": f"{subdir}/{va_file}",
                "size": fsize,
                "sha256": fsha,
                "shared_deps": deps,
            }
            print(f"  -> {osdi_name}: {fsize} bytes, sha256={fsha[:16]}..., deps={len(deps)}", flush=True)

        lic_text = LICENSES_OSDI_TEXT.format(
            ihp_tag=args.ihp_tag,
            openvaf_tag=args.openvaf_tag,
            source_url=args.source_url,
            source_sha256=args.source_sha256,
        )
        (stage / "LICENSES-OSDI.txt").write_text(lic_text, encoding="utf-8", newline="\n")

        meta = {
            "schema": "plain-analog-ngspice-osdi/1",
            "version": args.version,
            "platform": args.platform,
            "osdi_abi": "0.4",
            "compiler": {
                "name": "OpenVAF-Reloaded",
                "tag": args.openvaf_tag,
                "version_line": compiler_ver,
                "flags": ["-D__NGSPICE__", "--target_cpu", "generic"],
            },
            "upstream": {
                "repo": "IHP-GmbH/IHP-Open-PDK",
                "tag": args.ihp_tag,
                "source_url": args.source_url,
                "source_sha256": args.source_sha256,
            },
            "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "models": models_meta,
        }
        (stage / "OSDI-META.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")

        arc_root = f"ngspice-osdi-v{args.version}-{args.platform}"
        arc_path = out_dir / f"{arc_root}.tar.gz"
        write_deterministic_targz(stage, arc_path, arc_root)
        arc_sha = sha256_file(arc_path)
        arc_size = arc_path.stat().st_size
        print(
            f"[osdi-build] packaged {arc_path.name}: {arc_size} bytes ({arc_size / (1024 * 1024):.2f} MiB), sha256={arc_sha}",
            flush=True,
        )
    return 0


def run_4device_smoke(ngspice_bin: Path, osdi_dir: Path, spice_scripts: Optional[Path] = None) -> Dict[str, Any]:
    """Run real headless ngspice DC op testbench exercising all 4 IHP OSDI plugins."""
    expected = [m[0] for m in OSDI_MODELS]
    missing = [name for name in expected if not (osdi_dir / name).is_file()]
    if missing:
        raise RuntimeError(f"Missing expected .osdi files in {osdi_dir}: {missing}")

    cir_text = """\
* PlainAnalog ngspice OSDI 4-device smoke test (psp103, psp103_nqs, r3_cmc, mosvar)
.model m_psp psp103va type=1
.model m_nqs pspnqs103va type=1
.model m_r3 r3_cmc rsh=100
.model m_mv mosvar

* 1. PSP103 NMOS in saturation (Vds=1.2V, Vgs=1.2V)
Vdd_p p_src 0 DC 1.2
R_p p_src d_psp 100
Vg g_all 0 DC 1.2
N_psp d_psp g_all 0 0 m_psp w=2u l=0.13u

* 2. PSP103_NQS NMOS in saturation (Vds=1.2V, Vgs=1.2V)
Vdd_n n_src 0 DC 1.2
R_n n_src d_nqs 100
N_nqs d_nqs g_all 0 0 m_nqs w=2u l=0.13u

* 3. R3_CMC 3-terminal resistor divider (1V -> R_ref 1k -> mid -> N_r3 1k -> 0)
Vr r_in 0 DC 1.0
R_ref r_in r_mid 1k
N_r3 r_mid 0 0 0 m_r3 w=1u l=10u

* 4. MOSVAR biased through 10k resistor to 0.8V
Vmv mv_src 0 DC 0.8
R_mv mv_src mv_g 10k
N_mv mv_g 0 0 m_mv w=2u l=1u

.control
pre_osdi psp103.osdi
pre_osdi psp103_nqs.osdi
pre_osdi r3_cmc.osdi
pre_osdi mosvar.osdi
op
print v(d_psp) v(d_nqs) v(r_mid) v(mv_g)
quit
.endc
.end
"""
    env = os.environ.copy()
    env["NGSPICE_OSDI_DIR"] = str(osdi_dir.resolve())
    if spice_scripts is not None:
        env["SPICE_SCRIPTS"] = str(spice_scripts.resolve())

    with tempfile.TemporaryDirectory(prefix="pa-osdi-smoke-") as td:
        cir = Path(td) / "osdi_4dev_smoke.cir"
        cir.write_text(cir_text, encoding="utf-8", newline="\n")
        proc = subprocess.run([str(ngspice_bin), "-b", str(cir)], capture_output=True, text=True, env=env, timeout=60)
        combined = f"{proc.stdout}\n{proc.stderr}"
        if proc.returncode != 0:
            raise RuntimeError(f"ngspice exited rc={proc.returncode}:\n{combined[-1500:]}")
        bad_lines = [
            ln.strip()
            for ln in combined.splitlines()
            if re.match(r"^(error|fatal)\b", ln.strip(), re.I) or "couldn't be loaded" in ln.lower()
        ]
        if bad_lines:
            raise RuntimeError(f"ngspice reported OSDI/simulation errors: {bad_lines[:6]}\n{combined[-1200:]}")

        vals: Dict[str, float] = {}
        for node in ("d_psp", "d_nqs", "r_mid", "mv_g"):
            m = re.search(rf"v\({node}\)\s*=\s*([0-9eE+\-.]+)", combined, re.I)
            if not m:
                raise RuntimeError(f"Expected v({node}) measurement not found in ngspice output:\n{combined[-1200:]}")
            vals[node] = float(m.group(1))

        # Physical sanity checks proving all 4 models evaluated real equations:
        # 1 & 2: PSP103 and PSP103_NQS draw current through 100 ohm load -> drain voltage strictly < 1.2V and > 0V
        if not (0.0 < vals["d_psp"] < 1.199):
            raise RuntimeError(f"PSP103 drain voltage out of conducting range: v(d_psp)={vals['d_psp']}")
        if not (0.0 < vals["d_nqs"] < 1.199):
            raise RuntimeError(f"PSP103_NQS drain voltage out of conducting range: v(d_nqs)={vals['d_nqs']}")
        # 3: R3_CMC (rsh=100, L/W=10 -> ~1k) in divider with 1k resistor -> v(r_mid) near 0.5V
        if not (0.35 < vals["r_mid"] < 0.65):
            raise RuntimeError(f"R3_CMC divider voltage unexpected: v(r_mid)={vals['r_mid']}")
        # 4: MOSVAR DC gate voltage through 10k to 0.8V -> ~0.8V (no short / NaN)
        if not (0.75 < vals["mv_g"] < 0.85):
            raise RuntimeError(f"MOSVAR DC gate voltage unexpected: v(mv_g)={vals['mv_g']}")

        return {"ok": True, "models": expected, "measurements": vals}


def cmd_smoke_test(args: argparse.Namespace) -> int:
    ng_bin = args.ngspice.expanduser().resolve()
    if not ng_bin.is_file():
        raise RuntimeError(f"ngspice executable not found: {ng_bin}")

    if args.osdi_dir is not None:
        res = run_4device_smoke(ng_bin, args.osdi_dir.expanduser().resolve(), args.spice_scripts)
        print(json.dumps(res, indent=2))
        return 0

    arc = args.archive.expanduser().resolve()
    if not arc.is_file():
        raise RuntimeError(f"OSDI archive not found: {arc}")
    with tempfile.TemporaryDirectory(prefix="pa-osdi-unpack-") as td:
        root = Path(td)
        with tarfile.open(arc, "r:gz") as tf:
            tf.extractall(root)
        top_dirs = [p for p in root.iterdir() if p.is_dir()]
        if len(top_dirs) != 1:
            raise RuntimeError(f"Expected single top directory in {arc.name}, got {[p.name for p in top_dirs]}")
        pkg_root = top_dirs[0]
        if not (pkg_root / "LICENSES-OSDI.txt").is_file():
            raise RuntimeError(f"Missing LICENSES-OSDI.txt in {arc.name}")
        if not (pkg_root / "OSDI-META.json").is_file():
            raise RuntimeError(f"Missing OSDI-META.json in {arc.name}")
        res = run_4device_smoke(ng_bin, pkg_root / "lib" / "ngspice", args.spice_scripts)
        print(json.dumps(res, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="stage_ngspice_osdi.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build", help="Compile the 4 IHP OSDI plugins and stage platform tar.gz")
    pb.add_argument("--platform", required=True, choices=["linux-x86_64", "linux-aarch64", "macos-arm64", "macos-x86_64"])
    pb.add_argument("--version", required=True, help="OSDI bundle version (e.g. 0.4.0)")
    pb.add_argument("--va-root", required=True, type=Path, help="Path to ihp-sg13g2/libs.tech/verilog-a")
    pb.add_argument("--openvaf", required=True, help="Path to openvaf-r binary")
    pb.add_argument("--ihp-tag", required=True, help="Pinned IHP-Open-PDK tag (e.g. v.0.4.0)")
    pb.add_argument("--openvaf-tag", required=True, help="Pinned OpenVAF-Reloaded tag (e.g. v24.0.2mob)")
    pb.add_argument("--source-url", required=True, help="Pinned upstream source archive URL")
    pb.add_argument("--source-sha256", required=True, help="Pinned upstream source archive SHA-256")
    pb.add_argument("--out", required=True, type=Path, help="Output directory")

    ps = sub.add_parser("smoke-test", help="Run real ngspice-47 4-device DC smoke test against OSDI archive or dir")
    ps.add_argument("--ngspice", required=True, type=Path, help="Path to ngspice binary")
    ps.add_argument("--spice-scripts", type=Path, default=None, help="Optional SPICE_SCRIPTS directory")
    grp = ps.add_mutually_exclusive_group(required=True)
    grp.add_argument("--archive", type=Path, help="Path to ngspice-osdi-v*.tar.gz")
    grp.add_argument("--osdi-dir", type=Path, help="Path to directory holding *.osdi files")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "build":
        return cmd_build(args)
    if args.cmd == "smoke-test":
        return cmd_smoke_test(args)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
