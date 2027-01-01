#!/usr/bin/env python3
"""Offline unit tests for Wave A: Compatible catalog, online venv toolbox-adc, and interop assertions.

Uses Python 3.9+ standard library only (zero network access).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bootstrap  # noqa: E402


def _load_analog_canvas_checker():
    mod_path = REPO_ROOT / "interop" / "analog-canvas" / "run_check.py"
    spec = importlib.util.spec_from_file_location("pa_analog_canvas_run_check", mod_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CompatibleAndVenvTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-wave-a-test-")
        self.root = Path(self._td.name).resolve()
        self.manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        self.skills_idx = bootstrap.load_skills_index()
        self.compat = bootstrap.load_compatible_catalog(bootstrap.DEFAULT_COMPATIBLE)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_compatible_catalog_validation_and_schema(self) -> None:
        self.assertIsNotNone(self.compat)
        assert self.compat is not None

        res = bootstrap.verify_compatible_data(
            self.compat, repo_root=REPO_ROOT, valid_platforms=self.manifest["platforms"]
        )
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["compatible_count"], 1)

        try:
            import jsonschema  # type: ignore
            schema = json.loads((REPO_ROOT / "schemas" / "compatible-v1.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=self.compat, schema=schema)
            m_schema = json.loads((REPO_ROOT / "schemas" / "manifest-v1.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=self.manifest, schema=m_schema)
        except ImportError:
            pass

        # Reject invalid interop_test path outside interop/
        bad_path = copy.deepcopy(self.compat)
        bad_path["tools"]["analog-canvas"]["interop_test"] = "_tests/should_never_live_here.py"
        res_bad = bootstrap.verify_compatible_data(bad_path, repo_root=REPO_ROOT)
        self.assertFalse(res_bad["ok"])
        self.assertTrue(any("interop/" in e for e in res_bad["errors"]))

        # Reject extra top-level keys (strict schema contract)
        bad_top = copy.deepcopy(self.compat)
        bad_top["unexpected"] = True
        res_top = bootstrap.verify_compatible_data(bad_top, repo_root=REPO_ROOT)
        self.assertFalse(res_top["ok"])

        # Reject missing verified_against fields
        bad_va = copy.deepcopy(self.compat)
        del bad_va["tools"]["analog-canvas"]["verified_against"]["upstream_ref"]
        res_va = bootstrap.verify_compatible_data(bad_va, repo_root=REPO_ROOT)
        self.assertFalse(res_va["ok"])

    def test_list_compatible_cli_and_lite_whitelist(self) -> None:
        proc_j = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "bootstrap.py"), "list-compatible", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc_j.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["schema"], "plain-analog-compatible-list/1")
        self.assertFalse(data["bundled"])
        self.assertIn("External", data["note"])
        self.assertEqual([t["id"] for t in data["tools"]], ["analog-canvas"])
        self.assertFalse(data["tools"][0]["bundled"])

        proc_h = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "bootstrap.py"), "list-compatible"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("External · Not bundled in core/full", proc_h.stdout)
        self.assertIn("Analog Canvas", proc_h.stdout)

        proc_tb = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "bootstrap.py"), "list-toolboxes"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("list-compatible", proc_tb.stdout)
        self.assertIn("toolbox-adc", proc_tb.stdout)

        # Lite bundle includes static compatible.json metadata and never external tools
        out_dir = self.root / "lite-dist"
        bres = bootstrap.cmd_bundle(
            manifest=self.manifest,
            skills_index=self.skills_idx,
            target_platform="linux-x86_64",
            out_dir=out_dir,
            version_override="0.1.0-test",
            include_engines=False,
            include_skills=False,
            include_default_pdks=False,
            include_pdks={},
            local_bins={},
            local_skills={},
            python_tags=None,
            lite_only=True,
            quiet=True,
        )
        lite_zip = Path(bres["artifacts"][0]["path"])
        with zipfile.ZipFile(lite_zip, "r") as zf:
            names = set(zf.namelist())
        self.assertIn("plainanalog-tools-0.1.0-test-lite/compatible.json", names)
        self.assertIn("plainanalog-tools-0.1.0-test-lite/schemas/compatible-v1.schema.json", names)
        self.assertFalse(any("interop/" in n for n in names))

    def test_online_only_toolbox_disallowed_in_profiles_and_rejected_offline(self) -> None:
        # 1. verify-manifest rejects online_only toolbox inside core/full profiles
        bad_m = copy.deepcopy(self.manifest)
        bad_m["profiles"]["full"]["toolboxes"].append("toolbox-adc")
        bad_m["profiles"]["full"]["tools"].append("adctoolbox")
        vres = bootstrap.verify_manifest_data(bad_m, skills_index=self.skills_idx, check_urls=False)
        self.assertFalse(vres["ok"])
        self.assertTrue(any("online_only" in e for e in vres["errors"]))

        # 2. Hard offline rejection before touching disk or writing fake installed.json
        bundle_dir = self.root / "fake-core-bundle"
        (bundle_dir / "bin").mkdir(parents=True)
        (bundle_dir / "bundle-meta.json").write_text(
            json.dumps({"schema": "plain-analog-bundle/1", "tier": "core", "platform": bootstrap.detect_platform()}),
            encoding="utf-8",
        )
        (bundle_dir / "BUNDLE-SHA256SUMS").write_text("", encoding="utf-8")

        target_prefix = self.root / "offline-adc-prefix"
        with self.assertRaises(RuntimeError) as ctx:
            bootstrap.cmd_install_offline(
                manifest=self.manifest,
                skills_index=self.skills_idx,
                bundle_path=bundle_dir,
                auto_detected=False,
                prefix=target_prefix,
                local_bins={},
                local_pdks={},
                local_skills={},
                skip_skills=True,
                skills_targets=["none"],
                skills_dirs=[],
                configure_path=False,
                shell_profile=None,
                dry_run=False,
                quiet=True,
                profile_name="custom",
                requested_pdks=["none"],
                selected_toolboxes=["plain-core", "toolbox-adc"],
            )
        self.assertIn("online-only", str(ctx.exception).lower())
        self.assertIn("toolbox-adc", str(ctx.exception))
        # Prefix and installed.json MUST NOT have been created
        self.assertFalse(target_prefix.exists())
        self.assertFalse((target_prefix / "installed.json").exists())

    def test_on_demand_min_python_enforcement(self) -> None:
        # Python 3.9 MUST still succeed when core/full (without toolbox-adc) is selected
        bootstrap.check_selected_min_python(
            self.manifest,
            ["plain-core", "open-sim", "open-pv", "remote-eda"],
            ["toa", "rnl", "laylark", "seancer", "ngspice", "pa-verify"],
            current_version=(3, 9),
        )
        # Python 3.9 MUST fail loudly when toolbox-adc is selected
        with self.assertRaises(RuntimeError) as ctx:
            bootstrap.check_selected_min_python(
                self.manifest,
                ["plain-core", "toolbox-adc"],
                ["toa", "rnl", "laylark", "adctoolbox"],
                current_version=(3, 9),
            )
        self.assertIn("3.10", str(ctx.exception))
        self.assertIn("toolbox-adc", str(ctx.exception))

        # Python 3.10+ passes cleanly
        bootstrap.check_selected_min_python(
            self.manifest,
            ["plain-core", "toolbox-adc"],
            ["toa", "rnl", "laylark", "adctoolbox"],
            current_version=(3, 10),
        )

    def test_doctor_skips_unselected_toolbox_adc_and_probes_selected_venv(self) -> None:
        # 1. Core prefix without toolbox-adc -> adctoolbox tool & skill cleanly marked skipped
        core_prefix = self.root / "core-prefix"
        bootstrap.write_installed_ledger(
            core_prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "core",
                "toolboxes": ["plain-core", "open-sim", "open-pv", "remote-eda"],
                "pdks_selected": [],
                "skills_installed": False,
            },
        )
        doc_core = bootstrap.run_doctor(
            self.manifest, core_prefix, strict=False, skills_index=self.skills_idx
        )
        self.assertEqual(doc_core["tools"]["adctoolbox"]["status"], "skipped")
        self.assertEqual(doc_core["tools"]["adctoolbox"]["source"], "none")
        self.assertEqual(doc_core["skills"]["adctoolbox"]["status"], "skipped")

        # 2. Selected toolbox-adc with missing venv -> doctor reports missing + error
        adc_prefix = self.root / "adc-missing-prefix"
        bootstrap.write_installed_ledger(
            adc_prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "custom",
                "toolboxes": ["plain-core", "toolbox-adc"],
                "pdks_selected": [],
                "skills_installed": False,
            },
        )
        doc_miss = bootstrap.run_doctor(
            self.manifest, adc_prefix, strict=False, skills_index=self.skills_idx
        )
        self.assertEqual(doc_miss["tools"]["adctoolbox"]["status"], "missing")
        self.assertTrue(any("adctoolbox" in e for e in doc_miss["errors"]))

        # 3. Legacy/unscoped ledger without `toolboxes` -> optional online_only venv tool is optional_missing (no error)
        legacy_prefix = self.root / "legacy-noskills-prefix"
        bootstrap.write_installed_ledger(
            legacy_prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "skills_installed": False,
            },
        )
        doc_legacy = bootstrap.run_doctor(
            self.manifest, legacy_prefix, strict=False, skills_index=self.skills_idx
        )
        self.assertEqual(doc_legacy["tools"]["adctoolbox"]["status"], "optional_missing")
        self.assertFalse(any("adctoolbox" in e for e in doc_legacy["errors"]))

        # Validate doctor output conforms strictly to doctor-v1.schema.json when jsonschema is available
        try:
            import jsonschema  # type: ignore
            d_schema = json.loads((REPO_ROOT / "schemas" / "doctor-v1.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=doc_core, schema=d_schema)
            jsonschema.validate(instance=doc_miss, schema=d_schema)
            jsonschema.validate(instance=doc_legacy, schema=d_schema)
        except ImportError:
            pass

    def test_analog_canvas_interop_anti_false_green_and_equivalence(self) -> None:
        rc_mod = _load_analog_canvas_checker()
        exp_file = self.root / "out.sp"
        exp_file.write_text("* @RNL(type=\"header\") { @VERSION(\"0.4\"); }\nM1 d g s 0 nch w=4u l=0.5u\n.end\n", encoding="utf-8")

        # Valid driver report passes
        ok_drv = {"case": "c1", "entry": "c1.sp", "import": "ready", "export": "ready", "importMessages": []}
        self.assertEqual(rc_mod.validate_driver_report(ok_drv, exp_file), [])

        # Caught error in driver JSON MUST fail even if vitest exited 0!
        bad_err = {**ok_drv, "error": "TypeError: boom"}
        self.assertTrue(rc_mod.validate_driver_report(bad_err, exp_file))

        # Non-ready import/export MUST fail!
        bad_imp = {**ok_drv, "import": "failed"}
        self.assertTrue(rc_mod.validate_driver_report(bad_imp, exp_file))
        bad_exp = {**ok_drv, "export": "empty"}
        self.assertTrue(rc_mod.validate_driver_report(bad_exp, exp_file))

        # Output missing @RNL MUST fail!
        no_rnl = self.root / "no_rnl.sp"
        no_rnl.write_text("M1 d g s 0 nch w=4u l=0.5u\n.end\n", encoding="utf-8")
        self.assertTrue(rc_mod.validate_driver_report(ok_drv, no_rnl))

        # Equivalence check: engineering unit equivalence (4u == 4e-6) + mirrored 2-pin resistor passes
        snap_in = {
            "failed": None,
            "diagnostics": [],
            "levels": [
                {
                    "kind": "file",
                    "name": "inv.sp",
                    "host": {
                        "ports": [],
                        "instances": [
                            {
                                "id": "#M1",
                                "type": "nmos",
                                "master": "nch",
                                "terminals": [
                                    {"n": 1, "name": "d", "net": "&out"},
                                    {"n": 2, "name": "g", "net": "&in"},
                                    {"n": 3, "name": "s", "net": "&0"},
                                    {"n": 4, "name": "b", "net": "&0"},
                                ],
                            },
                            {
                                "id": "#R1",
                                "type": "resistor",
                                "master": "",
                                "terminals": [
                                    {"n": 1, "name": "p", "net": "&out"},
                                    {"n": 2, "name": "n", "net": "&vdd"},
                                ],
                            },
                        ],
                    },
                    "model": {"objects": [{"id": 1}], "wires": [{"id": 1}]},
                }
            ],
        }
        snap_ok = copy.deepcopy(snap_in)
        # Swap resistor pins (symmetric 2-pin) & rename 0 -> gnd
        snap_ok["levels"][0]["host"]["instances"][0]["terminals"][2]["net"] = "&gnd"
        snap_ok["levels"][0]["host"]["instances"][0]["terminals"][3]["net"] = "&gnd"
        snap_ok["levels"][0]["host"]["instances"][1]["terminals"][0]["net"] = "&vdd"
        snap_ok["levels"][0]["host"]["instances"][1]["terminals"][1]["net"] = "&out"

        txt_in = "M1 out in 0 0 nch w=4u l=0.5u\nR1 out vdd 10k\n.end\n"
        txt_ok = "M1 out in gnd gnd nch W=4e-6 L=500n\nR1 vdd out 1e4\n.end\n"
        self.assertEqual(rc_mod.compare_snapshots_and_params(snap_in, snap_ok, txt_in, txt_ok), [])

        # Corrupted parameter MUST fail
        txt_bad_param = "M1 out in gnd gnd nch W=8e-6 L=500n\nR1 vdd out 1e4\n.end\n"
        errs_p = rc_mod.compare_snapshots_and_params(snap_in, snap_ok, txt_in, txt_bad_param)
        self.assertTrue(any("parameter 'w'" in e for e in errs_p), errs_p)

        # Swapped MOSFET gate/drain wiring MUST fail
        snap_bad_wire = copy.deepcopy(snap_in)
        snap_bad_wire["levels"][0]["host"]["instances"][0]["terminals"][0]["net"] = "&in"
        snap_bad_wire["levels"][0]["host"]["instances"][0]["terminals"][1]["net"] = "&out"
        errs_w = rc_mod.compare_snapshots_and_params(snap_in, snap_bad_wire, txt_in, txt_in)
        self.assertTrue(any("net connectivity mismatch" in e for e in errs_w), errs_w)


if __name__ == "__main__":
    unittest.main()
