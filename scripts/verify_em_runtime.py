#!/usr/bin/env python3
"""Cross-platform EM M0 runtime verifier (`palace-solver`, `gmsh`, `pa-snp2le`).

Creates a clean isolated Python venv outside the repository, installs official
binary PyPI wheels with `--only-binary=:all:` (`palace-solver==0.20.0.post2`,
`gmsh==4.15.2` where published) plus the newly built `plainanalog-snp2le-headless`
wheel, runs real executable/API smoke assertions, checks shared library linkage
on Linux (`ldd`), and emits a structured JSON report.

Uses Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import platform
import shutil
import subprocess
import sys
import tempfile
import venv
from typing import Any, Dict, List, Optional, Sequence


def _venv_bin(venv_dir: pathlib.Path, name: str) -> pathlib.Path:
    if os.name == "nt":
        for ext in (".exe", ".cmd", ".bat", ""):
            cand = venv_dir / "Scripts" / f"{name}{ext}"
            if cand.exists():
                return cand
        return venv_dir / "Scripts" / f"{name}.exe"
    return venv_dir / "bin" / name


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _dir_size(path: pathlib.Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for p in path.rglob("*"):
        if p.is_file() and not p.is_symlink():
            total += p.stat().st_size
    return total


def _run(
    cmd: Sequence[str],
    *,
    cwd: Optional[pathlib.Path] = None,
    env: Optional[Dict[str, str]] = None,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _ldd_missing(paths: Sequence[pathlib.Path]) -> Dict[str, List[str]]:
    """Run `ldd` on Linux ELF targets and return {path: [missing_sonames]}."""
    if sys.platform != "linux" or not shutil.which("ldd"):
        return {}
    missing_map: Dict[str, List[str]] = {}
    for target in paths:
        if not target.is_file():
            continue
        proc = _run(["ldd", str(target)], timeout=60)
        missing: List[str] = []
        for line in (proc.stdout + "\n" + proc.stderr).splitlines():
            if "not found" in line:
                missing.append(line.strip())
        if missing:
            missing_map[target.name] = sorted(set(missing))
    return missing_map


def _find_site_packages(vpy: pathlib.Path, cwd: pathlib.Path) -> pathlib.Path:
    proc = _run(
        [str(vpy), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        cwd=cwd,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to resolve venv site-packages: {proc.stderr}")
    return pathlib.Path(proc.stdout.strip()).resolve()


def _pip_download_with_retry(
    vpy: pathlib.Path,
    spec: str,
    dl_dir: pathlib.Path,
    work_dir: pathlib.Path,
    env: Dict[str, str],
    attempts: int = 3,
) -> subprocess.CompletedProcess[str]:
    last: Optional[subprocess.CompletedProcess[str]] = None
    for attempt in range(1, attempts + 1):
        for old in dl_dir.glob("*"):
            if old.is_file():
                old.unlink(missing_ok=True)
        proc = _run(
            [
                str(vpy),
                "-m",
                "pip",
                "download",
                "--no-cache-dir",
                "--retries",
                "5",
                "--only-binary=:all:",
                "--no-deps",
                "-d",
                str(dl_dir),
                spec,
            ],
            cwd=work_dir,
            env=env,
        )
        last = proc
        if proc.returncode == 0:
            return proc
        # Non-transient "no matching distribution" (e.g., gmsh on linux-aarch64) -> stop immediately
        combined = (proc.stderr or "") + "\n" + (proc.stdout or "")
        if "No matching distribution found" in combined or "Could not find a version" in combined:
            return proc
    assert last is not None
    return last


def _verify_palace(
    vpy: pathlib.Path,
    venv_dir: pathlib.Path,
    work_dir: pathlib.Path,
    palace_version: str,
    env: Dict[str, str],
) -> Dict[str, Any]:
    dl_dir = work_dir / "wheels-palace"
    dl_dir.mkdir(parents=True, exist_ok=True)
    spec = f"palace-solver=={palace_version}"
    dl = _pip_download_with_retry(vpy, spec, dl_dir, work_dir, env, attempts=3)
    if dl.returncode != 0:
        return {
            "ok": False,
            "version": palace_version,
            "error": f"pip download failed (rc={dl.returncode}): {(dl.stderr or dl.stdout)[-1000:]}",
        }
    whls = sorted(dl_dir.glob("palace_solver-*.whl"))
    if len(whls) != 1:
        return {"ok": False, "version": palace_version, "error": f"Expected 1 palace wheel, got {whls}"}
    whl = whls[0]

    inst = _run(
        [str(vpy), "-m", "pip", "install", "--only-binary=:all:", "--no-index", "--find-links", str(dl_dir), str(whl)],
        cwd=work_dir,
        env=env,
    )
    if inst.returncode != 0:
        return {
            "ok": False,
            "version": palace_version,
            "wheel": whl.name,
            "error": f"pip install failed (rc={inst.returncode}): {(inst.stderr or inst.stdout)[-1000:]}",
        }

    palace_exe = _venv_bin(venv_dir, "palace")
    mpiexec_exe = _venv_bin(venv_dir, "palace-mpiexec")
    if not palace_exe.is_file():
        return {"ok": False, "version": palace_version, "wheel": whl.name, "error": f"Missing {palace_exe}"}

    ver_proc = _run([str(palace_exe), "--version"], cwd=work_dir, env=env, timeout=120)
    ver_out = (ver_proc.stdout or ver_proc.stderr).strip()

    sp = _find_site_packages(vpy, work_dir)
    unpacked_bytes = 0
    elf_targets: List[pathlib.Path] = []
    for cand in sp.iterdir():
        if cand.name.startswith("palace_solver") or cand.name == "palace":
            unpacked_bytes += _dir_size(cand) if cand.is_dir() else cand.stat().st_size
            if cand.is_dir() and sys.platform == "linux":
                for p in cand.rglob("*"):
                    if p.is_file() and (
                        ".so" in p.name or p.name.startswith("palace-") or p.name == "palace"
                    ):
                        # Only inspect ELF files (check magic bytes)
                        try:
                            with p.open("rb") as fh:
                                if fh.read(4) == b"\x7fELF":
                                    elf_targets.append(p)
                        except OSError:
                            pass

    ldd_missing = _ldd_missing(elf_targets)
    ok = (ver_proc.returncode == 0) and (len(ldd_missing) == 0)
    return {
        "ok": ok,
        "version": palace_version,
        "wheel": whl.name,
        "wheel_bytes": whl.stat().st_size,
        "wheel_mib": round(whl.stat().st_size / 1048576.0, 2),
        "wheel_sha256": _sha256_file(whl),
        "unpacked_bytes": unpacked_bytes,
        "unpacked_mib": round(unpacked_bytes / 1048576.0, 2),
        "palace_bin": str(palace_exe),
        "palace_mpiexec_present": mpiexec_exe.is_file(),
        "version_rc": ver_proc.returncode,
        "version_output": ver_out.splitlines()[0] if ver_out else "",
        "version_full": ver_out[:500],
        "linux_elf_checked": len(elf_targets),
        "linux_ldd_missing": ldd_missing,
    }


def _verify_gmsh(
    vpy: pathlib.Path,
    venv_dir: pathlib.Path,
    work_dir: pathlib.Path,
    gmsh_version: str,
    expect_wheel: bool,
    env: Dict[str, str],
) -> Dict[str, Any]:
    dl_dir = work_dir / "wheels-gmsh"
    dl_dir.mkdir(parents=True, exist_ok=True)
    spec = f"gmsh=={gmsh_version}"
    dl = _pip_download_with_retry(vpy, spec, dl_dir, work_dir, env, attempts=3)
    if dl.returncode != 0:
        if not expect_wheel:
            return {
                "ok": True,
                "status": "no_pypi_wheel_expected",
                "version": gmsh_version,
                "note": "No official PyPI binary wheel for this platform (expected on linux-aarch64; M3 headless native build required).",
            }
        return {
            "ok": False,
            "status": "download_failed",
            "version": gmsh_version,
            "error": (dl.stderr or dl.stdout)[-1000:],
        }

    whls = sorted(dl_dir.glob("gmsh-*.whl"))
    if len(whls) != 1:
        return {"ok": False, "status": "unexpected_wheels", "version": gmsh_version, "error": str(whls)}
    whl = whls[0]

    inst = _run(
        [str(vpy), "-m", "pip", "install", "--only-binary=:all:", "--no-index", "--find-links", str(dl_dir), str(whl)],
        cwd=work_dir,
        env=env,
    )
    if inst.returncode != 0:
        return {
            "ok": False,
            "status": "install_failed",
            "version": gmsh_version,
            "wheel": whl.name,
            "error": (inst.stderr or inst.stdout)[-1000:],
        }

    sp = _find_site_packages(vpy, work_dir)
    unpacked_bytes = 0
    seen_paths: set[pathlib.Path] = set()
    libgmsh_targets: List[pathlib.Path] = []
    # gmsh wheel installs `gmsh.py` in site-packages and `libgmsh.*` / `gmsh*.dll` under
    # venv/lib, venv/Lib, venv/bin, or venv/Scripts via wheel `.data/data/`.
    search_roots = [sp, venv_dir / "lib", venv_dir / "lib64", venv_dir / "Lib", venv_dir / "bin", venv_dir / "Scripts"]
    for root in search_roots:
        if not root.is_dir():
            continue
        for cand in root.iterdir():
            low = cand.name.lower()
            if not (low.startswith("gmsh") or low.startswith("libgmsh")):
                continue
            rcand = cand.resolve()
            if rcand in seen_paths:
                continue
            seen_paths.add(rcand)
            if cand.is_dir():
                unpacked_bytes += _dir_size(cand)
                if sys.platform == "linux":
                    for p in cand.rglob("libgmsh*.so*"):
                        if p.is_file() and not p.is_symlink():
                            libgmsh_targets.append(p)
            elif cand.is_file() and not cand.is_symlink():
                unpacked_bytes += cand.stat().st_size
                if sys.platform == "linux" and "libgmsh" in low and ".so" in low:
                    libgmsh_targets.append(cand)
    ldd_missing = _ldd_missing(libgmsh_targets)

    probe = _run(
        [
            str(vpy),
            "-c",
            (
                "import json, gmsh; "
                "gmsh.initialize(['-noenv']); "
                "v = gmsh.GMSH_API_VERSION; "
                "gmsh.finalize(); "
                "print(json.dumps({'api_version': v}))"
            ),
        ],
        cwd=work_dir,
        env=env,
        timeout=120,
    )
    api_version = ""
    probe_error = ""
    if probe.returncode == 0:
        try:
            api_version = json.loads(probe.stdout.strip().splitlines()[-1])["api_version"]
        except Exception:
            api_version = probe.stdout.strip()
    else:
        probe_error = (probe.stderr or probe.stdout).strip()[-500:]

    gmsh_ok = probe.returncode == 0 and api_version.startswith(gmsh_version.split(".", 1)[0])
    # In bare Linux hosts/containers without X11/GL, record missing libGLU/libX11 diagnostically
    missing_shared_err = "cannot open shared object file" in probe_error
    status = (
        "ok"
        if gmsh_ok
        else ("missing_os_gl_libs" if (ldd_missing or missing_shared_err) else "probe_failed")
    )
    return {
        "ok": gmsh_ok or (not expect_wheel),
        "status": status,
        "version": gmsh_version,
        "wheel": whl.name,
        "wheel_bytes": whl.stat().st_size,
        "wheel_mib": round(whl.stat().st_size / 1048576.0, 2),
        "wheel_sha256": _sha256_file(whl),
        "unpacked_bytes": unpacked_bytes,
        "unpacked_mib": round(unpacked_bytes / 1048576.0, 2),
        "api_version": api_version,
        "probe_rc": probe.returncode,
        "probe_error": probe_error,
        "linux_ldd_missing": ldd_missing,
    }


def _verify_snp2le_wheel(
    vpy: pathlib.Path,
    venv_dir: pathlib.Path,
    work_dir: pathlib.Path,
    wheel_path: pathlib.Path,
    env: Dict[str, str],
) -> Dict[str, Any]:
    inst = _run(
        [str(vpy), "-m", "pip", "install", "--only-binary=:all:", str(wheel_path)],
        cwd=work_dir,
        env=env,
    )
    if inst.returncode != 0:
        return {
            "ok": False,
            "wheel": wheel_path.name,
            "error": (inst.stderr or inst.stdout)[-1000:],
        }

    cli_exe = _venv_bin(venv_dir, "pa-snp2le")
    ver_proc = _run([str(cli_exe), "--version"], cwd=work_dir, env=env)
    ex_proc = _run(
        [
            str(vpy),
            "-c",
            (
                "import importlib.util, pathlib, snp2le; "
                "assert importlib.util.find_spec('PySide6') is None; "
                "p = pathlib.Path(snp2le.__file__).parent / 'examples' / 'ind_d20_w7_sp3_nw1_r10_ihp-sg13g2.s2p'; "
                "print(str(p))"
            ),
        ],
        cwd=work_dir,
        env=env,
    )
    if ver_proc.returncode != 0 or ex_proc.returncode != 0:
        return {
            "ok": False,
            "wheel": wheel_path.name,
            "error": f"probe failed: {ver_proc.stderr} {ex_proc.stderr}",
        }

    sample_s2p = pathlib.Path(ex_proc.stdout.strip().splitlines()[-1])
    out_spice = work_dir / "coinstall_ind.spice"
    synth = _run(
        [str(cli_exe), "-b", "-i", str(sample_s2p), "-o", str(out_spice)],
        cwd=work_dir,
        env=env,
    )
    spice_text = out_spice.read_text(encoding="utf-8", errors="replace") if out_spice.is_file() else ""
    valid_spice = ".subckt " in spice_text.lower() and ".ends" in spice_text.lower()
    return {
        "ok": synth.returncode == 0 and valid_spice,
        "wheel": wheel_path.name,
        "cli_version": ver_proc.stdout.strip(),
        "synth_rc": synth.returncode,
        "spice_bytes": out_spice.stat().st_size if out_spice.is_file() else 0,
        "valid_spice": valid_spice,
    }


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Verify M0 EM runtimes in an isolated venv.")
    p.add_argument("--platform-label", required=True)
    p.add_argument("--palace-version", default="0.20.0.post2")
    p.add_argument("--gmsh-version", default="4.15.2")
    p.add_argument("--expect-gmsh-wheel", choices=("true", "false"), default="true")
    p.add_argument("--allow-gmsh-missing-os-gl", action="store_true")
    p.add_argument("--snp2le-wheel", type=pathlib.Path, default=None)
    p.add_argument("--skip-gmsh", action="store_true")
    p.add_argument("--report-json", type=pathlib.Path, required=True)
    args = p.parse_args(argv)

    expect_gmsh = args.expect_gmsh_wheel == "true"
    with tempfile.TemporaryDirectory(prefix="pa-em-m0-verify-") as td:
        work = pathlib.Path(td).resolve()
        venv_dir = work / "venv"
        venv.EnvBuilder(with_pip=True, clear=True).create(str(venv_dir))
        vpy = _venv_bin(venv_dir, "python")
        env = {**os.environ, "MPLBACKEND": "Agg"}
        env.pop("PYTHONPATH", None)

        palace_res = _verify_palace(vpy, venv_dir, work, args.palace_version, env)
        gmsh_res: Optional[Dict[str, Any]] = None
        if not args.skip_gmsh:
            gmsh_res = _verify_gmsh(vpy, venv_dir, work, args.gmsh_version, expect_gmsh, env)

        snp2le_res: Optional[Dict[str, Any]] = None
        if args.snp2le_wheel:
            snp2le_res = _verify_snp2le_wheel(
                vpy, venv_dir, work, args.snp2le_wheel.expanduser().resolve(), env
            )

        gmsh_pass = True
        if gmsh_res is not None:
            if gmsh_res.get("ok"):
                gmsh_pass = True
            elif args.allow_gmsh_missing_os_gl and gmsh_res.get("status") == "missing_os_gl_libs":
                gmsh_pass = True
            else:
                gmsh_pass = False

        overall_ok = (
            bool(palace_res.get("ok"))
            and gmsh_pass
            and (True if snp2le_res is None else bool(snp2le_res.get("ok")))
        )

        report = {
            "schema": "plain-analog-em-runtime-verify/1",
            "ok": overall_ok,
            "platform": args.platform_label,
            "host": {
                "system": platform.system(),
                "machine": platform.machine(),
                "python": platform.python_version(),
            },
            "palace_solver": palace_res,
            "gmsh": gmsh_res,
            "snp2le_headless": snp2le_res,
        }
        args.report_json.parent.mkdir(parents=True, exist_ok=True)
        args.report_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
