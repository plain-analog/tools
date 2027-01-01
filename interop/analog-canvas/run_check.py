#!/usr/bin/env python3
"""Headless RNL 0.4 round-trip interoperability check for cascode-ai/analog-canvas.

Runs Analog Canvas's upstream Vitest conformance driver
(`apps/editor/src/features/netlist-export/rnl-conformance.test.ts`, zero Playwright)
against PlainAnalog's public zero-NDA SPICE + RNL 0.4 fixtures, then enforces:
  1. Anti-false-green `.driver.json` assertions (`import == "ready"`, `export == "ready"`,
     zero `error`, non-empty output with `@RNL` drawing records).
  2. PlainAnalog `rnl check --offline` (pre-seeded with Analog Canvas's locked
     `analog-canvas-extensions-0.7.rnl` package) passes with 0 errors.
  3. PlainAnalog `rnl snapshot --parts host,model --offline` equivalence between
     input and exported netlists: ports, devices, types/masters, isomorphic net
     connectivity, and normalized SPICE numeric parameters.

Exit codes:
  0 — all fixtures passed interoperability checks
  1 — real interoperability regression (driver/RNL/topology/parameter failure)
  2 — infrastructure / setup error (missing binary, missing checkout, etc.)

Uses Python 3.9+ standard library ONLY.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

CHECK_SCHEMA = "plain-analog-compat-check/1"
NETLIST_EXTS = {".sp", ".spi", ".cir", ".net", ".scs"}
CONFORMANCE_TEST_REL = "apps/editor/src/features/netlist-export/rnl-conformance.test.ts"
CANVAS_PKG_DIR_REL = "apps/editor/src/features/netlist-export"

SPICE_SCALES: Dict[str, float] = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
    "a": 1e-18,
}

SPICE_NUM_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(meg|[tgkmunpfa])?[a-z]*$",
    re.IGNORECASE,
)


def parse_spice_number(raw: str) -> Optional[float]:
    """Parse a SPICE numeric token with optional engineering suffix into float."""
    s = raw.strip().strip("\"'")
    if not s:
        return None
    m = SPICE_NUM_RE.match(s)
    if not m:
        return None
    base = float(m.group(1))
    suf = (m.group(2) or "").lower()
    return base * SPICE_SCALES.get(suf, 1.0)


def parse_spice_instance_params(netlist_text: str) -> Dict[str, Dict[str, float]]:
    """Extract normalized numeric parameters for SPICE primitive instances (M/R/C/L/V/I).

    Returns {instance_name_lower: {param_key_lower: float_value}}.
    For 2-pin passives/sources (R/C/L/V/I), positional value is normalized under key 'value'.
    """
    logical_lines: List[str] = []
    for raw in netlist_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("*"):
            continue
        # Strip inline semicolon/dollar comments safely
        line = re.split(r"\s+[;$]", line, maxsplit=1)[0].strip()
        if not line:
            continue
        if line.startswith("+") and logical_lines:
            logical_lines[-1] = logical_lines[-1] + " " + line[1:].strip()
        else:
            logical_lines.append(line)

    out: Dict[str, Dict[str, float]] = {}
    for line in logical_lines:
        if line.startswith("."):
            continue
        tokens = line.split()
        if len(tokens) < 4:
            continue
        name = tokens[0]
        prefix = name[0].lower()
        if prefix not in ("m", "r", "c", "l", "v", "i"):
            continue
        params: Dict[str, float] = {}
        positional: List[str] = []
        # Skip device name + known pin tokens (4 pins + model for M; 2 pins for R/C/L/V/I)
        start_idx = 5 if prefix == "m" else 3
        i = start_idx
        while i < len(tokens):
            tok = tokens[i]
            if "=" in tok:
                k, v = tok.split("=", 1)
                num = parse_spice_number(v)
                if num is not None:
                    params[k.strip().lower()] = num
            elif tok.lower() == "dc" and i + 1 < len(tokens):
                num = parse_spice_number(tokens[i + 1])
                if num is not None:
                    params["value"] = num
                    i += 1
            else:
                positional.append(tok)
            i += 1
        if prefix in ("r", "c", "l", "v", "i") and "value" not in params:
            for ptok in positional:
                num = parse_spice_number(ptok)
                if num is not None:
                    params["value"] = num
                    break
        out[name.lower()] = params
    return out


def validate_driver_report(report: Dict[str, Any], exported_path: Path) -> List[str]:
    """Anti-false-green validation of Analog Canvas `.driver.json` and exported file."""
    errors: List[str] = []
    if report.get("error"):
        errors.append(f"driver reported runtime error: {report.get('error')}")
    if report.get("import") != "ready":
        errors.append(
            f"driver import status is {report.get('import')!r}, expected 'ready' "
            f"(diagnostics={report.get('importDiagnostics')}, messages={report.get('importMessages')})"
        )
    if report.get("export") != "ready":
        errors.append(f"driver export status is {report.get('export')!r}, expected 'ready'")
    for msg in report.get("importMessages") or []:
        errors.append(f"driver import error diagnostic: {msg}")
    if not exported_path.is_file():
        errors.append(f"exported netlist missing at {exported_path}")
    else:
        txt = exported_path.read_text(encoding="utf-8", errors="replace")
        if not txt.strip():
            errors.append(f"exported netlist is empty: {exported_path}")
        if "@RNL" not in txt:
            errors.append(f"exported netlist lost @RNL drawing records: {exported_path}")
    return errors


def _canonical_level_signature(level: Dict[str, Any]) -> Dict[str, Any]:
    host = level.get("host") or {}
    ports = sorted(str(p).lower() for p in (host.get("ports") or []))
    devices: Dict[str, Dict[str, Any]] = {}
    # Map net_name -> set of (inst_id, term_label) for directed/3+ pin devices
    directed_net_groups: Dict[str, Set[Tuple[str, str]]] = {}
    # Store 2-pin symmetric passives (R/C/L) separately so mirrored orientations still compare cleanly
    symmetric_two_pin: Dict[str, Tuple[str, str]] = {}

    for inst in host.get("instances") or []:
        iid = str(inst.get("id") or "").lstrip("#").lower()
        itype = str(inst.get("type") or "").lower()
        master = str(inst.get("master") or "").lower()
        terms = inst.get("terminals") or []
        devices[iid] = {
            "type": itype,
            "master": master,
            "terminal_count": len(terms),
        }
        is_sym_passive = len(terms) == 2 and (
            itype in ("resistor", "capacitor", "inductor", "res", "cap", "ind")
            or iid[:1] in ("r", "c", "l")
        )
        if is_sym_passive:
            n0 = str(terms[0].get("net") or "").lstrip("&").lower()
            n1 = str(terms[1].get("net") or "").lstrip("&").lower()
            symmetric_two_pin[iid] = (n0, n1)
        for idx, t in enumerate(terms):
            net = str(t.get("net") or "").lstrip("&").lower()
            tlabel = str(t.get("name") or t.get("n") or idx).lower()
            if not is_sym_passive:
                directed_net_groups.setdefault(net, set()).add((iid, tlabel))

    # Build canonical net IDs from directed pin partitions, then attach symmetric 2-pin endpoints
    # by mapping each net to its canonical partition key (or sorted attached passive set).
    net_to_key: Dict[str, FrozenSet[Tuple[str, str]]] = {}
    for net, pins in directed_net_groups.items():
        net_to_key[net] = frozenset(pins)

    # Include any net that only touches symmetric 2-pin devices
    all_nets: Set[str] = set(directed_net_groups.keys())
    for n0, n1 in symmetric_two_pin.values():
        all_nets.add(n0)
        all_nets.add(n1)

    # Build full connectivity partition over ALL pins using symmetric pin markers for 2-pin passives
    full_groups: Dict[str, Set[Tuple[str, str]]] = {n: set(directed_net_groups.get(n, set())) for n in all_nets}
    for iid, (n0, n1) in symmetric_two_pin.items():
        full_groups[n0].add((iid, "*"))
        full_groups[n1].add((iid, "*"))

    partitions: Set[FrozenSet[Tuple[str, str]]] = {
        frozenset(pins) for pins in full_groups.values() if pins
    }
    return {
        "kind": str(level.get("kind") or ""),
        "name": str(level.get("name") or "").lower() if level.get("kind") != "file" else "<file>",
        "ports": ports,
        "devices": devices,
        "net_partitions": partitions,
    }


def compare_snapshots_and_params(
    input_snapshot: Dict[str, Any],
    exported_snapshot: Dict[str, Any],
    input_text: str,
    exported_text: str,
) -> List[str]:
    """Compare RNL snapshots (ports, devices, connectivity, drawings) and SPICE numeric params."""
    errors: List[str] = []

    if exported_snapshot.get("failed"):
        errors.append(f"exported rnl snapshot failed: {exported_snapshot.get('failed')}")
    exp_diags = [
        d for d in (exported_snapshot.get("diagnostics") or [])
        if str(d.get("severity") or "").lower() in ("error", "violation")
    ]
    if exp_diags:
        errors.append(f"exported rnl snapshot reported {len(exp_diags)} error/violation diagnostics: {exp_diags[:3]}")

    in_levels = input_snapshot.get("levels") or []
    exp_levels = exported_snapshot.get("levels") or []
    if len(in_levels) != len(exp_levels):
        errors.append(f"level count mismatch: input={len(in_levels)}, exported={len(exp_levels)}")
        return errors

    for in_lvl, exp_lvl in zip(in_levels, exp_levels):
        in_sig = _canonical_level_signature(in_lvl)
        exp_sig = _canonical_level_signature(exp_lvl)
        lvl_label = in_sig["name"]

        if in_sig["ports"] != exp_sig["ports"]:
            errors.append(f"level {lvl_label}: ports mismatch input={in_sig['ports']} vs exported={exp_sig['ports']}")

        if set(in_sig["devices"].keys()) != set(exp_sig["devices"].keys()):
            errors.append(
                f"level {lvl_label}: devices mismatch input={sorted(in_sig['devices'])} "
                f"vs exported={sorted(exp_sig['devices'])}"
            )
        else:
            for dev_id, in_dev in in_sig["devices"].items():
                exp_dev = exp_sig["devices"][dev_id]
                if in_dev["type"] != exp_dev["type"]:
                    errors.append(
                        f"level {lvl_label}: device '{dev_id}' type mismatch "
                        f"input={in_dev['type']!r} vs exported={exp_dev['type']!r}"
                    )
                if in_dev["master"] and in_dev["master"] != exp_dev["master"]:
                    errors.append(
                        f"level {lvl_label}: device '{dev_id}' master mismatch "
                        f"input={in_dev['master']!r} vs exported={exp_dev['master']!r}"
                    )
                if in_dev["terminal_count"] != exp_dev["terminal_count"]:
                    errors.append(
                        f"level {lvl_label}: device '{dev_id}' terminal_count mismatch "
                        f"input={in_dev['terminal_count']} vs exported={exp_dev['terminal_count']}"
                    )

        if in_sig["net_partitions"] != exp_sig["net_partitions"]:
            only_in = sorted(sorted(g) for g in (in_sig["net_partitions"] - exp_sig["net_partitions"]))
            only_exp = sorted(sorted(g) for g in (exp_sig["net_partitions"] - in_sig["net_partitions"]))
            errors.append(
                f"level {lvl_label}: net connectivity mismatch; input-only={only_in[:3]}, exported-only={only_exp[:3]}"
            )

        # Verify exported drawing model still contains schematic objects/wires
        exp_model = exp_lvl.get("model") or {}
        obj_cnt = len(exp_model.get("objects") or [])
        wire_cnt = len(exp_model.get("wires") or [])
        if obj_cnt == 0:
            errors.append(f"level {lvl_label}: exported RNL drawing model has 0 placed objects")
        if wire_cnt == 0:
            errors.append(f"level {lvl_label}: exported RNL drawing model has 0 wires")

    # Verify key SPICE numeric parameters survived round-trip
    in_params = parse_spice_instance_params(input_text)
    exp_params = parse_spice_instance_params(exported_text)
    for dev_id, pmap in in_params.items():
        if dev_id not in exp_params:
            errors.append(f"parameters missing for device '{dev_id}' in exported netlist")
            continue
        emap = exp_params[dev_id]
        for k, expected_val in pmap.items():
            if k not in emap:
                errors.append(f"device '{dev_id}': parameter '{k}' missing in exported netlist (expected {expected_val})")
            elif not math.isclose(expected_val, emap[k], rel_tol=1e-6, abs_tol=1e-18):
                errors.append(
                    f"device '{dev_id}': parameter '{k}' mismatch input={expected_val} vs exported={emap[k]}"
                )

    return errors


def discover_fixture_cases(fixtures_dir: Path) -> List[Tuple[str, str]]:
    cases: List[Tuple[str, str]] = []
    for case_dir in sorted(p for p in fixtures_dir.iterdir() if p.is_dir()):
        for f in sorted(case_dir.rglob("*")):
            if f.is_file() and f.suffix.lower() in NETLIST_EXTS:
                cases.append((case_dir.name, f.relative_to(case_dir).as_posix()))
    return cases


def _run_rnl(rnl_bin: Path, args: Sequence[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(rnl_bin), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def render_summary_markdown(report: Dict[str, Any]) -> str:
    status_badge = "PASS" if report.get("ok") else "FAIL"
    lines = [
        f"## External Interoperability Check: Analog Canvas (`{status_badge}`)",
        "",
        f"- **Tool**: `analog-canvas` (`cascode-ai/analog-canvas` @ `{report.get('upstream_ref') or 'local'}`)",
        f"- **PlainAnalog Release**: `{report.get('release_tag') or 'local'}` (`{report.get('rnl_version') or 'unknown'}`)",
        f"- **Fixtures Checked**: `{report.get('case_count', 0)}`",
        "",
        "| Case | Entry | Driver Import | Driver Export | `rnl check --offline` | Topology & Params | Result |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in report.get("cases") or []:
        res = "PASS" if c.get("ok") else "FAIL"
        lines.append(
            f"| `{c['case']}` | `{c['entry']}` | `{c.get('driver_import')}` | `{c.get('driver_export')}` "
            f"| `{c.get('rnl_check_rc')}` | `{'ok' if not c.get('equivalence_errors') else 'mismatch'}` | **{res}** |"
        )
    if report.get("errors"):
        lines.extend(["", "### Failures", ""])
        for e in report["errors"]:
            lines.append(f"- {e}")
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="run_check.py",
        description="Run headless RNL 0.4 round-trip interoperability check for cascode-ai/analog-canvas.",
    )
    p.add_argument("--rnl-bin", required=True, type=Path, help="Path to PlainAnalog rnl CLI binary")
    p.add_argument("--canvas-dir", required=True, type=Path, help="Path to checked-out cascode-ai/analog-canvas repo")
    p.add_argument(
        "--fixtures-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "fixtures",
        help="Path to public zero-NDA RNL 0.4 fixtures directory",
    )
    p.add_argument("--out-dir", type=Path, help="Optional output directory for driver reports and exported netlists")
    p.add_argument("--release-tag", default="", help="PlainAnalog release tag being tested (for reporting)")
    p.add_argument("--upstream-ref", default="", help="Analog Canvas Git ref being tested (for reporting)")
    p.add_argument("--summary-md", type=Path, help="Write Markdown summary report to PATH")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary on stdout")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    rnl_bin = args.rnl_bin.expanduser().resolve()
    canvas_dir = args.canvas_dir.expanduser().resolve()
    fixtures_dir = args.fixtures_dir.expanduser().resolve()

    if not rnl_bin.is_file():
        print(f"infra-error: rnl binary not found at {rnl_bin}", file=sys.stderr)
        return 2
    if not (canvas_dir / CONFORMANCE_TEST_REL).is_file():
        print(f"infra-error: Analog Canvas conformance test missing at {canvas_dir / CONFORMANCE_TEST_REL}", file=sys.stderr)
        return 2
    pkg_dir = canvas_dir / CANVAS_PKG_DIR_REL
    if not list(pkg_dir.glob("analog-canvas-extensions-*.rnl")):
        print(f"infra-error: Canvas RNL extension package not found under {pkg_dir}", file=sys.stderr)
        return 2
    pnpm_bin = shutil.which("pnpm")
    if not pnpm_bin:
        print("infra-error: pnpm is not on PATH", file=sys.stderr)
        return 2

    cases = discover_fixture_cases(fixtures_dir)
    if not cases:
        print(f"infra-error: no fixtures found under {fixtures_dir}", file=sys.stderr)
        return 2

    rnl_ver_proc = _run_rnl(rnl_bin, ["--version"])
    if rnl_ver_proc.returncode != 0:
        print(f"infra-error: rnl --version failed (rc={rnl_ver_proc.returncode}): {rnl_ver_proc.stderr}", file=sys.stderr)
        return 2
    rnl_version = rnl_ver_proc.stdout.strip().splitlines()[0] if rnl_ver_proc.stdout.strip() else "unknown"

    td_obj: Optional[tempfile.TemporaryDirectory] = None
    if args.out_dir:
        out_dir = args.out_dir.expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        td_obj = tempfile.TemporaryDirectory(prefix="pa-canvas-interop-")
        out_dir = Path(td_obj.name)

    try:
        env = os.environ.copy()
        env["RNL_CONF_CORPUS"] = str(fixtures_dir)
        env["RNL_CONF_OUT"] = str(out_dir)

        vproc = subprocess.run(
            [pnpm_bin, "exec", "vitest", "run", CONFORMANCE_TEST_REL],
            cwd=canvas_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )

        top_errors: List[str] = []
        if vproc.returncode != 0:
            top_errors.append(
                f"vitest conformance driver exited with code {vproc.returncode}: "
                f"{(vproc.stderr or vproc.stdout).strip()[-1000:]}"
            )

        case_reports: List[Dict[str, Any]] = []
        for case_name, entry_rel in cases:
            flat_name = entry_rel.replace("/", "__")
            driver_json_path = out_dir / case_name / f"{flat_name}.driver.json"
            exported_path = out_dir / case_name / flat_name
            input_path = fixtures_dir / case_name / entry_rel
            c_errors: List[str] = []
            eq_errors: List[str] = []
            driver_import = None
            driver_export = None
            rnl_check_rc: Optional[int] = None

            if not driver_json_path.is_file():
                c_errors.append(f"missing driver report: {driver_json_path}")
            else:
                drv = json.loads(driver_json_path.read_text(encoding="utf-8"))
                driver_import = drv.get("import")
                driver_export = drv.get("export")
                c_errors.extend(validate_driver_report(drv, exported_path))

            if not c_errors and exported_path.is_file():
                chk = _run_rnl(rnl_bin, ["check", str(exported_path), "--offline", "--package-dir", str(pkg_dir)])
                rnl_check_rc = chk.returncode
                if chk.returncode != 0:
                    c_errors.append(
                        f"rnl check --offline failed on {exported_path.name} (rc={chk.returncode}): "
                        f"{(chk.stdout + chr(10) + chk.stderr).strip()[:1000]}"
                    )

                in_snap_proc = _run_rnl(rnl_bin, ["snapshot", str(input_path), "--parts", "host,model", "--offline"])
                exp_snap_proc = _run_rnl(
                    rnl_bin,
                    ["snapshot", str(exported_path), "--parts", "host,model", "--offline", "--package-dir", str(pkg_dir)],
                )
                if in_snap_proc.returncode != 0:
                    c_errors.append(f"input rnl snapshot failed: {in_snap_proc.stderr[:400]}")
                elif exp_snap_proc.returncode != 0:
                    c_errors.append(f"exported rnl snapshot failed: {exp_snap_proc.stderr[:400]}")
                else:
                    in_snap = json.loads(in_snap_proc.stdout)
                    exp_snap = json.loads(exp_snap_proc.stdout)
                    eq_errors = compare_snapshots_and_params(
                        in_snap,
                        exp_snap,
                        input_path.read_text(encoding="utf-8"),
                        exported_path.read_text(encoding="utf-8"),
                    )
                    c_errors.extend(eq_errors)

            case_ok = len(c_errors) == 0
            if not case_ok:
                for ce in c_errors:
                    top_errors.append(f"[{case_name}/{entry_rel}] {ce}")
            case_reports.append({
                "case": case_name,
                "entry": entry_rel,
                "ok": case_ok,
                "driver_import": driver_import,
                "driver_export": driver_export,
                "rnl_check_rc": rnl_check_rc,
                "equivalence_errors": eq_errors,
                "errors": c_errors,
            })

        report = {
            "schema": CHECK_SCHEMA,
            "ok": len(top_errors) == 0,
            "tool": "analog-canvas",
            "release_tag": args.release_tag,
            "upstream_ref": args.upstream_ref,
            "rnl_version": rnl_version,
            "vitest_rc": vproc.returncode,
            "case_count": len(case_reports),
            "cases": case_reports,
            "errors": top_errors,
        }

        summary_md = render_summary_markdown(report)
        if args.summary_md:
            args.summary_md.parent.mkdir(parents=True, exist_ok=True)
            with args.summary_md.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(summary_md)

        if args.as_json:
            print(json.dumps(report, indent=2))
        else:
            print(summary_md)

        return 0 if report["ok"] else 1
    finally:
        if td_obj is not None:
            td_obj.cleanup()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
