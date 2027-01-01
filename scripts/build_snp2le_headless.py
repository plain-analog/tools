#!/usr/bin/env python3
"""Build and smoke-test `plainanalog-snp2le-headless` (CLI `pa-snp2le`).

Creates a transparent, reproducible, Qt-free headless Python wheel and sdist
directly from a pinned upstream `iic-jku/snp2le` Apache-2.0 release archive
(zero persistent fork), with full Apache-2.0 Section 4(b) modification notices
and out-of-tree clean-venv verification.

Uses Python 3.9+ standard library only at import time.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import venv
import zipfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

UPSTREAM_REPO = "iic-jku/snp2le"
DEFAULT_UPSTREAM_VERSION = "0.2.2"
DEFAULT_UPSTREAM_TAG = f"v{DEFAULT_UPSTREAM_VERSION}"
DEFAULT_UPSTREAM_URL = (
    f"https://github.com/{UPSTREAM_REPO}/archive/refs/tags/{DEFAULT_UPSTREAM_TAG}.tar.gz"
)
DEFAULT_UPSTREAM_SHA256 = (
    "b258376caf985e306dafc23addb3bbf692730971a52edb721faca083e22f8fe3"
)

DERIVED_DIST_NAME = "plainanalog-snp2le-headless"
DERIVED_WHEEL_PREFIX = "plainanalog_snp2le_headless"
DERIVED_CLI_NAME = "pa-snp2le"
USER_AGENT = "plain-analog-snp2le-builder/1"

FORBIDDEN_IMPORT_ROOTS = frozenset(
    {"PySide6", "PyQt5", "PyQt6", "qtpy", "shiboken6"}
)
FORBIDDEN_INTERNAL_MODULES = frozenset({"snp2le.gui", "snp2le.app"})

UPSTREAM_NON_GUI_TESTS: Tuple[str, ...] = (
    "test_blas_threads.py",
    "test_convex_passivity.py",
    "test_core.py",
    "test_dc_point.py",
    "test_inductor_wideband.py",
    "test_noise.py",
    "test_parallel_callers.py",
    "test_progress.py",
    "test_reproducibility.py",
    "test_xschem.py",
    "test_xyce.py",
)


class HeadlessPatchError(RuntimeError):
    """Raised fail-closed when upstream structure or metadata drifts."""


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def download_and_verify_archive(
    url: str, expected_sha256: str, dest: pathlib.Path
) -> Tuple[pathlib.Path, str, int]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    h = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(req, timeout=180) as resp, dest.open("wb") as out:
        while True:
            chunk = resp.read(262144)
            if not chunk:
                break
            out.write(chunk)
            h.update(chunk)
            size += len(chunk)
    actual = h.hexdigest()
    exp = expected_sha256.strip().lower()
    if exp and actual != exp:
        dest.unlink(missing_ok=True)
        raise HeadlessPatchError(
            f"SHA-256 mismatch for {url}: expected {exp}, got {actual}"
        )
    return dest, actual, size


def safe_extract_tar_gz(archive_path: pathlib.Path, dest_dir: pathlib.Path) -> pathlib.Path:
    """Safely extract tar.gz and return the single top-level extracted directory."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    top_dirs: List[str] = []
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.replace("\\", "/")
            if not name or name.startswith("/") or ".." in pathlib.PurePosixPath(name).parts:
                raise HeadlessPatchError(f"Unsafe tar member path: {member.name!r}")
            target = (dest_resolved / name).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise HeadlessPatchError(f"Tar member escapes destination: {member.name!r}")
            first = pathlib.PurePosixPath(name).parts[0]
            if first not in top_dirs:
                top_dirs.append(first)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    raise HeadlessPatchError(f"Could not read tar member {member.name!r}")
                with src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
            elif member.issym() or member.islnk():
                raise HeadlessPatchError(f"Refusing link member in source tarball: {member.name!r}")
    if len(top_dirs) != 1:
        raise HeadlessPatchError(f"Expected 1 top-level directory in archive, found {top_dirs}")
    root = dest_resolved / top_dirs[0]
    if not root.is_dir():
        raise HeadlessPatchError(f"Top-level entry is not a directory: {root}")
    return root


def format_modification_notice(
    *,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
    changes: Sequence[str],
) -> str:
    lines = [
        "# ==============================================================================",
        "# Apache-2.0 Section 4(b) Modification Notice (PlainAnalog Headless Repackaging)",
        f"# Derived distribution: {DERIVED_DIST_NAME} (CLI entry point: {DERIVED_CLI_NAME})",
        f"# Upstream project:     https://github.com/{UPSTREAM_REPO} (tag {upstream_tag})",
        f"# Upstream archive:     {source_url}",
        f"# Upstream SHA-256:     {source_sha256}",
        "# Modifications in this file:",
    ]
    for item in changes:
        lines.append(f"#   - {item}")
    lines.extend([
        "# Upstream copyright and Apache-2.0 license notices are preserved intact.",
        "# ==============================================================================",
    ])
    return "\n".join(lines) + "\n"


def patch_pyproject_toml(
    text: str,
    *,
    upstream_version: str,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> str:
    """Strip Qt/GUI metadata and rename distribution & CLI script fail-closed."""
    body = text.replace("\r\n", "\n")

    if 'name = "snp2le"' not in body:
        raise HeadlessPatchError('Expected `name = "snp2le"` in upstream pyproject.toml')
    body = body.replace('name = "snp2le"', f'name = "{DERIVED_DIST_NAME}"', 1)

    expected_ver_line = f'version = "{upstream_version}"'
    if expected_ver_line not in body:
        raise HeadlessPatchError(
            f"Expected `{expected_ver_line}` in upstream pyproject.toml"
        )

    desc_re = re.compile(r'^(description\s*=\s*")([^"]+)(")$', re.MULTILINE)
    m_desc = desc_re.search(body)
    if not m_desc:
        raise HeadlessPatchError("Expected `description = \"...\"` in upstream pyproject.toml")
    body = desc_re.sub(
        r'\1\2 (PlainAnalog Qt-free headless CLI build)\3', body, count=1
    )

    if 'license-files = ["LICENSE"]' not in body:
        raise HeadlessPatchError('Expected `license-files = ["LICENSE"]` in upstream pyproject.toml')
    body = body.replace(
        'license-files = ["LICENSE"]',
        'license-files = ["LICENSE", "PLAINANALOG-CHANGES.txt"]',
        1,
    )

    qt_classifier = '    "Environment :: X11 Applications :: Qt",\n'
    if qt_classifier not in body:
        raise HeadlessPatchError(
            "Expected Qt classifier `Environment :: X11 Applications :: Qt` in pyproject.toml"
        )
    body = body.replace(qt_classifier, "", 1)

    lines = body.splitlines()
    new_lines: List[str] = []
    pyside_dep_count = 0
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#") and "PySide6" in stripped:
            continue
        if "PySide6-Essentials" in line:
            pyside_dep_count += 1
            continue
        new_lines.append(line)
    if pyside_dep_count != 2:
        raise HeadlessPatchError(
            f"Expected exactly 2 platform-conditional PySide6-Essentials dependency lines "
            f"in pyproject.toml, found {pyside_dep_count}"
        )
    body = "\n".join(new_lines) + "\n"

    orig_script = 'snp2le = "snp2le.__main__:main"'
    if orig_script not in body:
        raise HeadlessPatchError(f"Expected `{orig_script}` in [project.scripts]")
    body = body.replace(orig_script, f'{DERIVED_CLI_NAME} = "snp2le.__main__:main"', 1)

    gui_pkg_data = '"snp2le.gui" = ["assets/*"]\n'
    if gui_pkg_data not in body:
        raise HeadlessPatchError('Expected `"snp2le.gui" = ["assets/*"]` in pyproject.toml')
    body = body.replace(gui_pkg_data, "", 1)

    if '"snp2le" = ["examples/*"]' not in body:
        raise HeadlessPatchError('Expected `"snp2le" = ["examples/*"]` to remain in pyproject.toml')

    # Fail-closed check: zero PySide6 / Qt / snp2le.gui strings left in patched TOML body
    for forbidden in ("PySide6", "X11 Applications :: Qt", "snp2le.gui"):
        if forbidden in body:
            raise HeadlessPatchError(
                f"Forbidden GUI reference {forbidden!r} still present in patched pyproject.toml"
            )

    # Validate TOML syntax when tomllib is available (Python 3.11+)
    try:
        import tomllib  # type: ignore[import-not-found]
    except ImportError:
        tomllib = None
    if tomllib is not None:
        parsed = tomllib.loads(body)
        if parsed["project"]["name"] != DERIVED_DIST_NAME:
            raise HeadlessPatchError("Patched pyproject.toml name verification failed")
        deps = parsed["project"].get("dependencies", [])
        if any("pyside" in str(d).lower() or "pyqt" in str(d).lower() for d in deps):
            raise HeadlessPatchError(f"Qt dependency survived in pyproject.toml: {deps}")
        scripts = parsed["project"].get("scripts", {})
        if scripts != {DERIVED_CLI_NAME: "snp2le.__main__:main"}:
            raise HeadlessPatchError(f"Unexpected [project.scripts]: {scripts}")

    notice = format_modification_notice(
        upstream_tag=upstream_tag,
        source_url=source_url,
        source_sha256=source_sha256,
        changes=[
            f"Renamed distribution from `snp2le` to `{DERIVED_DIST_NAME}` and CLI script to `{DERIVED_CLI_NAME}`.",
            "Removed both platform-conditional `PySide6-Essentials` runtime dependencies.",
            "Removed `Environment :: X11 Applications :: Qt` classifier and `snp2le.gui` package-data.",
            "Included `PLAINANALOG-CHANGES.txt` alongside upstream `LICENSE` in `license-files`.",
        ],
    )
    return notice + "\n" + body


def render_headless_main_py(
    *,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> str:
    """Render the Qt-free headless batch CLI `snp2le/__main__.py`."""
    notice = format_modification_notice(
        upstream_tag=upstream_tag,
        source_url=source_url,
        source_sha256=source_sha256,
        changes=[
            "Removed `snp2le.app` GUI launch path; non-batch GUI invocations now exit with code 2.",
            f"Updated usage/version banners for `{DERIVED_DIST_NAME}` (`{DERIVED_CLI_NAME}`).",
            "Added `-b -i <file.sNp> -o <out.spice>` shorthand forwarding cleanly to `convert` for laylark-palace compatibility.",
        ],
    )
    return (
        "# SPDX-FileCopyrightText: 2026 Simon Dorrer\n"
        "# SPDX-FileCopyrightText: 2026-2027 PlainAnalog Contributors\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        + notice
        + '''"""pa-snp2le entry point (PlainAnalog Qt-free headless batch CLI build).

    pa-snp2le -b convert <file.sNp> [options] -o <out.spice>
    pa-snp2le -b -i <file.sNp> -o <out.spice> [options]
    pa-snp2le -b list-structures
    pa-snp2le -b -h

GUI launch forms (`pa-snp2le` with no arguments or a single Touchstone file
without `-b`) exit with status 2 because PySide6 and `snp2le.gui` are stripped
from this headless repackaging.
"""
from __future__ import annotations

import sys
from typing import List, Optional, Sequence, Tuple

_USAGE = (
    "pa-snp2le - S-parameter to lumped-element netlist converter (headless CLI build)\\n\\n"
    "  pa-snp2le -b convert <file.sNp> [options] -o <out.spice>\\n"
    "  pa-snp2le -b -i <file.sNp> -o <out.spice> [options]   (shorthand for convert)\\n"
    "  pa-snp2le -b list-structures\\n"
    "  pa-snp2le -b -h                                        (full batch CLI help)\\n"
    "  pa-snp2le --version\\n\\n"
    "Note: GUI mode is disabled in plainanalog-snp2le-headless (Qt-free CLI build).\\n"
)

_BATCH_SUBCOMMANDS = ("convert", "list-structures")


def _normalize_batch_argv(
    rest: Sequence[str],
) -> Tuple[Optional[List[str]], Optional[str]]:
    """Normalize batch arguments passed after `-b` / `--batch`.

    Preserves all standard upstream subcommands (`convert`, `list-structures`,
    `-h`/`--help`) verbatim, and rewrites the PlainAnalog/laylark-palace
    shorthand (`-i <in.sNp> -o <out.spice>`) into `convert <in.sNp> -o <out.spice>`.
    """
    args = list(rest)
    if not args:
        return args, None
    if args[0] in _BATCH_SUBCOMMANDS or args[0] in ("-h", "--help"):
        return args, None

    has_input_flag = any(
        tok in ("-i", "--input") or tok.startswith("--input=") for tok in args
    )
    if not has_input_flag:
        return args, None

    inputs: List[str] = []
    passthrough: List[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in ("-i", "--input"):
            if idx + 1 >= len(args):
                return None, f"option {tok} requires an input Touchstone file path"
            val = args[idx + 1]
            if not val or val.startswith("-"):
                return (
                    None,
                    f"option {tok} requires an input Touchstone file path (got {val!r})",
                )
            inputs.append(val)
            idx += 2
            continue
        if tok.startswith("--input="):
            val = tok.split("=", 1)[1]
            if not val:
                return None, "option --input= requires a non-empty Touchstone file path"
            inputs.append(val)
            idx += 1
            continue
        passthrough.append(tok)
        idx += 1

    if not inputs:
        return None, "no input Touchstone file provided with -i / --input"
    return ["convert", *inputs, *passthrough], None


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Headless CLI dispatch: `-b` / `--batch` runs batch mode; GUI invocations exit 2."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-b", "--batch"):
        norm, err = _normalize_batch_argv(args[1:])
        if err is not None:
            sys.stderr.write(f"pa-snp2le: {err}\\n\\n")
            sys.stderr.write(_USAGE)
            return 2
        from snp2le import cli
        return cli.main(norm)
    if args and args[0] in ("-h", "--help"):
        sys.stdout.write(_USAGE)
        return 0
    if args and args[0] in ("-V", "--version"):
        from snp2le import __version__
        sys.stdout.write(f"pa-snp2le {__version__} (plainanalog-snp2le-headless)\\n")
        return 0
    if not args:
        sys.stderr.write(
            "pa-snp2le: GUI mode is disabled in plainanalog-snp2le-headless "
            "(Qt-free headless CLI build). Use '-b convert <file.sNp> -o <out.spice>' "
            "or '-b -i <file.sNp> -o <out.spice>'.\\n\\n"
        )
        sys.stderr.write(_USAGE)
        return 2
    if len(args) == 1 and not args[0].startswith("-"):
        sys.stderr.write(
            "pa-snp2le: GUI mode is disabled in plainanalog-snp2le-headless "
            f"(Qt-free headless CLI build); cannot open '{args[0]}' interactively. "
            f"Run 'pa-snp2le -b convert {args[0]} -o <out.spice>' or "
            f"'pa-snp2le -b -i {args[0]} -o <out.spice>' instead.\\n\\n"
        )
        sys.stderr.write(_USAGE)
        return 2
    if all(not a.startswith("-") for a in args):
        msg = (
            "GUI mode is disabled; pass '-b convert' or '-b -i <file.sNp>' for "
            f"headless batch conversion (got {len(args)} positional arguments)"
        )
    else:
        msg = "unrecognised arguments (use -b for headless batch mode)"
    sys.stderr.write(f"pa-snp2le: {msg}\\n\\n")
    sys.stderr.write(_USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
'''
    )


def patch_init_py(
    text: str,
    *,
    upstream_version: str,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> str:
    body = text.replace("\r\n", "\n")
    expected_ver = f'__version__ = "{upstream_version}"'
    if expected_ver not in body:
        raise HeadlessPatchError(f"Expected `{expected_ver}` in snp2le/__init__.py")
    notice = format_modification_notice(
        upstream_tag=upstream_tag,
        source_url=source_url,
        source_sha256=source_sha256,
        changes=[
            f"Updated package docstring to identify `{DERIVED_DIST_NAME}` Qt-free headless CLI repackaging.",
        ],
    )
    return (
        "# SPDX-FileCopyrightText: 2026 Simon Dorrer\n"
        "# SPDX-FileCopyrightText: 2026-2027 PlainAnalog Contributors\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        + notice
        + '"""snp2le - convert Touchstone S-parameters into lumped-element netlists.\n\n'
        f"PlainAnalog Qt-free headless CLI repackaging (`{DERIVED_DIST_NAME}`, CLI `{DERIVED_CLI_NAME}`),\n"
        f"derived from upstream https://github.com/{UPSTREAM_REPO} ({upstream_tag}).\n"
        '"""\n'
        f'__version__ = "{upstream_version}"\n'
    )


def patch_manifest_in(
    text: str,
    *,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> str:
    body = text.replace("\r\n", "\n")
    gui_line = "recursive-include snp2le/gui/assets *"
    if gui_line not in body:
        raise HeadlessPatchError(f"Expected `{gui_line}` in MANIFEST.in")
    lines = [ln for ln in body.splitlines() if ln.strip() != gui_line]
    if "include PLAINANALOG-CHANGES.txt" not in lines:
        lines.insert(0, "include PLAINANALOG-CHANGES.txt")
    notice = format_modification_notice(
        upstream_tag=upstream_tag,
        source_url=source_url,
        source_sha256=source_sha256,
        changes=[
            "Removed `recursive-include snp2le/gui/assets *` after deleting `snp2le/gui/`.",
            "Added `include PLAINANALOG-CHANGES.txt` for Apache-2.0 Section 4(b) provenance.",
        ],
    )
    return notice + "\n".join(lines) + "\n"


def patch_requirements_txt(
    text: str,
    *,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> str:
    body = text.replace("\r\n", "\n")
    removed = 0
    kept: List[str] = []
    for line in body.splitlines():
        if "PySide6-Essentials" in line:
            removed += 1
            continue
        kept.append(line)
    if removed != 2:
        raise HeadlessPatchError(
            f"Expected 2 PySide6-Essentials lines in requirements.txt, found {removed}"
        )
    notice = format_modification_notice(
        upstream_tag=upstream_tag,
        source_url=source_url,
        source_sha256=source_sha256,
        changes=[
            "Removed both platform-conditional `PySide6-Essentials` runtime dependency lines.",
        ],
    )
    return notice + "\n".join(kept) + "\n"


def render_changes_notice(
    *,
    upstream_version: str,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> str:
    return "\n".join([
        f"PlainAnalog Headless Repackaging Modification Notice ({DERIVED_DIST_NAME} {upstream_version})",
        "==============================================================================",
        "",
        "This distribution is a Qt-free, headless CLI derivative of `iic-jku/snp2le`,",
        "redistributed under the Apache License, Version 2.0 (see `LICENSE`).",
        "Original copyright: Copyright 2026 Simon Dorrer (JKU IIC).",
        "",
        "Upstream Provenance:",
        f"  Repository:     https://github.com/{UPSTREAM_REPO}",
        f"  Release Tag:    {upstream_tag}",
        f"  Source Archive: {source_url}",
        f"  Source SHA-256: {source_sha256}",
        "",
        "Summary of Modifications (Apache-2.0 Section 4(b)):",
        "  Deleted files/directories:",
        "    - snp2le/gui/          (PySide6 GUI widgets, windows, and icon/SVG assets)",
        "    - snp2le/app.py        (top-level PySide6 QApplication launcher)",
        "  Modified files (each carries an inline Section 4(b) Modification Notice):",
        f"    - pyproject.toml       (renamed distribution to `{DERIVED_DIST_NAME}` and CLI entry",
        f"                            point to `{DERIVED_CLI_NAME}`; removed both `PySide6-Essentials`",
        "                            dependencies, Qt classifier, and `snp2le.gui` package-data)",
        "    - snp2le/__main__.py   (headless batch-only dispatch; GUI invocations exit with code 2;",
        "                            supports both `-b convert <in> -o <out>` and `-b -i <in> -o <out>`)",
        "    - snp2le/__init__.py   (updated package docstring to note headless CLI repackaging)",
        "    - MANIFEST.in          (removed `snp2le/gui/assets`; included this notice file)",
        "    - requirements.txt     (removed both `PySide6-Essentials` runtime lines)",
        "  Preserved intact:",
        "    - LICENSE, LICENSES/Apache-2.0.txt, all `snp2le/core/` numerical synthesis modules,",
        "      `snp2le/cli.py`, and bundled `snp2le/examples/` Touchstone files.",
        "",
    ])


def audit_tree_qt_free(src_root: pathlib.Path) -> Dict[str, Any]:
    """Static AST audit asserting zero Qt/GUI code or imports remain in snp2le/."""
    pkg_dir = src_root / "snp2le"
    if not pkg_dir.is_dir():
        raise HeadlessPatchError(f"Package directory missing: {pkg_dir}")
    if (pkg_dir / "gui").exists():
        raise HeadlessPatchError("snp2le/gui/ still exists after stripping")
    if (pkg_dir / "app.py").exists():
        raise HeadlessPatchError("snp2le/app.py still exists after stripping")
    if not (src_root / "LICENSE").is_file():
        raise HeadlessPatchError("Upstream LICENSE file missing")
    if not (src_root / "PLAINANALOG-CHANGES.txt").is_file():
        raise HeadlessPatchError("PLAINANALOG-CHANGES.txt notice missing")

    py_files = sorted(pkg_dir.rglob("*.py"))
    if not py_files:
        raise HeadlessPatchError("No Python modules found under snp2le/")

    violations: List[str] = []
    for py in py_files:
        rel = py.relative_to(src_root).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    if root in FORBIDDEN_IMPORT_ROOTS or alias.name in FORBIDDEN_INTERNAL_MODULES:
                        violations.append(f"{rel}:L{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                if root in FORBIDDEN_IMPORT_ROOTS or node.module in FORBIDDEN_INTERNAL_MODULES:
                    violations.append(f"{rel}:L{node.lineno} imports from {node.module}")
                if node.module == "snp2le":
                    for alias in node.names:
                        if alias.name in ("gui", "app"):
                            violations.append(
                                f"{rel}:L{node.lineno} imports snp2le.{alias.name}"
                            )
    if violations:
        raise HeadlessPatchError(
            "Forbidden Qt/GUI imports detected after headless stripping:\n  "
            + "\n  ".join(violations)
        )
    return {"checked_python_files": len(py_files), "violations": []}


def apply_headless_patch(
    src_root: pathlib.Path,
    *,
    upstream_version: str,
    upstream_tag: str,
    source_url: str,
    source_sha256: str,
) -> Dict[str, Any]:
    """Apply full headless stripping & Apache-2.0 Section 4(b) notices to extracted source."""
    gui_dir = src_root / "snp2le" / "gui"
    app_py = src_root / "snp2le" / "app.py"
    if not gui_dir.is_dir():
        raise HeadlessPatchError(f"Expected upstream directory missing: {gui_dir}")
    if not app_py.is_file():
        raise HeadlessPatchError(f"Expected upstream file missing: {app_py}")
    if not (src_root / "LICENSE").is_file():
        raise HeadlessPatchError("Expected upstream LICENSE file missing")

    shutil.rmtree(gui_dir)
    app_py.unlink()

    pyproject_path = src_root / "pyproject.toml"
    pyproject_path.write_text(
        patch_pyproject_toml(
            pyproject_path.read_text(encoding="utf-8"),
            upstream_version=upstream_version,
            upstream_tag=upstream_tag,
            source_url=source_url,
            source_sha256=source_sha256,
        ),
        encoding="utf-8",
        newline="\n",
    )

    main_path = src_root / "snp2le" / "__main__.py"
    main_path.write_text(
        render_headless_main_py(
            upstream_tag=upstream_tag,
            source_url=source_url,
            source_sha256=source_sha256,
        ),
        encoding="utf-8",
        newline="\n",
    )

    init_path = src_root / "snp2le" / "__init__.py"
    init_path.write_text(
        patch_init_py(
            init_path.read_text(encoding="utf-8"),
            upstream_version=upstream_version,
            upstream_tag=upstream_tag,
            source_url=source_url,
            source_sha256=source_sha256,
        ),
        encoding="utf-8",
        newline="\n",
    )

    manifest_in = src_root / "MANIFEST.in"
    if manifest_in.is_file():
        manifest_in.write_text(
            patch_manifest_in(
                manifest_in.read_text(encoding="utf-8"),
                upstream_tag=upstream_tag,
                source_url=source_url,
                source_sha256=source_sha256,
            ),
            encoding="utf-8",
            newline="\n",
        )

    req_txt = src_root / "requirements.txt"
    if req_txt.is_file():
        req_txt.write_text(
            patch_requirements_txt(
                req_txt.read_text(encoding="utf-8"),
                upstream_tag=upstream_tag,
                source_url=source_url,
                source_sha256=source_sha256,
            ),
            encoding="utf-8",
            newline="\n",
        )

    changes_path = src_root / "PLAINANALOG-CHANGES.txt"
    changes_path.write_text(
        render_changes_notice(
            upstream_version=upstream_version,
            upstream_tag=upstream_tag,
            source_url=source_url,
            source_sha256=source_sha256,
        ),
        encoding="utf-8",
        newline="\n",
    )

    audit = audit_tree_qt_free(src_root)
    return {
        "upstream_repo": UPSTREAM_REPO,
        "upstream_version": upstream_version,
        "upstream_tag": upstream_tag,
        "source_url": source_url,
        "source_sha256": source_sha256,
        "derived_dist_name": DERIVED_DIST_NAME,
        "derived_cli_name": DERIVED_CLI_NAME,
        "deleted": ["snp2le/gui/", "snp2le/app.py"],
        "modified": [
            "pyproject.toml",
            "snp2le/__main__.py",
            "snp2le/__init__.py",
            "MANIFEST.in",
            "requirements.txt",
        ],
        "added": ["PLAINANALOG-CHANGES.txt"],
        "audit": audit,
    }


def inspect_built_wheel(wheel_path: pathlib.Path, expected_version: str) -> Dict[str, Any]:
    """Inspect built wheel ZIP archive fail-closed."""
    if not wheel_path.is_file():
        raise HeadlessPatchError(f"Built wheel missing: {wheel_path}")
    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = zf.namelist()
        if any(n.startswith("snp2le/gui/") or n == "snp2le/app.py" for n in names):
            raise HeadlessPatchError("Wheel unexpectedly contains snp2le/gui/ or snp2le/app.py")
        if not any(n.startswith("snp2le/examples/") and n.endswith(".s2p") for n in names):
            raise HeadlessPatchError("Wheel is missing bundled snp2le/examples/*.s2p files")

        meta_files = [n for n in names if n.endswith(".dist-info/METADATA")]
        ep_files = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
        if len(meta_files) != 1 or len(ep_files) != 1:
            raise HeadlessPatchError(
                f"Expected 1 METADATA and 1 entry_points.txt in wheel, got {meta_files}, {ep_files}"
            )
        metadata_txt = zf.read(meta_files[0]).decode("utf-8")
        ep_txt = zf.read(ep_files[0]).decode("utf-8")

        if f"Name: {DERIVED_DIST_NAME}" not in metadata_txt:
            raise HeadlessPatchError(f"Wheel METADATA missing Name: {DERIVED_DIST_NAME}")
        if f"Version: {expected_version}" not in metadata_txt:
            raise HeadlessPatchError(f"Wheel METADATA missing Version: {expected_version}")
        for line in metadata_txt.splitlines():
            if line.startswith("Requires-Dist:") and (
                "pyside" in line.lower() or "pyqt" in line.lower()
            ):
                raise HeadlessPatchError(f"Wheel METADATA still declares Qt dependency: {line}")
        if f"{DERIVED_CLI_NAME} = snp2le.__main__:main" not in ep_txt:
            raise HeadlessPatchError(f"Wheel entry_points.txt missing {DERIVED_CLI_NAME}: {ep_txt!r}")
        if re.search(r"^snp2le\s*=", ep_txt, re.MULTILINE):
            raise HeadlessPatchError(f"Wheel entry_points.txt must not expose raw `snp2le`: {ep_txt!r}")

        has_license = any(n.endswith("/LICENSE") or n == "LICENSE" for n in names)
        has_changes = any(n.endswith("/PLAINANALOG-CHANGES.txt") for n in names)
        if not has_license or not has_changes:
            raise HeadlessPatchError(
                f"Wheel missing Apache-2.0 license/changes files: license={has_license}, changes={has_changes}"
            )

    return {
        "filename": wheel_path.name,
        "size": wheel_path.stat().st_size,
        "sha256": sha256_file(wheel_path),
        "member_count": len(names),
    }


def _venv_bin(venv_dir: pathlib.Path, name: str) -> pathlib.Path:
    if os.name == "nt":
        for ext in (".exe", ".cmd", ".bat", ""):
            cand = venv_dir / "Scripts" / f"{name}{ext}"
            if cand.exists():
                return cand
        return venv_dir / "Scripts" / f"{name}.exe"
    return venv_dir / "bin" / name


def _run(
    cmd: Sequence[str],
    *,
    cwd: Optional[pathlib.Path] = None,
    env: Optional[Dict[str, str]] = None,
    check: bool = True,
    timeout: int = 600,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise HeadlessPatchError(
            f"Command failed (rc={proc.returncode}): {' '.join(str(c) for c in cmd)}\n"
            f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"
        )
    return proc


def cmd_build(args: argparse.Namespace) -> int:
    ver = args.upstream_version.strip().lstrip("v")
    tag = args.upstream_tag or f"v{ver}"
    url = args.source_url or f"https://github.com/{UPSTREAM_REPO}/archive/refs/tags/{tag}.tar.gz"
    out_dir = args.out.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="pa-snp2le-build-") as td:
        tmp = pathlib.Path(td)
        if args.source_tarball:
            arc_path = args.source_tarball.expanduser().resolve()
            if not arc_path.is_file():
                raise HeadlessPatchError(f"Local source tarball not found: {arc_path}")
            actual_sha = sha256_file(arc_path)
            if args.source_sha256 and actual_sha != args.source_sha256.strip().lower():
                raise HeadlessPatchError(
                    f"Local tarball SHA-256 mismatch: expected {args.source_sha256}, got {actual_sha}"
                )
            src_size = arc_path.stat().st_size
        else:
            arc_path, actual_sha, src_size = download_and_verify_archive(
                url, args.source_sha256, tmp / f"snp2le-{tag}.tar.gz"
            )

        src_root = safe_extract_tar_gz(arc_path, tmp / "src")
        patch_report = apply_headless_patch(
            src_root,
            upstream_version=ver,
            upstream_tag=tag,
            source_url=url,
            source_sha256=actual_sha,
        )

        # Build wheel & sdist using `python -m build`
        build_cmd = [sys.executable, "-m", "build", "--sdist", "--wheel", "--outdir", str(out_dir)]
        if args.no_isolation:
            build_cmd.append("--no-isolation")
        build_cmd.append(str(src_root))
        _run(build_cmd, cwd=tmp)

        wheels = sorted(out_dir.glob(f"{DERIVED_WHEEL_PREFIX}-{ver}-*.whl"))
        sdists = sorted(out_dir.glob(f"{DERIVED_WHEEL_PREFIX}-{ver}.tar.gz"))
        if len(wheels) != 1 or len(sdists) != 1:
            raise HeadlessPatchError(
                f"Expected 1 wheel and 1 sdist in {out_dir}, found wheels={wheels}, sdists={sdists}"
            )
        wheel_info = inspect_built_wheel(wheels[0], expected_version=ver)
        sdist_info = {
            "filename": sdists[0].name,
            "size": sdists[0].stat().st_size,
            "sha256": sha256_file(sdists[0]),
        }

        result = {
            "ok": True,
            "source_size": src_size,
            "patch": patch_report,
            "wheel": wheel_info,
            "sdist": sdist_info,
        }
        if args.report_json:
            args.report_json.parent.mkdir(parents=True, exist_ok=True)
            args.report_json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
    return 0


def _assert_valid_spice_subckt(path: pathlib.Path) -> Dict[str, Any]:
    if not path.is_file():
        raise HeadlessPatchError(f"Expected SPICE output file missing: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 5:
        raise HeadlessPatchError(f"SPICE output {path.name} is unexpectedly tiny ({len(lines)} lines)")
    has_subckt = any(ln.lower().startswith(".subckt ") for ln in lines)
    has_ends = any(ln.lower().startswith(".ends") for ln in lines)
    elem_lines = [
        ln for ln in lines
        if ln and ln[0].upper() in ("R", "L", "C", "G", "E", "K", "V", "B")
    ]
    if not has_subckt or not has_ends or not elem_lines:
        raise HeadlessPatchError(
            f"SPICE output {path.name} invalid (subckt={has_subckt}, ends={has_ends}, elems={len(elem_lines)})"
        )
    return {"path": str(path), "bytes": path.stat().st_size, "lines": len(lines), "elements": len(elem_lines)}


def _run_upstream_non_gui_pytest(
    *,
    venv_python: pathlib.Path,
    source_tarball: pathlib.Path,
    expected_sha256: str,
    work_dir: pathlib.Path,
) -> Dict[str, Any]:
    """Run upstream non-GUI pytest suite strictly against the wheel installed in clean venv.

    Extracts ONLY test files and testbenches (NEVER `snp2le/` source) into a separate
    staging folder so `site-packages/snp2le` cannot be shadowed, and rewrites example
    path lookups to read directly from the wheel's installed `snp2le/examples/`.
    """
    actual = sha256_file(source_tarball)
    if expected_sha256 and actual != expected_sha256.strip().lower():
        raise HeadlessPatchError(
            f"Source tarball SHA-256 mismatch for upstream tests: expected {expected_sha256}, got {actual}"
        )

    raw_extract = work_dir / "upstream_extract"
    src_root = safe_extract_tar_gz(source_tarball, raw_extract)

    stage = work_dir / "pytest_stage"
    tests_dst = stage / "tests"
    tests_dst.mkdir(parents=True, exist_ok=True)
    if (src_root / "testbenches").is_dir():
        shutil.copytree(src_root / "testbenches", stage / "testbenches")

    copied: List[str] = []
    for fname in UPSTREAM_NON_GUI_TESTS:
        src_test = src_root / "tests" / fname
        if not src_test.is_file():
            raise HeadlessPatchError(f"Expected upstream non-GUI test missing: {src_test}")
        txt = src_test.read_text(encoding="utf-8")
        # Redirect `"snp2le", "examples"` lookups to the wheel's installed `snp2le/examples`
        # without ever placing a `snp2le/` directory inside pytest_stage (which would shadow site-packages).
        txt = txt.replace(
            '"snp2le", "examples"',
            '__import__("os").path.dirname(__import__("snp2le").__file__), "examples"',
        )
        (tests_dst / fname).write_text(txt, encoding="utf-8", newline="\n")
        copied.append(fname)

    # Remove the extracted upstream source tree completely before running pytest!
    shutil.rmtree(raw_extract)
    assert not (stage / "snp2le").exists()

    # Add session-start guard asserting snp2le comes from the clean venv and Qt is absent.
    (tests_dst / "conftest.py").write_text(
        "import importlib.util, pathlib, sys, snp2le\n"
        "venv_root = pathlib.Path(sys.prefix).resolve()\n"
        "snp2le_file = pathlib.Path(snp2le.__file__).resolve()\n"
        "assert venv_root in snp2le_file.parents, f'snp2le not from clean venv: {snp2le_file}'\n"
        "assert importlib.util.find_spec('PySide6') is None, 'PySide6 unexpectedly importable'\n"
        "assert importlib.util.find_spec('snp2le.gui') is None, 'snp2le.gui unexpectedly importable'\n"
        "assert importlib.util.find_spec('snp2le.app') is None, 'snp2le.app unexpectedly importable'\n",
        encoding="utf-8",
        newline="\n",
    )

    _run([str(venv_python), "-m", "pip", "install", "--quiet", "pytest"], cwd=work_dir)
    proc = _run(
        [str(venv_python), "-m", "pytest", "-q", str(tests_dst)],
        cwd=stage,
        env={**os.environ, "MPLBACKEND": "Agg"},
        timeout=600,
    )
    summary_line = ""
    for line in reversed(proc.stdout.splitlines()):
        if line.strip():
            summary_line = line.strip()
            break
    return {
        "test_files": copied,
        "summary": summary_line,
        "returncode": proc.returncode,
    }


def cmd_smoke_test(args: argparse.Namespace) -> int:
    wheel_path = args.wheel.expanduser().resolve()
    if not wheel_path.is_file():
        raise HeadlessPatchError(f"Wheel file not found: {wheel_path}")
    expected_ver = args.expected_version.strip().lstrip("v")

    with tempfile.TemporaryDirectory(prefix="pa-snp2le-smoke-") as td:
        work = pathlib.Path(td).resolve()
        venv_dir = work / "venv"
        run_cwd = work / "empty_cwd"
        run_cwd.mkdir(parents=True, exist_ok=True)

        # Create clean isolated venv strictly outside any source tree
        venv.EnvBuilder(with_pip=True, clear=True).create(str(venv_dir))
        vpy = _venv_bin(venv_dir, "python")

        pip_cmd = [str(vpy), "-m", "pip", "install", "--only-binary=:all:"]
        if args.pip_find_links:
            pip_cmd.extend(["--find-links", str(args.pip_find_links.expanduser().resolve())])
        pip_cmd.append(str(wheel_path))
        _run(pip_cmd, cwd=run_cwd, timeout=600)

        cli_exe = _venv_bin(venv_dir, DERIVED_CLI_NAME)
        if not cli_exe.is_file():
            raise HeadlessPatchError(f"Expected CLI script missing in clean venv: {cli_exe}")

        # 1. Verify import origin, metadata, zero Qt, and locate bundled .s2p examples
        probe_code = (
            "import importlib.metadata, importlib.util, json, pathlib, sys, snp2le\n"
            "venv_root = pathlib.Path(sys.prefix).resolve()\n"
            "mod_file = pathlib.Path(snp2le.__file__).resolve()\n"
            "assert venv_root in mod_file.parents, f'not in venv: {mod_file}'\n"
            "assert importlib.util.find_spec('PySide6') is None, 'PySide6 must not be installed'\n"
            "assert importlib.util.find_spec('snp2le.gui') is None, 'snp2le.gui must be absent'\n"
            "assert importlib.util.find_spec('snp2le.app') is None, 'snp2le.app must be absent'\n"
            f"dist_ver = importlib.metadata.version({DERIVED_DIST_NAME!r})\n"
            f"assert dist_ver == {expected_ver!r}, f'version mismatch: {{dist_ver}}'\n"
            f"reqs = importlib.metadata.requires({DERIVED_DIST_NAME!r}) or []\n"
            "assert not any('pyside' in r.lower() or 'pyqt' in r.lower() for r in reqs), reqs\n"
            "ex_dir = mod_file.parent / 'examples'\n"
            "s2p = sorted(str(p) for p in ex_dir.glob('*.s2p'))\n"
            "assert s2p, 'no bundled .s2p examples in wheel'\n"
            "print(json.dumps({'snp2le_file': str(mod_file), 'dist_version': dist_ver, 'examples': s2p}))\n"
        )
        env = {**os.environ, "MPLBACKEND": "Agg"}
        env.pop("PYTHONPATH", None)
        probe_proc = _run([str(vpy), "-c", probe_code], cwd=run_cwd, env=env)
        probe = json.loads(probe_proc.stdout)

        # 2. CLI contract assertions (version, help, GUI exit-2, list-structures)
        ver_proc = _run([str(cli_exe), "--version"], cwd=run_cwd, env=env)
        if expected_ver not in ver_proc.stdout or DERIVED_DIST_NAME not in ver_proc.stdout:
            raise HeadlessPatchError(f"Unexpected --version output: {ver_proc.stdout!r}")

        _run([str(cli_exe), "-h"], cwd=run_cwd, env=env)

        noarg_proc = _run([str(cli_exe)], cwd=run_cwd, env=env, check=False)
        if noarg_proc.returncode != 2 or "headless" not in noarg_proc.stderr.lower():
            raise HeadlessPatchError(
                f"Expected rc=2 headless notice for no-arg GUI invocation, got rc={noarg_proc.returncode}, stderr={noarg_proc.stderr!r}"
            )

        onefile_proc = _run([str(cli_exe), "dummy.s2p"], cwd=run_cwd, env=env, check=False)
        if onefile_proc.returncode != 2 or "headless" not in onefile_proc.stderr.lower():
            raise HeadlessPatchError(
                f"Expected rc=2 headless notice for single-file GUI invocation, got rc={onefile_proc.returncode}, stderr={onefile_proc.stderr!r}"
            )

        list_proc = _run([str(cli_exe), "-b", "list-structures"], cwd=run_cwd, env=env)
        if "inductor-pi" not in list_proc.stdout or "inductor-wideband" not in list_proc.stdout:
            raise HeadlessPatchError(f"Unexpected list-structures output: {list_proc.stdout!r}")

        # 3. Real Touchstone .s2p -> SPICE .subckt synthesis in BOTH invocation styles
        examples_by_name = {pathlib.Path(p).name: pathlib.Path(p) for p in probe["examples"]}
        ind_s2p = examples_by_name.get(
            "ind_d20_w7_sp3_nw1_r10_ihp-sg13g2.s2p", pathlib.Path(probe["examples"][0])
        )
        tline_s2p = examples_by_name.get(
            "tline_100um_ihp-sg13g2.s2p", pathlib.Path(probe["examples"][0])
        )

        # Style A: laylark-palace exact command: `pa-snp2le -b -i <in.s2p> -o <out.spice>`
        out_laylark = run_cwd / "ind_laylark.spice"
        _run(
            [str(cli_exe), "-b", "-i", str(ind_s2p), "-o", str(out_laylark)],
            cwd=run_cwd,
            env=env,
        )
        spice_laylark = _assert_valid_spice_subckt(out_laylark)

        # Style B: upstream batch command: `pa-snp2le -b convert <in.s2p> --mode structure --structure inductor-pi -o <out.spice>`
        out_struct = run_cwd / "ind_struct.spice"
        _run(
            [
                str(cli_exe),
                "-b",
                "convert",
                str(ind_s2p),
                "--mode",
                "structure",
                "--structure",
                "inductor-pi",
                "-o",
                str(out_struct),
            ],
            cwd=run_cwd,
            env=env,
        )
        spice_struct = _assert_valid_spice_subckt(out_struct)

        # Style C: upstream universal mode on SG13G2 transmission line
        out_tline = run_cwd / "tline_univ.spice"
        _run(
            [
                str(cli_exe),
                "-b",
                "convert",
                str(tline_s2p),
                "--mode",
                "universal",
                "--order",
                "6",
                "-o",
                str(out_tline),
            ],
            cwd=run_cwd,
            env=env,
        )
        spice_tline = _assert_valid_spice_subckt(out_tline)

        # Optional ngspice verification of synthesized SPICE subcircuit
        ngspice_check: Optional[Dict[str, Any]] = None
        if args.ngspice:
            ng_exe = args.ngspice.expanduser().resolve()
            subckt_name = "ind_laylark"
            port_count = 2
            for raw_ln in out_laylark.read_text(encoding="utf-8", errors="replace").splitlines():
                st = raw_ln.strip()
                if st.lower().startswith(".subckt "):
                    parts = st.split()
                    if len(parts) >= 3:
                        subckt_name = parts[1]
                        port_count = len(parts) - 2
                    break
            if port_count == 2:
                inst_pins = "n1 n2"
            elif port_count == 3:
                inst_pins = "n1 n2 0"
            else:
                inst_pins = " ".join(["n1", "n2"] + ["0"] * max(0, port_count - 2))
            tb = run_cwd / "tb_check.cir"
            tb.write_text(
                f"* PlainAnalog pa-snp2le ngspice smoke test\n"
                f".include \"{out_laylark.as_posix()}\"\n"
                f"V1 p1 0 DC 0 AC 1\n"
                f"R1 p1 n1 50\n"
                f"X1 {inst_pins} {subckt_name}\n"
                f"R2 n2 0 50\n"
                f".op\n"
                f".ac dec 5 1e9 10e9\n"
                f".print ac vm(n2) vp(n2)\n"
                f".end\n",
                encoding="utf-8",
                newline="\n",
            )
            ng_proc = _run([str(ng_exe), "-b", str(tb)], cwd=run_cwd, env=env)
            ngspice_check = {
                "ok": True,
                "subckt_name": subckt_name,
                "port_count": port_count,
                "stdout_lines": len(ng_proc.stdout.splitlines()),
            }

        # 4. Optional full upstream non-GUI pytest suite against the clean venv wheel
        upstream_tests: Optional[Dict[str, Any]] = None
        if args.upstream_tests_tarball:
            upstream_tests = _run_upstream_non_gui_pytest(
                venv_python=vpy,
                source_tarball=args.upstream_tests_tarball.expanduser().resolve(),
                expected_sha256=args.source_sha256 or "",
                work_dir=work,
            )

        summary = {
            "ok": True,
            "wheel": wheel_path.name,
            "dist_version": probe["dist_version"],
            "snp2le_file": probe["snp2le_file"],
            "cli_version_banner": ver_proc.stdout.strip(),
            "gui_disabled_exit_codes": {
                "no_args": noarg_proc.returncode,
                "single_file": onefile_proc.returncode,
            },
            "synthesized_spice": {
                "laylark_shorthand": spice_laylark,
                "structure_inductor_pi": spice_struct,
                "universal_tline": spice_tline,
            },
            "ngspice_check": ngspice_check,
            "upstream_non_gui_pytest": upstream_tests,
        }
        if args.report_json:
            args.report_json.parent.mkdir(parents=True, exist_ok=True)
            args.report_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="build_snp2le_headless.py",
        description="Build and out-of-tree smoke-test plainanalog-snp2le-headless (pa-snp2le).",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="Fetch/patch upstream snp2le and build headless wheel + sdist")
    b.add_argument("--upstream-version", default=DEFAULT_UPSTREAM_VERSION)
    b.add_argument("--upstream-tag", default="")
    b.add_argument("--source-url", default="")
    b.add_argument("--source-sha256", default=DEFAULT_UPSTREAM_SHA256)
    b.add_argument("--source-tarball", type=pathlib.Path, default=None)
    b.add_argument("--out", type=pathlib.Path, required=True)
    b.add_argument("--no-isolation", action="store_true")
    b.add_argument("--report-json", type=pathlib.Path, default=None)

    s = sub.add_parser("smoke-test", help="Out-of-tree clean-venv smoke test for built headless wheel")
    s.add_argument("--wheel", type=pathlib.Path, required=True)
    s.add_argument("--expected-version", default=DEFAULT_UPSTREAM_VERSION)
    s.add_argument("--upstream-tests-tarball", type=pathlib.Path, default=None)
    s.add_argument("--source-sha256", default=DEFAULT_UPSTREAM_SHA256)
    s.add_argument("--pip-find-links", type=pathlib.Path, default=None)
    s.add_argument("--ngspice", type=pathlib.Path, default=None)
    s.add_argument("--report-json", type=pathlib.Path, default=None)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "build":
        return cmd_build(args)
    if args.cmd == "smoke-test":
        return cmd_smoke_test(args)
    raise HeadlessPatchError(f"Unknown subcommand: {args.cmd}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
