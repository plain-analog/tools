#!/usr/bin/env python3
"""Offline unit tests for scripts/build_snp2le_headless.py.

Uses Python 3.9+ stdlib only (zero network access, zero Qt).
"""

from __future__ import annotations

import io
import contextlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from typing import List

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (REPO_ROOT, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import build_snp2le_headless as bsh  # noqa: E402


SAMPLE_PYPROJECT = """[build-system]
requires = ["setuptools>=77", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "snp2le"
version = "0.2.2"
description = "Convert Touchstone S-parameter files into lumped-element netlists for Ngspice, VACASK and Xyce"
readme = "README.md"
requires-python = ">=3.10"
license = "Apache-2.0"
license-files = ["LICENSE"]
authors = [{ name = "Simon Dorrer", email = "simon.dorrer@jku.at" }]
classifiers = [
    "Development Status :: 4 - Beta",
    "Environment :: X11 Applications :: Qt",
    "Topic :: Scientific/Engineering",
]
# The PySide6 6.12.0 Linux wheels drop references to None, which aborts Python 3.10 and 3.11 (PYSIDE-3474, fixed for 6.12.1).
dependencies = [
    "PySide6-Essentials>=6.6,<6.12; sys_platform == 'linux' and python_version < '3.12'",
    "PySide6-Essentials>=6.6; sys_platform != 'linux' or python_version >= '3.12'",
    "scikit-rf>=1.12",
    "numpy>=1.24",
    "scipy>=1.10",
    "matplotlib>=3.7",
    "schemdraw>=0.18",
    "threadpoolctl>=3.5",
    "clarabel>=0.11",
]

[project.scripts]
snp2le = "snp2le.__main__:main"

[tool.setuptools.packages.find]
include = ["snp2le*"]

[tool.setuptools.package-data]
"snp2le.gui" = ["assets/*"]
"snp2le" = ["examples/*"]
"""

SAMPLE_INIT = '''# SPDX-FileCopyrightText: 2026 Simon Dorrer
# SPDX-License-Identifier: Apache-2.0
"""snp2le - convert Touchstone S-parameters into lumped-element netlists.

A PySide6 GUI and command-line tool.
"""
__version__ = "0.2.2"
'''

SAMPLE_MANIFEST_IN = """include LICENSE README.md REUSE.toml
recursive-include LICENSES *
recursive-include snp2le/examples *
recursive-include snp2le/gui/assets *
"""

SAMPLE_REQUIREMENTS = """# runtime
PySide6-Essentials>=6.6,<6.12; sys_platform == 'linux' and python_version < '3.12'
PySide6-Essentials>=6.6; sys_platform != 'linux' or python_version >= '3.12'
scikit-rf>=1.12
numpy>=1.24
"""


def _make_fake_upstream_tree(root: Path) -> None:
    (root / "LICENSE").write_text("Apache License Version 2.0\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(SAMPLE_PYPROJECT, encoding="utf-8")
    (root / "MANIFEST.in").write_text(SAMPLE_MANIFEST_IN, encoding="utf-8")
    (root / "requirements.txt").write_text(SAMPLE_REQUIREMENTS, encoding="utf-8")
    pkg = root / "snp2le"
    (pkg / "gui" / "assets").mkdir(parents=True, exist_ok=True)
    (pkg / "core").mkdir(parents=True, exist_ok=True)
    (pkg / "examples").mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(SAMPLE_INIT, encoding="utf-8")
    (pkg / "__main__.py").write_text("from snp2le import app\n", encoding="utf-8")
    (pkg / "app.py").write_text("from PySide6 import QtWidgets\n", encoding="utf-8")
    (pkg / "cli.py").write_text("def main(argv=None):\n    return 0\n", encoding="utf-8")
    (pkg / "gui" / "__init__.py").write_text("from PySide6 import QtCore\n", encoding="utf-8")
    (pkg / "gui" / "assets" / "logo.svg").write_text("<svg/>\n", encoding="utf-8")
    (pkg / "core" / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (pkg / "examples" / "sample.s2p").write_text("! sample\n", encoding="utf-8")


class BuildSnp2leHeadlessTests(unittest.TestCase):
    def test_apply_headless_patch_strips_qt_and_adds_apache_notices(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-snp2le-unit-") as td:
            root = Path(td) / "snp2le-0.2.2"
            root.mkdir()
            _make_fake_upstream_tree(root)

            report = bsh.apply_headless_patch(
                root,
                upstream_version="0.2.2",
                upstream_tag="v0.2.2",
                source_url=bsh.DEFAULT_UPSTREAM_URL,
                source_sha256=bsh.DEFAULT_UPSTREAM_SHA256,
            )

            self.assertEqual(report["derived_dist_name"], "plainanalog-snp2le-headless")
            self.assertEqual(report["derived_cli_name"], "pa-snp2le")
            self.assertFalse((root / "snp2le" / "gui").exists())
            self.assertFalse((root / "snp2le" / "app.py").exists())
            self.assertTrue((root / "LICENSE").is_file())
            self.assertTrue((root / "PLAINANALOG-CHANGES.txt").is_file())

            # Every modified file must carry an Apache-2.0 Section 4(b) Modification Notice
            for rel in (
                "pyproject.toml",
                "snp2le/__main__.py",
                "snp2le/__init__.py",
                "MANIFEST.in",
                "requirements.txt",
            ):
                txt = (root / rel).read_text(encoding="utf-8")
                self.assertIn("Apache-2.0 Section 4(b) Modification Notice", txt, rel)
                self.assertIn(bsh.DEFAULT_UPSTREAM_SHA256, txt, rel)

            pyp = (root / "pyproject.toml").read_text(encoding="utf-8")
            body = pyp.split("# ==============================================================================\n", 2)[-1]
            self.assertIn('name = "plainanalog-snp2le-headless"', body)
            self.assertIn('\npa-snp2le = "snp2le.__main__:main"\n', body)
            self.assertNotIn('\nsnp2le = ', body)
            self.assertNotIn("PySide6", body)
            self.assertNotIn("X11 Applications :: Qt", body)
            self.assertNotIn("snp2le.gui", body)
            self.assertIn('"snp2le" = ["examples/*"]', body)
            self.assertIn("PLAINANALOG-CHANGES.txt", body)

            # Static AST audit passes with 0 violations
            audit = bsh.audit_tree_qt_free(root)
            self.assertEqual(audit["violations"], [])
            self.assertGreaterEqual(audit["checked_python_files"], 4)

    def test_patch_fails_closed_when_upstream_structure_drifts(self) -> None:
        # Missing one PySide6-Essentials line -> fail closed
        drifted = SAMPLE_PYPROJECT.replace(
            '    "PySide6-Essentials>=6.6; sys_platform != \'linux\' or python_version >= \'3.12\'",\n',
            "",
        )
        with self.assertRaises(bsh.HeadlessPatchError):
            bsh.patch_pyproject_toml(
                drifted,
                upstream_version="0.2.2",
                upstream_tag="v0.2.2",
                source_url=bsh.DEFAULT_UPSTREAM_URL,
                source_sha256=bsh.DEFAULT_UPSTREAM_SHA256,
            )

        # Stray PySide6 import left in snp2le/core -> AST audit fails closed
        with tempfile.TemporaryDirectory(prefix="pa-snp2le-drift-") as td:
            root = Path(td) / "snp2le-0.2.2"
            root.mkdir()
            _make_fake_upstream_tree(root)
            (root / "snp2le" / "core" / "bad.py").write_text(
                "from PySide6.QtCore import QObject\n", encoding="utf-8"
            )
            with self.assertRaises(bsh.HeadlessPatchError):
                bsh.apply_headless_patch(
                    root,
                    upstream_version="0.2.2",
                    upstream_tag="v0.2.2",
                    source_url=bsh.DEFAULT_UPSTREAM_URL,
                    source_sha256=bsh.DEFAULT_UPSTREAM_SHA256,
                )

    def test_rendered_headless_main_dispatch_and_laylark_shorthand(self) -> None:
        code = bsh.render_headless_main_py(
            upstream_tag="v0.2.2",
            source_url=bsh.DEFAULT_UPSTREAM_URL,
            source_sha256=bsh.DEFAULT_UPSTREAM_SHA256,
        )
        with tempfile.TemporaryDirectory(prefix="pa-snp2le-main-") as td:
            mod_path = Path(td) / "headless_main.py"
            mod_path.write_text(code, encoding="utf-8")
            spec = importlib.util.spec_from_file_location("pa_headless_main_test", mod_path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            # 1. Batch shorthand normalization (`laylark-palace` style)
            self.assertEqual(
                mod._normalize_batch_argv(["-i", "in.s2p", "-o", "out.spice"]),
                (["convert", "in.s2p", "-o", "out.spice"], None),
            )
            self.assertEqual(
                mod._normalize_batch_argv(["-o", "out.spice", "--input=in.s2p", "--order", "8"]),
                (["convert", "in.s2p", "-o", "out.spice", "--order", "8"], None),
            )
            # Standard upstream subcommands pass through verbatim
            self.assertEqual(
                mod._normalize_batch_argv(["convert", "a.s2p", "--mode", "structure", "-o", "a.sp"]),
                (["convert", "a.s2p", "--mode", "structure", "-o", "a.sp"], None),
            )
            self.assertEqual(
                mod._normalize_batch_argv(["list-structures"]),
                (["list-structures"], None),
            )
            # Missing value after -i returns error
            norm_err, msg_err = mod._normalize_batch_argv(["-i"])
            self.assertIsNone(norm_err)
            self.assertIn("requires an input", msg_err)

            # 2. GUI invocations without -b exit with code 2 and headless message
            buf_err = io.StringIO()
            with contextlib.redirect_stderr(buf_err):
                rc_empty = mod.main([])
            self.assertEqual(rc_empty, 2)
            self.assertIn("GUI mode is disabled", buf_err.getvalue())

            buf_err2 = io.StringIO()
            with contextlib.redirect_stderr(buf_err2):
                rc_file = mod.main(["inductor.s2p"])
            self.assertEqual(rc_file, 2)
            self.assertIn("GUI mode is disabled", buf_err2.getvalue())
            self.assertIn("-b -i inductor.s2p", buf_err2.getvalue())

            # 3. Help exits 0
            buf_out = io.StringIO()
            with contextlib.redirect_stdout(buf_out):
                rc_help = mod.main(["-h"])
            self.assertEqual(rc_help, 0)
            self.assertIn("pa-snp2le -b -i <file.sNp> -o <out.spice>", buf_out.getvalue())

            # 4. Batch forwarding invokes snp2le.cli.main with normalized args
            recorded: List[List[str]] = []

            class _FakeCli:
                @staticmethod
                def main(argv=None):
                    recorded.append(list(argv or []))
                    return 0

            class _FakePkg:
                __version__ = "0.2.2"
                cli = _FakeCli

            prev_pkg = sys.modules.get("snp2le")
            prev_cli = sys.modules.get("snp2le.cli")
            try:
                sys.modules["snp2le"] = _FakePkg  # type: ignore[assignment]
                sys.modules["snp2le.cli"] = _FakeCli  # type: ignore[assignment]
                self.assertEqual(mod.main(["-b", "-i", "dut.s2p", "-o", "dut.sp"]), 0)
                self.assertEqual(recorded[-1], ["convert", "dut.s2p", "-o", "dut.sp"])
                self.assertEqual(mod.main(["-b", "list-structures"]), 0)
                self.assertEqual(recorded[-1], ["list-structures"])

                buf_v = io.StringIO()
                with contextlib.redirect_stdout(buf_v):
                    self.assertEqual(mod.main(["--version"]), 0)
                self.assertEqual(
                    buf_v.getvalue().strip(),
                    "pa-snp2le 0.2.2 (plainanalog-snp2le-headless)",
                )
            finally:
                if prev_pkg is None:
                    sys.modules.pop("snp2le", None)
                else:
                    sys.modules["snp2le"] = prev_pkg
                if prev_cli is None:
                    sys.modules.pop("snp2le.cli", None)
                else:
                    sys.modules["snp2le.cli"] = prev_cli


if __name__ == "__main__":
    unittest.main()
