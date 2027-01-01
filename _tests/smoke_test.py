#!/usr/bin/env python3
"""PlainAnalog Tools end-to-end smoke test suite (Python 3.9+ stdlib only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
BOOTSTRAP = REPO_ROOT / "bootstrap.py"
MANIFEST = REPO_ROOT / "manifest.json"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "manifest-v1.schema.json"
DOCTOR_SCHEMA_PATH = REPO_ROOT / "schemas" / "doctor-v1.schema.json"


def run_proc(
    cmd: List[str], timeout: int = 30, env: Optional[Dict[str, str]] = None, cwd: Optional[Path] = None
) -> Tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def find_bin(prefix: Path, name: str) -> Optional[Path]:
    is_win = os.name == "nt"
    if is_win and name == "pa-verify":
        c = prefix / "bin" / "pa-verify.cmd"
        if c.is_file():
            return c
    target = name + ".exe" if (is_win and not name.endswith((".exe", ".cmd"))) else name
    p = prefix / "bin" / target
    if p.is_file():
        return p
    w = shutil.which(name)
    return Path(w) if w else None


def maybe_validate_jsonschema(instance: Any, schema_path: Path) -> Optional[str]:
    try:
        import jsonschema  # type: ignore
    except ImportError:
        return None
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=instance, schema=schema)
    return "jsonschema-validated"


def check_manifest() -> Dict[str, Any]:
    rc, out, err = run_proc([sys.executable, str(BOOTSTRAP), "verify-manifest", "--json"])
    if rc != 0:
        return {"name": "verify_manifest", "status": "fail", "detail": err or out}
    data = json.loads(out)
    if not data.get("ok"):
        return {"name": "verify_manifest", "status": "fail", "detail": data.get("errors")}
    manifest_obj = json.loads(MANIFEST.read_text(encoding="utf-8"))
    schema_note = maybe_validate_jsonschema(manifest_obj, MANIFEST_SCHEMA_PATH)
    return {
        "name": "verify_manifest",
        "status": "pass",
        "detail": f"{data['verified_artifact_entries']} artifacts verified"
        + (f" ({schema_note})" if schema_note else ""),
    }


def check_compat_sync() -> Dict[str, Any]:
    rc, out, err = run_proc([sys.executable, str(BOOTSTRAP), "render-compat", "--check"])
    if rc != 0:
        return {"name": "render_compat_check", "status": "fail", "detail": err or out}
    return {"name": "render_compat_check", "status": "pass", "detail": out}


def check_doctor(prefix: Path, require_upcoming: bool) -> Dict[str, Any]:
    cmd = [sys.executable, str(BOOTSTRAP), "doctor", "--prefix", str(prefix), "--json"]
    if require_upcoming:
        cmd.append("--strict")
    rc, out, err = run_proc(cmd)
    if not out:
        return {"name": "doctor", "status": "fail", "detail": f"empty output (rc={rc}): {err}"}
    report = json.loads(out)
    schema_note = maybe_validate_jsonschema(report, DOCTOR_SCHEMA_PATH)
    if report.get("schema") != "plain-analog-doctor/1":
        return {"name": "doctor", "status": "fail", "detail": f"unexpected schema {report.get('schema')!r}"}
    if not report.get("ok"):
        return {
            "name": "doctor",
            "status": "fail",
            "detail": f"doctor reported errors: {report.get('errors')}",
        }
    return {
        "name": "doctor",
        "status": "pass",
        "detail": f"ok=true, warnings={len(report.get('warnings', []))}"
        + (f" ({schema_note})" if schema_note else ""),
    }


def check_toa(prefix: Path, env: Dict[str, str]) -> Dict[str, Any]:
    exe = find_bin(prefix, "toa")
    if not exe:
        return {"name": "toa", "status": "fail", "detail": "toa binary not found"}
    rc, out, err = run_proc([str(exe), "--version", "--json"], env=env)
    if rc != 0:
        return {"name": "toa", "status": "fail", "detail": err or out}
    ver_obj = None
    for line in out.splitlines():
        if line.strip().startswith("{"):
            obj = json.loads(line)
            if obj.get("kind") == "version":
                ver_obj = obj
                break
    if not ver_obj:
        return {"name": "toa", "status": "fail", "detail": f"missing version JSON: {out}"}
    subtools = ver_obj.get("tools", [])
    if len(subtools) < 9:
        return {"name": "toa", "status": "fail", "detail": f"expected 9 toa-* subtools, got {len(subtools)}"}
    return {
        "name": "toa",
        "status": "pass",
        "detail": f"toa {ver_obj.get('version')} (format {ver_obj.get('toa')}, {len(subtools)} subtools)",
    }


def check_rnl(prefix: Path, env: Dict[str, str], allow_missing: bool = False) -> Dict[str, Any]:
    exe = find_bin(prefix, "rnl")
    if not exe:
        return {
            "name": "rnl",
            "status": "skip" if allow_missing else "fail",
            "detail": "rnl binary not found (upstream core-v0.7.0 has no prebuilt artifact for this platform)"
            if allow_missing
            else "rnl binary not found",
        }
    rc, out, err = run_proc([str(exe), "--version"], env=env)
    if rc != 0 or not out.startswith("rnl "):
        return {"name": "rnl", "status": "fail", "detail": err or out}
    return {"name": "rnl", "status": "pass", "detail": out.splitlines()[0]}


def check_laylark(prefix: Path, env: Dict[str, str], allow_missing: bool = False) -> Dict[str, Any]:
    exe = find_bin(prefix, "laylark")
    if not exe:
        return {
            "name": "laylark",
            "status": "skip" if allow_missing else "fail",
            "detail": "laylark binary not found (upstream core-v0.2.0 has no prebuilt artifact for this platform)"
            if allow_missing
            else "laylark binary not found",
        }
    rc, out, err = run_proc([str(exe), "--version"], env=env)
    if rc != 0 or "language 0.2" not in (out + err):
        return {"name": "laylark", "status": "fail", "detail": err or out}
    return {"name": "laylark", "status": "pass", "detail": out.splitlines()[0]}


def check_seancer(prefix: Path, env: Dict[str, str]) -> Dict[str, Any]:
    exe = find_bin(prefix, "seancer")
    if not exe:
        return {
            "name": "seancer",
            "status": "skip",
            "detail": "optional seancer CLI not installed",
        }
    rc, out, err = run_proc([str(exe), "--version"], env=env)
    if rc != 0:
        return {"name": "seancer", "status": "fail", "detail": err or out}
    data = json.loads(out)
    if not data.get("ok"):
        return {"name": "seancer", "status": "fail", "detail": out}
    return {"name": "seancer", "status": "pass", "detail": f"seancer {data.get('version')}"}


def check_ngspice(prefix: Path, env: Dict[str, str]) -> Dict[str, Any]:
    exe = find_bin(prefix, "ngspice")
    if not exe:
        return {"name": "ngspice", "status": "fail", "detail": "ngspice binary not found"}
    rc, out, err = run_proc([str(exe), "--version"], env=env)
    if rc != 0:
        return {"name": "ngspice", "status": "fail", "detail": err or out}
    ver_match = re.search(r"ngspice-([0-9]+(?:\.[0-9]+)?)", out)
    ver_str = ver_match.group(1) if ver_match else "unknown"

    with tempfile.TemporaryDirectory(prefix="pa-smoke-ngspice-") as td:
        cir = Path(td) / "smoke.cir"
        cir.write_text(
            "* PlainAnalog smoke test: DC op + XSPICE analog.cm gain block\n"
            "V1 in 0 DC 1.0\n"
            "R1 in mid 1k\n"
            "R2 mid 0 1k\n"
            "A1 mid out amp1\n"
            ".model amp1 gain(gain=4.0)\n"
            ".control\n"
            "op\n"
            "print v(mid) v(out)\n"
            "quit\n"
            ".endc\n"
            ".end\n",
            encoding="utf-8",
        )
        rc2, out2, err2 = run_proc([str(exe), "-b", str(cir)], env=env, timeout=30)
        if rc2 != 0:
            return {"name": "ngspice", "status": "fail", "detail": f"batch sim failed (rc={rc2}): {err2 or out2}"}
        m_mid = re.search(r"v\(mid\)\s*=\s*([0-9eE+\-.]+)", out2)
        m_out = re.search(r"v\(out\)\s*=\s*([0-9eE+\-.]+)", out2)
        if not (m_mid and m_out):
            return {"name": "ngspice", "status": "fail", "detail": f"expected v(mid)/v(out) not in output: {out2[-300:]}"}
        vmid = float(m_mid.group(1))
        vout = float(m_out.group(1))
        if abs(vmid - 0.5) > 1e-4 or abs(vout - 2.0) > 1e-4:
            return {"name": "ngspice", "status": "fail", "detail": f"unexpected voltages v(mid)={vmid}, v(out)={vout}"}

        osdi_note = ""
        osdi_dir = prefix / "lib" / "ngspice"
        core_osdis = ("psp103.osdi", "psp103_nqs.osdi", "r3_cmc.osdi", "mosvar.osdi")
        if osdi_dir.is_dir() and all((osdi_dir / f).is_file() for f in core_osdis):
            osdi_env = env.copy()
            osdi_env["NGSPICE_OSDI_DIR"] = str(osdi_dir.resolve())
            cir_osdi = Path(td) / "smoke_osdi.cir"
            cir_osdi.write_text(
                "* PlainAnalog smoke test: verify OSDI loading via NGSPICE_OSDI_DIR\n"
                ".model m_psp psp103va type=1\n"
                ".model m_nqs pspnqs103va type=1\n"
                ".model m_r3 r3_cmc rsh=100\n"
                ".model m_mv mosvar\n"
                "Vdd p_src 0 DC 1.2\n"
                "R_p p_src d_psp 100\n"
                "Vg g_all 0 DC 1.2\n"
                "N_psp d_psp g_all 0 0 m_psp w=2u l=0.13u\n"
                "R_n p_src d_nqs 100\n"
                "N_nqs d_nqs g_all 0 0 m_nqs w=2u l=0.13u\n"
                "Vr r_in 0 DC 1.0\n"
                "R_ref r_in r_mid 1k\n"
                "N_r3 r_mid 0 0 0 m_r3 w=1u l=10u\n"
                "Vmv mv_src 0 DC 0.8\n"
                "R_mv mv_src mv_g 10k\n"
                "N_mv mv_g 0 0 m_mv w=2u l=1u\n"
                ".control\n"
                "pre_osdi psp103.osdi\n"
                "pre_osdi psp103_nqs.osdi\n"
                "pre_osdi r3_cmc.osdi\n"
                "pre_osdi mosvar.osdi\n"
                "op\n"
                "print v(d_psp) v(d_nqs) v(r_mid) v(mv_g)\n"
                "quit\n"
                ".endc\n"
                ".end\n",
                encoding="utf-8",
            )
            rc3, out3, err3 = run_proc([str(exe), "-b", str(cir_osdi)], env=osdi_env, timeout=30)
            comb3 = f"{out3}\n{err3}"
            if rc3 != 0 or re.search(r"(?im)^(error|fatal):", comb3) or "couldn't be loaded" in comb3.lower():
                return {"name": "ngspice", "status": "fail", "detail": f"OSDI smoke failed (rc={rc3}): {(err3 or out3)[-400:]}"}
            m_r = re.search(r"v\(r_mid\)\s*=\s*([0-9eE+\-.]+)", comb3)
            if not m_r or not (0.35 < float(m_r.group(1)) < 0.65):
                return {"name": "ngspice", "status": "fail", "detail": f"OSDI r3_cmc check failed: {comb3[-300:]}"}
            osdi_note = f"; 4 OSDI plugins verified (v(r_mid)={float(m_r.group(1)):.3f}V)"

    return {
        "name": "ngspice",
        "status": "pass",
        "detail": f"ngspice-{ver_str} batch DC + XSPICE gain verified (v(mid)={vmid:.3f}V, v(out)={vout:.3f}V){osdi_note}",
    }


def check_pa_verify(prefix: Path, env: Dict[str, str]) -> Dict[str, Any]:
    cli_bin = find_bin(prefix, "pa-verify")
    if not cli_bin:
        return {"name": "pa_verify", "status": "fail", "detail": f"pa-verify CLI not found under {prefix / 'bin'}"}

    # Ensure raw KLayout/strmrun binaries and legacy klayout-py shims are never exposed in prefix/bin
    for forbidden in ("klayout", "klayout.exe", "strmrun", "strmrun.exe", "klayout-py", "klayout-py.cmd"):
        if (prefix / "bin" / forbidden).exists():
            return {"name": "pa_verify", "status": "fail", "detail": f"unexpected exposed engine binary in bin/: {forbidden}"}

    rc_v, out_v, err_v = run_proc([str(cli_bin), "--version"], env=env)
    if rc_v != 0 or not out_v.startswith("pa-verify "):
        return {"name": "pa_verify", "status": "fail", "detail": err_v or out_v}

    rc_vj, out_vj, err_vj = run_proc([str(cli_bin), "version", "--json"], env=env)
    if rc_vj != 0:
        return {"name": "pa_verify", "status": "fail", "detail": err_vj or out_vj}
    ver_info = json.loads(out_vj)
    if not ver_info.get("ok"):
        return {"name": "pa_verify", "status": "fail", "detail": f"version --json not ok: {ver_info}"}

    rc_st, out_st, err_st = run_proc([str(cli_bin), "self-test", "--json"], env=env)
    if rc_st != 0:
        return {"name": "pa_verify", "status": "fail", "detail": f"self-test failed: {err_st or out_st}"}
    st = json.loads(out_st)
    if not (
        st.get("ok")
        and st.get("drc_region_engine")
        and st.get("lvs_layout_to_netlist")
        and st.get("lvs_netlist_comparer")
    ):
        return {"name": "pa_verify", "status": "fail", "detail": f"unexpected self-test output: {st}"}

    checks = st.get("checks", {})
    return {
        "name": "pa_verify",
        "status": "pass",
        "detail": (
            f"pa-verify {ver_info.get('cli_version')} (runtime={st.get('version')}, "
            f"drc_w_ok={checks.get('drc_width_detected')}, nets={checks.get('lvs_nets_extracted')}, "
            f"lvs={checks.get('lvs_self_match')})"
        ),
    }


def check_skills_and_env(prefix: Path) -> Dict[str, Any]:
    missing_env = [name for name in ("env.sh", "env.ps1") if not (prefix / name).is_file()]
    if missing_env:
        return {"name": "skills_and_env", "status": "fail", "detail": f"missing env scripts: {', '.join(missing_env)}"}

    ledger_path = prefix / "installed.json"
    if ledger_path.is_file():
        try:
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        except Exception:
            ledger = {}
        if ledger.get("skills_installed") is False:
            return {
                "name": "skills_and_env",
                "status": "pass",
                "detail": "env.sh/env.ps1 present; skills intentionally skipped (skills_installed=false)",
            }

    skills_root = prefix / "skills"
    required_skills = ("plain-analog", "toa", "rnl", "laylark")
    present: List[str] = []
    missing: List[str] = []
    for sname in required_skills:
        sdir = skills_root / sname
        s_md = sdir / "SKILL.md"
        marker = sdir / ".plain-analog-skill.json"
        if not s_md.is_file():
            missing.append(sname)
            continue
        if not marker.is_file():
            return {"name": "skills_and_env", "status": "fail", "detail": f"skill '{sname}' missing .plain-analog-skill.json marker"}
        mdata = json.loads(marker.read_text(encoding="utf-8"))
        if mdata.get("managed_by") != "plain-analog-tools":
            return {"name": "skills_and_env", "status": "fail", "detail": f"skill '{sname}' has unexpected marker: {mdata}"}
        present.append(sname)

    if missing:
        return {"name": "skills_and_env", "status": "fail", "detail": f"missing required installed skills: {', '.join(missing)}"}

    extras: List[str] = []
    for d in sorted(skills_root.iterdir()):
        if not (d.is_dir() and (d / "SKILL.md").is_file() and d.name not in required_skills):
            continue
        marker = d / ".plain-analog-skill.json"
        if not marker.is_file():
            return {"name": "skills_and_env", "status": "fail", "detail": f"skill '{d.name}' missing .plain-analog-skill.json marker"}
        mdata = json.loads(marker.read_text(encoding="utf-8"))
        if mdata.get("managed_by") != "plain-analog-tools":
            return {"name": "skills_and_env", "status": "fail", "detail": f"skill '{d.name}' has unexpected marker: {mdata}"}
        extras.append(d.name)

    if "seancer" in extras and "seancer-client" in extras:
        return {
            "name": "skills_and_env",
            "status": "fail",
            "detail": "duplicate legacy 'seancer' and 'seancer-client' skill directories present under skills/",
        }

    extra_note = f" + extras={','.join(extras)}" if extras else ""
    return {
        "name": "skills_and_env",
        "status": "pass",
        "detail": f"env.sh/env.ps1 present; verified skills={','.join(present)}{extra_note}",
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_pdk_sha256sums(pdk_dir: Path) -> Tuple[bool, str]:
    sums_path = pdk_dir / "SHA256SUMS"
    if not sums_path.is_file():
        return False, f"missing {sums_path}"
    pdk_root = pdk_dir.resolve()
    count = 0
    for lineno, raw in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            return False, f"SHA256SUMS:{lineno}: malformed entry"
        expected, rel_str = parts[0].lower(), parts[1].strip().lstrip("*")
        target = (pdk_root / rel_str).resolve()
        if pdk_root not in target.parents or not target.is_file():
            return False, f"SHA256SUMS:{lineno}: missing or invalid path '{rel_str}'"
        actual = sha256_file(target)
        if actual != expected:
            return False, f"SHA256 mismatch for '{rel_str}': expected {expected}, got {actual}"
        count += 1
    if count == 0:
        return False, "SHA256SUMS has 0 entries"
    return True, f"{count} files verified"


def check_pdk_hook(
    prefix: Path,
    pdk_dir_arg: Optional[Path],
    env: Dict[str, str],
    require_rnl_and_laylark: bool,
) -> Dict[str, Any]:
    pdk_dir = (pdk_dir_arg.expanduser().resolve() if pdk_dir_arg else (prefix / "pdks" / "mock180"))
    if not pdk_dir.is_dir():
        return {
            "name": "pdk_mock180_hook",
            "status": "skip",
            "detail": "mock180 not installed yet (pass --pdk-dir or install mock180)",
        }

    # 1. Validate pdk.json (plain-analog-pdk/1) & SHA256SUMS
    pjson = pdk_dir / "pdk.json"
    if not pjson.is_file():
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"missing {pjson}"}
    meta = json.loads(pjson.read_text(encoding="utf-8"))
    if meta.get("schema") != "plain-analog-pdk/1":
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"bad schema: {meta.get('schema')}"}

    sums_path = pdk_dir / "SHA256SUMS"
    if sums_path.is_file():
        sums_ok, sums_msg = verify_pdk_sha256sums(pdk_dir)
        if not sums_ok:
            return {"name": "pdk_mock180_hook", "status": "fail", "detail": sums_msg}
    else:
        sums_msg = "SHA256SUMS pending"

    sub_env = env.copy()
    sub_env["PYTHONDONTWRITEBYTECODE"] = "1"

    # 2. Run installed ngspice across tt / ss / ff corners using frontend/models/smoke.cir
    ng_exe = find_bin(prefix, "ngspice")
    if not ng_exe:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": "ngspice binary not found"}
    models_dir = pdk_dir / "frontend" / "models"
    smoke_cir = models_dir / "smoke.cir"
    model_lib = models_dir / "models.lib"
    ota_spi = pdk_dir / "backend" / "laylark" / "app" / "ota.spi"
    if not smoke_cir.is_file() or not model_lib.is_file():
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": "missing smoke.cir or models.lib"}

    base_cir = smoke_cir.read_text(encoding="utf-8")
    corners_ok: List[str] = []
    with tempfile.TemporaryDirectory(prefix="pa-smoke-pdk-corners-") as td:
        td_path = Path(td)
        # Stage relative files cleanly so both .lib "models.lib" and .include "../../backend/laylark/app/ota.spi" resolve
        stage_models = td_path / "frontend" / "models"
        stage_models.mkdir(parents=True, exist_ok=True)
        shutil.copy2(model_lib, stage_models / "models.lib")
        if ota_spi.is_file():
            stage_app = td_path / "backend" / "laylark" / "app"
            stage_app.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ota_spi, stage_app / "ota.spi")

        for corner in ("tt", "ss", "ff"):
            mod_text = re.sub(
                r'(?im)^\.lib\s+"models\.lib"\s+\S+',
                f'.lib "models.lib" {corner}',
                base_cir,
                count=1,
            )
            cir_path = stage_models / f"smoke_{corner}.cir"
            cir_path.write_text(mod_text, encoding="utf-8")
            rc, out, err = run_proc([str(ng_exe), "-b", cir_path.name], env=sub_env, cwd=stage_models, timeout=60)
            combined = f"{out}\n{err}"
            if rc != 0 or re.search(r"(?im)^(error|fatal):", combined):
                return {
                    "name": "pdk_mock180_hook",
                    "status": "fail",
                    "detail": f"ngspice {corner} corner failed (rc={rc}): {(err or out)[-300:]}",
                }
            if not re.search(r"gain_1k\s*=", combined, re.IGNORECASE):
                return {
                    "name": "pdk_mock180_hook",
                    "status": "fail",
                    "detail": f"ngspice {corner} corner missing gain_1k measurement",
                }
            corners_ok.append(corner)

    # 3. Run installed pa-verify for PDK self-test, DRC, and LVS
    pv_bin = find_bin(prefix, "pa-verify")
    if not pv_bin:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"pa-verify CLI missing under {prefix / 'bin'}"}
    ota_gds = pdk_dir / "backend" / "samples" / "ota.gds"

    lvs_cases = (meta.get("verification") or {}).get("lvs_cases") or []
    ota_lvs = next((c for c in lvs_cases if c.get("name") == "ota"), lvs_cases[0] if lvs_cases else {})
    lvs_top = ota_lvs.get("top_cell") or "ota"
    lvs_subckt = ota_lvs.get("reference_subckt") or "ota"

    rc_pst, out_pst, err_pst = run_proc(
        [str(pv_bin), "self-test", "--pdk", str(pdk_dir), "--json"],
        env=sub_env,
        timeout=60,
    )
    if rc_pst != 0:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"pa-verify self-test --pdk failed: {err_pst or out_pst}"}
    pst_data = json.loads(out_pst)
    if not pst_data.get("ok"):
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"pa-verify PDK self-test failed: {pst_data}"}

    rc_drc, out_drc, err_drc = run_proc(
        [str(pv_bin), "drc", "--pdk", str(pdk_dir), "--gds", str(ota_gds), "--top", lvs_top, "--json"],
        env=sub_env,
        timeout=60,
    )
    if rc_drc != 0:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"mock180 DRC failed: {err_drc or out_drc}"}
    drc_data = json.loads(out_drc)
    drc_viols = drc_data.get("violations")
    if not drc_data.get("ok") or bool(drc_viols):
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"mock180 DRC violations: {drc_data}"}

    rc_lvs, out_lvs, err_lvs = run_proc(
        [
            str(pv_bin),
            "lvs",
            "--pdk",
            str(pdk_dir),
            "--gds",
            str(ota_gds),
            "--top",
            lvs_top,
            "--schematic",
            str(ota_spi),
            "--subckt",
            lvs_subckt,
            "--json",
        ],
        env=sub_env,
        timeout=60,
    )
    if rc_lvs != 0:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"mock180 LVS failed: {err_lvs or out_lvs}"}
    lvs_data = json.loads(out_lvs)
    if not lvs_data.get("ok"):
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": f"mock180 LVS mismatch: {lvs_data}"}

    # 4. Run installed rnl check on frontend/symbols/symbols.rnl
    rnl_exe = find_bin(prefix, "rnl")
    rnl_note = "rnl=skipped"
    if rnl_exe:
        sym_dir = pdk_dir / "frontend" / "symbols"
        rc_rnl, out_rnl, err_rnl = run_proc([str(rnl_exe), "check", "symbols.rnl"], env=sub_env, cwd=sym_dir, timeout=30)
        if rc_rnl != 0:
            return {
                "name": "pdk_mock180_hook",
                "status": "fail",
                "detail": f"rnl check symbols.rnl failed (rc={rc_rnl}): {err_rnl or out_rnl}",
            }
        rnl_note = "rnl=ok"
    elif require_rnl_and_laylark:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": "rnl binary not found"}

    # 5. Run installed laylark check --deep --config backend/laylark/ota.json
    laylark_exe = find_bin(prefix, "laylark")
    laylark_note = "laylark=skipped"
    if laylark_exe:
        lay_dir = pdk_dir / "backend" / "laylark"
        rc_ll, out_ll, err_ll = run_proc(
            [str(laylark_exe), "check", "--deep", "--config", "ota.json"],
            env=sub_env,
            cwd=lay_dir,
            timeout=60,
        )
        if rc_ll != 0:
            return {
                "name": "pdk_mock180_hook",
                "status": "fail",
                "detail": f"laylark check --deep --config ota.json failed (rc={rc_ll}): {err_ll or out_ll}",
            }
        laylark_note = "laylark-deep=ok"
    elif require_rnl_and_laylark:
        return {"name": "pdk_mock180_hook", "status": "fail", "detail": "laylark binary missing for mock180 check"}

    return {
        "name": "pdk_mock180_hook",
        "status": "pass",
        "detail": (
            f"{meta.get('id', 'mock180')} {meta.get('version')} ({sums_msg}; "
            f"ngspice={'/'.join(corners_ok)}=ok; "
            f"pa-verify: self-test=ok, drc={drc_data.get('rules_checked')}r/0v, "
            f"lvs={lvs_top}=={lvs_subckt}; {rnl_note}; {laylark_note})"
        ),
    }


def check_no_skills_doctor_regression(prefix: Path) -> Dict[str, Any]:
    """Verify doctor honors skills_installed=false in installed.json and --ignore-skills."""
    env = os.environ.copy()
    env["PATH"] = str(prefix / "bin") + os.pathsep + env.get("PATH", "")

    with tempfile.TemporaryDirectory(prefix="pa-noskills-reg-") as td:
        shadow = Path(td)
        # Provide default PDK metadata in shadow prefix so doctor focuses strictly on skills behavior
        src_pdk_json = prefix / "pdks" / "mock180" / "pdk.json"
        if src_pdk_json.is_file():
            (shadow / "pdks" / "mock180").mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_pdk_json, shadow / "pdks" / "mock180" / "pdk.json")
        # Case 1: installed.json marks skills_installed=false -> doctor returns ok=true, skills='skipped'
        (shadow / "installed.json").write_text(
            json.dumps({"schema": "plain-analog-install/1", "skills_installed": False}, indent=2) + "\n",
            encoding="utf-8",
        )
        rc1, out1, err1 = run_proc([sys.executable, str(BOOTSTRAP), "doctor", "--prefix", str(shadow), "--json"], env=env)
        if rc1 != 0 or not out1:
            return {"name": "no_skills_doctor_regression", "status": "fail", "detail": f"ledger skip failed (rc={rc1}): {err1 or out1}"}
        rep1 = json.loads(out1)
        maybe_validate_jsonschema(rep1, DOCTOR_SCHEMA_PATH)
        if not rep1.get("ok") or not all(v.get("status") == "skipped" for v in rep1.get("skills", {}).values()):
            return {"name": "no_skills_doctor_regression", "status": "fail", "detail": f"expected ok=true & all skills skipped: {rep1.get('skills')}"}

        # Case 2: --strict overrides skills_installed=false unless --ignore-skills is passed
        rc2, out2, _ = run_proc([sys.executable, str(BOOTSTRAP), "doctor", "--prefix", str(shadow), "--strict", "--json"], env=env)
        rep2 = json.loads(out2) if out2 else {}
        if rc2 == 0 or rep2.get("ok"):
            return {"name": "no_skills_doctor_regression", "status": "fail", "detail": "expected --strict without --ignore-skills to fail when skills missing"}

        # Case 3: explicit --ignore-skills skips missing skills even when skills_installed=true
        (shadow / "installed.json").write_text(
            json.dumps({"schema": "plain-analog-install/1", "skills_installed": True}, indent=2) + "\n",
            encoding="utf-8",
        )
        rc3, out3, err3 = run_proc(
            [sys.executable, str(BOOTSTRAP), "doctor", "--prefix", str(shadow), "--ignore-skills", "--json"], env=env
        )
        if rc3 != 0 or not out3:
            return {"name": "no_skills_doctor_regression", "status": "fail", "detail": f"--ignore-skills failed (rc={rc3}): {err3 or out3}"}
        rep3 = json.loads(out3)
        maybe_validate_jsonschema(rep3, DOCTOR_SCHEMA_PATH)
        if not rep3.get("ok") or not all(
            v.get("status") == "skipped" and (v.get("details") or {}).get("reason") == "ignored_by_flag"
            for v in rep3.get("skills", {}).values()
        ):
            return {"name": "no_skills_doctor_regression", "status": "fail", "detail": f"--ignore-skills unexpected statuses: {rep3.get('skills')}"}

    return {
        "name": "no_skills_doctor_regression",
        "status": "pass",
        "detail": "skills_installed=false -> skipped/ok=true; --strict enforces; --ignore-skills overrides (jsonschema-validated)",
    }


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="PlainAnalog Tools smoke test suite")
    p.add_argument("--prefix", required=True, type=Path, help="Installed PlainAnalog prefix directory")
    p.add_argument("--pdk-dir", type=Path, help="Optional mock180 PDK directory for end-to-end integration check")
    p.add_argument(
        "--require-upcoming",
        action="store_true",
        help="Strict flag requiring all core tools (kept for backwards compatibility; laylark is now required by default)",
    )
    p.add_argument(
        "--allow-missing-platform-arm64",
        "--allow-missing-platform-rnl",
        dest="allow_missing_platform_arm64",
        action="store_true",
        help="Skip rnl/laylark/doctor failure when testing a platform without upstream prebuilt rnl/laylark binaries (e.g. linux-aarch64)",
    )
    p.add_argument(
        "--check-no-skills-doctor",
        action="store_true",
        help="Also run an isolated regression check verifying doctor returns ok=true with skills status='skipped' when installed.json has skills_installed=false",
    )
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON test summary")
    args = p.parse_args(argv)

    prefix = args.prefix.expanduser().resolve()
    env = os.environ.copy()
    env["PLAIN_ANALOG_HOME"] = str(prefix)
    env["PATH"] = str(prefix / "bin") + os.pathsep + env.get("PATH", "")

    checks = [
        check_manifest(),
        check_compat_sync(),
        check_doctor(prefix, require_upcoming=False)
        if not args.allow_missing_platform_arm64
        else {"name": "doctor", "status": "skip", "detail": "skipped strict doctor ok due to --allow-missing-platform-arm64"},
        check_toa(prefix, env),
        check_rnl(prefix, env, allow_missing=args.allow_missing_platform_arm64),
        check_laylark(prefix, env, allow_missing=args.allow_missing_platform_arm64),
        check_seancer(prefix, env),
        check_ngspice(prefix, env),
        check_pa_verify(prefix, env),
        check_skills_and_env(prefix),
        check_pdk_hook(prefix, args.pdk_dir, env, require_rnl_and_laylark=not args.allow_missing_platform_arm64),
    ]
    if args.check_no_skills_doctor:
        checks.append(check_no_skills_doctor_regression(prefix))

    failed = [c for c in checks if c["status"] == "fail"]
    passed = [c for c in checks if c["status"] == "pass"]
    skipped = [c for c in checks if c["status"] == "skip"]
    summary = {
        "schema": "plain-analog-smoke/1",
        "ok": len(failed) == 0,
        "prefix": str(prefix),
        "counts": {"pass": len(passed), "fail": len(failed), "skip": len(skipped)},
        "checks": checks,
    }

    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"PlainAnalog Smoke Tests [{'PASS' if summary['ok'] else 'FAIL'}] (pass={len(passed)}, fail={len(failed)}, skip={len(skipped)})")
        for c in checks:
            tag = c["status"].upper()
            print(f"  [{tag:4s}] {c['name']:20s} — {c['detail']}")

    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
