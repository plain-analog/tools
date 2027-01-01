#!/usr/bin/env python3
"""Verify Linux ELF symbol version ceilings (GLIBC/GLIBCXX/CXXABI/GCC/GOMP).

Scans individual ELF binaries, directories, or `.tar.gz`/`.tgz` archives and
inspects `.gnu.version_r` (`Version needs section`) via `readelf -V --wide` to
ensure every shipped Linux binary and shared library stays within the target
enterprise Linux ABI floor (default: EL9 — GLIBC <= 2.34, GLIBCXX <= 3.4.29,
CXXABI <= 1.3.13).

Uses Python 3.9+ standard library ONLY.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ELF_COMPAT_SCHEMA = "plain-analog-elf-compat/1"
ELF_MAGIC = b"\x7fELF"

DEFAULT_LIMITS: Dict[str, str] = {
    "GLIBC": "2.34",
    "GLIBCXX": "3.4.29",
    "CXXABI": "1.3.13",
}

FORBIDDEN_GLIBC_TAGS = {
    "GLIBC_PRIVATE",
    "GLIBC_ABI_DT_RELR",
}

NUMERIC_VER_RE = re.compile(r"^\d+(?:\.\d+)*$")
VERNEED_HEADER_RE = re.compile(r"^\s*Version needs section\s+'\.gnu\.version_r'")
OTHER_SECTION_RE = re.compile(r"^\s*Version (?:definition|symbols) section\b")
VERNEED_FILE_RE = re.compile(r"\bFile:\s*(\S+)")
VERNEED_NAME_RE = re.compile(r"\bName:\s*(GLIBC|GLIBCXX|CXXABI|GCC|GOMP)_([^\s]+)")
DYNAMIC_NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library:\s*\[([^\]]+)\]")


def parse_ver_tuple(ver: str) -> Tuple[int, ...]:
    ver = ver.strip()
    if not NUMERIC_VER_RE.match(ver):
        raise ValueError(f"Invalid numeric version: {ver!r}")
    return tuple(int(p) for p in ver.split("."))


def compare_ver(a: str, b: str) -> int:
    """Compare dotted version strings (e.g. '2.34' vs '2.35', '3.4.29' vs '3.4.32')."""
    ta = parse_ver_tuple(a)
    tb = parse_ver_tuple(b)
    max_len = max(len(ta), len(tb))
    pa = ta + (0,) * (max_len - len(ta))
    pb = tb + (0,) * (max_len - len(tb))
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def is_elf_file(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(4) == ELF_MAGIC
    except OSError:
        return False


def parse_readelf_version_needs(output: str) -> List[Dict[str, str]]:
    """Parse ONLY `.gnu.version_r` (`Version needs section`) from `readelf -V --wide`.

    Version definitions (`.gnu.version_d`) and symbol tables (`.gnu.version`) are
    deliberately ignored so libraries that export newer symbols without requiring
    them do not trigger false positives.
    """
    needs: List[Dict[str, str]] = []
    in_verneed = False
    current_lib = ""

    for line in output.splitlines():
        if VERNEED_HEADER_RE.match(line):
            in_verneed = True
            current_lib = ""
            continue
        if OTHER_SECTION_RE.match(line):
            in_verneed = False
            current_lib = ""
            continue
        if not in_verneed:
            continue

        m_file = VERNEED_FILE_RE.search(line)
        if m_file:
            current_lib = m_file.group(1)
            continue

        m_name = VERNEED_NAME_RE.search(line)
        if m_name:
            family = m_name.group(1)
            suffix = m_name.group(2)
            needs.append({
                "library": current_lib,
                "family": family,
                "version": suffix,
                "tag": f"{family}_{suffix}",
            })
    return needs


def parse_readelf_needed_libs(output: str) -> List[str]:
    return DYNAMIC_NEEDED_RE.findall(output)


def inspect_elf_binary(
    elf_path: Path,
    readelf_bin: str = "readelf",
    check_needed: bool = False,
) -> Tuple[List[Dict[str, str]], List[str]]:
    proc_v = subprocess.run(
        [readelf_bin, "-V", "--wide", str(elf_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc_v.returncode != 0:
        raise RuntimeError(
            f"readelf -V failed on {elf_path} (rc={proc_v.returncode}): {proc_v.stderr.strip()}"
        )
    needs = parse_readelf_version_needs(proc_v.stdout)

    needed_libs: List[str] = []
    if check_needed:
        proc_d = subprocess.run(
            [readelf_bin, "-d", "--wide", str(elf_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc_d.returncode == 0:
            needed_libs = parse_readelf_needed_libs(proc_d.stdout)
    return needs, needed_libs


def _collect_elf_targets(
    paths: Sequence[Path],
    temp_dirs: List[tempfile.TemporaryDirectory],
) -> List[Tuple[str, Path]]:
    targets: List[Tuple[str, Path]] = []
    for raw in paths:
        p = raw.expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"Path does not exist: {raw}")
        if p.is_file():
            lower = p.name.lower()
            if lower.endswith((".tar.gz", ".tgz")):
                td = tempfile.TemporaryDirectory(prefix="pa-elf-scan-")
                temp_dirs.append(td)
                root = Path(td.name)
                with tarfile.open(p, "r:*") as tf:
                    try:
                        tf.extractall(root, filter="tar")
                    except TypeError:
                        tf.extractall(root)
                for f in sorted(root.rglob("*")):
                    if is_elf_file(f):
                        rel = f.relative_to(root).as_posix()
                        targets.append((f"{p.name}:{rel}", f))
            elif is_elf_file(p):
                targets.append((p.name, p))
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if is_elf_file(f):
                    rel = f.relative_to(p).as_posix()
                    targets.append((rel, f))
    return targets


def evaluate_elf_records(
    records: Sequence[Tuple[str, List[Dict[str, str]], List[str]]],
    limits: Dict[str, str],
    forbidden_needed: Sequence[str] = (),
    min_files: int = 1,
) -> Dict[str, Any]:
    max_observed: Dict[str, str] = {}
    violations: List[Dict[str, Any]] = []
    file_summaries: List[Dict[str, Any]] = []
    forbid_low = [f.lower() for f in forbidden_needed if f]

    for label, needs, needed_libs in records:
        per_file_max: Dict[str, str] = {}
        for item in needs:
            fam = item["family"]
            ver = item["version"]
            tag = item["tag"]
            lib = item.get("library", "")

            if tag in FORBIDDEN_GLIBC_TAGS:
                violations.append({
                    "file": label,
                    "library": lib,
                    "symbol_version": tag,
                    "limit": f"<= {fam}_{limits.get(fam, 'N/A')} (forbidden tag)",
                })
                continue

            if not NUMERIC_VER_RE.match(ver):
                continue

            if fam not in per_file_max or compare_ver(ver, per_file_max[fam]) > 0:
                per_file_max[fam] = ver
            if fam not in max_observed or compare_ver(ver, max_observed[fam]) > 0:
                max_observed[fam] = ver

            if fam in limits and compare_ver(ver, limits[fam]) > 0:
                violations.append({
                    "file": label,
                    "library": lib,
                    "symbol_version": tag,
                    "limit": f"{fam}_{limits[fam]}",
                })

        for nlib in needed_libs:
            low = nlib.lower()
            for frag in forbid_low:
                if frag in low:
                    violations.append({
                        "file": label,
                        "library": nlib,
                        "symbol_version": f"NEEDED:{nlib}",
                        "limit": f"forbidden shared library fragment {frag!r}",
                    })

        file_summaries.append({
            "file": label,
            "max_versions": per_file_max,
        })

    if len(records) < min_files:
        violations.append({
            "file": "<scan>",
            "library": "",
            "symbol_version": f"scanned_elf_count={len(records)}",
            "limit": f"min_files>={min_files}",
        })

    return {
        "schema": ELF_COMPAT_SCHEMA,
        "ok": len(violations) == 0,
        "scanned_elf_count": len(records),
        "min_files": min_files,
        "limits": dict(limits),
        "max_observed": max_observed,
        "violation_count": len(violations),
        "violations": violations,
        "files": file_summaries,
    }


def scan_paths(
    paths: Sequence[Path],
    limits: Dict[str, str],
    forbidden_needed: Sequence[str] = (),
    min_files: int = 1,
    readelf_bin: Optional[str] = None,
) -> Dict[str, Any]:
    readelf = readelf_bin or shutil.which("readelf")
    if not readelf:
        raise RuntimeError("readelf is required to inspect Linux ELF symbol versions")

    temp_dirs: List[tempfile.TemporaryDirectory] = []
    try:
        targets = _collect_elf_targets(paths, temp_dirs)
        records: List[Tuple[str, List[Dict[str, str]], List[str]]] = []
        check_needed = bool(forbidden_needed)
        for label, elf_path in targets:
            needs, needed_libs = inspect_elf_binary(
                elf_path, readelf_bin=readelf, check_needed=check_needed
            )
            records.append((label, needs, needed_libs))
        return evaluate_elf_records(
            records,
            limits=limits,
            forbidden_needed=forbidden_needed,
            min_files=min_files,
        )
    finally:
        for td in temp_dirs:
            td.cleanup()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="check_elf_compat.py",
        description="Verify Linux ELF symbol version ceilings (GLIBC/GLIBCXX/CXXABI/GCC/GOMP).",
    )
    p.add_argument(
        "--path",
        action="append",
        required=True,
        type=Path,
        help="ELF file, directory, or .tar.gz archive to scan (repeatable)",
    )
    p.add_argument("--max-glibc", default=DEFAULT_LIMITS["GLIBC"], help="Maximum allowed GLIBC version (default: 2.34)")
    p.add_argument("--max-glibcxx", default=DEFAULT_LIMITS["GLIBCXX"], help="Maximum allowed GLIBCXX version (default: 3.4.29)")
    p.add_argument("--max-cxxabi", default=DEFAULT_LIMITS["CXXABI"], help="Maximum allowed CXXABI version (default: 1.3.13)")
    p.add_argument("--max-gcc", default="", help="Optional maximum allowed GCC_* symbol version")
    p.add_argument("--max-gomp", default="", help="Optional maximum allowed GOMP_* symbol version")
    p.add_argument("--forbid-needed", action="append", default=[], help="Forbidden DT_NEEDED substring (repeatable)")
    p.add_argument("--min-files", type=int, default=1, help="Minimum ELF files expected (default: 1)")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    limits: Dict[str, str] = {
        "GLIBC": args.max_glibc,
        "GLIBCXX": args.max_glibcxx,
        "CXXABI": args.max_cxxabi,
    }
    if args.max_gcc:
        limits["GCC"] = args.max_gcc
    if args.max_gomp:
        limits["GOMP"] = args.max_gomp
    for fam, ver in limits.items():
        parse_ver_tuple(ver)

    report = scan_paths(
        paths=args.path,
        limits=limits,
        forbidden_needed=args.forbid_needed,
        min_files=args.min_files,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(
            f"[{status}] ELF compatibility scan: {report['scanned_elf_count']} ELF files, "
            f"max_observed={report['max_observed']}, limits={report['limits']}"
        )
        for v in report["violations"]:
            print(
                f"  VIOLATION: {v['file']} ({v['library']}): {v['symbol_version']} exceeds {v['limit']}",
                file=sys.stderr,
            )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
