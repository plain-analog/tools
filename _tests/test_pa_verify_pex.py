#!/usr/bin/env python3
"""Offline unit tests for pa-verify 0.2.0 (dual-engine dispatch, parsers, and 2.5D PEX).

Uses Python 3.9+ stdlib only (plus klayout.db when available on PYTHONPATH/runtime).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pa_verify_cli  # noqa: E402


def _has_klayout_db() -> bool:
    try:
        import klayout.db  # type: ignore # noqa: F401
        return True
    except Exception:
        return False


class PaVerifyDispatchAndParserTests(unittest.TestCase):
    def test_parse_lyrdb_clean_and_violations(self) -> None:
        xml_clean = """<?xml version="1.0" encoding="utf-8"?>
<report-database>
  <description>Test DRC</description>
  <categories>
    <category><name>M1.W.1</name><description>Min M1 width</description></category>
    <category><name>M1.S.1</name><description>Min M1 space</description></category>
  </categories>
  <cells><cell><name>TOP</name></cell></cells>
  <items/>
</report-database>
"""
        xml_dirty = """<?xml version="1.0" encoding="utf-8"?>
<report-database>
  <description>Test DRC</description>
  <categories>
    <category><name>'M1.W.1'</name><description>Min M1 width</description></category>
    <category><name>M1.S.1</name><description>Min M1 space</description></category>
  </categories>
  <cells><cell><name>TOP</name></cell></cells>
  <items>
    <item><category>'M1.W.1'</category><cell>TOP</cell></item>
    <item><category>'M1.W.1'</category><cell>TOP</cell></item>
    <item><category>M1.S.1</category><cell>TOP</cell></item>
  </items>
</report-database>
"""
        with tempfile.TemporaryDirectory(prefix="pa-test-lyrdb-") as td:
            p1 = Path(td) / "clean.lyrdb"
            p2 = Path(td) / "dirty.lyrdb"
            p1.write_text(xml_clean, encoding="utf-8")
            p2.write_text(xml_dirty, encoding="utf-8")

            r1 = pa_verify_cli.parse_lyrdb_report(p1)
            self.assertTrue(r1["exists"])
            self.assertEqual(r1["rules_checked"], 2)
            self.assertEqual(r1["total_violations"], 0)
            self.assertEqual(r1["violations"], {})

            r2 = pa_verify_cli.parse_lyrdb_report(p2)
            self.assertTrue(r2["exists"])
            self.assertEqual(r2["rules_checked"], 2)
            self.assertEqual(r2["total_violations"], 3)
            self.assertEqual(r2["violations"], {"M1.S.1": 1, "M1.W.1": 2})

    def test_dispatch_python_vs_strmrun_and_var_expansion(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-test-dispatch-") as td:
            root = Path(td)

            # Python runner PDK
            py_pdk = root / "mock180"
            (py_pdk / "verification").mkdir(parents=True)
            (py_pdk / "verification" / "run_klayout.py").write_text("# stub\n", encoding="utf-8")
            py_meta = {
                "id": "mock180",
                "verification": {"klayout_runner": "verification/run_klayout.py"},
                "capabilities": {"drc": {"runner": "python"}, "lvs": {"runner": "python"}},
            }
            d_py = pa_verify_cli.resolve_verification_dispatch(py_pdk, py_meta, "drc")
            self.assertEqual(d_py["runner"], "python")
            self.assertEqual(d_py["script"], (py_pdk / "verification" / "run_klayout.py").resolve())

            # Explicit strmrun Ruby PDK
            rb_pdk = root / "sky130A"
            (rb_pdk / "verification" / "drc" / "klayout").mkdir(parents=True)
            deck = rb_pdk / "verification" / "drc" / "klayout" / "sky130A_mr.drc"
            deck.write_text("# ruby drc\n", encoding="utf-8")
            rb_meta = {
                "id": "sky130A",
                "capabilities": {
                    "drc": {
                        "runner": "strmrun",
                        "deck": "verification/drc/klayout/sky130A_mr.drc",
                        "vars": {
                            "input": "{input}",
                            "top_cell": "{top}",
                            "report": "{report}",
                            "feol": "true",
                        },
                    }
                },
            }
            d_rb = pa_verify_cli.resolve_verification_dispatch(rb_pdk, rb_meta, "drc")
            self.assertEqual(d_rb["runner"], "strmrun")
            self.assertEqual(d_rb["deck"], deck.resolve())

            expanded = dict(
                pa_verify_cli.expand_strmrun_vars(
                    d_rb["vars"],
                    {"input": "/tmp/a.gds", "top": None, "report": "/tmp/out.lyrdb"},
                    overrides={"feol": "false", "beol": "true"},
                )
            )
            self.assertEqual(expanded["input"], "/tmp/a.gds")
            self.assertNotIn("top_cell", expanded)
            self.assertEqual(expanded["report"], "/tmp/out.lyrdb")
            self.assertEqual(expanded["feol"], "false")
            self.assertEqual(expanded["beol"], "true")

    def test_missing_pv_engine_returns_clean_error_hint(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-test-missing-eng-") as td:
            root = Path(td)
            rb_pdk = root / "open_pdk"
            (rb_pdk / "verification").mkdir(parents=True)
            (rb_pdk / "verification" / "test.drc").write_text("# stub\n", encoding="utf-8")
            (rb_pdk / "pdk.json").write_text(
                json.dumps(
                    {
                        "schema": "plain-analog-pdk/1",
                        "id": "open_pdk",
                        "capabilities": {"drc": {"runner": "strmrun", "deck": "verification/test.drc"}},
                    }
                ),
                encoding="utf-8",
            )
            gds = root / "dummy.gds"
            gds.write_bytes(b"\x00\x06\x00\x02\x02\x58")

            old_rt = pa_verify_cli.RUNTIME_DIR
            try:
                pa_verify_cli.RUNTIME_DIR = root / "empty_runtime"
                rc = pa_verify_cli._cmd_drc(str(rb_pdk), str(gds), None, None, None, [], as_json=True)
                self.assertEqual(rc, 2)
            finally:
                pa_verify_cli.RUNTIME_DIR = old_rt

    def test_emit_pex_omits_orphan_n_pex_and_strips_rnl_records(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-test-f006-f007-") as td:
            root = Path(td)
            sch = root / "amp_rnl.sp"
            sch.write_text(
                "* Regular electrical header comment\n"
                "* @RNL(type=\"header\") { @VERSION(\"0.4\"); @USE-PACKAGE(name=\"pdk-mock180\", version=\"0.1\"); }\n"
                ".subckt amp in out vdd vss\n"
                "* @RNL 0.4 {\n"
                "*   @USE-PACKAGE(name=\"pdk-mock180\", version=\"0.1\");\n"
                "*   #M1 @PLACE(0, 0);\n"
                "*   &in @WIRE((0, 0), (10, 0));\n"
                "*   @TEXT(x=5, y=5, text=\"braces { } inside string \\\"ok\\\"\");\n"
                "* }\n"
                "* Normal prose comment inside subckt\n"
                "// @RNL {\n"
                "//   #M2 @PLACE(0, 14);\n"
                "//   &out @WIRE((10, 0), (20, 0));\n"
                "// }\n"
                "* @RNL wire net=in \\\n"
                "*   (0,0) (10,0)\n"
                "* @RNL wire net=out\n"
                "* + (20,0) (30,0)\n"
                "M1 out in vss vss nch w=2u l=0.5u\n"
                "M2 out in vdd vdd pch w=4u l=0.5u\n"
                ".ends amp\n"
                "* @RNL footer end\n",
                encoding="utf-8",
                newline="\n",
            )
            out_sch = root / "amp_pex_rc.sp"
            info = pa_verify_cli._emit_pex_spice(
                top_name="amp",
                mode="rc",
                substrate_net="VSS",
                gnd_caps_fF={"in": 1.2, "out": 2.4, "n_pex_8": 0.9, "n_pex_9": 0.4},
                ovl_caps_fF={("in", "out"): 0.3, ("in", "n_pex_8"): 0.5},
                lat_caps_fF={("n_pex_8", "n_pex_9"): 0.25},
                net_res_ohm={"in": 12.0, "out": 8.0, "n_pex_8": 25.0},
                schematic_path=sch,
                out_path=out_sch,
            )
            spice = out_sch.read_text(encoding="utf-8")

            # F-006: zero floating n_pex_* nodes emitted into schematic back-annotation
            self.assertNotIn("n_pex_8", spice)
            self.assertNotIn("n_pex_9", spice)
            self.assertEqual(info["omitted_unmatched_nets"], ["n_pex_8", "n_pex_9"])
            self.assertAlmostEqual(info["omitted_cap_fF"], 0.9 + 0.4 + 0.5 + 0.25, places=4)
            self.assertAlmostEqual(info["omitted_res_ohm"], 25.0, places=4)
            self.assertIn("* [pa-verify pex] omitted 2 unlabeled internal metal cluster(s)", spice)
            # Matched port parasitics remain emitted
            self.assertIn("R_pex_in in in__pex_int 12", spice)
            self.assertIn("C_pex_gnd_in_a in vss 0.6f", spice)
            self.assertIn("C_pex_ovl_in_out in out 0.3f", spice)

            # F-007: zero literal @RNL, @USE-PACKAGE, @WIRE, or stray `* }` anywhere in extracted netlist
            self.assertNotIn("@RNL", spice)
            self.assertNotIn("@USE-PACKAGE", spice)
            self.assertNotIn("@WIRE", spice)
            self.assertNotIn("@PLACE", spice)
            self.assertNotIn("* }", spice)
            self.assertNotIn("// }", spice)
            self.assertEqual(info["stripped_rnl_lines"], 16)
            self.assertIn("* [pa-verify pex] stripped 16 schematic RNL comment line(s) from extracted netlist", spice)
            # Normal non-RNL comments and electrical statements stay 100% intact
            self.assertIn("* Regular electrical header comment", spice)
            self.assertIn("* Normal prose comment inside subckt", spice)
            self.assertIn("M1 out__pex_int in__pex_int vss vss nch w=2u l=0.5u", spice)
            self.assertIn("M2 out__pex_int in__pex_int vdd vdd pch w=4u l=0.5u", spice)

            # Standalone output (no --schematic) keeps all n_pex_* nodes untouched
            out_sa = root / "amp_standalone.sp"
            info_sa = pa_verify_cli._emit_pex_spice(
                top_name="amp",
                mode="rc",
                substrate_net="VSS",
                gnd_caps_fF={"in": 1.2, "n_pex_8": 0.9},
                ovl_caps_fF={("in", "n_pex_8"): 0.5},
                lat_caps_fF={},
                net_res_ohm={"in": 12.0, "n_pex_8": 25.0},
                schematic_path=None,
                out_path=out_sa,
            )
            sa_spice = out_sa.read_text(encoding="utf-8")
            self.assertIn("n_pex_8", sa_spice)
            self.assertEqual(info_sa["omitted_unmatched_nets"], [])
            self.assertEqual(info_sa["omitted_cap_fF"], 0.0)
            self.assertEqual(info_sa["omitted_res_ohm"], 0.0)
            self.assertEqual(info_sa["stripped_rnl_lines"], 0)
            self.assertEqual(info_sa["warnings"], [])

    def test_emit_pex_floating_substrate_warning_positive_and_negative(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-test-pex-subwarn-") as td:
            root = Path(td)

            # Positive case: passive RC subckt without VSS port emits default substrate_net='VSS' caps
            rc_sch = root / "rc.sp"
            rc_sch.write_text(
                ".subckt rc vin vout ref\n"
                "R1 vin vout 1k\n"
                "C1 vout ref 100f\n"
                ".ends rc\n",
                encoding="utf-8",
                newline="\n",
            )
            out_rc = root / "rc_pex.sp"
            info_rc = pa_verify_cli._emit_pex_spice(
                top_name="rc",
                mode="c",
                substrate_net="VSS",
                gnd_caps_fF={"vin": 1.5, "vout": 2.0},
                ovl_caps_fF={},
                lat_caps_fF={},
                net_res_ohm={},
                schematic_path=rc_sch,
                out_path=out_rc,
            )
            spice_rc = out_rc.read_text(encoding="utf-8")
            expected_warn = (
                "substrate_net 'VSS' is not referenced in schematic subcircuit 'rc'; "
                "tie it in the testbench (e.g. .global VSS and Vsub VSS 0 0) "
                "or override substrate_net via --stack to avoid a floating node."
            )
            self.assertEqual(info_rc["warnings"], [expected_warn])
            self.assertIn(f"* NOTE: {expected_warn}", spice_rc)
            # SPICE topology stays completely unchanged
            self.assertIn("C_pex_gnd_vin vin VSS 1.5f", spice_rc)
            self.assertIn("C_pex_gnd_vout vout VSS 2f", spice_rc)

            # Negative case 1: inverter with VSS port does NOT trigger warning
            inv_sch = root / "inv.sp"
            inv_sch.write_text(
                ".subckt inv in out vdd vss\n"
                "M1 out in vss vss nch w=1u l=0.2u\n"
                "M2 out in vdd vdd pch w=2u l=0.2u\n"
                ".ends inv\n",
                encoding="utf-8",
                newline="\n",
            )
            out_inv = root / "inv_pex.sp"
            info_inv = pa_verify_cli._emit_pex_spice(
                top_name="inv",
                mode="c",
                substrate_net="VSS",
                gnd_caps_fF={"in": 1.2, "out": 2.4},
                ovl_caps_fF={},
                lat_caps_fF={},
                net_res_ohm={},
                schematic_path=inv_sch,
                out_path=out_inv,
            )
            self.assertEqual(info_inv["warnings"], [])
            self.assertNotIn("* NOTE: substrate_net", out_inv.read_text(encoding="utf-8"))

            # Negative case 2: passive RC overriding substrate_net to 'ref' does NOT trigger warning
            out_ref = root / "rc_ref_pex.sp"
            info_ref = pa_verify_cli._emit_pex_spice(
                top_name="rc",
                mode="c",
                substrate_net="ref",
                gnd_caps_fF={"vin": 1.5, "vout": 2.0},
                ovl_caps_fF={},
                lat_caps_fF={},
                net_res_ohm={},
                schematic_path=rc_sch,
                out_path=out_ref,
            )
            self.assertEqual(info_ref["warnings"], [])
            self.assertNotIn("* NOTE: substrate_net", out_ref.read_text(encoding="utf-8"))

            # Negative case 3: global ground substrate_net ('0', 'GND', 'gnd!') does NOT trigger warning
            for gnd_net in ("0", "GND", "gnd!"):
                out_g = root / f"rc_{gnd_net.replace('!', 'b')}_pex.sp"
                info_g = pa_verify_cli._emit_pex_spice(
                    top_name="rc",
                    mode="c",
                    substrate_net=gnd_net,
                    gnd_caps_fF={"vin": 1.5},
                    ovl_caps_fF={},
                    lat_caps_fF={},
                    net_res_ohm={},
                    schematic_path=rc_sch,
                    out_path=out_g,
                )
                self.assertEqual(info_g["warnings"], [], gnd_net)

            # Negative case 4: zero grounded caps emitted does NOT trigger warning
            out_empty = root / "rc_nocap_pex.sp"
            info_empty = pa_verify_cli._emit_pex_spice(
                top_name="rc",
                mode="c",
                substrate_net="VSS",
                gnd_caps_fF={},
                ovl_caps_fF={("vin", "vout"): 0.5},
                lat_caps_fF={},
                net_res_ohm={},
                schematic_path=rc_sch,
                out_path=out_empty,
            )
            self.assertEqual(info_empty["warnings"], [])
            self.assertNotIn("* NOTE: substrate_net", out_empty.read_text(encoding="utf-8"))


@unittest.skipUnless(_has_klayout_db(), "klayout.db not installed in current Python environment")
class PaVerifyPex25DTests(unittest.TestCase):
    def _build_fixture(self, root: Path):
        import klayout.db as db  # type: ignore

        pdk_dir = root / "testpdk"
        (pdk_dir / "verification" / "pex").mkdir(parents=True)

        stack = {
            "schema": "plain-analog-pex-stack/1",
            "pdk": "testpdk",
            "substrate_net": "VSS",
            "dbu_um": 0.001,
            "layers": [
                {
                    "name": "PO",
                    "gds": [2, 0],
                    "label_gds": [2, 5],
                    "r_sheet_ohm_sq": 10.0,
                    "c_area_fF_um2": 0.10,
                    "c_fringe_fF_um": 0.05,
                    "c_lateral_fF_um_at_min_s": 0.0,
                    "min_space_um": 0.2,
                    "max_coupling_dist_um": 0.0,
                },
                {
                    "name": "M1",
                    "gds": [10, 0],
                    "label_gds": [10, 5],
                    "r_sheet_ohm_sq": 0.10,
                    "c_area_fF_um2": 0.04,
                    "c_fringe_fF_um": 0.02,
                    "c_lateral_fF_um_at_min_s": 0.06,
                    "min_space_um": 0.20,
                    "max_coupling_dist_um": 1.00,
                },
                {
                    "name": "M2",
                    "gds": [12, 0],
                    "label_gds": [12, 5],
                    "r_sheet_ohm_sq": 0.08,
                    "c_area_fF_um2": 0.02,
                    "c_fringe_fF_um": 0.015,
                    "c_lateral_fF_um_at_min_s": 0.05,
                    "min_space_um": 0.25,
                    "max_coupling_dist_um": 1.00,
                },
            ],
            "vias": [
                {"name": "CT", "gds": [3, 0], "lower": "PO", "upper": "M1", "r_via_ohm": 12.0},
                {"name": "V1", "gds": [11, 0], "lower": "M1", "upper": "M2", "r_via_ohm": 4.0},
            ],
            "overlaps": [
                {"lower": "M1", "upper": "M2", "c_overlap_fF_um2": 0.08},
            ],
            "exclude_device_regions": [
                {"name": "mos_gate", "op": "and", "layers": [[1, 0], [2, 0]], "apply_to": ["PO"]},
            ],
        }
        (pdk_dir / "verification" / "pex" / "stack.json").write_text(json.dumps(stack, indent=2), encoding="utf-8")
        pdk_meta = {"schema": "plain-analog-pdk/1", "id": "testpdk"}
        (pdk_dir / "pdk.json").write_text(json.dumps(pdk_meta, indent=2), encoding="utf-8")

        ly = db.Layout()
        ly.dbu = 0.001
        top = ly.create_cell("INV")
        od = ly.layer(1, 0)
        po = ly.layer(2, 0)
        ct = ly.layer(3, 0)
        m1 = ly.layer(10, 0)
        m1_lbl = ly.layer(10, 5)
        v1 = ly.layer(11, 0)
        m2 = ly.layer(12, 0)
        m2_lbl = ly.layer(12, 5)

        # Net IN: PO 2um x 1um crossing OD 1um x 1um (so 1um^2 excluded -> 1um^2 remaining PO) + CT + M1 1um x 10um
        top.shapes(od).insert(db.Box(0, 0, 1000, 1000))
        top.shapes(po).insert(db.Box(0, 0, 2000, 1000))
        top.shapes(ct).insert(db.Box(1400, 400, 1600, 600))
        top.shapes(m1).insert(db.Box(1000, 0, 2000, 10000))
        top.shapes(m1_lbl).insert(db.Text("IN", db.Trans(1500, 5000)))

        # Net OUT: M1 parallel to IN at spacing 0.4um (2x min_space_um) over 5um facing length
        top.shapes(m1).insert(db.Box(2400, 2000, 3400, 7000))
        top.shapes(m1_lbl).insert(db.Text("OUT", db.Trans(2900, 4500)))
        # Via V1 + M2 crossing over IN's M1 by 1um x 2um (2 um^2 overlap!)
        top.shapes(v1).insert(db.Box(2800, 4400, 3000, 4600))
        top.shapes(m2).insert(db.Box(1000, 3500, 3400, 5500))
        top.shapes(m2_lbl).insert(db.Text("OUT", db.Trans(3000, 4500)))

        gds_path = root / "inv.gds"
        ly.write(str(gds_path))

        sch_path = root / "inv.sp"
        sch_path.write_text(
            ".subckt inv in out vdd vss\n"
            "M1 out in vss vss nch w=1u l=0.2u\n"
            "M2 out in vdd vdd pch w=2u l=0.2u\n"
            ".ends inv\n",
            encoding="utf-8",
            newline="\n",
        )
        return pdk_dir, pdk_meta, gds_path, sch_path

    def test_pex_mode_c_coupling_and_no_coupling_and_device_exclusion(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-test-pex-c-") as td:
            root = Path(td)
            pdk_dir, pdk_meta, gds_path, sch_path = self._build_fixture(root)

            # 1. Mode C with coupling + schematic annotation
            out_c = root / "inv_pex_c.sp"
            res_c = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_c,
                schematic_path=sch_path,
                top_cell="INV",
                mode="c",
                coupling=True,
            )
            self.assertEqual(res_c["schema"], "plain-analog-verify-pex/1")
            self.assertTrue(res_c["ok"])
            self.assertEqual(res_c["mode"], "c")
            self.assertEqual(res_c["nets_extracted"], 2)
            self.assertEqual(res_c["resistors_count"], 0)
            self.assertGreater(res_c["capacitors_count"], 2)
            self.assertGreater(res_c["total_cap_fF"], 0.0)

            spice_c = out_c.read_text(encoding="utf-8")
            # Case-insensitive schematic net matching: IN -> in, OUT -> out, VSS -> vss
            self.assertIn("C_pex_gnd_in in vss", spice_c)
            self.assertIn("C_pex_gnd_out out vss", spice_c)
            self.assertIn("C_pex_ovl_in_out in out", spice_c)
            self.assertIn("C_pex_lat_in_out in out", spice_c)
            # Verify analytical overlap C: 1um x 2um = 2.0 um^2 * 0.08 fF/um^2 = 0.16 fF
            self.assertIn("C_pex_ovl_in_out in out 0.16f", spice_c)
            # Verify analytical lateral C: 5um facing * 0.06 fF/um * (0.2 / 0.4) = 0.15 fF
            self.assertIn("C_pex_lat_in_out in out 0.15f", spice_c)

            # 2. Mode C with --no-coupling omits inter-net coupling capacitors
            out_nc = root / "inv_pex_nc.sp"
            res_nc = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_nc,
                schematic_path=sch_path,
                top_cell="INV",
                mode="c",
                coupling=False,
            )
            spice_nc = out_nc.read_text(encoding="utf-8")
            self.assertNotIn("C_pex_ovl_", spice_nc)
            self.assertNotIn("C_pex_lat_", spice_nc)
            self.assertLess(res_nc["total_cap_fF"], res_c["total_cap_fF"])
            # Analytical grounded C for IN:
            # PO after excluding 1x1 OD&PO leaves 1x1 um (area=1, perim=4): 1*0.10 + 4*0.05 = 0.30 fF
            # M1 is 1x10 um (area=10, perim=22): 10*0.04 + 22*0.02 = 0.84 fF
            # Total grounded IN = 1.14 fF
            self.assertAlmostEqual(res_nc["per_net_cap_fF"]["IN"], 1.14, places=3)

    def test_pex_mode_rc_and_standalone_subckt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pa-test-pex-rc-") as td:
            root = Path(td)
            pdk_dir, pdk_meta, gds_path, sch_path = self._build_fixture(root)

            # Mode RC with schematic annotation -> emits symmetric RC pi-model + rewires port pins
            out_rc = root / "inv_pex_rc.sp"
            res_rc = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_rc,
                schematic_path=sch_path,
                top_cell="INV",
                mode="rc",
                coupling=True,
            )
            self.assertEqual(res_rc["mode"], "rc")
            self.assertGreater(res_rc["resistors_count"], 0)
            spice_rc = out_rc.read_text(encoding="utf-8")
            self.assertIn("R_pex_in in in__pex_int", spice_rc)
            self.assertIn("C_pex_gnd_in_a in vss", spice_rc)
            self.assertIn("C_pex_gnd_in_b in__pex_int vss", spice_rc)
            self.assertIn("M1 out__pex_int in__pex_int vss vss nch", spice_rc)

            # Standalone output (no --schematic)
            out_sa = root / "inv_standalone.sp"
            res_sa = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_sa,
                schematic_path=None,
                top_cell="INV",
                mode="c",
                coupling=True,
            )
            self.assertTrue(res_sa["ok"])
            spice_sa = out_sa.read_text(encoding="utf-8")
            self.assertIn(".subckt INV_pex", spice_sa)
            self.assertIn(".ends INV_pex", spice_sa)

    def test_pex_real_layout_omits_unlabeled_island_and_strips_rnl_on_schematic_mode(self) -> None:
        import klayout.db as db  # type: ignore

        with tempfile.TemporaryDirectory(prefix="pa-test-pex-orphan-") as td:
            root = Path(td)
            pdk_dir, pdk_meta, gds_path, sch_path = self._build_fixture(root)

            # Add an unlabeled floating metal island right next to OUT in the GDS
            ly = db.Layout()
            ly.read(str(gds_path))
            top = ly.cell("INV")
            m1 = ly.find_layer(10, 0)
            top.shapes(m1).insert(db.Box(3800, 2000, 4800, 7000))
            ly.write(str(gds_path))

            # Add multi-line RNL 0.4 block + Spectre comment to schematic
            sch_path.write_text(
                "* @RNL 0.4 {\n"
                "*   @USE-PACKAGE(name=\"pdk-demo\", version=\"0.1\");\n"
                "*   &in @WIRE((0, 0), (10, 0));\n"
                "* }\n"
                ".subckt inv in out vdd vss\n"
                "// @RNL { #M1 @PLACE(0, 0); }\n"
                "M1 out in vss vss nch w=1u l=0.2u\n"
                "M2 out in vdd vdd pch w=2u l=0.2u\n"
                ".ends inv\n",
                encoding="utf-8",
                newline="\n",
            )

            out_rc = root / "inv_orphan_rc.sp"
            res_rc = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_rc,
                schematic_path=sch_path,
                top_cell="INV",
                mode="rc",
                coupling=True,
            )
            self.assertTrue(res_rc["ok"])
            self.assertEqual(len(res_rc["omitted_unmatched_nets"]), 1)
            self.assertTrue(res_rc["omitted_unmatched_nets"][0].startswith("n_pex_"))
            self.assertGreater(res_rc["omitted_cap_fF"], 0.0)
            self.assertGreater(res_rc["omitted_res_ohm"], 0.0)
            self.assertEqual(res_rc["stripped_rnl_lines"], 5)

            spice_rc = out_rc.read_text(encoding="utf-8")
            self.assertNotIn("n_pex_", spice_rc)
            self.assertNotIn("@RNL", spice_rc)
            self.assertNotIn("@USE-PACKAGE", spice_rc)
            self.assertNotIn("@WIRE", spice_rc)
            self.assertNotIn("* }", spice_rc)
            self.assertIn("* [pa-verify pex] omitted 1 unlabeled internal metal cluster(s)", spice_rc)
            self.assertIn("* [pa-verify pex] stripped 5 schematic RNL comment line(s) from extracted netlist", spice_rc)
            self.assertIn("C_pex_gnd_in_a in vss", spice_rc)
            self.assertIn("R_pex_out out out__pex_int", spice_rc)

            # Standalone mode (no --schematic) still emits the unlabeled n_pex_* cluster
            out_sa = root / "inv_orphan_sa.sp"
            res_sa = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_sa,
                schematic_path=None,
                top_cell="INV",
                mode="c",
                coupling=True,
            )
            self.assertEqual(res_sa["omitted_unmatched_nets"], [])
            self.assertIn("n_pex_", out_sa.read_text(encoding="utf-8"))

    def test_pex_rc_parallel_local_interconnect_shunting_vs_pure_local_series(self) -> None:
        import klayout.db as db  # type: ignore

        with tempfile.TemporaryDirectory(prefix="pa-test-pex-f012-") as td:
            root = Path(td)
            pdk_dir = root / "openpdk"
            (pdk_dir / "verification" / "pex").mkdir(parents=True)
            stack = {
                "schema": "plain-analog-pex-stack/1",
                "pdk": "openpdk",
                "substrate_net": "VSS",
                "dbu_um": 0.001,
                "layers": [
                    {
                        "name": "li1",
                        "gds": [67, 20],
                        "label_gds": [67, 5],
                        "r_sheet_ohm_sq": 12.8,
                        "c_area_fF_um2": 0.037,
                        "c_fringe_fF_um": 0.035,
                        "c_lateral_fF_um_at_min_s": 0.0,
                        "min_space_um": 0.17,
                        "max_coupling_dist_um": 0.0,
                    },
                    {
                        "name": "met1",
                        "gds": [68, 20],
                        "label_gds": [68, 5],
                        "r_sheet_ohm_sq": 0.125,
                        "c_area_fF_um2": 0.026,
                        "c_fringe_fF_um": 0.036,
                        "c_lateral_fF_um_at_min_s": 0.0,
                        "min_space_um": 0.14,
                        "max_coupling_dist_um": 0.0,
                    },
                ],
                "vias": [
                    {"name": "mcon", "gds": [67, 44], "lower": "li1", "upper": "met1", "r_via_ohm": 9.3},
                ],
                "overlaps": [],
                "exclude_device_regions": [],
            }
            (pdk_dir / "verification" / "pex" / "stack.json").write_text(json.dumps(stack, indent=2), encoding="utf-8")
            pdk_meta = {"schema": "plain-analog-pdk/1", "id": "openpdk"}
            (pdk_dir / "pdk.json").write_text(json.dumps(pdk_meta, indent=2), encoding="utf-8")

            ly = db.Layout()
            ly.dbu = 0.001
            top = ly.create_cell("BUS")
            li1 = ly.layer(67, 20)
            li1_lbl = ly.layer(67, 5)
            mcon = ly.layer(67, 44)
            met1 = ly.layer(68, 20)
            met1_lbl = ly.layer(68, 5)

            # Net VDD_STRAPPED: 16 parallel li1 straps (0.2um x 4.0um, ~256 ohm each) connected by
            # one low-r_sheet met1 bus (1.0um x 20.0um, ~2.5 ohm) via 16 mcon cuts.
            top.shapes(met1).insert(db.Box(0, 0, 20000, 1000))
            top.shapes(met1_lbl).insert(db.Text("VDD_STRAPPED", db.Trans(10000, 500)))
            for k in range(16):
                x0 = 500 + k * 1200
                top.shapes(li1).insert(db.Box(x0, 0, x0 + 200, 4000))
                top.shapes(mcon).insert(db.Box(x0 + 15, 400, x0 + 185, 570))

            # Net PURE_LI: pure li1 routing (0.2um x 4.0um, ~256 ohm) with NO upper met1 bus.
            top.shapes(li1).insert(db.Box(0, 10000, 200, 14000))
            top.shapes(li1_lbl).insert(db.Text("PURE_LI", db.Trans(100, 12000)))

            gds_path = root / "bus.gds"
            ly.write(str(gds_path))
            out_rc = root / "bus_rc.sp"
            res = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_rc,
                schematic_path=None,
                top_cell="BUS",
                mode="rc",
                coupling=False,
            )
            r_strapped = res["per_net_res_ohm"]["VDD_STRAPPED"]
            r_pure = res["per_net_res_ohm"]["PURE_LI"]
            # Parallel combination + met1 shunting keeps strapped net in realistic ~10-25 ohm (NOT >4000 ohm!)
            self.assertGreater(r_strapped, 1.0)
            self.assertLess(r_strapped, 30.0)
            # Pure local-interconnect net without upper metal retains full series resistance (~256 ohm)
            self.assertGreater(r_pure, 180.0)

    def test_pex_via_clipping_inside_excluded_mom_region_produces_zero_orphan_islands(self) -> None:
        import klayout.db as db  # type: ignore

        with tempfile.TemporaryDirectory(prefix="pa-test-pex-viaclip-") as td:
            root = Path(td)
            pdk_dir, pdk_meta, gds_path, sch_path = self._build_fixture(root)

            # Add MOM exclusion marker [23, 1] applied to M1 & M2
            stack_path = pdk_dir / "verification" / "pex" / "stack.json"
            stack = json.loads(stack_path.read_text(encoding="utf-8"))
            stack["exclude_device_regions"].append({"gds": [23, 1], "apply_to": ["M1", "M2"]})
            stack_path.write_text(json.dumps(stack, indent=2), encoding="utf-8")

            # Add an excluded MOM capacitor block containing M1, M2, and 4 V1 vias completely inside marker [23, 1]
            ly = db.Layout()
            ly.read(str(gds_path))
            top = ly.cell("INV")
            m1 = ly.find_layer(10, 0)
            v1 = ly.find_layer(11, 0)
            m2 = ly.find_layer(12, 0)
            mom_mk = ly.layer(23, 1)
            top.shapes(mom_mk).insert(db.Box(10000, 10000, 15000, 15000))
            top.shapes(m1).insert(db.Box(10500, 10500, 14500, 14500))
            top.shapes(m2).insert(db.Box(10500, 10500, 14500, 14500))
            for k in range(4):
                x0 = 11000 + k * 800
                top.shapes(v1).insert(db.Box(x0, 12000, x0 + 200, 12200))
            ly.write(str(gds_path))

            out_rc = root / "inv_mom_rc.sp"
            res = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=gds_path,
                out_path=out_rc,
                schematic_path=sch_path,
                top_cell="INV",
                mode="rc",
                coupling=True,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["nets_extracted"], 2)
            self.assertEqual(res["omitted_unmatched_nets"], [])
            self.assertEqual(res["omitted_res_ohm"], 0.0)
            self.assertEqual(res["omitted_cap_fF"], 0.0)

    def test_parse_real_klayout_lvsdb_match_and_mismatch(self) -> None:
        import klayout.db as db  # type: ignore

        with tempfile.TemporaryDirectory(prefix="pa-test-lvsdb-") as td:
            root = Path(td)

            # 1. Real MATCH .lvsdb generated by klayout.db.LayoutVsSchematic
            ly = db.Layout()
            ly.dbu = 0.001
            top = ly.create_cell("AMP")
            m1 = ly.layer(10, 0)
            top.shapes(m1).insert(db.Box(0, 0, 1000, 1000))
            top.shapes(m1).insert(db.Box(2000, 0, 3000, 1000))

            lvs_ok = db.LayoutVsSchematic(db.RecursiveShapeIterator(ly, top, [m1]))
            rm1 = lvs_ok.make_polygon_layer(m1, "M1")
            lvs_ok.connect(rm1)
            lvs_ok.extract_netlist()
            lvs_ok.reference = lvs_ok.netlist().dup()
            self.assertTrue(lvs_ok.compare(db.NetlistComparer()))
            match_db = root / "match.lvsdb"
            lvs_ok.write(str(match_db))

            res_match = pa_verify_cli.parse_lvsdb_report(match_db)
            self.assertTrue(res_match["exists"])
            self.assertEqual(res_match["parser"], "klayout-db")
            self.assertTrue(res_match["matched"])
            self.assertEqual(res_match["mismatches"], 0)
            self.assertEqual(len(res_match["circuits"]), 1)
            self.assertEqual(res_match["circuits"][0]["layout_circuit"], "AMP")
            self.assertEqual(res_match["circuits"][0]["status"], "match")

            # 2. Real MISMATCH .lvsdb (extra resistor device in reference netlist)
            lvs_bad = db.LayoutVsSchematic(db.RecursiveShapeIterator(ly, top, [m1]))
            rm1_b = lvs_bad.make_polygon_layer(m1, "M1")
            lvs_bad.connect(rm1_b)
            lvs_bad.extract_netlist()
            ref_nl = lvs_bad.netlist().dup()
            rcls = db.DeviceClassResistor()
            rcls.name = "RES"
            ref_nl.add(rcls)
            ref_top = ref_nl.top_circuit()
            na = ref_top.create_net("NA")
            nb = ref_top.create_net("NB")
            dev = ref_top.create_device(rcls, "R1")
            dev.connect_terminal("A", na)
            dev.connect_terminal("B", nb)
            lvs_bad.reference = ref_nl
            self.assertFalse(lvs_bad.compare(db.NetlistComparer()))
            mismatch_db = root / "mismatch.lvsdb"
            lvs_bad.write(str(mismatch_db))

            res_bad = pa_verify_cli.parse_lvsdb_report(mismatch_db)
            self.assertTrue(res_bad["exists"])
            self.assertEqual(res_bad["parser"], "klayout-db")
            self.assertFalse(res_bad["matched"])
            self.assertGreater(res_bad["mismatches"], 0)
            self.assertEqual(res_bad["schematic_devices"], 1)
            self.assertEqual(res_bad["extracted_devices"], 0)

    def test_pex_run_extraction_floating_substrate_warning_and_stack_override(self) -> None:
        import klayout.db as db  # type: ignore

        with tempfile.TemporaryDirectory(prefix="pa-test-pex-subwarn-e2e-") as td:
            root = Path(td)
            pdk_dir, pdk_meta, inv_gds, inv_sch = self._build_fixture(root)

            # 1. Inverter fixture with VSS port -> zero warnings
            out_inv = root / "inv_pex.sp"
            res_inv = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=inv_gds,
                out_path=out_inv,
                schematic_path=inv_sch,
                top_cell="INV",
                mode="c",
                coupling=True,
            )
            self.assertTrue(res_inv["ok"])
            self.assertEqual(res_inv["warnings"], [])

            # 2. Passive RC fixture (rc vin vout ref) without VSS port -> emits warning + SPICE note
            ly = db.Layout()
            ly.dbu = 0.001
            top = ly.create_cell("rc")
            m1 = ly.layer(10, 0)
            m1_lbl = ly.layer(10, 5)
            top.shapes(m1).insert(db.Box(0, 0, 1000, 5000))
            top.shapes(m1_lbl).insert(db.Text("vin", db.Trans(500, 2500)))
            top.shapes(m1).insert(db.Box(2000, 0, 3000, 5000))
            top.shapes(m1_lbl).insert(db.Text("vout", db.Trans(2500, 2500)))
            rc_gds = root / "rc.gds"
            ly.write(str(rc_gds))

            rc_sch = root / "rc.sp"
            rc_sch.write_text(
                ".subckt rc vin vout ref\n"
                "R1 vin vout 1k\n"
                "C1 vout ref 100f\n"
                ".ends rc\n",
                encoding="utf-8",
                newline="\n",
            )
            out_rc = root / "rc_pex.sp"
            res_rc = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=rc_gds,
                out_path=out_rc,
                schematic_path=rc_sch,
                top_cell="rc",
                mode="c",
                coupling=True,
            )
            self.assertTrue(res_rc["ok"])
            self.assertEqual(len(res_rc["warnings"]), 1)
            self.assertIn("substrate_net 'VSS' is not referenced in schematic subcircuit 'rc'", res_rc["warnings"][0])
            self.assertIn("* NOTE: substrate_net 'VSS' is not referenced in schematic subcircuit 'rc'", out_rc.read_text(encoding="utf-8"))

            # 3. Overriding substrate_net via --stack to 'ref' clears warning cleanly
            stack_data = json.loads((pdk_dir / "verification" / "pex" / "stack.json").read_text(encoding="utf-8"))
            stack_data["substrate_net"] = "ref"
            stack_ref = root / "stack_ref.json"
            stack_ref.write_text(json.dumps(stack_data, indent=2), encoding="utf-8")
            out_rc_ref = root / "rc_ref_pex.sp"
            res_rc_ref = pa_verify_cli.run_pex_extraction(
                pdk_dir=pdk_dir,
                pdk_meta=pdk_meta,
                gds_path=rc_gds,
                out_path=out_rc_ref,
                schematic_path=rc_sch,
                top_cell="rc",
                mode="c",
                coupling=True,
                stack_override=str(stack_ref),
            )
            self.assertTrue(res_rc_ref["ok"])
            self.assertEqual(res_rc_ref["warnings"], [])
            self.assertNotIn("* NOTE: substrate_net", out_rc_ref.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
