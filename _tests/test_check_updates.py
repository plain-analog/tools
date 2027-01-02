#!/usr/bin/env python3
"""Offline unit tests for `bootstrap.py check-updates` and `bootstrap.py upgrade --latest`.

Uses Python 3.9+ standard library only (zero external network access).
"""

from __future__ import annotations

import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bootstrap  # noqa: E402


def _run_bootstrap(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "bootstrap.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _make_remote_dir(
    root: Path,
    manifest: dict,
    skills_index: dict,
    plain_analog_skill_md: str = "---\nname: plain-analog\n---\n# Remote Skill\n",
) -> Path:
    rdir = root / "remote-repo"
    _write_json(rdir / "manifest.json", manifest)
    _write_json(rdir / "skills" / "index.json", skills_index)
    pa_md = rdir / "skills" / "plain-analog" / "SKILL.md"
    pa_md.parent.mkdir(parents=True, exist_ok=True)
    pa_md.write_text(plain_analog_skill_md, encoding="utf-8")
    return rdir


def _seed_installed_prefix(
    prefix: Path,
    manifest: dict,
    skills_index: dict,
    *,
    plat: str = "linux-x86_64",
    include_viewer: bool = True,
) -> dict:
    """Create a realistic installed prefix + installed.json matching `manifest` and `skills_index`."""
    prefix.mkdir(parents=True, exist_ok=True)
    (prefix / "bin").mkdir(parents=True, exist_ok=True)

    pv_spec = manifest["tools"]["pa-verify"]
    pv_eng = (pv_spec.get("engine_artifacts") or {}).get(plat) or {}
    ng_spec = manifest["tools"]["ngspice"]
    ng_osdi = (ng_spec.get("osdi_artifacts") or {}).get(plat)

    installed_tools: dict = {}
    for tid in ("toa", "rnl", "laylark", "seancer"):
        ts = manifest["tools"][tid]
        installed_tools[tid] = {
            "version": ts["version"],
            "release_tag": ts.get("release_tag"),
            "source": "github-release",
        }
    installed_tools["pa-verify"] = {
        "version": pv_spec["version"],
        "source": "pypi-wheel",
        "wheel": f"klayout-{pv_spec['version']}-cp312-cp312-manylinux_2_27_x86_64.whl",
        "pv_engine": {
            "engine_archive": pv_eng.get("filename", "pv-engine-v0.30.14-r2-linux-x86_64.tar.gz"),
            "sha256": pv_eng.get("sha256", "a" * 64),
        },
    }
    ng_rec: dict = {"version": ng_spec["version"], "source": "bundle"}
    if isinstance(ng_osdi, dict) and ng_osdi.get("url"):
        ng_rec["osdi_models"] = 4
        ng_rec["osdi_plugins"] = {
            "sha256": ng_osdi["sha256"],
            "filename": ng_osdi["filename"],
            "count": 4,
            "models": ["mosvar.osdi", "psp103.osdi", "psp103_nqs.osdi", "r3_cmc.osdi"],
        }
        osdi_dir = prefix / "lib" / "ngspice"
        osdi_dir.mkdir(parents=True, exist_ok=True)
        for mname in ng_rec["osdi_plugins"]["models"]:
            (osdi_dir / mname).write_bytes(b"osdi")
    installed_tools["ngspice"] = ng_rec

    toolboxes = ["plain-core", "open-sim", "open-pv", "remote-eda"]
    if include_viewer:
        rv = manifest["tools"]["rnl-viewer"]
        installed_tools["rnl-viewer"] = {
            "version": rv["version"],
            "release_tag": rv.get("release_tag"),
            "source": "github-release",
            "path": str(prefix / "engines" / "rnl-viewer"),
        }
        vdir = prefix / "engines" / "rnl-viewer"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "rnl-viewer").write_text("bin", encoding="utf-8")
        toolboxes.append("viewers")

    pdk_spec = manifest["pdks"]["mock180"]
    _write_json(
        prefix / "pdks" / "mock180" / "pdk.json",
        {"schema": "plain-analog-pdk/1", "id": "mock180", "version": pdk_spec["version"]},
    )
    installed_pdks = {
        "mock180": {
            "source": "github-release",
            "path": str(prefix / "pdks" / "mock180"),
            "version": pdk_spec["version"],
            "release_tag": pdk_spec.get("release_tag"),
        }
    }

    installed_skills: dict = {}
    for sname in ("plain-analog", "toa", "rnl", "laylark", "seancer"):
        ss = skills_index["skills"][sname]
        dname = bootstrap.skill_install_name(sname, ss)
        sdir = prefix / "skills" / dname
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(f"# {sname}\n", encoding="utf-8")
        bootstrap.write_skill_marker(
            sdir,
            sname,
            ss["tool_version"],
            source="github-release" if sname != "plain-analog" else "bundled-local",
            install_name=dname,
            release_tag=ss.get("release_tag"),
        )
        installed_skills[sname] = {
            "source": "github-release" if sname != "plain-analog" else "bundled-local",
            "install_name": dname,
            "path": str(sdir / "SKILL.md"),
            "version": ss["tool_version"],
            "release_tag": ss.get("release_tag"),
            "file_count": 1,
        }

    ledger = {
        "schema": "plain-analog-install/1",
        "ok": True,
        "mode": "online",
        "distribution_version": manifest["distribution"]["version"],
        "distribution_release_tag": manifest["distribution"]["release_tag"],
        "platform": plat,
        "profile": "core",
        "toolboxes": toolboxes,
        "pdks_selected": ["mock180"],
        "prefix": str(prefix),
        "installed_tools": installed_tools,
        "skills_installed": True,
        "installed_skills": installed_skills,
        "installed_pdks": installed_pdks,
    }
    _write_json(prefix / "installed.json", ledger)
    return ledger


class CheckUpdatesAndUpgradeLatestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-updates-test-")
        self.root = Path(self._td.name).resolve()
        self.manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        self.skills_idx = bootstrap.load_skills_index()

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_check_updates_detects_all_update_categories_and_formats_output(self) -> None:
        prefix = self.root / "prefix-outdated"
        _seed_installed_prefix(prefix, self.manifest, self.skills_idx, plat="linux-x86_64", include_viewer=True)

        rem_m = copy.deepcopy(self.manifest)
        rem_s = copy.deepcopy(self.skills_idx)
        rem_m["distribution"]["release_tag"] = "v0.1.0-20990109"
        rem_m["tools"]["rnl"]["version"] = "99.7.2"
        rem_m["tools"]["rnl"]["release_tag"] = "core-v99.7.2"
        rem_m["tools"]["rnl-viewer"]["version"] = "99.7.3"
        rem_m["tools"]["rnl-viewer"]["release_tag"] = "viewer-v99.7.3"
        rem_m["tools"]["pa-verify"]["engine_artifacts"]["linux-x86_64"]["filename"] = (
            "pv-engine-v0.30.14-r99-linux-x86_64.tar.gz"
        )
        rem_m["tools"]["pa-verify"]["engine_artifacts"]["linux-x86_64"]["sha256"] = "b" * 64
        rem_m["tools"]["ngspice"]["osdi_artifacts"]["linux-x86_64"]["filename"] = (
            "ngspice-osdi-v99.5.0-linux-x86_64.tar.gz"
        )
        rem_m["tools"]["ngspice"]["osdi_artifacts"]["linux-x86_64"]["sha256"] = "c" * 64
        rem_m["pdks"]["mock180"]["version"] = "99.6.1"
        rem_m["pdks"]["mock180"]["release_tag"] = "v99.6.1"
        rem_s["skills"]["plain-analog"]["release_tag"] = "v0.1.0-20990109"
        rem_s["skills"]["rnl"]["tool_version"] = "99.7.2"
        rem_s["skills"]["rnl"]["release_tag"] = "core-v99.7.2"

        rdir = _make_remote_dir(self.root, rem_m, rem_s)

        # Direct API check pinned to linux-x86_64 (verifies OSDI + pv-engine cross-platform logic)
        loaded_m, loaded_s, src_info = bootstrap.load_remote_manifest_and_skills(
            remote_manifest=str(rdir),
            local_skills_fallback=self.skills_idx,
        )
        report = bootstrap.cmd_check_updates(
            prefix=prefix,
            remote_manifest=loaded_m,
            remote_skills_index=loaded_s,
            source_info=src_info,
            include_all=False,
            plat="linux-x86_64",
        )
        self.assertEqual(report["schema"], "plain-analog-updates/1")
        self.assertTrue(report["ok"])
        self.assertTrue(report["installed"])
        self.assertTrue(report["has_updates"])
        self.assertEqual(report["current_release"], self.manifest["distribution"]["release_tag"])
        self.assertEqual(report["latest_release"], "v0.1.0-20990109")

        upd_keys = {(u["kind"], u["id"]) for u in report["updates"]}
        self.assertIn(("distribution", "plain-analog-tools"), upd_keys)
        self.assertIn(("tool", "rnl"), upd_keys)
        self.assertIn(("tool", "rnl-viewer"), upd_keys)
        self.assertIn(("tool", "pa-verify"), upd_keys)
        self.assertIn(("tool", "ngspice"), upd_keys)
        self.assertIn(("pdk", "mock180"), upd_keys)
        self.assertIn(("skill", "plain-analog"), upd_keys)
        self.assertIn(("skill", "rnl"), upd_keys)

        self.assertEqual(report["tools"]["toa"]["status"], "up-to-date")
        self.assertEqual(report["tools"]["laylark"]["status"], "up-to-date")
        self.assertEqual(report["tools"]["seancer"]["status"], "up-to-date")
        self.assertEqual(report["tools"]["pa-verify"]["status"], "update-available")
        self.assertTrue(report["tools"]["pa-verify"]["details"]["pv_engine"]["update_available"])
        self.assertEqual(report["tools"]["ngspice"]["status"], "update-available")
        self.assertTrue(report["tools"]["ngspice"]["details"]["osdi_plugins"]["update_available"])
        self.assertNotIn("sky130A", report["pdks"])

        # Human formatting must disambiguate tool vs skill updates with identical ID ('rnl')
        buf = io.StringIO()
        with redirect_stdout(buf):
            bootstrap.print_updates_human(report)
        human = buf.getvalue()
        self.assertIn("update-available", human)
        self.assertIn("up-to-date", human)
        self.assertIn("python bootstrap.py upgrade --latest", human)
        self.assertIn("'-core' or '-full' offline bundle", human)

        # Subprocess CLI --json + --all check
        cp_json = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(prefix),
            "--remote-manifest",
            str(rdir),
            "--all",
            "--json",
        )
        self.assertEqual(cp_json.returncode, 0, cp_json.stderr)
        payload = json.loads(cp_json.stdout)
        self.assertEqual(payload["schema"], "plain-analog-updates/1")
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["has_updates"])
        self.assertEqual(payload["pdks"]["sky130A"]["status"], "not_installed")
        self.assertEqual(payload["tools"]["adctoolbox"]["status"], "not_installed")

        # Subprocess CLI human output
        cp_human = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(prefix),
            "--remote-manifest",
            str(rdir),
        )
        self.assertEqual(cp_human.returncode, 0, cp_human.stderr)
        self.assertIn("python bootstrap.py upgrade --latest", cp_human.stdout)

    def test_check_updates_all_up_to_date_and_local_overrides(self) -> None:
        prefix = self.root / "prefix-current"
        ledger = _seed_installed_prefix(prefix, self.manifest, self.skills_idx, plat="linux-x86_64", include_viewer=False)

        # Mark one tool, one PDK, and one skill as local overrides — must never trigger false updates
        ledger["installed_tools"]["laylark"]["source"] = "local-bin"
        ledger["installed_tools"]["laylark"]["version"] = "0.0.1-dev"
        ledger["installed_pdks"]["mock180"]["source"] = "local-pdk"
        ledger["installed_pdks"]["mock180"]["version"] = "0.0.1-dev"
        _write_json(prefix / "installed.json", ledger)
        bootstrap.write_skill_marker(
            prefix / "skills" / "rnl",
            "rnl",
            "0.0.1-dev",
            source="local-skill",
            install_name="rnl",
        )

        rdir = _make_remote_dir(self.root, self.manifest, self.skills_idx)
        loaded_m, loaded_s, src_info = bootstrap.load_remote_manifest_and_skills(
            remote_manifest=str(rdir),
            local_skills_fallback=self.skills_idx,
        )
        report = bootstrap.cmd_check_updates(
            prefix=prefix,
            remote_manifest=loaded_m,
            remote_skills_index=loaded_s,
            source_info=src_info,
            plat="linux-x86_64",
        )
        self.assertTrue(report["ok"])
        self.assertFalse(report["has_updates"], report["updates"])
        self.assertEqual(report["updates"], [])
        self.assertEqual(report["tools"]["laylark"]["status"], "local_override")
        self.assertEqual(report["pdks"]["mock180"]["status"], "local_override")
        self.assertEqual(report["skills"]["rnl"]["status"], "local_override")

        buf = io.StringIO()
        with redirect_stdout(buf):
            bootstrap.print_updates_human(report)
        human = buf.getvalue()
        self.assertIn("All installed PlainAnalog components are up to date.", human)
        self.assertNotIn("upgrade --latest", human)

    def test_check_updates_legacy_installed_ledger_compatibility(self) -> None:
        prefix = self.root / "prefix-legacy"
        (prefix / "bin").mkdir(parents=True, exist_ok=True)
        for bname in ("toa", "rnl", "laylark", "seancer", "ngspice", "pa-verify"):
            (prefix / "bin" / bname).write_text("stub", encoding="utf-8")

        _write_json(
            prefix / "pdks" / "mock180" / "pdk.json",
            {"schema": "plain-analog-pdk/1", "id": "mock180", "version": self.manifest["pdks"]["mock180"]["version"]},
        )
        # Legacy skill marker (no release_tag field)
        rnl_sdir = prefix / "skills" / "rnl"
        rnl_sdir.mkdir(parents=True, exist_ok=True)
        (rnl_sdir / "SKILL.md").write_text("# rnl\n", encoding="utf-8")
        _write_json(
            rnl_sdir / bootstrap.SKILL_MARKER_NAME,
            {
                "schema": "plain-analog-skill-marker/1",
                "managed_by": bootstrap.SKILL_MANAGED_BY,
                "skill": "rnl",
                "version": self.skills_idx["skills"]["rnl"]["tool_version"],
                "source": "offline-bundle",
            },
        )
        # Legacy offline ledger: no distribution_release_tag, no per-tool entries for CLIs, no sha256 on pv_engine/osdi
        pv_eng_fname = self.manifest["tools"]["pa-verify"]["engine_artifacts"]["linux-x86_64"]["filename"]
        legacy_ledger = {
            "schema": "plain-analog-install/1",
            "ok": True,
            "mode": "offline",
            "distribution_version": self.manifest["distribution"]["version"],
            "profile": "minimal",
            "installed_tools": {
                "_bundled_binaries": ["laylark", "ngspice", "pa-verify", "rnl", "seancer", "toa"],
                "ngspice": {"source": "bundle", "osdi_models": 4},
                "pa-verify": {
                    "source": "bundle",
                    "wheel": f"klayout-{self.manifest['tools']['pa-verify']['version']}-cp312-cp312-manylinux_2_27_x86_64.whl",
                    "pv_engine": {"engine_archive": pv_eng_fname},
                },
            },
            "skills_installed": True,
            "installed_skills": {"rnl": {"version": self.skills_idx["skills"]["rnl"]["tool_version"]}},
            "installed_pdks": {"mock180": {"source": "bundle"}},
        }
        _write_json(prefix / "installed.json", legacy_ledger)

        # Against current manifest: zero crashes, zero false positives
        rdir_same = _make_remote_dir(self.root / "same", self.manifest, self.skills_idx)
        m_same, s_same, src_same = bootstrap.load_remote_manifest_and_skills(
            remote_manifest=str(rdir_same),
            local_skills_fallback=self.skills_idx,
        )
        rep_same = bootstrap.cmd_check_updates(
            prefix=prefix,
            remote_manifest=m_same,
            remote_skills_index=s_same,
            source_info=src_same,
            plat="linux-x86_64",
        )
        self.assertTrue(rep_same["ok"])
        self.assertFalse(rep_same["has_updates"], rep_same["updates"])
        self.assertEqual(rep_same["pdks"]["mock180"]["status"], "up-to-date")
        self.assertEqual(rep_same["tools"]["pa-verify"]["status"], "up-to-date")
        buf = io.StringIO()
        with redirect_stdout(buf):
            bootstrap.print_updates_human(rep_same)
        self.assertNotIn("Release : update-available", buf.getvalue())

        # Against bumped PDK + bumped pv-engine + bumped skill + pre-OSDI (osdi_models=0) legacy prefix
        legacy_ledger["installed_tools"]["ngspice"]["osdi_models"] = 0
        _write_json(prefix / "installed.json", legacy_ledger)
        rem_m = copy.deepcopy(self.manifest)
        rem_s = copy.deepcopy(self.skills_idx)
        rem_m["pdks"]["mock180"]["version"] = "99.6.1"
        rem_m["tools"]["pa-verify"]["engine_artifacts"]["linux-x86_64"]["filename"] = (
            "pv-engine-v0.30.14-r99-linux-x86_64.tar.gz"
        )
        rem_s["skills"]["rnl"]["tool_version"] = "99.7.2"
        rdir_new = _make_remote_dir(self.root / "newer", rem_m, rem_s)
        m_new, s_new, src_new = bootstrap.load_remote_manifest_and_skills(
            remote_manifest=str(rdir_new),
            local_skills_fallback=self.skills_idx,
        )
        rep_new = bootstrap.cmd_check_updates(
            prefix=prefix,
            remote_manifest=m_new,
            remote_skills_index=s_new,
            source_info=src_new,
            plat="linux-x86_64",
        )
        self.assertTrue(rep_new["has_updates"])
        keys = {(u["kind"], u["id"]) for u in rep_new["updates"]}
        self.assertIn(("pdk", "mock180"), keys)
        self.assertIn(("tool", "pa-verify"), keys)
        self.assertIn(("tool", "ngspice"), keys)
        self.assertIn(("skill", "rnl"), keys)

    def test_check_updates_uninstalled_prefix(self) -> None:
        empty_prefix = self.root / "does-not-exist"
        rdir = _make_remote_dir(self.root, self.manifest, self.skills_idx)

        cp = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(empty_prefix),
            "--remote-manifest",
            str(rdir),
            "--json",
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        data = json.loads(cp.stdout)
        self.assertEqual(data["schema"], "plain-analog-updates/1")
        self.assertTrue(data["ok"])
        self.assertFalse(data["installed"])
        self.assertFalse(data["has_updates"])
        self.assertEqual(data["updates"], [])

        cp_h = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(empty_prefix),
            "--remote-manifest",
            str(rdir),
        )
        self.assertEqual(cp_h.returncode, 0, cp_h.stderr)
        self.assertIn("python bootstrap.py install", cp_h.stdout)

    def test_check_updates_incompatible_schema_and_missing_path_fail_closed(self) -> None:
        prefix = self.root / "prefix-schema"
        bad_m = copy.deepcopy(self.manifest)
        bad_m["schema"] = "plain-analog-tools/2"
        rdir_bad_m = _make_remote_dir(self.root / "bad-manifest", bad_m, self.skills_idx)

        cp = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(prefix),
            "--remote-manifest",
            str(rdir_bad_m),
            "--json",
        )
        self.assertEqual(cp.returncode, 1)
        payload = json.loads(cp.stdout)
        self.assertEqual(payload["schema"], "plain-analog-updates/1")
        self.assertFalse(payload["ok"])
        self.assertIn("plain-analog-tools/2", payload["error"])
        self.assertIn("git pull", payload["error"])

        # Incompatible sibling skills/index.json schema also fails closed
        bad_s = copy.deepcopy(self.skills_idx)
        bad_s["schema"] = "plain-analog-skills/2"
        rdir_bad_s = _make_remote_dir(self.root / "bad-skills", self.manifest, bad_s)
        cp_s = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(prefix),
            "--remote-manifest",
            str(rdir_bad_s),
        )
        self.assertEqual(cp_s.returncode, 1)
        self.assertIn("plain-analog-skills/2", cp_s.stderr)

        # Missing path fails closed with exit code 1
        cp_missing = _run_bootstrap(
            "check-updates",
            "--prefix",
            str(prefix),
            "--remote-manifest",
            str(self.root / "missing-manifest.json"),
        )
        self.assertEqual(cp_missing.returncode, 1)

    def test_upgrade_latest_dry_run_and_remote_skills_propagation(self) -> None:
        prefix = self.root / "prefix-upg"
        _seed_installed_prefix(prefix, self.manifest, self.skills_idx, plat=bootstrap.detect_platform(), include_viewer=False)

        # Record a previously managed skill deploy dir to confirm upgrade --latest preserves it
        managed_dir = self.root / "agent-skills"
        (managed_dir / "plain-analog").mkdir(parents=True, exist_ok=True)
        (managed_dir / "plain-analog" / "SKILL.md").write_text("# old\n", encoding="utf-8")
        bootstrap.write_skill_marker(
            managed_dir / "plain-analog",
            "plain-analog",
            self.skills_idx["skills"]["plain-analog"]["tool_version"],
            source="bundled-local",
            install_name="plain-analog",
        )
        _write_json(
            prefix / "skills" / "deployed.json",
            {
                "schema": "plain-analog-skills-deployed/1",
                "targets": [str(managed_dir)],
            },
        )

        rem_m = copy.deepcopy(self.manifest)
        rem_s = copy.deepcopy(self.skills_idx)
        rem_m["distribution"]["release_tag"] = "v0.1.0-20990109"
        rem_m["tools"]["rnl"]["version"] = "99.7.2"
        rem_m["tools"]["rnl"]["release_tag"] = "core-v99.7.2"
        rem_m["pdks"]["mock180"]["version"] = "99.6.1"
        rem_m["pdks"]["mock180"]["release_tag"] = "v99.6.1"
        rem_s["skills"]["plain-analog"]["release_tag"] = "v0.1.0-20990109"
        rem_s["skills"]["rnl"]["tool_version"] = "99.7.2"
        rem_s["skills"]["rnl"]["release_tag"] = "core-v99.7.2"
        rem_s["skills"]["rnl"]["source_archive"]["url"] = "https://example.invalid/rnl-core-v99.7.2.tar.gz"
        rem_s["skills"]["rnl"]["source_archive"]["sha256"] = "d" * 64

        remote_skill_body = "---\nname: plain-analog\n---\n# Remote Updated Master Skill v0.1.0-20990109\n"
        rdir = _make_remote_dir(self.root, rem_m, rem_s, plain_analog_skill_md=remote_skill_body)

        before_ledger = (prefix / "installed.json").read_text(encoding="utf-8")

        cp = _run_bootstrap(
            "upgrade",
            "--latest",
            "--remote-manifest",
            str(rdir),
            "--prefix",
            str(prefix),
            "--no-path",
            "--dry-run",
            "--json",
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        res = json.loads(cp.stdout)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["mode"], "online")
        self.assertEqual(res["distribution_release_tag"], "v0.1.0-20990109")
        self.assertEqual(res["profile"], "core")
        self.assertEqual(res["pdks_selected"], ["mock180"])
        self.assertTrue(res["upgrade"]["preserved_from_ledger"])
        self.assertTrue(res["upgrade"]["latest"]["enabled"])
        self.assertEqual(res["upgrade"]["latest"]["release_tag"], "v0.1.0-20990109")
        self.assertIn(str(managed_dir), res["upgrade"]["refreshed_skill_dirs"])

        # Dry-run must NOT mutate installed.json
        self.assertEqual((prefix / "installed.json").read_text(encoding="utf-8"), before_ledger)

        # Verify remote skills/index.json + remote plain-analog SKILL.md are actually used in install_skills_into_prefix
        loaded_m, loaded_s, src_info = bootstrap.load_remote_manifest_and_skills(
            remote_manifest=str(rdir),
            local_skills_fallback=self.skills_idx,
        )
        # 1) URL dry-run must produce exactly ONE action for plain-analog (no duplicate fallback action)
        url_dry = bootstrap.install_skills_into_prefix(
            skills_index=loaded_s,
            prefix=prefix,
            mode="online",
            bundle_root=None,
            local_skills={},
            skills_targets=["none"],
            skills_dirs=[],
            cache_dir=prefix / ".cache",
            dry_run=True,
            quiet=True,
            selected_tools=["rnl"],
            remote_bundled_skills={"plain-analog": (rdir / "skills" / "plain-analog" / "SKILL.md").as_uri()},
            write_skills_index_payload=True,
        )
        pa_actions = [a for a in url_dry["actions"] if a.get("skill") == "plain-analog"]
        self.assertEqual(len(pa_actions), 1)
        self.assertEqual(pa_actions[0]["action"], "download_remote_bundled_skill")
        rnl_actions = [a for a in url_dry["actions"] if a.get("skill") == "rnl"]
        self.assertEqual(len(rnl_actions), 1)
        self.assertEqual(rnl_actions[0]["url"], "https://example.invalid/rnl-core-v99.7.2.tar.gz")
        self.assertEqual(rnl_actions[0]["sha256"], "d" * 64)

        # 2) Non-dry-run with local remote_bundled_skills writes updated skills/index.json and remote SKILL.md
        only_pa_idx = {"schema": bootstrap.SKILLS_SCHEMA, "skills": {"plain-analog": loaded_s["skills"]["plain-analog"]}}
        sk_live = bootstrap.install_skills_into_prefix(
            skills_index=only_pa_idx,
            prefix=prefix,
            mode="online",
            bundle_root=None,
            local_skills={},
            skills_targets=["none"],
            skills_dirs=[],
            cache_dir=prefix / ".cache",
            dry_run=False,
            quiet=True,
            selected_tools=[],
            remote_bundled_skills=src_info["remote_bundled_skills"],
            write_skills_index_payload=True,
        )
        self.assertTrue(sk_live["ok"])
        self.assertEqual(sk_live["installed_skills"]["plain-analog"]["release_tag"], "v0.1.0-20990109")
        self.assertIn("Remote Updated Master Skill v0.1.0-20990109", (prefix / "skills" / "plain-analog" / "SKILL.md").read_text(encoding="utf-8"))
        saved_idx = json.loads((prefix / "skills" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_idx["skills"]["plain-analog"]["release_tag"], "v0.1.0-20990109")

    def test_upgrade_latest_fail_closed_offline_safety_guards(self) -> None:
        prefix = self.root / "prefix-guard"
        rdir = _make_remote_dir(self.root, self.manifest, self.skills_idx)

        # 1) --latest + --mode offline must be rejected immediately
        cp_off = _run_bootstrap(
            "upgrade",
            "--latest",
            "--mode",
            "offline",
            "--remote-manifest",
            str(rdir),
            "--prefix",
            str(prefix),
            "--dry-run",
        )
        self.assertEqual(cp_off.returncode, 1)
        self.assertIn("--mode offline", cp_off.stderr)

        # 2) --latest + --bundle must be rejected immediately
        fake_bundle = self.root / "fake-bundle"
        fake_bundle.mkdir()
        cp_bun = _run_bootstrap(
            "upgrade",
            "--latest",
            "--bundle",
            str(fake_bundle),
            "--remote-manifest",
            str(rdir),
            "--prefix",
            str(prefix),
            "--dry-run",
        )
        self.assertEqual(cp_bun.returncode, 1)
        self.assertIn("--bundle", cp_bun.stderr)

        # 3) --remote-manifest without --latest must be rejected
        cp_no_lat = _run_bootstrap(
            "upgrade",
            "--remote-manifest",
            str(rdir),
            "--prefix",
            str(prefix),
            "--dry-run",
        )
        self.assertEqual(cp_no_lat.returncode, 1)
        self.assertIn("requires --latest", cp_no_lat.stderr)

        # 4) Self-bundle directory rejects implicit --mode auto --latest, allows explicit --mode online --latest
        self_bundle = self.root / "extracted-offline-bundle"
        (self_bundle / "bin").mkdir(parents=True, exist_ok=True)
        _write_json(self_bundle / "bundle-meta.json", {"schema": "plain-analog-bundle/1", "tier": "core"})
        (self_bundle / "BUNDLE-SHA256SUMS").write_text("", encoding="utf-8")
        with self.assertRaises(RuntimeError) as ctx:
            bootstrap.validate_upgrade_latest_safety(mode="auto", bundle=None, script_dir=self_bundle)
        self.assertIn("--mode online --latest", str(ctx.exception))
        # Explicit --mode online is allowed
        bootstrap.validate_upgrade_latest_safety(mode="online", bundle=None, script_dir=self_bundle)

        # 5) Incompatible remote schema fails closed on upgrade --latest
        bad_m = copy.deepcopy(self.manifest)
        bad_m["schema"] = "plain-analog-tools/2"
        rdir_bad = _make_remote_dir(self.root / "bad-upg", bad_m, self.skills_idx)
        cp_bad = _run_bootstrap(
            "upgrade",
            "--latest",
            "--remote-manifest",
            str(rdir_bad),
            "--prefix",
            str(prefix),
            "--dry-run",
        )
        self.assertEqual(cp_bad.returncode, 1)
        self.assertIn("plain-analog-tools/2", cp_bad.stderr)

    def test_offline_install_enriches_ledger_for_clean_check_updates(self) -> None:
        plat = bootstrap.detect_platform()
        broot = self.root / "mini-offline-bundle"
        (broot / "bin").mkdir(parents=True, exist_ok=True)
        for tid in ("toa", "rnl", "laylark", "seancer"):
            for b in self.manifest["tools"][tid].get("binaries") or [tid]:
                (broot / "bin" / bootstrap.exe_name(b, plat)).write_text("stub", encoding="utf-8")
        _write_json(
            broot / "pdks" / "mock180" / "pdk.json",
            {
                "schema": "plain-analog-pdk/1",
                "id": "mock180",
                "version": self.manifest["pdks"]["mock180"]["version"],
            },
        )
        _write_json(broot / "manifest.json", self.manifest)
        _write_json(broot / "skills" / "index.json", self.skills_idx)
        for sname in ("plain-analog", "toa", "rnl", "laylark", "seancer"):
            ss = self.skills_idx["skills"][sname]
            dname = bootstrap.skill_install_name(sname, ss)
            sdir = broot / "skills" / dname
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "SKILL.md").write_text(f"# {sname}\n", encoding="utf-8")
        _write_json(
            broot / "bundle-meta.json",
            {
                "schema": "plain-analog-bundle/1",
                "version": self.manifest["distribution"]["release_tag"].lstrip("v"),
                "platform": plat,
                "tier": "core",
                "include_viewers": False,
            },
        )
        bootstrap.write_bundle_internal_sums(broot)

        prefix = self.root / "offline-prefix"
        res = bootstrap.cmd_install_offline(
            manifest=self.manifest,
            skills_index=self.skills_idx,
            bundle_path=broot,
            auto_detected=False,
            prefix=prefix,
            local_bins={},
            local_pdks={},
            local_skills={},
            skip_skills=False,
            skills_targets=["none"],
            skills_dirs=[],
            configure_path=False,
            shell_profile=None,
            dry_run=False,
            quiet=True,
            profile_name="custom",
            requested_pdks=["mock180"],
            selected_toolboxes=["plain-core", "remote-eda"],
            pdk_base_profile="core",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["distribution_release_tag"], self.manifest["distribution"]["release_tag"])
        self.assertEqual(res["installed_tools"]["rnl"]["version"], self.manifest["tools"]["rnl"]["version"])
        self.assertEqual(res["installed_tools"]["rnl"]["release_tag"], self.manifest["tools"]["rnl"]["release_tag"])
        self.assertEqual(res["installed_pdks"]["mock180"]["release_tag"], self.manifest["pdks"]["mock180"]["release_tag"])
        self.assertEqual(
            res["installed_skills"]["plain-analog"]["release_tag"],
            self.skills_idx["skills"]["plain-analog"]["release_tag"],
        )

        # Immediately running check-updates against the same manifest must report 0 updates
        rdir = _make_remote_dir(self.root, self.manifest, self.skills_idx)
        m_rem, s_rem, src_rem = bootstrap.load_remote_manifest_and_skills(
            remote_manifest=str(rdir),
            local_skills_fallback=self.skills_idx,
        )
        rep = bootstrap.cmd_check_updates(
            prefix=prefix,
            remote_manifest=m_rem,
            remote_skills_index=s_rem,
            source_info=src_rem,
            plat=plat,
        )
        self.assertTrue(rep["ok"])
        self.assertFalse(rep["has_updates"], rep["updates"])
        self.assertEqual(rep["tools"]["rnl"]["status"], "up-to-date")
        self.assertEqual(rep["pdks"]["mock180"]["status"], "up-to-date")
        self.assertEqual(rep["skills"]["plain-analog"]["status"], "up-to-date")


if __name__ == "__main__":
    unittest.main()
