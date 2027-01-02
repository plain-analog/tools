#!/usr/bin/env python3
"""PlainAnalog read-only headless physical verification CLI (pa-verify).

Exposes ONLY read-only verification subcommands (`drc`, `lvs`, `pex`,
`self-test`, `version`) with zero GUI and zero layout-authoring commands.

Backends encapsulated strictly under `<prefix>/engines/pv-runtime/`:
  1. Python `klayout.db` / `klayout.rdb` / `klayout.pex` wheels (`site-packages/`)
     - Used for synthetic Python-deck PDKs (`mock180`..`mock28`) and 2.5D `pex`.
  2. Headless Qt-less KLayout `pv-engine` (`bin/strmrun(.exe)` + bundled Ruby)
     - Used for open foundry Ruby DRC/LVS decks (`sky130A`, `gf180mcuD`, etc.).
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
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CLI_VERSION = "0.2.0"
RUNTIME_DIR = Path(__file__).resolve().parent
PREFIX_DIR = RUNTIME_DIR.parent.parent
SITE_PACKAGES = RUNTIME_DIR / "site-packages"

DRC_SCHEMA = "plain-analog-verify-drc/1"
LVS_SCHEMA = "plain-analog-verify-lvs/1"
PEX_SCHEMA = "plain-analog-verify-pex/1"
PEX_STACK_SCHEMA = "plain-analog-pex-stack/1"
VERSION_SCHEMA = "plain-analog-verify-version/1"
SELFTEST_SCHEMA = "plain-analog-verify-selftest/1"


# ---------------------------------------------------------------------------
# Runtime discovery helpers
# ---------------------------------------------------------------------------


def _inject_runtime() -> Path:
    if SITE_PACKAGES.is_dir() and str(SITE_PACKAGES) not in sys.path:
        sys.path.insert(0, str(SITE_PACKAGES))
    return SITE_PACKAGES


def _load_python_runtime():
    sp = _inject_runtime()
    try:
        import klayout  # type: ignore
        import klayout.db as db  # type: ignore
        return klayout, db, sp
    except Exception as exc:
        raise RuntimeError(f"Failed to load headless Python verification runtime ({exc})") from exc


def _try_load_klayout_pex():
    _inject_runtime()
    try:
        import klayout.pex as pex  # type: ignore
        return pex
    except Exception:
        return None


def _python_runtime_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if SITE_PACKAGES.is_dir():
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(SITE_PACKAGES) + (os.pathsep + existing if existing else "")
    return env


def _locate_pv_engine(runtime_dir: Path = RUNTIME_DIR) -> Tuple[Optional[Path], Dict[str, Any]]:
    meta_path = runtime_dir / "engine-meta.json"
    meta: Dict[str, Any] = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    strmrun_rel = meta.get("strmrun_rel") or ("bin/strmrun.exe" if os.name == "nt" else "bin/strmrun")
    cand = runtime_dir / str(strmrun_rel)
    if cand.is_file():
        return cand, meta
    for fallback in ("bin/strmrun.exe", "bin/strmrun"):
        p = runtime_dir / fallback
        if p.is_file():
            return p, meta
    return None, meta


def _build_strmrun_env(runtime_dir: Path, meta: Dict[str, Any]) -> Dict[str, str]:
    env = os.environ.copy()
    bin_dir = str(runtime_dir / "bin")
    env["PATH"] = bin_dir + (os.pathsep + env.get("PATH", "") if env.get("PATH") else "")

    ruby_paths: List[str] = [str(runtime_dir)]
    for rel in meta.get("ruby_lib_paths") or []:
        p = runtime_dir / str(rel)
        if p.is_dir():
            ruby_paths.append(str(p))
    if len(ruby_paths) == 1:
        for rel in ("lib/ruby/stdlib", "lib/ruby/arch"):
            p = runtime_dir / rel
            if p.is_dir():
                ruby_paths.append(str(p))
        gems_dir = runtime_dir / "lib" / "ruby" / "gems"
        if gems_dir.is_dir():
            for child in sorted(gems_dir.iterdir()):
                if child.is_dir():
                    ruby_paths.append(str(child))
    env["RUBYLIB"] = os.pathsep.join(ruby_paths)

    compat_mod = str(meta.get("compat_preload") or "pa_strmrun_compat")
    compat_file = runtime_dir / f"{compat_mod}.rb"
    if compat_file.is_file():
        env["RUBYOPT"] = f"--disable-gems -r{compat_mod}"
    else:
        env["RUBYOPT"] = "--disable-gems"

    klayout_ver = str(meta.get("klayout_version") or "")
    if klayout_ver:
        env["PA_VERIFY_KLAYOUT_VERSION"] = klayout_ver
    return env


def _emit_error(msg: str, as_json: bool, schema: Optional[str] = None) -> int:
    if as_json:
        payload: Dict[str, Any] = {"ok": False, "error": msg}
        if schema:
            payload = {"schema": schema, **payload}
        print(json.dumps(payload, indent=2))
    else:
        print(f"error: {msg}", file=sys.stderr)
    return 2


def _resolve_pdk_dir(pdk_arg: str, prefix_dir: Path = PREFIX_DIR) -> Tuple[Path, Dict[str, Any]]:
    raw = Path(pdk_arg).expanduser()
    if raw.is_dir():
        pdk_dir = raw.resolve()
    else:
        cand = (prefix_dir / "pdks" / pdk_arg).resolve()
        if cand.is_dir():
            pdk_dir = cand
        else:
            raise FileNotFoundError(
                f"PDK directory not found: {pdk_arg!r} (checked path and {prefix_dir / 'pdks' / pdk_arg})"
            )
    meta: Dict[str, Any] = {}
    pdk_json = pdk_dir / "pdk.json"
    if pdk_json.is_file():
        meta = json.loads(pdk_json.read_text(encoding="utf-8"))
    return pdk_dir, meta


def _safe_pdk_subpath(pdk_dir: Path, rel_path: str) -> Path:
    resolved = (pdk_dir / rel_path).resolve()
    if pdk_dir != resolved and pdk_dir not in resolved.parents:
        raise ValueError(f"Unsafe path outside PDK root: {rel_path!r}")
    return resolved


def _detect_top_cell_from_gds(gds_path: Path) -> Optional[str]:
    try:
        _, db, _ = _load_python_runtime()
        ly = db.Layout()
        ly.read(str(gds_path))
        top_cells = list(ly.top_cells())
        if len(top_cells) == 1:
            return str(top_cells[0].name)
        if top_cells:
            return str(top_cells[0].name)
    except Exception:
        pass
    return None


def _parse_var_overrides(raw_vars: Sequence[str]) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for item in raw_vars:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE for --var, got {item!r}")
        k, v = item.split("=", 1)
        k = k.strip()
        if not k:
            raise ValueError(f"Empty variable name in --var {item!r}")
        result[k] = v
    return result


# ---------------------------------------------------------------------------
# PDK Verification Engine Dispatch Resolution
# ---------------------------------------------------------------------------


def _default_strmrun_vars(pdk_id: str, op: str) -> Dict[str, str]:
    pid = pdk_id.lower()
    if op == "drc":
        if "sky130" in pid:
            return {
                "input": "{input}",
                "top_cell": "{top}",
                "report": "{report}",
                "feol": "true",
                "beol": "true",
                "offgrid": "true",
            }
        if "gf180" in pid:
            return {
                "input": "{input}",
                "topcell": "{top}",
                "report": "{report}",
                "variant": "D",
                "run_mode": "deep",
                "workers": "1",
            }
        return {"input": "{input}", "top_cell": "{top}", "report": "{report}"}

    # op == "lvs"
    if "sky130" in pid:
        return {
            "input": "{input}",
            "top_cell": "{top}",
            "schematic": "{schematic}",
            "report": "{report}",
            "target_netlist": "{extracted}",
            "lvs_sub": "VSS",
            "run_mode": "deep",
        }
    if "gf180" in pid:
        return {
            "input": "{input}",
            "topcell": "{top}",
            "schematic": "{schematic}",
            "report": "{report}",
            "target_netlist": "{extracted}",
            "metal_top": "11K",
            "metal_level": "5LM",
            "mim_option": "B",
            "mim_cap": "2",
            "run_mode": "deep",
        }
    return {
        "input": "{input}",
        "top_cell": "{top}",
        "schematic": "{schematic}",
        "report": "{report}",
        "target_netlist": "{extracted}",
    }


def _find_deck_in_capability(pdk_dir: Path, cap: Dict[str, Any], op: str) -> Optional[Path]:
    exts = (".drc", ".lydrc") if op == "drc" else (".lvs", ".lylvs")
    for key in ("deck", "script", "klayout_deck", "entry"):
        val = cap.get(key)
        if isinstance(val, str) and val.strip():
            cand = _safe_pdk_subpath(pdk_dir, val.strip())
            if cand.is_file():
                return cand
    entries = cap.get("entries")
    if isinstance(entries, list):
        for ent in entries:
            if not isinstance(ent, str):
                continue
            low = ent.lower()
            if any(low.endswith(ext) for ext in exts):
                cand = _safe_pdk_subpath(pdk_dir, ent)
                if cand.is_file():
                    return cand
    return None


def resolve_verification_dispatch(
    pdk_dir: Path,
    meta: Dict[str, Any],
    op: str,
    deck_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Determine whether PDK uses Python `klayout.db` runner or headless `strmrun` Ruby deck."""
    caps = meta.get("capabilities") if isinstance(meta.get("capabilities"), dict) else {}
    cap = caps.get(op) if isinstance(caps.get(op), dict) else {}
    ver_section = meta.get("verification") if isinstance(meta.get("verification"), dict) else {}
    pdk_id = str(meta.get("id") or pdk_dir.name)

    if deck_override:
        dp = Path(deck_override).expanduser()
        deck_path = dp.resolve() if dp.is_file() else _safe_pdk_subpath(pdk_dir, deck_override)
        if not deck_path.is_file():
            raise FileNotFoundError(f"Specified verification deck not found: {deck_override!r}")
        if deck_path.suffix.lower() == ".py":
            return {"runner": "python", "script": deck_path, "pdk_id": pdk_id}
        raw_vars = cap.get("vars") or cap.get("variables") or cap.get("args") or _default_strmrun_vars(pdk_id, op)
        return {"runner": "strmrun", "deck": deck_path, "vars": raw_vars, "pdk_id": pdk_id}

    explicit_runner = str(cap.get("runner") or "").strip().lower()

    if explicit_runner == "python":
        py_rel = str(cap.get("script") or ver_section.get("klayout_runner") or "verification/run_klayout.py")
        script = _safe_pdk_subpath(pdk_dir, py_rel)
        if not script.is_file():
            raise FileNotFoundError(f"PDK {pdk_id!r} declared Python runner not found at {py_rel!r}")
        return {"runner": "python", "script": script, "pdk_id": pdk_id}

    if explicit_runner == "strmrun":
        deck = _find_deck_in_capability(pdk_dir, cap, op)
        if deck is None:
            raise FileNotFoundError(f"PDK {pdk_id!r} declared runner='strmrun' for {op} without a valid deck file")
        raw_vars = cap.get("vars") or cap.get("variables") or cap.get("args") or _default_strmrun_vars(pdk_id, op)
        return {"runner": "strmrun", "deck": deck, "vars": raw_vars, "pdk_id": pdk_id}

    # Implicit dispatch: prefer verification/run_klayout.py if present, else Ruby deck via strmrun
    py_rel = str(ver_section.get("klayout_runner") or "verification/run_klayout.py")
    py_cand = _safe_pdk_subpath(pdk_dir, py_rel)
    if py_cand.is_file():
        return {"runner": "python", "script": py_cand, "pdk_id": pdk_id}

    deck = _find_deck_in_capability(pdk_dir, cap, op)
    if deck is not None:
        raw_vars = cap.get("vars") or cap.get("variables") or cap.get("args") or _default_strmrun_vars(pdk_id, op)
        return {"runner": "strmrun", "deck": deck, "vars": raw_vars, "pdk_id": pdk_id}

    raise FileNotFoundError(
        f"PDK {pdk_id!r} does not define a supported {op.upper()} runner (neither Python verification/run_klayout.py "
        f"nor a KLayout Ruby .{op} deck in pdk.json capabilities.{op})."
    )


def expand_strmrun_vars(
    raw_vars: Any,
    tokens: Dict[str, Optional[str]],
    overrides: Optional[Dict[str, str]] = None,
) -> List[Tuple[str, str]]:
    """Expand pdk.json variable templates ({input}, {top}, {schematic}, {report}, {extracted})."""
    pairs: Dict[str, str] = {}
    if isinstance(raw_vars, dict):
        items = list(raw_vars.items())
    elif isinstance(raw_vars, list):
        items = []
        for entry in raw_vars:
            if isinstance(entry, str) and "=" in entry:
                k, v = entry.split("=", 1)
                items.append((k.strip(), v))
    else:
        items = []

    for key, val in items:
        sval = str(val)
        # Omit optional variables referencing unset tokens (e.g. {top} when --top not available)
        referenced = re.findall(r"\{([a-zA-Z0-9_]+)\}", sval)
        if any(r in tokens and tokens[r] is None for r in referenced):
            continue
        expanded = sval
        for tname, tval in tokens.items():
            if tval is not None:
                expanded = expanded.replace("{" + tname + "}", tval)
        pairs[str(key)] = expanded

    if overrides:
        for k, v in overrides.items():
            pairs[k] = v

    return list(pairs.items())


# ---------------------------------------------------------------------------
# Report Parsers (.lyrdb XML & .lvsdb)
# ---------------------------------------------------------------------------


def _strip_klayout_quotes(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1]
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def parse_lyrdb_report(report_path: Path) -> Dict[str, Any]:
    """Parse a KLayout XML .lyrdb report into normalized rule violation counts."""
    if not report_path.is_file():
        return {
            "exists": False,
            "rules_checked": 0,
            "total_violations": 0,
            "violations": {},
            "categories": [],
        }

    root = ET.parse(report_path).getroot()
    if root.tag != "report-database":
        raise ValueError(f"Expected <report-database> root in {report_path}, got <{root.tag}>")

    cat_descs: Dict[str, str] = {}
    cat_order: List[str] = []

    def _walk_categories(parent: ET.Element, prefix: str = "") -> None:
        for cat in parent.findall("category"):
            name_el = cat.find("name")
            if name_el is None or not (name_el.text or "").strip():
                continue
            raw_name = _strip_klayout_quotes(name_el.text or "")
            full_name = f"{prefix}.{raw_name}" if prefix else raw_name
            desc_el = cat.find("description")
            desc = (desc_el.text or "").strip() if desc_el is not None else ""
            sub_cats = cat.find("categories")
            if sub_cats is not None and list(sub_cats.findall("category")):
                _walk_categories(sub_cats, full_name)
            else:
                if full_name not in cat_descs:
                    cat_order.append(full_name)
                cat_descs[full_name] = desc

    cats_el = root.find("categories")
    if cats_el is not None:
        _walk_categories(cats_el)

    counts: Dict[str, int] = {}
    total_items = 0
    for item in root.findall("./items/item"):
        total_items += 1
        cel = item.find("category")
        cname = _strip_klayout_quotes(cel.text or "UNKNOWN") if cel is not None else "UNKNOWN"
        counts[cname] = counts.get(cname, 0) + 1
        if cname not in cat_descs:
            cat_order.append(cname)
            cat_descs[cname] = ""

    violations = {k: v for k, v in sorted(counts.items()) if v > 0}
    categories = [
        {"name": name, "description": cat_descs.get(name, ""), "count": counts.get(name, 0)}
        for name in cat_order
    ]
    return {
        "exists": True,
        "rules_checked": len(cat_order),
        "total_violations": total_items,
        "violations": violations,
        "categories": categories,
    }


def _call_or_get(obj: Any, attr: str) -> Any:
    val = getattr(obj, attr, None)
    return val() if callable(val) else val


def _parse_lvsdb_with_klayout_db(report_path: Path) -> Optional[Dict[str, Any]]:
    try:
        _, db, _ = _load_python_runtime()
    except Exception:
        return None
    try:
        lvs = db.LayoutVsSchematic()
        lvs.read(str(report_path))
        xref = lvs.xref()
    except Exception:
        return None

    Status = db.NetlistCrossReference
    match_code = Status.Match
    warn_code = Status.MatchWithWarning

    circuits: List[Dict[str, Any]] = []
    total_mismatches = 0
    total_ext_devs = 0
    total_sch_devs = 0
    all_matched = True

    if xref is not None:
        for cp in xref.each_circuit_pair():
            ca = _call_or_get(cp, "first")
            cb = _call_or_get(cp, "second")
            st = _call_or_get(cp, "status")
            st_name = (
                "match"
                if st == match_code
                else ("match_with_warning" if st == warn_code else "mismatch")
            )
            if st not in (match_code, warn_code):
                all_matched = False

            m_nets = mm_nets = 0
            for np in xref.each_net_pair(cp):
                if _call_or_get(np, "status") in (match_code, warn_code):
                    m_nets += 1
                else:
                    mm_nets += 1

            m_devs = mm_devs = 0
            for dp in xref.each_device_pair(cp):
                if _call_or_get(dp, "first") is not None:
                    total_ext_devs += 1
                if _call_or_get(dp, "second") is not None:
                    total_sch_devs += 1
                if _call_or_get(dp, "status") in (match_code, warn_code):
                    m_devs += 1
                else:
                    mm_devs += 1

            m_pins = mm_pins = 0
            for pp in xref.each_pin_pair(cp):
                if _call_or_get(pp, "status") in (match_code, warn_code):
                    m_pins += 1
                else:
                    mm_pins += 1

            c_mm = mm_nets + mm_devs + mm_pins + (0 if st in (match_code, warn_code) else 1)
            total_mismatches += c_mm
            circuits.append(
                {
                    "layout_circuit": ca.name if ca is not None else None,
                    "reference_circuit": cb.name if cb is not None else None,
                    "status": st_name,
                    "matched_nets": m_nets,
                    "mismatched_nets": mm_nets,
                    "matched_devices": m_devs,
                    "mismatched_devices": mm_devs,
                    "matched_pins": m_pins,
                    "mismatched_pins": mm_pins,
                }
            )

    errors: List[str] = []
    try:
        for entry in lvs.each_log_entry():
            sev = _call_or_get(entry, "severity")
            msg = _call_or_get(entry, "message")
            if sev is not None and str(sev).lower() in ("error", "2", "3"):
                errors.append(str(msg or ""))
    except Exception:
        pass

    matched = bool(circuits) and all_matched and total_mismatches == 0 and not errors
    return {
        "exists": True,
        "parser": "klayout-db",
        "matched": matched,
        "mismatches": total_mismatches,
        "schematic_devices": total_sch_devs,
        "extracted_devices": total_ext_devs,
        "circuits": circuits,
        "errors": errors,
    }


def parse_lvsdb_report(report_path: Path) -> Dict[str, Any]:
    """Parse a KLayout .lvsdb report using klayout.db.LayoutVsSchematic with text fallback."""
    if not report_path.is_file():
        return {
            "exists": False,
            "parser": "none",
            "matched": False,
            "mismatches": 1,
            "schematic_devices": 0,
            "extracted_devices": 0,
            "circuits": [],
            "errors": [f"LVS report database was not produced at {report_path}"],
        }

    parsed = _parse_lvsdb_with_klayout_db(report_path)
    if parsed is not None:
        return parsed

    # Pure-Python text fallback for standard KLayout .lvsdb short/long syntax
    text = report_path.read_text(encoding="utf-8", errors="replace")
    mismatch_tokens = len(re.findall(r"\b(?:mismatch|nomatch|error)\b", text, re.IGNORECASE))
    # Short-format KLayout xref uses 'X(' blocks with 'C(' circuit status: 1=match, 2=warn, 3/4=mismatch/nomatch
    xref_errors = re.findall(r"^\s*E\((.+)\)\s*$", text, re.MULTILINE)
    # Match status tokens in KLayout short format inside xref: 'M(' = match, 'X(' = mismatch, 'N(' = nomatch
    has_xref = bool(re.search(r"(?:^|\n)\s*(?:xref|J)\s*\(", text))
    matched = has_xref and mismatch_tokens == 0 and len(xref_errors) == 0
    return {
        "exists": True,
        "parser": "text-fallback",
        "matched": matched,
        "mismatches": mismatch_tokens + len(xref_errors),
        "schematic_devices": 0,
        "extracted_devices": 0,
        "circuits": [],
        "errors": [e.strip() for e in xref_errors],
    }


# ---------------------------------------------------------------------------
# 2.5D RC Parasitic Extraction Engine (`pa-verify pex`)
# ---------------------------------------------------------------------------


def _sanitize_spice_id(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name.strip())
    if not cleaned:
        return "net"
    if cleaned[0].isdigit():
        cleaned = "n_" + cleaned
    return cleaned


def _edge_parallel_overlap_length(e1: Any, e2: Any) -> float:
    """Compute exact 1D projected overlap length (in DBU) between two facing edges."""
    dx = float(e1.p2.x - e1.p1.x)
    dy = float(e1.p2.y - e1.p1.y)
    len1 = math.hypot(dx, dy)
    if len1 <= 0.0:
        return 0.0
    ux, uy = dx / len1, dy / len1
    # Project e2 endpoints onto e1's axis (where e1 covers [0, len1])
    t1 = (float(e2.p1.x - e1.p1.x) * ux) + (float(e2.p1.y - e1.p1.y) * uy)
    t2 = (float(e2.p2.x - e1.p1.x) * ux) + (float(e2.p2.y - e1.p1.y) * uy)
    lo = max(0.0, min(t1, t2))
    hi = min(len1, max(t1, t2))
    return max(0.0, hi - lo)


def _estimate_polygon_squares(area_um2: float, perim_um: float) -> float:
    """Estimate effective resistor squares (L/W) from polygon area A and perimeter P.

    For a rectangle of width W and length L: P/2 = W + L and A = W * L,
    so W, L = (P/4) +/- sqrt((P/4)^2 - A). Returns L/W (>= 0.0).
    """
    if area_um2 <= 0.0 or perim_um <= 0.0:
        return 0.0
    half_p = perim_um * 0.5
    disc = (half_p * half_p) - (4.0 * area_um2)
    if disc <= 0.0:
        return 1.0
    root = math.sqrt(disc)
    w = max((half_p - root) * 0.5, 1e-4)
    length = (half_p + root) * 0.5
    return max(length / w, 0.25)


def _resolve_pex_stack_path(pdk_dir: Path, meta: Dict[str, Any], stack_override: Optional[str]) -> Path:
    if stack_override:
        p = Path(stack_override).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"PEX stack file not found: {stack_override!r}")
        return p
    caps = meta.get("capabilities") if isinstance(meta.get("capabilities"), dict) else {}
    pex_cap = caps.get("pex") if isinstance(caps.get("pex"), dict) else {}
    for key in ("stack", "stack_file", "config"):
        val = pex_cap.get(key)
        if isinstance(val, str) and val.strip():
            cand = _safe_pdk_subpath(pdk_dir, val.strip())
            if cand.is_file():
                return cand
    for ent in pex_cap.get("entries") or []:
        if isinstance(ent, str) and ent.lower().endswith("stack.json"):
            cand = _safe_pdk_subpath(pdk_dir, ent)
            if cand.is_file():
                return cand
    default_stack = pdk_dir / "verification" / "pex" / "stack.json"
    if default_stack.is_file():
        return default_stack
    raise FileNotFoundError(
        f"PDK {pdk_dir.name!r} does not define a declarative 2.5D PEX stack at verification/pex/stack.json "
        "(or pass --stack <path>)."
    )


def _resolve_region_spec(
    item: Any,
    layout: Any,
    cell: Any,
    raw_layer_regions: Dict[str, Any],
    db: Any,
) -> Any:
    if isinstance(item, str):
        if item in raw_layer_regions:
            return raw_layer_regions[item].dup()
        return db.Region()
    if isinstance(item, (list, tuple)) and len(item) == 2:
        li = layout.find_layer(int(item[0]), int(item[1]))
        if li is None or li < 0:
            return db.Region()
        return db.Region(cell.shapes(li)).merged()
    return db.Region()


def _build_exclusion_regions(
    stack: Dict[str, Any],
    layout: Any,
    cell: Any,
    raw_layer_regions: Dict[str, Any],
    db: Any,
) -> Dict[str, Any]:
    excl_by_layer: Dict[str, Any] = {}
    all_layer_names = [str(l["name"]) for l in stack.get("layers") or []]
    for rule in stack.get("exclude_device_regions") or []:
        if not isinstance(rule, dict):
            continue
        reg = db.Region()
        if "gds" in rule:
            reg = _resolve_region_spec(rule["gds"], layout, cell, raw_layer_regions, db)
        elif "layers" in rule and isinstance(rule["layers"], list) and rule["layers"]:
            op = str(rule.get("op") or "and").lower()
            parts = [_resolve_region_spec(spec, layout, cell, raw_layer_regions, db) for spec in rule["layers"]]
            reg = parts[0]
            for nxt in parts[1:]:
                if op == "or":
                    reg = reg | nxt
                elif op == "not":
                    reg = reg - nxt
                else:
                    reg = reg & nxt
        elif "layer_a" in rule and "layer_b" in rule:
            ra = _resolve_region_spec(rule["layer_a"], layout, cell, raw_layer_regions, db)
            rb = _resolve_region_spec(rule["layer_b"], layout, cell, raw_layer_regions, db)
            op = str(rule.get("op") or "and").lower()
            reg = (ra | rb) if op == "or" else ((ra - rb) if op == "not" else (ra & rb))
        elif "a" in rule and "b" in rule:
            ra = _resolve_region_spec(rule["a"], layout, cell, raw_layer_regions, db)
            rb = _resolve_region_spec(rule["b"], layout, cell, raw_layer_regions, db)
            reg = ra & rb

        if reg.is_empty():
            continue

        targets = rule.get("apply_to") or rule.get("subtract_from") or all_layer_names
        if isinstance(targets, str):
            targets = [targets]
        for tname in targets:
            ts = str(tname)
            if ts in excl_by_layer:
                excl_by_layer[ts] = (excl_by_layer[ts] | reg).merged()
            else:
                excl_by_layer[ts] = reg.merged()
    return excl_by_layer


def _format_spice_cap_fF(val_fF: float) -> str:
    return f"{val_fF:.6g}f"


def _format_spice_res_ohm(val_ohm: float) -> str:
    return f"{val_ohm:.6g}"


_COMMENT_LINE_RE = re.compile(r"^\s*(\*|//)(.*)$")
_RNL_HEADER_BODY_RE = re.compile(r"^\s*@RNL(?:\b|\(|$)", re.IGNORECASE)
_RNL_DIRECTIVE_BODY_RE = re.compile(
    r"^\s*@(?:RNL|VERSION|USE-PACKAGE|IMPORT|PACKAGE|SYMBOL|SET-SYMBOL|CELL|PLACE|WIRE|NET|PIN|LABEL|TEXT|ANNOTATE|GROUP|END)(?:\b|\(|$)",
    re.IGNORECASE,
)
_RNL_CONT_BODY_RE = re.compile(r"^\s*(?:\+|@|&|#|\{)")


def _scan_rnl_comment_body(
    body: str, brace_depth: int, paren_depth: int, in_string: bool
) -> Tuple[int, int, bool, bool, bool]:
    """Scan an RNL comment line body outside double-quoted strings.

    Returns (brace_depth, paren_depth, in_string, saw_open_brace, ended_with_semicolon).
    """
    saw_open_brace = False
    last_non_ws = ""
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            last_non_ws = ch
        elif ch == "{":
            brace_depth += 1
            saw_open_brace = True
            last_non_ws = ch
        elif ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
            last_non_ws = ch
        elif ch == "(":
            paren_depth += 1
            last_non_ws = ch
        elif ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            last_non_ws = ch
        elif not ch.isspace():
            last_non_ws = ch
        i += 1
    return brace_depth, paren_depth, in_string, saw_open_brace, (last_non_ws == ";")


def _strip_rnl_comment_lines(lines: List[str]) -> Tuple[List[str], int]:
    """Strip `* @RNL` / `// @RNL` records (including multi-line `{ ... }` blocks) while keeping electrical SPICE untouched."""
    kept: List[str] = []
    stripped = 0
    mode = "none"  # "none" | "brace" | "paren" | "backslash" | "stmt_pending"
    brace_depth = 0
    paren_depth = 0
    in_string = False

    for ln in lines:
        cm = _COMMENT_LINE_RE.match(ln)
        if not cm:
            # Never swallow non-comment electrical SPICE/Spectre statements
            mode = "none"
            brace_depth = 0
            paren_depth = 0
            in_string = False
            kept.append(ln)
            continue

        body = cm.group(2)
        ends_bs = body.rstrip().endswith("\\")

        if mode in ("brace", "paren", "backslash"):
            stripped += 1
            brace_depth, paren_depth, in_string, saw_open, ended_semi = _scan_rnl_comment_body(
                body, brace_depth, paren_depth, in_string
            )
            if brace_depth > 0:
                mode = "brace"
            elif paren_depth > 0:
                mode = "paren"
            elif ends_bs:
                mode = "backslash"
            elif saw_open or ended_semi:
                mode = "none"
            elif mode == "paren":
                # Closing `)` without `{` or `;` yet — allow `{` on the next comment line
                mode = "stmt_pending"
            else:
                mode = "none"
            continue

        if mode == "stmt_pending":
            if _RNL_CONT_BODY_RE.match(body) or _RNL_DIRECTIVE_BODY_RE.match(body):
                stripped += 1
                brace_depth, paren_depth, in_string, saw_open, ended_semi = _scan_rnl_comment_body(
                    body, brace_depth, paren_depth, in_string
                )
                if brace_depth > 0:
                    mode = "brace"
                elif paren_depth > 0:
                    mode = "paren"
                elif ends_bs:
                    mode = "backslash"
                elif saw_open or ended_semi:
                    mode = "none"
                else:
                    mode = "stmt_pending"
                continue
            mode = "none"
            brace_depth = 0
            paren_depth = 0
            in_string = False

        if _RNL_HEADER_BODY_RE.match(body) or _RNL_DIRECTIVE_BODY_RE.match(body):
            stripped += 1
            brace_depth, paren_depth, in_string, saw_open, ended_semi = _scan_rnl_comment_body(
                body, 0, 0, False
            )
            if brace_depth > 0:
                mode = "brace"
            elif paren_depth > 0:
                mode = "paren"
            elif ends_bs:
                mode = "backslash"
            elif saw_open or ended_semi:
                mode = "none"
            else:
                mode = "stmt_pending"
            continue

        kept.append(ln)

    return kept, stripped


def _emit_pex_spice(
    top_name: str,
    mode: str,
    substrate_net: str,
    gnd_caps_fF: Dict[str, float],
    ovl_caps_fF: Dict[Tuple[str, str], float],
    lat_caps_fF: Dict[Tuple[str, str], float],
    net_res_ohm: Dict[str, float],
    schematic_path: Optional[Path],
    out_path: Path,
) -> Dict[str, Any]:
    """Emit ngspice-simulatable post-layout SPICE file and return emission metadata."""
    cap_lines: List[str] = []
    res_lines: List[str] = []

    if schematic_path is not None:
        orig_lines = schematic_path.read_text(encoding="utf-8", errors="replace").splitlines()
        raw_lines, stripped_rnl_count = _strip_rnl_comment_lines(orig_lines)
        subckt_start = -1
        subckt_header_end = -1
        subckt_end = -1
        subckt_ports: List[str] = []
        subckt_name = top_name
        target_lo = top_name.lower()

        # Locate matching .subckt (prefer matching top_name, fallback to first .subckt)
        first_subckt: Optional[Tuple[int, int, int, List[str], str]] = None
        i = 0
        while i < len(raw_lines):
            toks = raw_lines[i].strip().split()
            if toks and toks[0].lower() == ".subckt" and len(toks) >= 2:
                sname_raw = toks[1]
                sname = sname_raw.lower()
                ports = [t for t in toks[2:] if "=" not in t]
                hdr_end = i
                while hdr_end + 1 < len(raw_lines) and raw_lines[hdr_end + 1].lstrip().startswith("+"):
                    hdr_end += 1
                    ctoks = raw_lines[hdr_end].lstrip()[1:].strip().split()
                    ports.extend(t for t in ctoks if "=" not in t)
                j = hdr_end + 1
                while j < len(raw_lines):
                    etoks = raw_lines[j].strip().split()
                    if etoks and etoks[0].lower() == ".ends":
                        break
                    j += 1
                if first_subckt is None:
                    first_subckt = (i, hdr_end, j, ports, sname_raw)
                if sname == target_lo:
                    subckt_start, subckt_header_end, subckt_end, subckt_ports, subckt_name = (
                        i,
                        hdr_end,
                        j,
                        ports,
                        sname_raw,
                    )
                    break
                i = j + 1
                continue
            i += 1

        if subckt_start < 0 and first_subckt is not None:
            subckt_start, subckt_header_end, subckt_end, subckt_ports, subckt_name = first_subckt

        if subckt_start < 0:
            raise ValueError(f"No .subckt definition found in schematic {schematic_path}")

        # Build case-insensitive map of schematic net names (ports + instance terminals)
        sch_net_map: Dict[str, str] = {}
        for p in subckt_ports:
            sch_net_map.setdefault(p.lower(), p)

        # Count terminal occurrences per net inside .subckt body for clean RC pi-network splitting
        body_lines = list(raw_lines[subckt_header_end + 1 : subckt_end])
        dev_pin_counts = {"m": 4, "q": 3, "j": 3, "r": 2, "c": 2, "l": 2, "d": 2, "v": 2, "i": 2}
        net_occurrences: Dict[str, int] = {}
        for ln in body_lines:
            s = ln.strip()
            if not s or s.startswith("*") or s.startswith(".") or s.startswith("+") or s.startswith("//"):
                continue
            toks = s.split()
            prefix = toks[0][0].lower()
            if prefix in dev_pin_counts:
                n_pins = dev_pin_counts[prefix]
                pin_toks = toks[1 : 1 + n_pins]
            elif prefix == "x" and len(toks) >= 3:
                # Subcircuit instance: Xname n1 n2 ... model [param=val ...]
                non_param = [t for t in toks[1:] if "=" not in t]
                pin_toks = non_param[:-1]
            else:
                pin_toks = []
            for pt in pin_toks:
                lo = pt.lower()
                sch_net_map.setdefault(lo, pt)
                net_occurrences[lo] = net_occurrences.get(lo, 0) + 1

        sub_lo = substrate_net.lower()
        sch_sub = sch_net_map.get(sub_lo, substrate_net)
        port_set_lo = {p.lower() for p in subckt_ports}
        active_nets_lo = set(sch_net_map.keys()) | {sub_lo}

        def _is_unmatched_synthetic(n: str) -> bool:
            lo = n.lower()
            return lo.startswith("n_pex_") and lo not in active_nets_lo

        def _map_net(n: str) -> str:
            return sch_net_map.get(n.lower(), n)

        omitted_nets: set = set()
        omitted_cap_fF = 0.0
        omitted_res_ohm = 0.0

        # In --mode rc, split non-substrate matched nets into symmetric RC pi-networks
        split_nets: Dict[str, str] = {}
        if mode == "rc":
            for net_name in sorted(net_res_ohm.keys()):
                r_val = net_res_ohm[net_name]
                lo = net_name.lower()
                if lo == sub_lo or r_val < 0.01:
                    continue
                if _is_unmatched_synthetic(net_name):
                    omitted_nets.add(net_name)
                    omitted_res_ohm += r_val
                    continue
                if lo not in sch_net_map:
                    continue
                mapped = sch_net_map[lo]
                int_node = f"{mapped}__pex_int"
                split_nets[lo] = int_node
                res_lines.append(f"R_pex_{_sanitize_spice_id(mapped)} {mapped} {int_node} {_format_spice_res_ohm(r_val)}")

            # Rewire device terminals cleanly so R_pex sits in series with zero floating nodes
            if split_nets:
                seen_internal: Dict[str, int] = {}
                rewired_body: List[str] = []
                for ln in body_lines:
                    s = ln.strip()
                    if not s or s.startswith("*") or s.startswith(".") or s.startswith("+") or s.startswith("//"):
                        rewired_body.append(ln)
                        continue
                    toks = s.split()
                    prefix = toks[0][0].lower()
                    if prefix in dev_pin_counts:
                        end_idx = min(1 + dev_pin_counts[prefix], len(toks))
                    elif prefix == "x" and len(toks) >= 3:
                        end_idx = 1
                        for k in range(1, len(toks)):
                            if "=" in toks[k]:
                                break
                            end_idx = k  # leave final non-param token (subckt model name) untouched
                    else:
                        end_idx = 1
                    for k in range(1, end_idx):
                        lo = toks[k].lower()
                        if lo in split_nets:
                            if lo in port_set_lo:
                                # Port keeps external pin name; internal devices connect to int_node
                                toks[k] = split_nets[lo]
                            else:
                                # Internal net: first connection stays on original node, rest on int_node
                                idx_seen = seen_internal.get(lo, 0)
                                seen_internal[lo] = idx_seen + 1
                                if idx_seen >= 1:
                                    toks[k] = split_nets[lo]
                    rewired_body.append(" ".join(toks))
                body_lines = rewired_body

        # Emit grounded capacitors (omitting unattached synthetic n_pex_* islands to prevent floating singular matrices)
        gnd_caps_emitted = 0
        for net_name in sorted(gnd_caps_fF.keys()):
            c_val = gnd_caps_fF[net_name]
            if c_val <= 1e-6 or net_name.lower() == sub_lo:
                continue
            if _is_unmatched_synthetic(net_name):
                omitted_nets.add(net_name)
                omitted_cap_fF += c_val
                continue
            mapped = _map_net(net_name)
            sid = _sanitize_spice_id(mapped)
            if net_name.lower() in split_nets:
                half = c_val * 0.5
                int_node = split_nets[net_name.lower()]
                cap_lines.append(f"C_pex_gnd_{sid}_a {mapped} {sch_sub} {_format_spice_cap_fF(half)}")
                cap_lines.append(f"C_pex_gnd_{sid}_b {int_node} {sch_sub} {_format_spice_cap_fF(half)}")
                gnd_caps_emitted += 2
            else:
                cap_lines.append(f"C_pex_gnd_{sid} {mapped} {sch_sub} {_format_spice_cap_fF(c_val)}")
                gnd_caps_emitted += 1

        for (n1, n2) in sorted(ovl_caps_fF.keys()):
            c_val = ovl_caps_fF[(n1, n2)]
            if c_val <= 1e-6:
                continue
            if _is_unmatched_synthetic(n1) or _is_unmatched_synthetic(n2):
                if _is_unmatched_synthetic(n1):
                    omitted_nets.add(n1)
                if _is_unmatched_synthetic(n2):
                    omitted_nets.add(n2)
                omitted_cap_fF += c_val
                continue
            m1, m2 = _map_net(n1), _map_net(n2)
            if m1.lower() == m2.lower():
                continue
            cap_lines.append(
                f"C_pex_ovl_{_sanitize_spice_id(m1)}_{_sanitize_spice_id(m2)} {m1} {m2} {_format_spice_cap_fF(c_val)}"
            )

        for (n1, n2) in sorted(lat_caps_fF.keys()):
            c_val = lat_caps_fF[(n1, n2)]
            if c_val <= 1e-6:
                continue
            if _is_unmatched_synthetic(n1) or _is_unmatched_synthetic(n2):
                if _is_unmatched_synthetic(n1):
                    omitted_nets.add(n1)
                if _is_unmatched_synthetic(n2):
                    omitted_nets.add(n2)
                omitted_cap_fF += c_val
                continue
            m1, m2 = _map_net(n1), _map_net(n2)
            if m1.lower() == m2.lower():
                continue
            cap_lines.append(
                f"C_pex_lat_{_sanitize_spice_id(m1)}_{_sanitize_spice_id(m2)} {m1} {m2} {_format_spice_cap_fF(c_val)}"
            )

        pex_notes: List[str] = []
        pex_warnings: List[str] = []
        if stripped_rnl_count > 0:
            pex_notes.append(
                f"* [pa-verify pex] stripped {stripped_rnl_count} schematic RNL comment line(s) from extracted netlist"
            )
        if omitted_nets:
            pex_notes.append(
                f"* [pa-verify pex] omitted {len(omitted_nets)} unlabeled internal metal cluster(s) "
                f"(total C={round(omitted_cap_fF, 4):.6g} fF, R={round(omitted_res_ohm, 4):.6g} ohm) "
                "not matched to schematic nets"
            )
        if (
            gnd_caps_emitted > 0
            and sub_lo not in sch_net_map
            and sub_lo not in port_set_lo
            and sub_lo not in {"0", "gnd", "gnd!"}
        ):
            sub_warn = (
                f"substrate_net '{substrate_net}' is not referenced in schematic subcircuit '{subckt_name}'; "
                f"tie it in the testbench (e.g. .global {substrate_net} and Vsub {substrate_net} 0 0) "
                "or override substrate_net via --stack to avoid a floating node."
            )
            pex_notes.append(f"* NOTE: {sub_warn}")
            pex_warnings.append(sub_warn)

        pex_block = [
            "* --- PlainAnalog pa-verify pex (2.5D) ---",
            *pex_notes,
            *res_lines,
            *cap_lines,
            "* --- End pa-verify pex ---",
        ]
        out_lines = [
            *raw_lines[: subckt_header_end + 1],
            *body_lines,
            *pex_block,
            *raw_lines[subckt_end:],
        ]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8", newline="\n")
        return {
            "capacitors_count": len(cap_lines),
            "resistors_count": len(res_lines),
            "omitted_unmatched_nets": sorted(omitted_nets),
            "omitted_cap_fF": round(omitted_cap_fF, 4),
            "omitted_res_ohm": round(omitted_res_ohm, 4),
            "stripped_rnl_lines": stripped_rnl_count,
            "warnings": pex_warnings,
        }

    # Standalone parasitic subcircuit output (when --schematic is omitted)
    sub_lo = substrate_net.lower()
    all_nets: List[str] = sorted(
        {
            substrate_net,
            *gnd_caps_fF.keys(),
            *(n for pair in ovl_caps_fF for n in pair),
            *(n for pair in lat_caps_fF for n in pair),
            *net_res_ohm.keys(),
        }
    )
    split_nets_standalone: Dict[str, str] = {}
    if mode == "rc":
        for net_name in sorted(net_res_ohm.keys()):
            r_val = net_res_ohm[net_name]
            if net_name.lower() == sub_lo or r_val < 0.01:
                continue
            int_node = f"{net_name}__pex_int"
            split_nets_standalone[net_name] = int_node
            res_lines.append(f"R_pex_{_sanitize_spice_id(net_name)} {net_name} {int_node} {_format_spice_res_ohm(r_val)}")

    for net_name in sorted(gnd_caps_fF.keys()):
        c_val = gnd_caps_fF[net_name]
        if c_val <= 1e-6 or net_name.lower() == sub_lo:
            continue
        sid = _sanitize_spice_id(net_name)
        if net_name in split_nets_standalone:
            half = c_val * 0.5
            int_node = split_nets_standalone[net_name]
            cap_lines.append(f"C_pex_gnd_{sid}_a {net_name} {substrate_net} {_format_spice_cap_fF(half)}")
            cap_lines.append(f"C_pex_gnd_{sid}_b {int_node} {substrate_net} {_format_spice_cap_fF(half)}")
        else:
            cap_lines.append(f"C_pex_gnd_{sid} {net_name} {substrate_net} {_format_spice_cap_fF(c_val)}")

    for (n1, n2) in sorted(ovl_caps_fF.keys()):
        c_val = ovl_caps_fF[(n1, n2)]
        if c_val > 1e-6 and n1.lower() != n2.lower():
            cap_lines.append(
                f"C_pex_ovl_{_sanitize_spice_id(n1)}_{_sanitize_spice_id(n2)} {n1} {n2} {_format_spice_cap_fF(c_val)}"
            )

    for (n1, n2) in sorted(lat_caps_fF.keys()):
        c_val = lat_caps_fF[(n1, n2)]
        if c_val > 1e-6 and n1.lower() != n2.lower():
            cap_lines.append(
                f"C_pex_lat_{_sanitize_spice_id(n1)}_{_sanitize_spice_id(n2)} {n1} {n2} {_format_spice_cap_fF(c_val)}"
            )

    sub_name = f"{_sanitize_spice_id(top_name)}_pex"
    header = f".subckt {sub_name} {' '.join(all_nets)}"
    lines = [
        f"* PlainAnalog pa-verify pex (2.5D, mode={mode}) extracted from {top_name}",
        header,
        *res_lines,
        *cap_lines,
        f".ends {sub_name}",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return {
        "capacitors_count": len(cap_lines),
        "resistors_count": len(res_lines),
        "omitted_unmatched_nets": [],
        "omitted_cap_fF": 0.0,
        "omitted_res_ohm": 0.0,
        "stripped_rnl_lines": 0,
        "warnings": [],
    }


def run_pex_extraction(
    pdk_dir: Path,
    pdk_meta: Dict[str, Any],
    gds_path: Path,
    out_path: Path,
    schematic_path: Optional[Path] = None,
    top_cell: Optional[str] = None,
    mode: str = "c",
    coupling: bool = True,
    stack_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute 2.5D RC parasitic extraction using klayout.db (+ optional klayout.pex)."""
    _, db, _ = _load_python_runtime()
    stack_path = _resolve_pex_stack_path(pdk_dir, pdk_meta, stack_override)
    stack = json.loads(stack_path.read_text(encoding="utf-8"))
    if stack.get("schema") != PEX_STACK_SCHEMA:
        raise ValueError(
            f"Invalid PEX stack schema {stack.get('schema')!r} in {stack_path}; expected {PEX_STACK_SCHEMA!r}"
        )

    substrate_net = str(stack.get("substrate_net") or "VSS")
    layer_defs: List[Dict[str, Any]] = list(stack.get("layers") or [])
    via_defs: List[Dict[str, Any]] = list(stack.get("vias") or [])
    overlap_defs: List[Dict[str, Any]] = list(stack.get("overlaps") or [])
    if not layer_defs:
        raise ValueError(f"PEX stack {stack_path} defines zero conductive layers")

    ly = db.Layout()
    ly.read(str(gds_path))
    cell = ly.cell(top_cell) if top_cell else ly.top_cell()
    if cell is None:
        raise ValueError(f"Top cell {top_cell!r} not found in {gds_path}")
    cell_name = str(cell.name)
    dbu = float(ly.dbu or stack.get("dbu_um") or 0.001)
    cell.flatten(True)

    # Read raw conductive polygons before device-region exclusion
    raw_layer_regions: Dict[str, Any] = {}
    layer_by_name: Dict[str, Dict[str, Any]] = {}
    for ldef in layer_defs:
        lname = str(ldef["name"])
        layer_by_name[lname] = ldef
        gds_pair = ldef["gds"]
        li = ly.find_layer(int(gds_pair[0]), int(gds_pair[1]))
        if li is not None and li >= 0:
            raw_layer_regions[lname] = db.Region(cell.shapes(li)).merged()
        else:
            raw_layer_regions[lname] = db.Region()

    exclusions = _build_exclusion_regions(stack, ly, cell, raw_layer_regions, db)

    # Build a clean working Layout for exact LayoutToNetlist connectivity extraction
    work_ly = db.Layout()
    work_ly.dbu = dbu
    work_top = work_ly.create_cell(cell_name)

    used_work_layers: List[int] = []
    cond_work_li: Dict[str, int] = {}
    cond_regions: Dict[str, Any] = {}
    text_work_li: Dict[str, int] = {}
    via_work_li: Dict[str, int] = {}
    via_regions: Dict[str, Any] = {}

    next_lid = 1
    for ldef in layer_defs:
        lname = str(ldef["name"])
        reg = raw_layer_regions[lname]
        if lname in exclusions:
            reg = (reg - exclusions[lname]).merged()
        cond_regions[lname] = reg
        wli = work_ly.layer(next_lid, 0)
        next_lid += 1
        if not reg.is_empty():
            work_top.shapes(wli).insert(reg)
        cond_work_li[lname] = wli
        used_work_layers.append(wli)

        # Collect net labels from label_gds (or conductive gds layer text labels)
        tli = work_ly.layer(next_lid, 0)
        next_lid += 1
        lbl_specs: List[Sequence[int]] = []
        raw_lbl = ldef.get("label_gds")
        if isinstance(raw_lbl, list) and raw_lbl:
            if isinstance(raw_lbl[0], list):
                lbl_specs.extend(raw_lbl)
            elif len(raw_lbl) == 2:
                lbl_specs.append(raw_lbl)
        gds_pair = ldef["gds"]
        if list(gds_pair) not in [list(x) for x in lbl_specs]:
            lbl_specs.append(gds_pair)
        for pair in lbl_specs:
            src_li = ly.find_layer(int(pair[0]), int(pair[1]))
            if src_li is None or src_li < 0:
                continue
            for sh in cell.shapes(src_li).each():
                if sh.is_text():
                    work_top.shapes(tli).insert(sh.text)
        text_work_li[lname] = tli
        used_work_layers.append(tli)

    for vdef in via_defs:
        vname = str(vdef["name"])
        vgds = vdef["gds"]
        src_li = ly.find_layer(int(vgds[0]), int(vgds[1]))
        vreg = db.Region(cell.shapes(src_li)).merged() if (src_li is not None and src_li >= 0) else db.Region()
        # Clip vias against post-exclusion lower & upper conductor regions so vias inside excluded
        # MOM/MIM device bodies cannot create conductor-less orphan n_pex_* islands.
        if not vreg.is_empty():
            lowers = [str(x) for x in (vdef["lower"] if isinstance(vdef["lower"], list) else [vdef["lower"]])]
            uppers = [str(x) for x in (vdef["upper"] if isinstance(vdef["upper"], list) else [vdef["upper"]])]
            lo_keys = [lo for lo in lowers if lo in cond_regions]
            up_keys = [up for up in uppers if up in cond_regions]
            if lo_keys:
                lo_reg = db.Region()
                for lo in lo_keys:
                    lo_reg = lo_reg | cond_regions[lo]
                vreg = vreg & lo_reg
            if up_keys and not vreg.is_empty():
                up_reg = db.Region()
                for up in up_keys:
                    up_reg = up_reg | cond_regions[up]
                vreg = vreg & up_reg
            if not vreg.is_empty():
                vreg = vreg.merged()
        via_regions[vname] = vreg
        vli = work_ly.layer(next_lid, 0)
        next_lid += 1
        if not vreg.is_empty():
            work_top.shapes(vli).insert(vreg)
        via_work_li[vname] = vli
        used_work_layers.append(vli)

    l2n = db.LayoutToNetlist(db.RecursiveShapeIterator(work_ly, work_top, used_work_layers))
    l2n_cond: Dict[str, Any] = {}
    for ldef in layer_defs:
        lname = str(ldef["name"])
        c_reg = l2n.make_polygon_layer(cond_work_li[lname], lname)
        t_reg = l2n.make_text_layer(text_work_li[lname], f"{lname}_LBL")
        l2n.connect(c_reg)
        l2n.connect(c_reg, t_reg)
        l2n_cond[lname] = c_reg

    l2n_via: Dict[str, Any] = {}
    for vdef in via_defs:
        vname = str(vdef["name"])
        v_reg = l2n.make_polygon_layer(via_work_li[vname], vname)
        l2n_via[vname] = v_reg
        lowers = vdef["lower"] if isinstance(vdef["lower"], list) else [vdef["lower"]]
        uppers = vdef["upper"] if isinstance(vdef["upper"], list) else [vdef["upper"]]
        for lo in lowers:
            if str(lo) in l2n_cond:
                l2n.connect(l2n_cond[str(lo)], v_reg)
        for up in uppers:
            if str(up) in l2n_cond:
                l2n.connect(v_reg, l2n_cond[str(up)])

    l2n.extract_netlist()
    nl = l2n.netlist()
    top_ckt = nl.top_circuit() if nl is not None else None
    if top_ckt is None:
        raise RuntimeError(f"LayoutToNetlist produced no top circuit for {cell_name}")

    # Collect per-net, per-layer Regions
    net_names: List[str] = []
    net_layer_regions: Dict[Tuple[str, str], Any] = {}
    used_names: Dict[str, int] = {}
    net_obj_by_name: Dict[str, Any] = {}

    for idx, net in enumerate(top_ckt.each_net(), start=1):
        raw_name = (net.name or "").strip()
        if not raw_name:
            raw_name = f"n_pex_{net.cluster_id if hasattr(net, 'cluster_id') else idx}"
        if raw_name in used_names:
            used_names[raw_name] += 1
            nname = f"{raw_name}_{used_names[raw_name]}"
        else:
            used_names[raw_name] = 1
            nname = raw_name
        net_names.append(nname)
        net_obj_by_name[nname] = net
        for lname, c_reg in l2n_cond.items():
            sh = l2n.shapes_of_net(net, c_reg, True)
            if sh is None:
                reg = db.Region()
            elif isinstance(sh, db.Region):
                reg = sh.merged()
            else:
                reg = db.Region(sh).merged()
            if not reg.is_empty():
                net_layer_regions[(nname, lname)] = reg

    sub_lo = substrate_net.lower()
    gnd_caps_fF: Dict[str, float] = {}
    ovl_caps_fF: Dict[Tuple[str, str], float] = {}
    lat_caps_fF: Dict[Tuple[str, str], float] = {}

    # 1. Grounded area + perimeter fringe capacitance
    for (nname, lname), reg in net_layer_regions.items():
        if nname.lower() == sub_lo:
            continue
        ldef = layer_by_name[lname]
        c_area = float(ldef.get("c_area_fF_um2") or 0.0)
        c_fringe = float(ldef.get("c_fringe_fF_um") or 0.0)
        area_um2 = float(reg.area()) * (dbu * dbu)
        perim_um = float(reg.perimeter()) * dbu
        c_gnd = (area_um2 * c_area) + (perim_um * c_fringe)
        if c_gnd > 0.0:
            gnd_caps_fF[nname] = gnd_caps_fF.get(nname, 0.0) + c_gnd

    # 2. Inter-layer overlap capacitance
    for odef in overlap_defs:
        lo_name = str(odef["lower"])
        up_name = str(odef["upper"])
        c_ovl_coeff = float(odef.get("c_overlap_fF_um2") or 0.0)
        if c_ovl_coeff <= 0.0:
            continue
        lo_nets = [(n, net_layer_regions[(n, lo_name)]) for n in net_names if (n, lo_name) in net_layer_regions]
        up_nets = [(n, net_layer_regions[(n, up_name)]) for n in net_names if (n, up_name) in net_layer_regions]
        for n1, r1 in lo_nets:
            bb1 = r1.bbox()
            for n2, r2 in up_nets:
                if n1.lower() == n2.lower():
                    continue
                if not bb1.overlaps(r2.bbox()):
                    continue
                ovl = r1 & r2
                if ovl.is_empty():
                    continue
                area_um2 = float(ovl.area()) * (dbu * dbu)
                c_val = area_um2 * c_ovl_coeff
                if c_val <= 0.0:
                    continue
                if n1.lower() == sub_lo:
                    gnd_caps_fF[n2] = gnd_caps_fF.get(n2, 0.0) + c_val
                elif n2.lower() == sub_lo:
                    gnd_caps_fF[n1] = gnd_caps_fF.get(n1, 0.0) + c_val
                elif coupling:
                    pair = (n1, n2) if n1 < n2 else (n2, n1)
                    ovl_caps_fF[pair] = ovl_caps_fF.get(pair, 0.0) + c_val

    # 3. Same-layer lateral coupling capacitance
    for ldef in layer_defs:
        lname = str(ldef["name"])
        c_lat_min = float(ldef.get("c_lateral_fF_um_at_min_s") or 0.0)
        max_dist_um = float(ldef.get("max_coupling_dist_um") or 0.0)
        min_space_um = max(float(ldef.get("min_space_um") or dbu), dbu)
        if c_lat_min <= 0.0 or max_dist_um <= 0.0:
            continue
        max_dist_dbu = max(1, round(max_dist_um / dbu))
        present = [(n, net_layer_regions[(n, lname)]) for n in net_names if (n, lname) in net_layer_regions]
        for idx1 in range(len(present)):
            n1, r1 = present[idx1]
            bb1_exp = r1.bbox().enlarged(max_dist_dbu)
            for idx2 in range(idx1 + 1, len(present)):
                n2, r2 = present[idx2]
                if not bb1_exp.overlaps(r2.bbox()):
                    continue
                if not coupling and n1.lower() != sub_lo and n2.lower() != sub_lo:
                    continue
                eps = r1.separation_check(r2, max_dist_dbu)
                if len(eps) == 0:
                    continue
                c_lat_total = 0.0
                for ep in eps.each():
                    dist_um = max(float(ep.distance()) * dbu, min_space_um)
                    proj_len_um = _edge_parallel_overlap_length(ep.first, ep.second) * dbu
                    if proj_len_um <= 0.0:
                        proj_len_um = min(float(ep.first.length()), float(ep.second.length())) * dbu
                    c_lat_total += c_lat_min * proj_len_um * (min_space_um / dist_um)
                if c_lat_total <= 0.0:
                    continue
                if n1.lower() == sub_lo:
                    gnd_caps_fF[n2] = gnd_caps_fF.get(n2, 0.0) + c_lat_total
                elif n2.lower() == sub_lo:
                    gnd_caps_fF[n1] = gnd_caps_fF.get(n1, 0.0) + c_lat_total
                elif coupling:
                    pair = (n1, n2) if n1 < n2 else (n2, n1)
                    lat_caps_fF[pair] = lat_caps_fF.get(pair, 0.0) + c_lat_total

    # 4. Lumped interconnect resistance estimation (--mode rc)
    net_res_ohm: Dict[str, float] = {}
    if mode == "rc":
        for nname in net_names:
            if nname.lower() == sub_lo:
                continue
            present_layers: List[Tuple[str, float, Any]] = []
            for ldef in layer_defs:
                lname = str(ldef["name"])
                reg = net_layer_regions.get((nname, lname))
                if reg is None or reg.is_empty():
                    continue
                r_sheet = float(ldef.get("r_sheet_ohm_sq") or 0.0)
                if r_sheet <= 0.0:
                    continue
                present_layers.append((lname, r_sheet, reg))

            min_r_sheet = min((rs for _, rs, _ in present_layers), default=0.0)
            r_total = 0.0
            for lname, r_sheet, reg in present_layers:
                # 4a. Same-net better-metal shunting: subtract overlapping strictly lower-r_sheet layers
                # on the same net before estimating resistance (full unmodified reg is kept for capacitance).
                better_reg = db.Region()
                for _, other_rs, other_reg in present_layers:
                    if other_rs < r_sheet:
                        better_reg = better_reg | other_reg
                reg_eff = (reg - better_reg).merged() if not better_reg.is_empty() else reg
                if reg_eff.is_empty():
                    continue

                poly_res: List[float] = []
                for poly in reg_eff.each():
                    a_um2 = float(poly.area()) * (dbu * dbu)
                    p_um = float(poly.perimeter()) * dbu
                    r_p = r_sheet * _estimate_polygon_squares(a_um2, p_um)
                    if r_p > 0.0:
                        poly_res.append(r_p)
                if not poly_res:
                    continue

                # 4b. High-r_sheet local layers strapped by a much lower-r_sheet metal bus on the same net
                # conduct in parallel across fingers/straps rather than in series; routing metals (and pure
                # local/poly nets with no upper metal) retain series summation.
                if min_r_sheet > 0.0 and r_sheet > 4.0 * min_r_sheet:
                    inv_sum = sum(1.0 / max(r_p, 1e-6) for r_p in poly_res)
                    r_layer = (1.0 / inv_sum) if inv_sum > 0.0 else 0.0
                else:
                    r_layer = sum(poly_res)
                r_total += r_layer

            # Add parallel via cut resistance for vias landing on this net
            for vdef in via_defs:
                vname = str(vdef["name"])
                r_via = float(vdef.get("r_via_ohm") or 0.0)
                if r_via <= 0.0:
                    continue
                v_reg = l2n_via.get(vname)
                if v_reg is None:
                    continue
                sh = l2n.shapes_of_net(net_obj_by_name[nname], v_reg, True)
                if sh is not None:
                    v_count = sh.count() if isinstance(sh, db.Region) else db.Region(sh).count()
                    if v_count > 0:
                        r_total += r_via / float(v_count)
            if r_total >= 0.01:
                net_res_ohm[nname] = round(r_total, 4)

    emit_info = _emit_pex_spice(
        top_name=cell_name,
        mode=mode,
        substrate_net=substrate_net,
        gnd_caps_fF=gnd_caps_fF,
        ovl_caps_fF=ovl_caps_fF,
        lat_caps_fF=lat_caps_fF,
        net_res_ohm=net_res_ohm,
        schematic_path=schematic_path,
        out_path=out_path,
    )
    cap_count = int(emit_info["capacitors_count"])
    res_count = int(emit_info["resistors_count"])

    # Per-net total capacitance summary (grounded + coupling attached to each net)
    per_net_cap: Dict[str, float] = {}
    for nname, val in gnd_caps_fF.items():
        if val > 1e-6:
            per_net_cap[nname] = per_net_cap.get(nname, 0.0) + val
    for (n1, n2), val in list(ovl_caps_fF.items()) + list(lat_caps_fF.items()):
        if val > 1e-6:
            per_net_cap[n1] = per_net_cap.get(n1, 0.0) + val
            per_net_cap[n2] = per_net_cap.get(n2, 0.0) + val

    per_net_cap_rounded = {k: round(v, 4) for k, v in sorted(per_net_cap.items())}
    total_cap_fF = round(
        sum(v for v in gnd_caps_fF.values() if v > 1e-6)
        + sum(v for v in ovl_caps_fF.values() if v > 1e-6)
        + sum(v for v in lat_caps_fF.values() if v > 1e-6),
        4,
    )

    return {
        "schema": PEX_SCHEMA,
        "ok": True,
        "pdk": str(pdk_meta.get("id") or pdk_dir.name),
        "top": cell_name,
        "mode": mode,
        "coupling": coupling,
        "substrate_net": substrate_net,
        "stack_file": str(stack_path),
        "nets_extracted": len(net_names),
        "total_cap_fF": total_cap_fF,
        "capacitors_count": cap_count,
        "resistors_count": res_count,
        "omitted_unmatched_nets": emit_info["omitted_unmatched_nets"],
        "omitted_cap_fF": emit_info["omitted_cap_fF"],
        "omitted_res_ohm": emit_info["omitted_res_ohm"],
        "stripped_rnl_lines": emit_info["stripped_rnl_lines"],
        "warnings": list(emit_info.get("warnings") or []),
        "per_net_cap_fF": per_net_cap_rounded,
        "per_net_res_ohm": {k: net_res_ohm[k] for k in sorted(net_res_ohm)},
        "out_file": str(out_path.resolve()),
    }


# ---------------------------------------------------------------------------
# CLI Subcommands
# ---------------------------------------------------------------------------


def _probe_strmrun_health() -> Dict[str, Any]:
    strmrun, meta = _locate_pv_engine(RUNTIME_DIR)
    if strmrun is None:
        return {"installed": False, "ok": False, "path": None, "klayout_version": None, "ruby_version": None}
    env = _build_strmrun_env(RUNTIME_DIR, meta)
    try:
        with tempfile.TemporaryDirectory(prefix="pa-strmrun-probe-") as td:
            rb = Path(td) / "probe.rb"
            rb.write_text(
                "require 'logger'\n"
                "require 'json'\n"
                "puts JSON.generate({ok: true, ruby: RUBY_VERSION, app: RBA::Application.instance.version})\n",
                encoding="utf-8",
                newline="\n",
            )
            proc = subprocess.run(
                [str(strmrun), str(rb)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                last = proc.stdout.strip().splitlines()[-1]
                info = json.loads(last)
                return {
                    "installed": True,
                    "ok": bool(info.get("ok")),
                    "path": str(strmrun),
                    "klayout_version": str(meta.get("klayout_version") or info.get("app") or ""),
                    "ruby_version": str(info.get("ruby") or meta.get("ruby_version") or ""),
                }
            return {
                "installed": True,
                "ok": False,
                "path": str(strmrun),
                "klayout_version": meta.get("klayout_version"),
                "ruby_version": meta.get("ruby_version"),
                "error": (proc.stderr or proc.stdout)[:300],
            }
    except Exception as exc:
        return {
            "installed": True,
            "ok": False,
            "path": str(strmrun),
            "klayout_version": meta.get("klayout_version"),
            "ruby_version": meta.get("ruby_version"),
            "error": str(exc),
        }


def _cmd_version(as_json: bool) -> int:
    try:
        klayout, _, sp = _load_python_runtime()
    except Exception as exc:
        return _emit_error(str(exc), as_json, schema=VERSION_SCHEMA)
    rt_ver = getattr(klayout, "__version__", "unknown")
    pyver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    strmrun, meta = _locate_pv_engine(RUNTIME_DIR)
    pex_mod = _try_load_klayout_pex()
    payload = {
        "schema": VERSION_SCHEMA,
        "ok": True,
        "cli_version": CLI_VERSION,
        "runtime": "klayout-db",
        "runtime_version": rt_ver,
        "python": pyver,
        "site_packages": str(sp) if sp.is_dir() else None,
        "pex_supported": True,
        "klayout_pex_module": pex_mod is not None,
        "strmrun_available": strmrun is not None,
        "strmrun_version": meta.get("klayout_version") if strmrun else None,
        "strmrun_ruby_version": meta.get("ruby_version") if strmrun else None,
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        eng = f", pv-engine {meta.get('klayout_version')} (ruby {meta.get('ruby_version')})" if strmrun else ", pv-engine not installed"
        print(f"pa-verify {CLI_VERSION} (runtime klayout-db {rt_ver}, python {pyver}{eng})")
    return 0


def _cmd_drc(
    pdk: str,
    gds: str,
    top: Optional[str],
    report: Optional[str],
    deck_override: Optional[str],
    raw_vars: Sequence[str],
    as_json: bool,
) -> int:
    try:
        pdk_dir, meta = _resolve_pdk_dir(pdk)
        dispatch = resolve_verification_dispatch(pdk_dir, meta, "drc", deck_override=deck_override)
        var_overrides = _parse_var_overrides(raw_vars)
    except Exception as exc:
        return _emit_error(str(exc), as_json, schema=DRC_SCHEMA)

    gds_path = Path(gds).expanduser().resolve()
    if not gds_path.is_file():
        return _emit_error(f"GDS file not found: {gds}", as_json, schema=DRC_SCHEMA)

    if dispatch["runner"] == "python":
        cmd: List[str] = [sys.executable, str(dispatch["script"]), "drc", "--gds", str(gds_path)]
        if top:
            cmd.extend(["--top", top])
        if as_json:
            cmd.append("--json")
            proc = subprocess.run(
                cmd,
                env=_python_runtime_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                raw = json.loads(proc.stdout)
                viols = raw.get("violations") if isinstance(raw.get("violations"), dict) else {}
                normalized = {
                    "schema": DRC_SCHEMA,
                    "engine": "python-klayout-db",
                    "pdk": dispatch["pdk_id"],
                    "total_violations": sum(int(v) for v in viols.values()),
                    **raw,
                }
                print(json.dumps(normalized, indent=2))
                return 0 if normalized.get("ok") else 1
            except Exception:
                if proc.stdout:
                    print(proc.stdout)
                if proc.stderr:
                    print(proc.stderr, file=sys.stderr)
                return proc.returncode
        return subprocess.run(cmd, env=_python_runtime_env()).returncode

    # strmrun Ruby DRC deck execution
    strmrun, eng_meta = _locate_pv_engine(RUNTIME_DIR)
    if strmrun is None:
        return _emit_error(
            f"Headless pv-engine (strmrun) is not installed under {RUNTIME_DIR}. "
            "Install a PlainAnalog release with pv-engine support to run Ruby DRC decks "
            f"(required by PDK {dispatch['pdk_id']!r}).",
            as_json,
            schema=DRC_SCHEMA,
        )

    eff_top = top or _detect_top_cell_from_gds(gds_path)
    deck_path: Path = dispatch["deck"]
    with tempfile.TemporaryDirectory(prefix="pa-verify-drc-") as td:
        report_path = Path(report).expanduser().resolve() if report else (Path(td) / "drc_report.lyrdb")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        tokens = {
            "input": str(gds_path),
            "gds": str(gds_path),
            "top": eff_top,
            "report": str(report_path),
            "pdk_dir": str(pdk_dir),
            "deck_dir": str(deck_path.parent),
        }
        var_pairs = expand_strmrun_vars(dispatch["vars"], tokens, overrides=var_overrides)
        cmd = [str(strmrun)]
        for k, v in var_pairs:
            cmd.extend(["-v", f"{k}={v}"])
        cmd.append(str(deck_path))

        proc = subprocess.run(
            cmd,
            cwd=str(deck_path.parent),
            env=_build_strmrun_env(RUNTIME_DIR, eng_meta),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        parsed = parse_lyrdb_report(report_path) if report_path.is_file() else {
            "exists": False,
            "rules_checked": 0,
            "total_violations": 0,
            "violations": {},
            "categories": [],
        }
        ok = bool(proc.returncode == 0 and parsed["exists"] and parsed["total_violations"] == 0)
        payload: Dict[str, Any] = {
            "schema": DRC_SCHEMA,
            "ok": ok,
            "pdk": dispatch["pdk_id"],
            "engine": "pv-engine-strmrun",
            "top": eff_top,
            "deck": str(deck_path),
            "rules_checked": parsed["rules_checked"],
            "total_violations": parsed["total_violations"],
            "violations": parsed["violations"],
            "categories": parsed["categories"],
            "report_file": str(report_path) if report else None,
            "strmrun_returncode": proc.returncode,
        }
        if proc.returncode != 0 or not parsed["exists"]:
            payload["error"] = (proc.stderr or proc.stdout).strip()[-800:] or f"strmrun exited with code {proc.returncode}"

        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            state = "CLEAN" if ok else "VIOLATIONS/ERROR"
            print(
                f"pa-verify drc [{state}] pdk={dispatch['pdk_id']} top={eff_top or '-'} "
                f"rules={parsed['rules_checked']} violations={parsed['total_violations']}"
            )
            for rname, cnt in parsed["violations"].items():
                print(f"  - {rname}: {cnt}")
            if "error" in payload:
                print(payload["error"], file=sys.stderr)
        return 0 if ok else 1


def _cmd_lvs(
    pdk: str,
    gds: str,
    schematic: str,
    top: Optional[str],
    subckt: Optional[str],
    report: Optional[str],
    extracted: Optional[str],
    deck_override: Optional[str],
    raw_vars: Sequence[str],
    as_json: bool,
) -> int:
    try:
        pdk_dir, meta = _resolve_pdk_dir(pdk)
        dispatch = resolve_verification_dispatch(pdk_dir, meta, "lvs", deck_override=deck_override)
        var_overrides = _parse_var_overrides(raw_vars)
    except Exception as exc:
        return _emit_error(str(exc), as_json, schema=LVS_SCHEMA)

    gds_path = Path(gds).expanduser().resolve()
    if not gds_path.is_file():
        return _emit_error(f"GDS file not found: {gds}", as_json, schema=LVS_SCHEMA)
    sch_path = Path(schematic).expanduser().resolve()
    if not sch_path.is_file():
        return _emit_error(f"Schematic netlist not found: {schematic}", as_json, schema=LVS_SCHEMA)

    if dispatch["runner"] == "python":
        effective_subckt = subckt or top
        if not effective_subckt:
            return _emit_error("LVS requires --subckt <name> (or --top <cell>)", as_json, schema=LVS_SCHEMA)
        cmd: List[str] = [sys.executable, str(dispatch["script"]), "lvs", "--gds", str(gds_path)]
        if top:
            cmd.extend(["--top", top])
        cmd.extend(["--schematic", str(sch_path), "--subckt", effective_subckt])
        if as_json:
            cmd.append("--json")
            proc = subprocess.run(
                cmd,
                env=_python_runtime_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                raw = json.loads(proc.stdout)
                normalized = {
                    "schema": LVS_SCHEMA,
                    "engine": "python-klayout-db",
                    "pdk": dispatch["pdk_id"],
                    "matched": bool(raw.get("ok")),
                    **raw,
                }
                print(json.dumps(normalized, indent=2))
                return 0 if normalized.get("ok") else 1
            except Exception:
                if proc.stdout:
                    print(proc.stdout)
                if proc.stderr:
                    print(proc.stderr, file=sys.stderr)
                return proc.returncode
        return subprocess.run(cmd, env=_python_runtime_env()).returncode

    # strmrun Ruby LVS deck execution
    strmrun, eng_meta = _locate_pv_engine(RUNTIME_DIR)
    if strmrun is None:
        return _emit_error(
            f"Headless pv-engine (strmrun) is not installed under {RUNTIME_DIR}. "
            "Install a PlainAnalog release with pv-engine support to run Ruby LVS decks "
            f"(required by PDK {dispatch['pdk_id']!r}).",
            as_json,
            schema=LVS_SCHEMA,
        )

    eff_top = top or subckt or _detect_top_cell_from_gds(gds_path)
    eff_subckt = subckt or eff_top
    deck_path: Path = dispatch["deck"]
    with tempfile.TemporaryDirectory(prefix="pa-verify-lvs-") as td:
        report_path = Path(report).expanduser().resolve() if report else (Path(td) / "lvs_report.lvsdb")
        extracted_path = Path(extracted).expanduser().resolve() if extracted else (Path(td) / "extracted.cir")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        extracted_path.parent.mkdir(parents=True, exist_ok=True)
        tokens = {
            "input": str(gds_path),
            "gds": str(gds_path),
            "top": eff_top,
            "subckt": eff_subckt,
            "schematic": str(sch_path),
            "report": str(report_path),
            "extracted": str(extracted_path),
            "pdk_dir": str(pdk_dir),
            "deck_dir": str(deck_path.parent),
        }
        var_pairs = expand_strmrun_vars(dispatch["vars"], tokens, overrides=var_overrides)
        cmd = [str(strmrun)]
        for k, v in var_pairs:
            cmd.extend(["-v", f"{k}={v}"])
        cmd.append(str(deck_path))

        proc = subprocess.run(
            cmd,
            cwd=str(deck_path.parent),
            env=_build_strmrun_env(RUNTIME_DIR, eng_meta),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        parsed = parse_lvsdb_report(report_path)
        ok = bool(proc.returncode == 0 and parsed["exists"] and parsed["matched"] and parsed["mismatches"] == 0)
        payload: Dict[str, Any] = {
            "schema": LVS_SCHEMA,
            "ok": ok,
            "matched": bool(parsed["matched"]),
            "pdk": dispatch["pdk_id"],
            "engine": "pv-engine-strmrun",
            "top": eff_top,
            "subckt": eff_subckt,
            "deck": str(deck_path),
            "schematic_devices": parsed["schematic_devices"],
            "extracted_devices": parsed["extracted_devices"],
            "mismatches": parsed["mismatches"],
            "circuits": parsed["circuits"],
            "errors": parsed["errors"],
            "report_file": str(report_path) if report else None,
            "extracted_file": str(extracted_path) if extracted else None,
            "strmrun_returncode": proc.returncode,
        }
        if proc.returncode != 0 or not parsed["exists"]:
            tail = (proc.stderr or proc.stdout).strip()[-800:]
            if tail:
                payload["error"] = tail

        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            state = "MATCH" if ok else "MISMATCH/ERROR"
            print(
                f"pa-verify lvs [{state}] pdk={dispatch['pdk_id']} top={eff_top or '-'} "
                f"ext_devs={parsed['extracted_devices']} sch_devs={parsed['schematic_devices']} "
                f"mismatches={parsed['mismatches']}"
            )
            if "error" in payload:
                print(payload["error"], file=sys.stderr)
        return 0 if ok else 1


def _cmd_pex(
    pdk: str,
    gds: str,
    out: str,
    schematic: Optional[str],
    top: Optional[str],
    mode: str,
    coupling: bool,
    stack_override: Optional[str],
    as_json: bool,
) -> int:
    try:
        pdk_dir, meta = _resolve_pdk_dir(pdk)
    except Exception as exc:
        return _emit_error(str(exc), as_json, schema=PEX_SCHEMA)

    gds_path = Path(gds).expanduser().resolve()
    if not gds_path.is_file():
        return _emit_error(f"GDS file not found: {gds}", as_json, schema=PEX_SCHEMA)
    sch_path: Optional[Path] = None
    if schematic:
        sch_path = Path(schematic).expanduser().resolve()
        if not sch_path.is_file():
            return _emit_error(f"Schematic netlist not found: {schematic}", as_json, schema=PEX_SCHEMA)
    out_path = Path(out).expanduser().resolve()

    try:
        result = run_pex_extraction(
            pdk_dir=pdk_dir,
            pdk_meta=meta,
            gds_path=gds_path,
            out_path=out_path,
            schematic_path=sch_path,
            top_cell=top,
            mode=mode,
            coupling=coupling,
            stack_override=stack_override,
        )
    except Exception as exc:
        return _emit_error(str(exc), as_json, schema=PEX_SCHEMA)

    if as_json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"pa-verify pex [OK] pdk={result['pdk']} top={result['top']} mode={result['mode']} "
            f"nets={result['nets_extracted']} C_total={result['total_cap_fF']} fF "
            f"caps={result['capacitors_count']} res={result['resistors_count']} -> {result['out_file']}"
        )
        for warn in result.get("warnings") or []:
            print(f"pa-verify pex [NOTE] {warn}", file=sys.stderr)
    return 0


def _cmd_self_test(pdk: Optional[str], as_json: bool) -> int:
    if pdk:
        try:
            pdk_dir, meta = _resolve_pdk_dir(pdk)
            dispatch = resolve_verification_dispatch(pdk_dir, meta, "drc")
        except Exception as exc:
            return _emit_error(str(exc), as_json, schema=SELFTEST_SCHEMA)
        if dispatch["runner"] == "python":
            cmd: List[str] = [sys.executable, str(dispatch["script"]), "--self-test"]
            if as_json:
                cmd.append("--json")
            return subprocess.run(cmd, env=_python_runtime_env()).returncode
        return _emit_error(
            f"PDK {dispatch['pdk_id']!r} uses Ruby decks (strmrun); run `pa-verify drc/lvs --pdk {dispatch['pdk_id']}` directly.",
            as_json,
            schema=SELFTEST_SCHEMA,
        )

    try:
        klayout, db, sp = _load_python_runtime()
    except Exception as exc:
        return _emit_error(str(exc), as_json, schema=SELFTEST_SCHEMA)
    rt_ver = getattr(klayout, "__version__", "unknown")
    drc_engine = all(hasattr(db.Region, attr) for attr in ("width_check", "space_check", "enclosing_check"))
    lvs_l2n = hasattr(db, "LayoutToNetlist")
    lvs_cmp = hasattr(db, "NetlistComparer")
    pex_mod = _try_load_klayout_pex()

    # Compact in-memory read-only DRC/LVS/PEX health check (writes zero files to disk)
    ly = db.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("PA_VERIFY_SELFTEST")
    m1 = ly.layer(10, 0)
    top.shapes(m1).insert(db.Box(0, 0, 200, 1000))
    top.shapes(m1).insert(db.Box(400, 0, 600, 1000))
    top.shapes(m1).insert(db.Box(1000, 0, 1050, 1000))

    reg = db.Region(top.begin_shapes_rec(m1))
    drc_w = len(reg.width_check(150))
    drc_s = len(reg.space_check(150))

    l2n = db.LayoutToNetlist(db.RecursiveShapeIterator(ly, top, [m1]))
    rm1 = l2n.make_layer(m1, "M1")
    l2n.connect(rm1)
    l2n.extract_netlist()
    nl = l2n.netlist()
    net_cnt = sum(1 for _ in nl.top_circuit().each_net())
    lvs_match = bool(db.NetlistComparer().compare(nl, nl))

    strmrun_probe = _probe_strmrun_health()
    strmrun_healthy = (not strmrun_probe["installed"]) or bool(strmrun_probe["ok"])

    checks = {
        "drc_width_detected": drc_w == 1,
        "drc_space_clean": drc_s == 0,
        "lvs_nets_extracted": net_cnt,
        "lvs_self_match": lvs_match,
        "pex_separation_check": hasattr(db.Region, "separation_check"),
        "strmrun_installed": bool(strmrun_probe["installed"]),
        "strmrun_ok": bool(strmrun_probe["ok"]),
    }
    ok = bool(
        drc_engine
        and lvs_l2n
        and lvs_cmp
        and drc_w == 1
        and drc_s == 0
        and net_cnt == 3
        and lvs_match
        and strmrun_healthy
    )
    payload = {
        "schema": SELFTEST_SCHEMA,
        "ok": ok,
        "version": rt_ver,
        "cli_version": CLI_VERSION,
        "runtime": "klayout-db",
        "site_packages": str(sp) if sp.is_dir() else None,
        "drc_region_engine": drc_engine,
        "lvs_layout_to_netlist": lvs_l2n,
        "lvs_netlist_comparer": lvs_cmp,
        "pex_engine_available": True,
        "klayout_pex_module": pex_mod is not None,
        "strmrun": strmrun_probe,
        "checks": checks,
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        state = "OK" if ok else "FAILED"
        sr = f"strmrun={'ok' if strmrun_probe['ok'] else ('missing' if not strmrun_probe['installed'] else 'error')}"
        print(f"pa-verify self-test [{state}] (runtime={rt_ver}, drc_w={drc_w}, nets={net_cnt}, lvs={lvs_match}, {sr})")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pa-verify",
        description="PlainAnalog read-only headless physical verification CLI (DRC / LVS / 2.5D PEX).",
    )
    p.add_argument("--version", action="store_true", help="Print pa-verify and headless runtime versions")
    sub = p.add_subparsers(dest="cmd")

    p_ver = sub.add_parser("version", help="Print pa-verify and headless runtime versions")
    p_ver.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_drc = sub.add_parser("drc", help="Run read-only PDK DRC on a GDSII layout")
    p_drc.add_argument("--pdk", required=True, help="PDK directory path or installed PDK ID (e.g. mock180, sky130A)")
    p_drc.add_argument("--gds", required=True, help="Input GDSII file path")
    p_drc.add_argument("--top", help="Optional top cell name")
    p_drc.add_argument("--report", help="Optional output .lyrdb report file path (for Ruby/strmrun decks)")
    p_drc.add_argument("--deck", help="Optional override path to DRC deck script")
    p_drc.add_argument("--var", action="append", default=[], metavar="KEY=VAL", help="Extra strmrun -v variable override")
    p_drc.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-verify-drc/1 JSON")

    p_lvs = sub.add_parser("lvs", help="Run read-only PDK LVS comparing a GDSII layout to a SPICE netlist")
    p_lvs.add_argument("--pdk", required=True, help="PDK directory path or installed PDK ID (e.g. mock180, sky130A)")
    p_lvs.add_argument("--gds", required=True, help="Input GDSII file path")
    p_lvs.add_argument("--schematic", required=True, help="Reference SPICE netlist path")
    p_lvs.add_argument("--top", help="Optional layout top cell name")
    p_lvs.add_argument("--subckt", help="Reference subcircuit name (defaults to --top if omitted)")
    p_lvs.add_argument("--report", help="Optional output .lvsdb report file path (for Ruby/strmrun decks)")
    p_lvs.add_argument("--extracted", help="Optional output extracted SPICE netlist path (for Ruby/strmrun decks)")
    p_lvs.add_argument("--deck", help="Optional override path to LVS deck script")
    p_lvs.add_argument("--var", action="append", default=[], metavar="KEY=VAL", help="Extra strmrun -v variable override")
    p_lvs.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-verify-lvs/1 JSON")

    p_pex = sub.add_parser("pex", help="Run 2.5D RC parasitic extraction using a PDK stack.json")
    p_pex.add_argument("--pdk", required=True, help="PDK directory path or installed PDK ID")
    p_pex.add_argument("--gds", required=True, help="Input GDSII file path")
    p_pex.add_argument("--schematic", help="Optional reference SPICE netlist to annotate with parasitics")
    p_pex.add_argument("--top", help="Optional layout top cell name")
    p_pex.add_argument("--out", required=True, help="Output post-layout SPICE file path (.sp)")
    p_pex.add_argument("--mode", choices=["c", "rc"], default="c", help="Extraction mode: c (default) or rc")
    coupling_grp = p_pex.add_mutually_exclusive_group()
    coupling_grp.add_argument("--coupling", dest="coupling", action="store_true", default=True, help="Include inter-net overlap and lateral coupling C (default)")
    coupling_grp.add_argument("--no-coupling", dest="coupling", action="store_false", help="Extract grounded capacitance only")
    p_pex.add_argument("--stack", help="Optional explicit path to plain-analog-pex-stack/1 JSON file")
    p_pex.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-verify-pex/1 JSON")

    p_st = sub.add_parser("self-test", help="Run read-only runtime or PDK verification self-test")
    p_st.add_argument("--pdk", help="Optional PDK directory path or installed PDK ID to run PDK --self-test")
    p_st.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        return _cmd_version(as_json=False)
    if args.cmd == "version":
        return _cmd_version(as_json=args.as_json)
    if args.cmd == "drc":
        return _cmd_drc(args.pdk, args.gds, args.top, args.report, args.deck, args.var, args.as_json)
    if args.cmd == "lvs":
        return _cmd_lvs(
            args.pdk, args.gds, args.schematic, args.top, args.subckt, args.report, args.extracted, args.deck, args.var, args.as_json
        )
    if args.cmd == "pex":
        return _cmd_pex(
            args.pdk, args.gds, args.out, args.schematic, args.top, args.mode, args.coupling, args.stack, args.as_json
        )
    if args.cmd == "self-test":
        return _cmd_self_test(args.pdk, args.as_json)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
