#!/usr/bin/env python3
"""Offline unit tests for scripts/check_elf_compat.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_elf_compat  # noqa: E402

SAMPLE_READELF_EL9_OK = """
Version symbols section '.gnu.version' contains 42 entries:
 Addr: 0x0000000000001234  Offset: 0x001234  Link: 5 (.dynsym)
  000:   0 (*local*)       2 (GLIBC_2.34)

Version definition section '.gnu.version_d' contains 4 entries:
  Addr: 0x0000000000002000  Offset: 0x002000  Link: 6 (.dynstr)
  000000: Rev: 1  Flags: BASE  Index: 1  Cnt: 1  Name: libgomp.so.1
  0x001c: Rev: 1  Flags: none  Index: 2  Cnt: 1  Name: GOMP_5.0.1
  0x0038: Rev: 1  Flags: none  Index: 3  Cnt: 1  Name: GLIBC_2.99

Version needs section '.gnu.version_r' contains 2 entries:
 Addr: 0x0000000000003000  Offset: 0x003000  Link: 6 (.dynstr)
  000000: Version: 1  File: libstdc++.so.6  Cnt: 3
  0x0010:   Name: GLIBCXX_3.4.29  Flags: none  Version: 5
  0x0020:   Name: CXXABI_1.3.13  Flags: none  Version: 4
  0x0030:   Name: CXXABI_TM_1  Flags: none  Version: 3
  0x0040: Version: 1  File: libc.so.6  Cnt: 3
  0x0050:   Name: GLIBC_2.34  Flags: none  Version: 2
  0x0060:   Name: GLIBC_2.17  Flags: none  Version: 6
  0x0070:   Name: GLIBC_2.2.5  Flags: none  Version: 7
"""

SAMPLE_READELF_UBUNTU24_FAIL = """
Version needs section '.gnu.version_r' contains 2 entries:
  000000: Version: 1  File: libstdc++.so.6  Cnt: 2
  0x0010:   Name: GLIBCXX_3.4.32  Flags: none  Version: 5
  0x0020:   Name: CXXABI_1.3.15  Flags: none  Version: 4
  0x0030: Version: 1  File: libc.so.6  Cnt: 3
  0x0040:   Name: GLIBC_2.38  Flags: none  Version: 2
  0x0050:   Name: GLIBC_2.35  Flags: none  Version: 3
  0x0060:   Name: GLIBC_ABI_DT_RELR  Flags: none  Version: 6
"""


class CheckElfCompatTests(unittest.TestCase):
    def test_compare_ver_handles_multi_segment_versions(self) -> None:
        self.assertEqual(check_elf_compat.compare_ver("2.34", "2.34"), 0)
        self.assertEqual(check_elf_compat.compare_ver("2.34", "2.35"), -1)
        self.assertEqual(check_elf_compat.compare_ver("2.38", "2.34"), 1)
        self.assertEqual(check_elf_compat.compare_ver("3.4.29", "3.4.32"), -1)
        self.assertEqual(check_elf_compat.compare_ver("3.4.9", "3.4.29"), -1)
        self.assertEqual(check_elf_compat.compare_ver("2.2.5", "2.34"), -1)

    def test_parse_ignores_version_definitions_and_passes_el9_ceiling(self) -> None:
        needs = check_elf_compat.parse_readelf_version_needs(SAMPLE_READELF_EL9_OK)
        tags = {n["tag"] for n in needs}
        # Must ignore `.gnu.version_d` entries (GOMP_5.0.1, GLIBC_2.99)
        self.assertNotIn("GLIBC_2.99", tags)
        self.assertNotIn("GOMP_5.0.1", tags)
        self.assertIn("GLIBC_2.34", tags)
        self.assertIn("GLIBCXX_3.4.29", tags)
        self.assertIn("CXXABI_1.3.13", tags)

        report = check_elf_compat.evaluate_elf_records(
            [("bin/strmrun", needs, ["libc.so.6", "libstdc++.so.6"])],
            limits=check_elf_compat.DEFAULT_LIMITS,
            forbidden_needed=["libQt5", "libQt6", "libpython"],
            min_files=1,
        )
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["violation_count"], 0)
        self.assertEqual(
            report["max_observed"],
            {"GLIBC": "2.34", "GLIBCXX": "3.4.29", "CXXABI": "1.3.13"},
        )

    def test_ubuntu24_symbols_and_dt_relr_fail_el9_gate(self) -> None:
        needs = check_elf_compat.parse_readelf_version_needs(SAMPLE_READELF_UBUNTU24_FAIL)
        report = check_elf_compat.evaluate_elf_records(
            [("lib/ngspice/analog.cm", needs, [])],
            limits=check_elf_compat.DEFAULT_LIMITS,
            min_files=1,
        )
        self.assertFalse(report["ok"])
        viol_tags = {v["symbol_version"] for v in report["violations"]}
        self.assertEqual(
            viol_tags,
            {"GLIBCXX_3.4.32", "CXXABI_1.3.15", "GLIBC_2.38", "GLIBC_2.35", "GLIBC_ABI_DT_RELR"},
        )
        self.assertEqual(report["max_observed"]["GLIBC"], "2.38")
        self.assertEqual(report["max_observed"]["GLIBCXX"], "3.4.32")

    def test_forbidden_needed_and_empty_scan_fail(self) -> None:
        report_empty = check_elf_compat.evaluate_elf_records(
            [],
            limits=check_elf_compat.DEFAULT_LIMITS,
            min_files=1,
        )
        self.assertFalse(report_empty["ok"])
        self.assertEqual(report_empty["violations"][0]["symbol_version"], "scanned_elf_count=0")

        report_qt = check_elf_compat.evaluate_elf_records(
            [("bin/strmrun", [], ["libQt5Core.so.5", "libc.so.6"])],
            limits=check_elf_compat.DEFAULT_LIMITS,
            forbidden_needed=["libQt5", "libQt6"],
            min_files=1,
        )
        self.assertFalse(report_qt["ok"])
        self.assertEqual(report_qt["violations"][0]["library"], "libQt5Core.so.5")


if __name__ == "__main__":
    unittest.main()
