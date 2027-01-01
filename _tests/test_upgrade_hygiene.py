#!/usr/bin/env python3
"""Isolated unit regression tests for PlainAnalog in-place upgrade hygiene & `bootstrap.py upgrade`.

Uses Python 3.9+ stdlib only, zero network access, writes strictly inside temporary
directories, and always passes `--no-path` so user PATH / PLAIN_ANALOG_HOME are never modified.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bootstrap  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    return path


def _write_bundle_dir(
    bundle_dir: Path,
    pdk_version: str,
    pdk_files: dict[str, str],
    skill_body: str,
    *,
    include_viewers: bool = False,
    tier: str | None = None,
) -> Path:
    """Create a minimal valid self-contained offline bundle directory with BUNDLE-SHA256SUMS."""
    bundle_dir.mkdir(parents=True, exist_ok=True)
    pdk_dir = bundle_dir / "pdks" / "mock180"
    pdk_dir.mkdir(parents=True, exist_ok=True)
    (pdk_dir / "pdk.json").write_text(
        json.dumps({"schema": "plain-analog-pdk/1", "id": "mock180", "version": pdk_version}, indent=2) + "\n",
        encoding="utf-8",
    )
    for rel, content in pdk_files.items():
        fp = pdk_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")

    if include_viewers:
        for vid, fname in (
            ("toa-viewer", "TOA-Viewer-test.bin"),
            ("rnl-viewer", "RNL-Viewer-test.bin"),
            ("laylark-viewer", "Laylark-Viewer-test.bin"),
        ):
            vdir = bundle_dir / "engines" / "viewers" / vid
            vdir.mkdir(parents=True, exist_ok=True)
            (vdir / fname).write_bytes(f"stub-{vid}\n".encode("utf-8"))

    sk_dir = bundle_dir / "skills" / "plain-analog"
    sk_dir.mkdir(parents=True, exist_ok=True)
    (sk_dir / "SKILL.md").write_text(skill_body, encoding="utf-8")
    (bundle_dir / "skills" / "index.json").write_text(
        json.dumps(
            {
                "schema": "plain-analog-skills/1",
                "skills": {
                    "plain-analog": {
                        "tool": None,
                        "tool_version": pdk_version,
                        "status": "available",
                        "required": True,
                        "source_type": "bundled_local",
                        "local_path": "skills/plain-analog",
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    eff_tier = tier or ("full" if include_viewers else "core")
    (bundle_dir / "bundle-meta.json").write_text(
        json.dumps(
            {
                "schema": "plain-analog-bundle/1",
                "version": f"0.1.0-test-{pdk_version}",
                "platform": bootstrap.detect_platform(),
                "tier": eff_tier,
                "include_viewers": include_viewers,
                "bundled_toolboxes": (
                    ["plain-core", "open-sim", "open-pv", "remote-eda", "viewers"]
                    if include_viewers
                    else ["plain-core", "open-sim", "open-pv", "remote-eda"]
                ),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    sums_lines: list[str] = []
    for fpath in sorted(p for p in bundle_dir.rglob("*") if p.is_file() and p.name != "BUNDLE-SHA256SUMS"):
        rel = fpath.relative_to(bundle_dir).as_posix()
        digest = _sha256_bytes(fpath.read_bytes())
        sums_lines.append(f"{digest}  {rel}")
    (bundle_dir / "BUNDLE-SHA256SUMS").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    return bundle_dir


class ViewerAndOfflinePdkUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-upgrade-hygiene-test-")
        self.root = Path(self._td.name).resolve()
        self.prefix = self.root / "prefix"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_viewer_single_file_upgrade_removes_old_exe_and_preserves_on_failure(self) -> None:
        dl = self.root / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        exe_v1 = dl / "Laylark-Viewer-0.2.1-windows-x64.exe"
        exe_v2 = dl / "Laylark-Viewer-0.2.2-windows-x64.exe"
        exe_v1.write_bytes(b"viewer-v0.2.1")
        exe_v2.write_bytes(b"viewer-v0.2.2")

        vdir1 = bootstrap.install_viewer_artifact(
            "laylark-viewer",
            {"filename": exe_v1.name, "archive_type": "exe"},
            exe_v1,
            self.prefix,
            quiet=True,
        )
        self.assertEqual([p.name for p in vdir1.iterdir()], [exe_v1.name])

        # Upgrade to 0.2.2: old 0.2.1 exe must be gone, zero leftover staging/backup dirs
        vdir2 = bootstrap.install_viewer_artifact(
            "laylark-viewer",
            {"filename": exe_v2.name, "archive_type": "exe"},
            exe_v2,
            self.prefix,
            quiet=True,
        )
        self.assertEqual(vdir2, vdir1)
        self.assertEqual([p.name for p in vdir2.iterdir()], [exe_v2.name])
        self.assertEqual((vdir2 / exe_v2.name).read_bytes(), b"viewer-v0.2.2")
        self.assertEqual([p.name for p in (self.prefix / "engines").iterdir()], ["laylark-viewer"])

        # Failed upgrade (missing source file) must NOT wipe existing 0.2.2 viewer
        with self.assertRaises(OSError):
            bootstrap.install_viewer_artifact(
                "laylark-viewer",
                {"filename": "Laylark-Viewer-0.2.3-windows-x64.exe", "archive_type": "exe"},
                dl / "missing.exe",
                self.prefix,
                quiet=True,
            )
        self.assertEqual([p.name for p in vdir2.iterdir()], [exe_v2.name])
        self.assertEqual((vdir2 / exe_v2.name).read_bytes(), b"viewer-v0.2.2")
        self.assertEqual([p.name for p in (self.prefix / "engines").iterdir()], ["laylark-viewer"])

    def test_viewer_zip_upgrade_removes_stale_files_and_preserves_on_corrupt_zip(self) -> None:
        dl = self.root / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        z1 = _make_zip(
            dl / "rnl-viewer-0.7.0.zip",
            {
                "RNL-Viewer.exe": "bin-0.7.0",
                "stale_helper.dll": "old-dll",
                "docs/deprecated.txt": "remove-me",
            },
        )
        z2 = _make_zip(
            dl / "rnl-viewer-0.7.1.zip",
            {
                "RNL-Viewer.exe": "bin-0.7.1",
                "fresh_helper.dll": "new-dll",
            },
        )
        corrupt = dl / "rnl-viewer-0.7.2.zip"
        corrupt.write_bytes(b"not-a-valid-zip-archive")

        vdir = bootstrap.install_viewer_artifact(
            "rnl-viewer",
            {"filename": z1.name, "archive_type": "zip"},
            z1,
            self.prefix,
            quiet=True,
        )
        self.assertTrue((vdir / "stale_helper.dll").is_file())
        self.assertTrue((vdir / "docs" / "deprecated.txt").is_file())

        # Upgrade to 0.7.1: stale files from 0.7.0 must be completely removed
        bootstrap.install_viewer_artifact(
            "rnl-viewer",
            {"filename": z2.name, "archive_type": "zip"},
            z2,
            self.prefix,
            quiet=True,
        )
        self.assertEqual((vdir / "RNL-Viewer.exe").read_text(encoding="utf-8"), "bin-0.7.1")
        self.assertTrue((vdir / "fresh_helper.dll").is_file())
        self.assertFalse((vdir / "stale_helper.dll").exists())
        self.assertFalse((vdir / "docs").exists())
        self.assertEqual([p.name for p in (self.prefix / "engines").iterdir()], ["rnl-viewer"])

        # Corrupt zip on upgrade must fail without wiping working 0.7.1 installation
        with self.assertRaises(zipfile.BadZipFile):
            bootstrap.install_viewer_artifact(
                "rnl-viewer",
                {"filename": corrupt.name, "archive_type": "zip"},
                corrupt,
                self.prefix,
                quiet=True,
            )
        self.assertEqual((vdir / "RNL-Viewer.exe").read_text(encoding="utf-8"), "bin-0.7.1")
        self.assertTrue((vdir / "fresh_helper.dll").is_file())
        self.assertEqual([p.name for p in (self.prefix / "engines").iterdir()], ["rnl-viewer"])

    def test_offline_upgrade_replaces_bundled_pdk_cleanly_while_preserving_other_pdks(self) -> None:
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        skills_idx = bootstrap.load_skills_index()

        # Pre-seed old mock180 with stale file + an unrelated extra PDK directory
        old_pdk = self.prefix / "pdks" / "mock180"
        old_pdk.mkdir(parents=True, exist_ok=True)
        (old_pdk / "pdk.json").write_text(
            json.dumps({"schema": "plain-analog-pdk/1", "id": "mock180", "version": "0.1.0"}) + "\n",
            encoding="utf-8",
        )
        (old_pdk / "obsolete_rule.txt").write_text("stale-v0.1.0\n", encoding="utf-8")

        extra_pdk = self.prefix / "pdks" / "custom_pdk"
        extra_pdk.mkdir(parents=True, exist_ok=True)
        (extra_pdk / "pdk.json").write_text(
            json.dumps({"schema": "plain-analog-pdk/1", "id": "custom_pdk", "version": "9.9.9"}) + "\n",
            encoding="utf-8",
        )

        bundle_dir = _write_bundle_dir(
            self.root / "bundle-v2",
            pdk_version="0.2.0",
            pdk_files={"verification/pex/stack.json": '{"layers": []}\n'},
            skill_body="---\nname: plain-analog\n---\n# v0.2.0\n",
        )

        res = bootstrap.cmd_install_offline(
            manifest=manifest,
            skills_index=skills_idx,
            bundle_path=bundle_dir,
            auto_detected=False,
            prefix=self.prefix,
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
        )
        self.assertTrue(res["ok"])
        self.assertEqual(json.loads((old_pdk / "pdk.json").read_text(encoding="utf-8"))["version"], "0.2.0")
        self.assertTrue((old_pdk / "verification" / "pex" / "stack.json").is_file())
        self.assertFalse((old_pdk / "obsolete_rule.txt").exists())
        # Unrelated user PDK directory must remain untouched
        self.assertTrue((extra_pdk / "pdk.json").is_file())
        self.assertEqual(sorted(p.name for p in (self.prefix / "pdks").iterdir()), ["custom_pdk", "mock180"])


class UpgradeSubcommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-upgrade-cmd-test-")
        self.root = Path(self._td.name).resolve()
        self.prefix = self.root / "prefix"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_resolve_upgrade_options_and_offline_cli_refresh_managed_targets_only(self) -> None:
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        managed_dir = self.root / "agent-managed"
        deleted_dir = self.root / "agent-deleted"
        unmanaged_dir = self.root / "agent-unmanaged"

        # managed_dir has one PlainAnalog-managed skill and one unrelated user skill
        (managed_dir / "plain-analog").mkdir(parents=True, exist_ok=True)
        (managed_dir / "plain-analog" / "SKILL.md").write_text("OLD-MANAGED-SKILL\n", encoding="utf-8")
        bootstrap.write_skill_marker(
            managed_dir / "plain-analog", "plain-analog", "0.1.0", source="bundled-local"
        )
        (managed_dir / "user-own-skill").mkdir(parents=True, exist_ok=True)
        (managed_dir / "user-own-skill" / "SKILL.md").write_text("USER-CUSTOM\n", encoding="utf-8")

        # unmanaged_dir exists on disk but holds NO PlainAnalog-managed skill directories
        (unmanaged_dir / "plain-analog").mkdir(parents=True, exist_ok=True)
        (unmanaged_dir / "plain-analog" / "SKILL.md").write_text("UNMANAGED-USER-COPY\n", encoding="utf-8")

        # Seed installed.json (prior full profile, --no-path, extra manifest PDK mock28) + deployed.json
        bootstrap.write_installed_ledger(
            self.prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "full",
                "skills_installed": True,
                "path_config": {"action": "skipped"},
                "installed_pdks": {
                    "mock180": {"source": "github-release"},
                    "mock28": {"source": "github-release"},
                    "my_local": {"source": "local-pdk"},
                },
            },
        )
        (self.prefix / "skills").mkdir(parents=True, exist_ok=True)
        (self.prefix / "skills" / "deployed.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-skills-deployed/1",
                    "targets": [str(managed_dir), str(deleted_dir), str(unmanaged_dir)],
                    "skills": {
                        "plain-analog": [str(managed_dir / "plain-analog" / "SKILL.md")],
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        upg = bootstrap.resolve_upgrade_options(
            self.prefix,
            manifest,
            explicit_profile=None,
            explicit_pdk="",
            explicit_skills_targets=[],
            explicit_skills_dirs=[],
            explicit_skip_skills=False,
            explicit_no_path=False,
            explicit_shell_profile=None,
            local_skills={},
        )
        self.assertEqual(upg["profile"], "full")
        self.assertTrue(upg["preserved_from_ledger"])
        self.assertFalse(upg["configure_path"])
        self.assertIn("mock28", upg["requested_pdks"])
        self.assertNotIn("my_local", upg["requested_pdks"])
        self.assertEqual(upg["skills_targets"], ["none"])
        self.assertEqual(upg["skills_dirs"], [managed_dir.resolve()])

        # Run real `bootstrap.py upgrade` CLI against a newer '-full' offline bundle with --no-path
        bundle_dir = _write_bundle_dir(
            self.root / "new-bundle",
            pdk_version="0.2.1",
            pdk_files={"notes.txt": "fresh-bundle\n"},
            skill_body="---\nname: plain-analog\n---\n# NEW-UPGRADED-SKILL\n",
            include_viewers=True,
        )
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "bootstrap.py"),
                "upgrade",
                "--prefix",
                str(self.prefix),
                "--bundle",
                str(bundle_dir),
                "--no-path",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["path_config"]["action"], "skipped")
        self.assertEqual(payload["upgrade"]["profile"], "full")
        self.assertEqual(payload["upgrade"]["refreshed_skill_dirs"], [str(managed_dir.resolve())])

        # Managed skill dir was refreshed; user skill untouched; deleted dir not recreated; unmanaged dir untouched
        self.assertIn("NEW-UPGRADED-SKILL", (managed_dir / "plain-analog" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual((managed_dir / "user-own-skill" / "SKILL.md").read_text(encoding="utf-8"), "USER-CUSTOM\n")
        self.assertFalse(deleted_dir.exists())
        self.assertEqual((unmanaged_dir / "plain-analog" / "SKILL.md").read_text(encoding="utf-8"), "UNMANAGED-USER-COPY\n")

    def test_cli_upgrade_dry_run_preserves_full_profile_and_allows_override(self) -> None:
        bootstrap.write_installed_ledger(
            self.prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "full",
                "skills_installed": True,
                "path_config": {"action": "skipped"},
            },
        )

        # Default upgrade inherits profile=full from installed.json
        proc_full = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "bootstrap.py"),
                "upgrade",
                "--prefix",
                str(self.prefix),
                "--dry-run",
                "--no-path",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        p_full = json.loads(proc_full.stdout)
        self.assertTrue(p_full["ok"])
        self.assertEqual(p_full["profile"], "full")
        self.assertEqual(p_full["upgrade"]["profile"], "full")
        action_tools = {a.get("tool") for a in p_full.get("actions", []) if "tool" in a}
        self.assertIn("toa-viewer", action_tools)
        self.assertIn("rnl-viewer", action_tools)
        self.assertIn("laylark-viewer", action_tools)

        # Explicit --profile minimal overrides prior profile (compatibility alias of 'core')
        proc_min = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "bootstrap.py"),
                "upgrade",
                "--prefix",
                str(self.prefix),
                "--profile",
                "minimal",
                "--dry-run",
                "--no-path",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        p_min = json.loads(proc_min.stdout)
        self.assertTrue(p_min["ok"])
        self.assertEqual(p_min["profile"], "core")
        self.assertEqual(p_min["upgrade"]["profile"], "core")
        min_tools = {a.get("tool") for a in p_min.get("actions", []) if "tool" in a}
        self.assertNotIn("toa-viewer", min_tools)
        self.assertNotIn("rnl-viewer", min_tools)
        self.assertNotIn("laylark-viewer", min_tools)

        # Without installed.json, upgrade defaults cleanly to core
        fresh_prefix = self.root / "fresh-prefix"
        proc_fresh = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "bootstrap.py"),
                "upgrade",
                "--prefix",
                str(fresh_prefix),
                "--dry-run",
                "--no-path",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        p_fresh = json.loads(proc_fresh.stdout)
        self.assertTrue(p_fresh["ok"])
        self.assertEqual(p_fresh["profile"], "core")
        self.assertFalse(p_fresh["upgrade"]["preserved_from_ledger"])


class EnvScriptsAndDoctorModelsOverlayTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-env-doctor-test-")
        self.root = Path(self._td.name).resolve()
        self.prefix = self.root / "prefix"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_write_env_scripts_exports_spice_scripts_in_sh_ps1_and_cmd(self) -> None:
        scripts = bootstrap.write_env_scripts(self.prefix)
        self.assertEqual(set(scripts.keys()), {"sh", "ps1", "cmd"})

        sh_txt = Path(scripts["sh"]).read_text(encoding="utf-8")
        ps1_txt = Path(scripts["ps1"]).read_text(encoding="utf-8")
        cmd_txt = Path(scripts["cmd"]).read_text(encoding="utf-8")

        self.assertIn('export SPICE_SCRIPTS="${SPICE_SCRIPTS:-${PLAIN_ANALOG_HOME}/share/ngspice/scripts}"', sh_txt)
        self.assertIn('if (-not $env:SPICE_SCRIPTS)', ps1_txt)
        self.assertIn('Join-Path $env:PLAIN_ANALOG_HOME "share\\ngspice\\scripts"', ps1_txt)
        self.assertIn('if not defined SPICE_SCRIPTS set "SPICE_SCRIPTS=%PLAIN_ANALOG_HOME%\\share\\ngspice\\scripts"', cmd_txt)

        # Verify doctor reports all three env scripts and matches doctor-v1.schema.json
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        skills_idx = bootstrap.load_skills_index()
        rep = bootstrap.run_doctor(manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True)
        self.assertEqual(rep["env_scripts"]["sh"], scripts["sh"])
        self.assertEqual(rep["env_scripts"]["ps1"], scripts["ps1"])
        self.assertEqual(rep["env_scripts"]["cmd"], scripts["cmd"])

    def test_write_env_scripts_exports_runnable_viewers_refreshes_on_upgrade_and_skips_dmg(self) -> None:
        # 1. Minimal profile (no viewers installed) -> zero *_VIEWER env vars emitted
        p_min = self.root / "prefix-min"
        s_min = bootstrap.write_env_scripts(p_min)
        for key in ("sh", "ps1", "cmd"):
            txt = Path(s_min[key]).read_text(encoding="utf-8")
            for var in ("TOA_VIEWER", "RNL_VIEWER", "LAYLARK_VIEWER"):
                self.assertNotIn(var, txt)

        # 2. Full Windows layout (including nested RNL-Viewer zip dir + uninstaller distraction) -> exact paths exported
        p_win = self.root / "prefix-full-win"
        dl = self.root / "dl-viewers"
        dl.mkdir(parents=True, exist_ok=True)
        toa_v1 = dl / "TOA-Viewer-0.1.2-windows-x64.exe"
        toa_v1.write_bytes(b"toa-012")
        ll_v1 = dl / "Laylark-Viewer-0.2.3-windows-x64.exe"
        ll_v1.write_bytes(b"ll-023")
        rnl_zip = _make_zip(
            dl / "RNL-Viewer-0.7.2-with-packages-windows-x64.zip",
            {
                "RNL-Viewer-0.7.2-with-packages-windows-x64/RNL-Viewer-0.7.2-windows-x64.exe": "rnl-072",
                "RNL-Viewer-0.7.2-with-packages-windows-x64/unins000.exe": "uninstaller",
                "RNL-Viewer-0.7.2-with-packages-windows-x64/packages/std/pkg.rnl": "* pkg",
            },
        )
        bootstrap.install_viewer_artifact("toa-viewer", {"filename": toa_v1.name, "archive_type": "raw"}, toa_v1, p_win, quiet=True)
        bootstrap.install_viewer_artifact("rnl-viewer", {"filename": rnl_zip.name, "archive_type": "zip"}, rnl_zip, p_win, quiet=True)
        bootstrap.install_viewer_artifact("laylark-viewer", {"filename": ll_v1.name, "archive_type": "raw"}, ll_v1, p_win, quiet=True)

        s_win = bootstrap.write_env_scripts(p_win)
        sh_w = Path(s_win["sh"]).read_text(encoding="utf-8")
        ps_w = Path(s_win["ps1"]).read_text(encoding="utf-8")
        cmd_w = Path(s_win["cmd"]).read_text(encoding="utf-8")

        self.assertIn('export TOA_VIEWER="${PLAIN_ANALOG_HOME}/engines/toa-viewer/TOA-Viewer-0.1.2-windows-x64.exe"', sh_w)
        self.assertIn(
            'export RNL_VIEWER="${PLAIN_ANALOG_HOME}/engines/rnl-viewer/RNL-Viewer-0.7.2-with-packages-windows-x64/RNL-Viewer-0.7.2-windows-x64.exe"',
            sh_w,
        )
        self.assertIn('export LAYLARK_VIEWER="${PLAIN_ANALOG_HOME}/engines/laylark-viewer/Laylark-Viewer-0.2.3-windows-x64.exe"', sh_w)
        self.assertIn(
            '$env:TOA_VIEWER = Join-Path $env:PLAIN_ANALOG_HOME "engines\\toa-viewer\\TOA-Viewer-0.1.2-windows-x64.exe"',
            ps_w,
        )
        self.assertIn(
            '$env:RNL_VIEWER = Join-Path $env:PLAIN_ANALOG_HOME "engines\\rnl-viewer\\RNL-Viewer-0.7.2-with-packages-windows-x64\\RNL-Viewer-0.7.2-windows-x64.exe"',
            ps_w,
        )
        self.assertIn(
            '$env:LAYLARK_VIEWER = Join-Path $env:PLAIN_ANALOG_HOME "engines\\laylark-viewer\\Laylark-Viewer-0.2.3-windows-x64.exe"',
            ps_w,
        )
        self.assertIn(
            'set "TOA_VIEWER=%PLAIN_ANALOG_HOME%\\engines\\toa-viewer\\TOA-Viewer-0.1.2-windows-x64.exe"',
            cmd_w,
        )
        self.assertNotIn("unins000.exe", ps_w)

        # 3. Cross-version upgrade refreshes env scripts to new versioned executable names
        toa_v2 = dl / "TOA-Viewer-0.1.3-windows-x64.exe"
        toa_v2.write_bytes(b"toa-013")
        ll_v2 = dl / "Laylark-Viewer-0.2.4-windows-x64.exe"
        ll_v2.write_bytes(b"ll-024")
        bootstrap.install_viewer_artifact("toa-viewer", {"filename": toa_v2.name, "archive_type": "raw"}, toa_v2, p_win, quiet=True)
        bootstrap.install_viewer_artifact("laylark-viewer", {"filename": ll_v2.name, "archive_type": "raw"}, ll_v2, p_win, quiet=True)
        s_win2 = bootstrap.write_env_scripts(p_win)
        ps_w2 = Path(s_win2["ps1"]).read_text(encoding="utf-8")
        sh_w2 = Path(s_win2["sh"]).read_text(encoding="utf-8")
        cmd_w2 = Path(s_win2["cmd"]).read_text(encoding="utf-8")
        self.assertIn("TOA-Viewer-0.1.3-windows-x64.exe", ps_w2)
        self.assertNotIn("TOA-Viewer-0.1.2-windows-x64.exe", ps_w2)
        self.assertIn("Laylark-Viewer-0.2.4-windows-x64.exe", sh_w2)
        self.assertNotIn("Laylark-Viewer-0.2.3-windows-x64.exe", sh_w2)
        self.assertIn("TOA-Viewer-0.1.3-windows-x64.exe", cmd_w2)

        # 4. Linux AppImage layout exports all three AppImage paths
        p_lin = self.root / "prefix-full-linux"
        for vid, fname in (
            ("toa-viewer", "TOA-Viewer-0.1.3-linux-x86_64.AppImage"),
            ("rnl-viewer", "RNL-Viewer-0.7.2-with-packages-linux-x86_64.AppImage"),
            ("laylark-viewer", "Laylark-Viewer-0.2.4-linux-x86_64.AppImage"),
        ):
            f = dl / fname
            f.write_bytes(b"appimage")
            bootstrap.install_viewer_artifact(vid, {"filename": fname, "archive_type": "raw"}, f, p_lin, quiet=True)
        sh_lin = Path(bootstrap.write_env_scripts(p_lin)["sh"]).read_text(encoding="utf-8")
        self.assertIn('export TOA_VIEWER="${PLAIN_ANALOG_HOME}/engines/toa-viewer/TOA-Viewer-0.1.3-linux-x86_64.AppImage"', sh_lin)
        self.assertIn('export RNL_VIEWER="${PLAIN_ANALOG_HOME}/engines/rnl-viewer/RNL-Viewer-0.7.2-with-packages-linux-x86_64.AppImage"', sh_lin)
        self.assertIn('export LAYLARK_VIEWER="${PLAIN_ANALOG_HOME}/engines/laylark-viewer/Laylark-Viewer-0.2.4-linux-x86_64.AppImage"', sh_lin)

        # 5. macOS .dmg disk images MUST NOT be exported; runnable .app/Contents/MacOS/<bin> IS exported
        p_mac = self.root / "prefix-full-macos"
        for vid, fname in (
            ("toa-viewer", "TOA-Viewer-0.1.3-macos-arm64.dmg"),
            ("rnl-viewer", "RNL-Viewer-0.7.2-with-packages-macos-arm64.dmg"),
        ):
            f = dl / fname
            f.write_bytes(b"dmg-image")
            bootstrap.install_viewer_artifact(vid, {"filename": fname, "archive_type": "raw"}, f, p_mac, quiet=True)
        # Simulate a future extracted Laylark Viewer .app bundle (plus an Electron Helper app that must be ignored)
        ll_app_bin = p_mac / "engines" / "laylark-viewer" / "Laylark Viewer.app" / "Contents" / "MacOS" / "Laylark Viewer"
        ll_helper_bin = (
            p_mac / "engines" / "laylark-viewer" / "Laylark Viewer.app" / "Contents"
            / "Frameworks" / "Laylark Viewer Helper.app" / "Contents" / "MacOS" / "Laylark Viewer Helper"
        )
        ll_app_bin.parent.mkdir(parents=True, exist_ok=True)
        ll_helper_bin.parent.mkdir(parents=True, exist_ok=True)
        ll_app_bin.write_bytes(b"macho")
        ll_helper_bin.write_bytes(b"helper")
        sh_mac = Path(bootstrap.write_env_scripts(p_mac)["sh"]).read_text(encoding="utf-8")
        self.assertNotIn("TOA_VIEWER", sh_mac)
        self.assertNotIn("RNL_VIEWER", sh_mac)
        self.assertNotIn(".dmg", sh_mac)
        self.assertIn(
            'export LAYLARK_VIEWER="${PLAIN_ANALOG_HOME}/engines/laylark-viewer/Laylark Viewer.app/Contents/MacOS/Laylark Viewer"',
            sh_mac,
        )

    def test_doctor_warns_missing_external_models_overlay_and_clears_when_present(self) -> None:
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        skills_idx = bootstrap.load_skills_index()

        # Install an adapter PDK declaring external device models (e.g. sky130A-style adapter pack)
        pdk_dir = self.prefix / "pdks" / "open_adapter"
        pdk_dir.mkdir(parents=True, exist_ok=True)
        (pdk_dir / "pdk.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk/1",
                    "id": "open_adapter",
                    "version": "0.2.0",
                    "upstream": "upstream.json",
                    "capabilities": {
                        "models": {
                            "status": "external",
                            "tool": "ngspice",
                            "entries": ["upstream.json"],
                        }
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (pdk_dir / "upstream.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk-upstream/1",
                    "id": "open_adapter",
                    "overlays": [{"target_path": "frontend/models"}],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        # 1. Missing frontend/models/ -> status stays "ok", details.models_overlay == "missing", warning emitted
        rep_missing = bootstrap.run_doctor(
            manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True
        )
        entry_missing = rep_missing["pdks"]["open_adapter"]
        self.assertEqual(entry_missing["status"], "ok")
        self.assertEqual(entry_missing["details"]["models_overlay"], "missing")
        self.assertTrue(
            any("open_adapter" in w and "upstream.json" in w for w in rep_missing["warnings"]),
            f"Expected external-model warning in {rep_missing['warnings']}",
        )

        # 2. Empty or placeholder-only frontend/models/ -> still "missing"
        models_dir = pdk_dir / "frontend" / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        (models_dir / ".gitkeep").write_text("", encoding="utf-8")
        rep_empty = bootstrap.run_doctor(
            manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True
        )
        self.assertEqual(rep_empty["pdks"]["open_adapter"]["details"]["models_overlay"], "missing")

        # 3. Populated frontend/models/ -> details.models_overlay == "present" and zero overlay warnings
        (models_dir / "libs.tech" / "ngspice").mkdir(parents=True, exist_ok=True)
        (models_dir / "libs.tech" / "ngspice" / "models.lib").write_text("* dummy open model\n", encoding="utf-8")
        rep_present = bootstrap.run_doctor(
            manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True
        )
        entry_present = rep_present["pdks"]["open_adapter"]
        self.assertEqual(entry_present["status"], "ok")
        self.assertEqual(entry_present["details"]["models_overlay"], "present")
        self.assertFalse(
            any("open_adapter" in w for w in rep_present["warnings"]),
            f"Unexpected warning after populating models: {rep_present['warnings']}",
        )

        # Validate both missing & present doctor reports against schemas/doctor-v1.schema.json when jsonschema is installed
        try:
            import jsonschema  # type: ignore

            schema = json.loads((REPO_ROOT / "schemas" / "doctor-v1.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=rep_missing, schema=schema)
            jsonschema.validate(instance=rep_present, schema=schema)
        except ImportError:
            pass

    def test_upgrade_preserves_external_models_overlay_across_online_and_offline_paths(self) -> None:
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        skills_idx = bootstrap.load_skills_index()

        # 1. Pre-seed installed external-model adapter PDK (v0.1.0) with user-fetched frontend/models/ + stale file
        pdk_dir = self.prefix / "pdks" / "open_adapter"
        pdk_dir.mkdir(parents=True, exist_ok=True)
        (pdk_dir / "pdk.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk/1",
                    "id": "open_adapter",
                    "version": "0.1.0",
                    "upstream": "upstream.json",
                    "capabilities": {"models": {"status": "external", "tool": "ngspice"}},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (pdk_dir / "upstream.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk-upstream/1",
                    "id": "open_adapter",
                    "overlays": [{"target_path": "frontend/models"}],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (pdk_dir / "stale_v01.drc").write_text("# old v0.1.0 rule\n", encoding="utf-8")
        user_model = pdk_dir / "frontend" / "models" / "libs.tech" / "ngspice" / "user_models.lib"
        user_model.parent.mkdir(parents=True, exist_ok=True)
        user_model.write_text("* user-fetched open device models\n", encoding="utf-8")

        # 2. Online release archive upgrade (v0.2.0, no frontend/models/ in archive)
        stage_v02 = self.root / "src_open_adapter_v02" / "open_adapter"
        stage_v02.mkdir(parents=True, exist_ok=True)
        (stage_v02 / "pdk.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk/1",
                    "id": "open_adapter",
                    "version": "0.2.0",
                    "upstream": "upstream.json",
                    "capabilities": {"models": {"status": "external", "tool": "ngspice"}},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (stage_v02 / "upstream.json").write_text((pdk_dir / "upstream.json").read_text(encoding="utf-8"), encoding="utf-8")
        (stage_v02 / "fresh_v02.drc").write_text("# new v0.2.0 rule\n", encoding="utf-8")
        tar_path = self.root / "open_adapter-0.2.0-adapter.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(stage_v02, arcname="open_adapter")

        res_online = bootstrap.extract_pdk_archive(tar_path, "tar.gz", "open_adapter", self.prefix, quiet=True)
        self.assertEqual(res_online["version"], "0.2.0")
        self.assertEqual(res_online.get("preserved_overlays"), ["frontend/models"])
        self.assertTrue((pdk_dir / "fresh_v02.drc").is_file())
        self.assertFalse((pdk_dir / "stale_v01.drc").exists())
        self.assertEqual(user_model.read_text(encoding="utf-8"), "* user-fetched open device models\n")

        # 3. Offline bundle upgrade via `bootstrap.py upgrade --bundle ... --no-path --no-skills --json` (v0.3.0)
        bundle_dir = _write_bundle_dir(
            self.root / "bundle-adapter-v03",
            pdk_version="0.3.0",
            pdk_files={"mock_v03.txt": "ok\n"},
            skill_body="---\nname: plain-analog\n---\n# v0.3.0\n",
        )
        b_adapter = bundle_dir / "pdks" / "open_adapter"
        b_adapter.mkdir(parents=True, exist_ok=True)
        (b_adapter / "pdk.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk/1",
                    "id": "open_adapter",
                    "version": "0.3.0",
                    "upstream": "upstream.json",
                    "capabilities": {"models": {"status": "external", "tool": "ngspice"}},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (b_adapter / "upstream.json").write_text((pdk_dir / "upstream.json").read_text(encoding="utf-8"), encoding="utf-8")
        (b_adapter / "fresh_v03.drc").write_text("# new v0.3.0 rule\n", encoding="utf-8")
        # Rebuild BUNDLE-SHA256SUMS after adding open_adapter to the test bundle
        sums_lines: list[str] = []
        for fpath in sorted(p for p in bundle_dir.rglob("*") if p.is_file() and p.name != "BUNDLE-SHA256SUMS"):
            rel = fpath.relative_to(bundle_dir).as_posix()
            sums_lines.append(f"{_sha256_bytes(fpath.read_bytes())}  {rel}")
        (bundle_dir / "BUNDLE-SHA256SUMS").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "bootstrap.py"),
                "upgrade",
                "--prefix",
                str(self.prefix),
                "--bundle",
                str(bundle_dir),
                "--no-path",
                "--no-skills",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(json.loads((pdk_dir / "pdk.json").read_text(encoding="utf-8"))["version"], "0.3.0")
        self.assertTrue((pdk_dir / "fresh_v03.drc").is_file())
        self.assertFalse((pdk_dir / "fresh_v02.drc").exists())
        self.assertEqual(user_model.read_text(encoding="utf-8"), "* user-fetched open device models\n")

        # doctor confirms overlay is still present with zero model warnings
        rep = bootstrap.run_doctor(manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True)
        self.assertEqual(rep["pdks"]["open_adapter"]["details"]["models_overlay"], "present")
        self.assertFalse(any("open_adapter" in w for w in rep["warnings"]))

        # 4. Upgrade from external-model adapter (v0.3.0) -> self-contained complete pack (v0.4.0,
        # capabilities.models.status == "ready" with newly bundled frontend/models/): must switch cleanly
        # to the newly bundled models (NOT overwrite with stale overlay) and pass doctor with 0 warnings!
        stage_v04 = self.root / "src_open_adapter_v04" / "open_adapter"
        stage_v04.mkdir(parents=True, exist_ok=True)
        (stage_v04 / "pdk.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk/1",
                    "id": "open_adapter",
                    "version": "0.4.0",
                    "capabilities": {"models": {"status": "ready", "tool": "ngspice"}},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        bundled_model = stage_v04 / "frontend" / "models" / "libs.tech" / "ngspice" / "bundled_v04.lib"
        bundled_model.parent.mkdir(parents=True, exist_ok=True)
        bundled_model.write_text("* bundled v0.4.0 Apache-2.0 models\n", encoding="utf-8")
        tar_v04 = self.root / "open_adapter-0.4.0-complete.tar.gz"
        with tarfile.open(tar_v04, "w:gz") as tf:
            tf.add(stage_v04, arcname="open_adapter")

        res_complete = bootstrap.extract_pdk_archive(tar_v04, "tar.gz", "open_adapter", self.prefix, quiet=True)
        self.assertEqual(res_complete["version"], "0.4.0")
        self.assertNotIn("preserved_overlays", res_complete)
        self.assertTrue((pdk_dir / "frontend" / "models" / "libs.tech" / "ngspice" / "bundled_v04.lib").is_file())
        self.assertFalse(user_model.exists())
        rep_complete = bootstrap.run_doctor(manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True)
        self.assertEqual(rep_complete["pdks"]["open_adapter"]["status"], "ok")
        self.assertNotIn("models_overlay", rep_complete["pdks"]["open_adapter"]["details"])
        self.assertFalse(any("open_adapter" in w for w in rep_complete["warnings"]))


class BundleAllPdksAndOfflineSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-bundle-pdks-test-")
        self.root = Path(self._td.name).resolve()

    def tearDown(self) -> None:
        self._td.cleanup()

    def _make_pdk_tar(self, pdk_id: str, ver: str, include_models: bool = True) -> Path:
        src = self.root / f"src_{pdk_id}" / pdk_id
        src.mkdir(parents=True, exist_ok=True)
        (src / "pdk.json").write_text(
            json.dumps(
                {
                    "schema": "plain-analog-pdk/1",
                    "id": pdk_id,
                    "version": ver,
                    "capabilities": {"models": {"status": "ready", "tool": "ngspice"}},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        if include_models:
            mf = src / "frontend" / "models" / "models.lib"
            mf.parent.mkdir(parents=True, exist_ok=True)
            mf.write_text(f"* bundled {pdk_id} {ver} models\n", encoding="utf-8")
        tar_path = self.root / f"{pdk_id}-{ver}-complete.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(src, arcname=pdk_id)
        return tar_path

    def test_cmd_bundle_stages_all_available_manifest_pdks_and_honors_overrides(self) -> None:
        tar_map: dict[str, Path] = {}
        pdks_cfg: dict[str, dict] = {}
        for pid in ("mock180", "mock28", "sky130A", "gf180mcuD"):
            tp = self._make_pdk_tar(pid, "0.2.2")
            url = f"https://example.invalid/{tp.name}"
            tar_map[url] = tp
            pdks_cfg[pid] = {
                "status": "available",
                "default": pid == "mock180",
                "pdk_schema": "plain-analog-pdk/1",
                "version": "0.2.2",
                "artifact": {
                    "url": url,
                    "filename": tp.name,
                    "archive_type": "tar.gz",
                    "size": tp.stat().st_size,
                    "sha256": _sha256_bytes(tp.read_bytes()),
                },
            }
        pdks_cfg["future_pdk"] = {
            "status": "upcoming",
            "default": False,
            "pdk_schema": "plain-analog-pdk/1",
            "version": "0.0.0",
            "artifact": None,
        }
        fake_manifest = {
            "schema": "plain-analog-tools/1",
            "distribution": {"name": "plain-analog-tools", "version": "0.1.0"},
            "platforms": ["linux-x86_64"],
            "profiles": {
                "minimal": {"tools": [], "pdks": ["mock180"]},
                "full": {"tools": [], "pdks": ["mock180", "sky130A", "gf180mcuD"]},
            },
            "tools": {
                tid: {"status": "upcoming", "version": "0.0.0", "artifacts": {}}
                for tid in ("toa", "rnl", "laylark", "seancer")
            },
            "pdks": pdks_cfg,
        }
        fake_skills = {"schema": "plain-analog-skills/1", "skills": {}}

        def _fake_dl(url, sha256, cache_dir, filename, quiet=False, expected_size=None):
            return tar_map[url]

        out_dir = self.root / "dist-all"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_fake_dl):
            res = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform="linux-x86_64",
                out_dir=out_dir,
                version_override="0.1.0-test",
                include_engines=False,
                include_skills=False,
                include_default_pdks=True,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
            )
        self.assertTrue(res["ok"])
        offline_art = [a for a in res["artifacts"] if a["kind"] == "offline-bundle"][0]
        with tarfile.open(offline_art["path"], "r:gz") as tf:
            names = set(tf.getnames())
        root_prefix = "plainanalog-tools-0.1.0-test-linux-x86_64-full"
        for pid in ("mock180", "mock28", "sky130A", "gf180mcuD"):
            self.assertIn(f"{root_prefix}/pdks/{pid}/pdk.json", names)
            self.assertIn(f"{root_prefix}/pdks/{pid}/frontend/models/models.lib", names)
        self.assertFalse(any("/pdks/future_pdk/" in n for n in names))

        # --no-pdks (include_default_pdks=False) excludes all manifest PDKs
        out_no_pdks = self.root / "dist-no-pdks"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_fake_dl):
            res_np = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform="linux-x86_64",
                out_dir=out_no_pdks,
                version_override="0.1.0-test",
                include_engines=False,
                include_skills=False,
                include_default_pdks=False,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
            )
        offline_np = [a for a in res_np["artifacts"] if a["kind"] == "offline-bundle"][0]
        with tarfile.open(offline_np["path"], "r:gz") as tf:
            np_names = tf.getnames()
        self.assertFalse(any("/pdks/" in n for n in np_names))

    def test_offline_bundle_install_selects_profile_pdk_list_and_all(self) -> None:
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        all_pdks = list(manifest["pdks"].keys())
        self.assertEqual(len(all_pdks), 9)

        # Build a self-contained '-full' offline bundle dir holding all 9 complete PDKs + viewer stubs
        bundle_dir = _write_bundle_dir(
            self.root / "all-8-bundle",
            pdk_version="0.2.2",
            pdk_files={"frontend/models/models.lib": "* mock180\n"},
            skill_body="---\nname: plain-analog\n---\n# ok\n",
            include_viewers=True,
        )
        for pid in all_pdks:
            pdir = bundle_dir / "pdks" / pid
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "pdk.json").write_text(
                json.dumps(
                    {
                        "schema": "plain-analog-pdk/1",
                        "id": pid,
                        "version": "0.2.2",
                        "capabilities": {"models": {"status": "ready", "tool": "ngspice"}},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            mf = pdir / "frontend" / "models" / "models.lib"
            mf.parent.mkdir(parents=True, exist_ok=True)
            mf.write_text(f"* {pid} bundled models\n", encoding="utf-8")

        sums_lines: list[str] = []
        for fpath in sorted(p for p in bundle_dir.rglob("*") if p.is_file() and p.name != "BUNDLE-SHA256SUMS"):
            rel = fpath.relative_to(bundle_dir).as_posix()
            sums_lines.append(f"{_sha256_bytes(fpath.read_bytes())}  {rel}")
        (bundle_dir / "BUNDLE-SHA256SUMS").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

        def _run_offline(name: str, extra_args: list[str]) -> tuple[Path, dict]:
            pfx = self.root / f"pfx-{name}"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(REPO_ROOT / "bootstrap.py"),
                    "install",
                    "--bundle",
                    str(bundle_dir),
                    "--prefix",
                    str(pfx),
                    "--no-path",
                    "--no-skills",
                    "--json",
                    *extra_args,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            return pfx, json.loads(proc.stdout)

        # 1. Default --profile minimal -> installs mock180 only
        pfx_min, rep_min = _run_offline("minimal", [])
        self.assertTrue(rep_min["ok"])
        self.assertEqual(sorted(d.name for d in (pfx_min / "pdks").iterdir()), ["mock180"])

        # 2. --profile full -> installs mock180 + sky130A + gf180mcuD + ihp_sg13g2 offline with bundled models
        pfx_full, rep_full = _run_offline("full", ["--profile", "full"])
        self.assertTrue(rep_full["ok"])
        self.assertEqual(rep_full.get("profile"), "full")
        self.assertEqual(
            sorted(d.name for d in (pfx_full / "pdks").iterdir()),
            ["gf180mcuD", "ihp_sg13g2", "mock180", "sky130A"],
        )
        self.assertTrue((pfx_full / "pdks" / "sky130A" / "frontend" / "models" / "models.lib").is_file())
        self.assertTrue((pfx_full / "pdks" / "gf180mcuD" / "frontend" / "models" / "models.lib").is_file())
        self.assertTrue((pfx_full / "pdks" / "ihp_sg13g2" / "frontend" / "models" / "models.lib").is_file())

        # 3. --pdk mock28,sky130A -> installs exact subset offline
        pfx_sub, rep_sub = _run_offline("subset", ["--pdk", "mock28,sky130A"])
        self.assertTrue(rep_sub["ok"])
        self.assertEqual(sorted(d.name for d in (pfx_sub / "pdks").iterdir()), ["mock28", "sky130A"])

        # 4. --pdk all -> installs all 9 PDKs offline with zero network
        pfx_all, rep_all = _run_offline("all", ["--pdk", "all"])
        self.assertTrue(rep_all["ok"])
        self.assertEqual(sorted(d.name for d in (pfx_all / "pdks").iterdir()), sorted(all_pdks))

    def test_toa_viewer_atomic_upgrade_bundle_and_offline_profile_selection(self) -> None:
        dl = self.root / "viewer_downloads"
        dl.mkdir(parents=True, exist_ok=True)
        toa_v1 = dl / "TOA-Viewer-0.1.1-windows-x64.exe"
        toa_v2 = dl / "TOA-Viewer-0.1.2-windows-x64.exe"
        toa_v1.write_bytes(b"toa-viewer-0.1.1")
        toa_v2.write_bytes(b"toa-viewer-0.1.2")

        # 1. Atomic upgrade replaces old portable exe cleanly and preserves on failure
        p_up = self.root / "prefix-viewer-upgrade"
        vdir1 = bootstrap.install_viewer_artifact(
            "toa-viewer",
            {"filename": toa_v1.name, "archive_type": "raw"},
            toa_v1,
            p_up,
            quiet=True,
        )
        self.assertEqual([p.name for p in vdir1.iterdir()], [toa_v1.name])
        vdir2 = bootstrap.install_viewer_artifact(
            "toa-viewer",
            {"filename": toa_v2.name, "archive_type": "raw"},
            toa_v2,
            p_up,
            quiet=True,
        )
        self.assertEqual(vdir2, p_up / "engines" / "toa-viewer")
        self.assertEqual([p.name for p in vdir2.iterdir()], [toa_v2.name])
        self.assertEqual((vdir2 / toa_v2.name).read_bytes(), b"toa-viewer-0.1.2")
        with self.assertRaises(OSError):
            bootstrap.install_viewer_artifact(
                "toa-viewer",
                {"filename": "TOA-Viewer-0.1.3-windows-x64.exe", "archive_type": "raw"},
                dl / "missing-toa.exe",
                p_up,
                quiet=True,
            )
        self.assertEqual([p.name for p in vdir2.iterdir()], [toa_v2.name])

        # 2. cmd_bundle stages toa-viewer/rnl-viewer/laylark-viewer when include_viewers=True and omits on False
        plat = bootstrap.detect_platform()
        v_files = {
            "toa-viewer": (f"TOA-Viewer-0.1.2-{plat}.bin", "raw", b"toa-v012"),
            "rnl-viewer": (f"RNL-Viewer-0.7.1-{plat}.zip", "zip", None),
            "laylark-viewer": (f"Laylark-Viewer-0.2.2-{plat}.bin", "raw", b"ll-v022"),
        }
        url_map: dict[str, Path] = {}
        tools_cfg: dict[str, dict] = {
            tid: {"status": "upcoming", "version": "0.0.0", "artifacts": {}}
            for tid in ("toa", "rnl", "laylark", "seancer")
        }
        for vid, (fname, atype, payload) in v_files.items():
            fpath = dl / fname
            if atype == "zip":
                _make_zip(fpath, {"RNL-Viewer.bin": "rnl-v071"})
            else:
                fpath.write_bytes(payload or b"viewer")
            url = f"https://example.invalid/{fname}"
            url_map[url] = fpath
            tools_cfg[vid] = {
                "name": vid,
                "role": "viewer",
                "category": "viewer",
                "status": "available",
                "required": False,
                "optional": True,
                "license": "MIT",
                "version": "0.1.2" if vid == "toa-viewer" else "0.2.2",
                "artifacts": {
                    plat: {
                        "url": url,
                        "filename": fname,
                        "archive_type": atype,
                        "size": fpath.stat().st_size,
                        "sha256": _sha256_bytes(fpath.read_bytes()),
                    }
                },
            }
        fake_manifest = {
            "schema": "plain-analog-tools/1",
            "distribution": {"name": "plain-analog-tools", "version": "0.1.0"},
            "platforms": [plat],
            "profiles": {
                "minimal": {"tools": [], "pdks": []},
                "full": {"tools": ["toa-viewer", "rnl-viewer", "laylark-viewer"], "pdks": []},
            },
            "tools": tools_cfg,
            "pdks": {},
        }
        fake_skills = {"schema": "plain-analog-skills/1", "skills": {}}

        def _fake_dl(url, sha256, cache_dir, filename, quiet=False, expected_size=None):
            return url_map[url]

        out_with_v = self.root / "dist-with-viewers"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_fake_dl):
            res_v = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform=plat,
                out_dir=out_with_v,
                version_override="0.1.0-vtest",
                include_engines=False,
                include_viewers=True,
                include_skills=False,
                include_default_pdks=False,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
            )
        offline_art = [a for a in res_v["artifacts"] if a["kind"] == "offline-bundle"][0]
        bundle_archive = Path(offline_art["path"])

        # 3. Offline install: minimal installs ZERO viewers; full installs all 3 viewers cleanly
        p_min = self.root / "prefix-offline-min"
        r_min = bootstrap.cmd_install_offline(
            manifest=fake_manifest,
            skills_index=fake_skills,
            bundle_path=bundle_archive,
            auto_detected=False,
            prefix=p_min,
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
            profile_name="minimal",
            requested_pdks=[],
        )
        self.assertTrue(r_min["ok"])
        self.assertFalse((p_min / "engines" / "toa-viewer").exists())
        doc_min = bootstrap.run_doctor(fake_manifest, p_min, strict=False, skills_index=fake_skills, ignore_skills=True)
        self.assertEqual(doc_min["tools"]["toa-viewer"]["status"], "skipped")

        p_full = self.root / "prefix-offline-full"
        r_full = bootstrap.cmd_install_offline(
            manifest=fake_manifest,
            skills_index=fake_skills,
            bundle_path=bundle_archive,
            auto_detected=False,
            prefix=p_full,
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
            profile_name="full",
            requested_pdks=[],
        )
        self.assertTrue(r_full["ok"])
        for vid in ("toa-viewer", "rnl-viewer", "laylark-viewer"):
            self.assertIn(vid, r_full["installed_tools"])
            self.assertTrue((p_full / "engines" / vid).is_dir())
        self.assertTrue((p_full / "engines" / "rnl-viewer" / "RNL-Viewer.bin").is_file())
        doc_full = bootstrap.run_doctor(fake_manifest, p_full, strict=False, skills_index=fake_skills, ignore_skills=True)
        for vid in ("toa-viewer", "rnl-viewer", "laylark-viewer"):
            self.assertEqual(doc_full["tools"][vid]["status"], "ok")

        # 4. --no-viewers excludes viewer binaries from the bundle
        out_no_v = self.root / "dist-no-viewers"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_fake_dl):
            res_nv = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform=plat,
                out_dir=out_no_v,
                version_override="0.1.0-nvtest",
                include_engines=False,
                include_viewers=False,
                include_skills=False,
                include_default_pdks=False,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
            )
        nv_path = Path([a for a in res_nv["artifacts"] if a["kind"] == "offline-bundle"][0]["path"])
        if nv_path.suffix == ".zip":
            with zipfile.ZipFile(nv_path, "r") as zf:
                nv_names = zf.namelist()
        else:
            with tarfile.open(nv_path, "r:gz") as tf:
                nv_names = tf.getnames()
        self.assertFalse(any("/engines/viewers/" in n for n in nv_names))


class PdkToaSourceListAggregationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-pdk-toa-index-")
        self.root = Path(self._td.name).resolve()

    def tearDown(self) -> None:
        self._td.cleanup()

    def _make_pdk_dir(
        self,
        parent: Path,
        pdk_id: str,
        version: str,
        toa_lay_hash: str | None = None,
        license_name: str = "MIT",
        extra_label: str | None = None,
        mode: str = "v030",
        include_object_path: bool = True,
        create_target_dir: bool = True,
        use_backslash_path: bool = False,
    ) -> Path:
        """Create a synthetic PDK pack:
        - mode='v030': single-root pdks v0.3.0+ (pdk.json -> toa only; NO nested toa/library.source.jsonl)
        - mode='legacy_nested': transitional pack with nested toa/library.source.jsonl fallback only
        - toa_lay_hash=None: legacy v0.2.2 pack without toa metadata or toa/ directory
        """
        pdir = parent / pdk_id
        pdir.mkdir(parents=True, exist_ok=True)
        meta: dict = {
            "schema": "plain-analog-pdk/1",
            "id": pdk_id,
            "version": version,
            "license": license_name,
            "capabilities": {"models": {"status": "ready", "tool": "ngspice"}},
        }
        if toa_lay_hash:
            toa_dir = pdir / "toa"
            if create_target_dir:
                (toa_dir / toa_lay_hash).mkdir(parents=True, exist_ok=True)
                (toa_dir / toa_lay_hash / "toa.yaml").write_text("toa: 0.3\n", encoding="utf-8")
            if mode == "v030":
                toa_cfg: dict = {
                    "laylark_tech": toa_lay_hash,
                    "library_root": "toa",
                    "label": extra_label or f"{pdk_id}-tech",
                }
                if include_object_path:
                    toa_cfg["object_path"] = f"toa\\{toa_lay_hash}" if use_backslash_path else f"toa/{toa_lay_hash}"
                meta["toa"] = toa_cfg
            elif mode == "legacy_nested":
                toa_dir.mkdir(parents=True, exist_ok=True)
                meta["toa"] = {"library_root": "toa", "source_list": "toa/library.source.jsonl"}
                loc_val = f".\\{toa_lay_hash}" if use_backslash_path else toa_lay_hash
                entry = {
                    "object": toa_lay_hash,
                    "sources": [{"local": loc_val}],
                    "label": extra_label or f"{pdk_id}-tech",
                    "latest": True,
                    "license": license_name,
                }
                (toa_dir / "library.source.jsonl").write_text(
                    '{"toa":"source/2"}\n' + json.dumps(entry) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
        (pdir / "pdk.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        return pdir

    def test_aggregates_toa_enabled_and_legacy_pdks_with_posix_paths_and_upgrade_rebuild(self) -> None:
        h_sky = "lay_" + "1" * 40
        h_mock_v1 = "lay_" + "a" * 40
        h_mock_v2 = "lay_" + "2" * 40
        h_gf_legacy = "lay_" + "5" * 40
        h_dangling = "lay_" + "9" * 40

        # 1. Legacy-only prefix (pdks v0.2.2 without toa/) stays 100% compatible and writes no file
        legacy_prefix = self.root / "prefix-legacy"
        self._make_pdk_dir(legacy_prefix / "pdks", "mock180", "0.2.2", toa_lay_hash=None)
        res_none = bootstrap.rebuild_pdks_toa_source_list(legacy_prefix, quiet=True)
        self.assertIsNone(res_none)
        self.assertFalse((legacy_prefix / "pdks" / "library.source.jsonl").exists())

        # 2. Offline bundle mixing:
        #    - sky130A: v0.3.0 pdk.json -> toa with explicit object_path (NO nested toa/library.source.jsonl)
        #    - mock180: v0.3.0 pdk.json -> toa omitting object_path (defaults to toa/<laylark_tech>)
        #    - gf180mcuD: transitional legacy nested toa/library.source.jsonl fallback (with backslashes)
        #    - broken_pdk: v0.3.0 pdk.json -> toa whose target object dir does not exist (must be skipped)
        #    - mock28: v0.2.2 legacy PDK without toa
        bundle_v1 = self.root / "bundle-v1"
        self._make_pdk_dir(
            bundle_v1 / "pdks", "sky130A", "0.3.0", toa_lay_hash=h_sky,
            license_name="Apache-2.0", mode="v030", include_object_path=True, use_backslash_path=True,
        )
        self._make_pdk_dir(
            bundle_v1 / "pdks", "mock180", "0.3.0", toa_lay_hash=h_mock_v1,
            license_name="MIT", mode="v030", include_object_path=False,
        )
        self._make_pdk_dir(
            bundle_v1 / "pdks", "gf180mcuD", "0.3.0-rc", toa_lay_hash=h_gf_legacy,
            license_name="Apache-2.0", mode="legacy_nested", use_backslash_path=True,
        )
        self._make_pdk_dir(
            bundle_v1 / "pdks", "broken_pdk", "0.3.0", toa_lay_hash=h_dangling,
            license_name="MIT", mode="v030", create_target_dir=False,
        )
        self._make_pdk_dir(bundle_v1 / "pdks", "mock28", "0.2.2", toa_lay_hash=None)
        self.assertFalse((bundle_v1 / "pdks" / "sky130A" / "toa" / "library.source.jsonl").exists())
        self.assertFalse((bundle_v1 / "pdks" / "mock180" / "toa" / "library.source.jsonl").exists())
        (bundle_v1 / "bundle-meta.json").write_text(
            json.dumps({"schema": "plain-analog-bundle/1", "version": "0.1.0", "platform": bootstrap.detect_platform()}),
            encoding="utf-8",
        )
        bootstrap.write_bundle_internal_sums(bundle_v1)

        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        skills_idx = bootstrap.load_skills_index()
        prefix = self.root / "prefix-mixed"
        res_v1 = bootstrap.cmd_install_offline(
            manifest=manifest,
            skills_index=skills_idx,
            bundle_path=bundle_v1,
            auto_detected=False,
            prefix=prefix,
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
            profile_name="minimal",
            requested_pdks=["mock180", "sky130A", "gf180mcuD", "broken_pdk", "mock28"],
        )
        self.assertTrue(res_v1["ok"])
        agg_path = prefix / "pdks" / "library.source.jsonl"
        self.assertTrue(agg_path.is_file())
        self.assertEqual(res_v1["pdk_toa_source_list"]["object_count"], 3)

        raw_bytes = agg_path.read_bytes()
        self.assertNotIn(b"\r\n", raw_bytes, "library.source.jsonl must be LF-only")
        raw_text = raw_bytes.decode("utf-8")
        self.assertNotIn("\\", raw_text, "library.source.jsonl must use forward slashes only")
        lines = raw_text.splitlines()
        self.assertEqual(lines[0], '{"toa":"source/2"}')
        recs = [json.loads(ln) for ln in lines[1:]]
        # Sorted deterministically by object ID (h_sky 'lay_1...' < h_gf_legacy 'lay_5...' < h_mock_v1 'lay_a...'); dangling skipped
        self.assertEqual([r["object"] for r in recs], [h_sky, h_gf_legacy, h_mock_v1])
        self.assertEqual(recs[0]["sources"], [{"local": f"sky130A/toa/{h_sky}"}])
        self.assertEqual(recs[0]["label"], "sky130A-tech")
        self.assertEqual(recs[0]["license"], "Apache-2.0")
        self.assertTrue(recs[0]["latest"])
        self.assertEqual(recs[1]["sources"], [{"local": f"gf180mcuD/toa/{h_gf_legacy}"}])
        self.assertEqual(recs[1]["label"], "gf180mcuD-tech")
        self.assertEqual(recs[1]["license"], "Apache-2.0")
        self.assertEqual(recs[2]["sources"], [{"local": f"mock180/toa/{h_mock_v1}"}])
        self.assertEqual(recs[2]["label"], "mock180-tech")
        self.assertEqual(recs[2]["license"], "MIT")
        self.assertTrue(recs[2]["latest"])

        # 3. Cross-version upgrade of mock180 (new v0.3.1 lay hash, no nested jsonl) rebuilds index cleanly
        local_mock_v2 = self._make_pdk_dir(
            self.root / "local-override", "mock180", "0.3.1", toa_lay_hash=h_mock_v2,
            license_name="MIT", mode="v030", include_object_path=True,
        )
        res_v2 = bootstrap.cmd_install_offline(
            manifest=manifest,
            skills_index=skills_idx,
            bundle_path=bundle_v1,
            auto_detected=False,
            prefix=prefix,
            local_bins={},
            local_pdks={"mock180": local_mock_v2},
            local_skills={},
            skip_skills=True,
            skills_targets=["none"],
            skills_dirs=[],
            configure_path=False,
            shell_profile=None,
            dry_run=False,
            quiet=True,
            profile_name="minimal",
            requested_pdks=["mock180"],
        )
        self.assertTrue(res_v2["ok"])
        lines2 = agg_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines2[0], '{"toa":"source/2"}')
        recs2 = [json.loads(ln) for ln in lines2[1:]]
        # Old h_mock_v1 is replaced by h_mock_v2; existing sky130A & gf180mcuD entries are preserved
        self.assertEqual([r["object"] for r in recs2], [h_sky, h_mock_v2, h_gf_legacy])
        self.assertEqual(recs2[1]["sources"], [{"local": f"mock180/toa/{h_mock_v2}"}])

        # 4. Online install path (via local_pdk override + empty profile tools) builds aggregate index from pdk.json -> toa
        online_prefix = self.root / "prefix-online"
        fake_online_manifest = {
            "schema": "plain-analog-tools/1",
            "distribution": {"name": "plain-analog-tools", "version": "0.1.0"},
            "platforms": [bootstrap.detect_platform()],
            "profiles": {"minimal": {"tools": [], "pdks": ["mock180"]}},
            "tools": {},
            "pdks": {"mock180": manifest["pdks"]["mock180"]},
        }
        res_on = bootstrap.cmd_install_online(
            manifest=fake_online_manifest,
            skills_index=skills_idx,
            prefix=online_prefix,
            profile_name="minimal",
            requested_pdks=["mock180"],
            local_bins={},
            local_pdks={"mock180": local_mock_v2},
            local_skills={},
            skip_skills=True,
            skills_targets=["none"],
            skills_dirs=[],
            configure_path=False,
            shell_profile=None,
            build_ngspice=False,
            dry_run=False,
            quiet=True,
        )
        self.assertTrue(res_on["ok"])
        online_agg = online_prefix / "pdks" / "library.source.jsonl"
        self.assertTrue(online_agg.is_file())
        on_lines = online_agg.read_text(encoding="utf-8").splitlines()
        self.assertEqual(on_lines[0], '{"toa":"source/2"}')
        self.assertEqual(json.loads(on_lines[1])["sources"], [{"local": f"mock180/toa/{h_mock_v2}"}])


class ModularToolboxesAndTwoTierBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-toolboxes-test-")
        self.root = Path(self._td.name).resolve()
        self.manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        self.skills_idx = bootstrap.load_skills_index()

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_verify_manifest_checks_toolboxes_and_profile_unions(self) -> None:
        import copy

        ok_res = bootstrap.verify_manifest_data(self.manifest, skills_index=self.skills_idx, check_urls=False)
        self.assertTrue(ok_res["ok"], ok_res["errors"])
        self.assertEqual(ok_res["toolbox_count"], 6)
        self.assertGreaterEqual(ok_res["compatible_count"], 1)
        self.assertEqual(ok_res["warnings"], [])

        # Unknown tool inside a toolbox must fail verify-manifest
        bad_unknown = copy.deepcopy(self.manifest)
        bad_unknown["toolboxes"]["remote-eda"]["tools"].append("ghost-tool")
        res_unknown = bootstrap.verify_manifest_data(bad_unknown, skills_index=self.skills_idx, check_urls=False)
        self.assertFalse(res_unknown["ok"])
        self.assertTrue(any("ghost-tool" in e for e in res_unknown["errors"]))

        # Tool not belonging to any toolbox must fail verify-manifest
        bad_orphan = copy.deepcopy(self.manifest)
        bad_orphan["toolboxes"]["remote-eda"]["tools"] = []
        bad_orphan["profiles"]["core"]["tools"] = [t for t in bad_orphan["profiles"]["core"]["tools"] if t != "seancer"]
        bad_orphan["profiles"]["full"]["tools"] = [t for t in bad_orphan["profiles"]["full"]["tools"] if t != "seancer"]
        bad_orphan["profiles"]["minimal"]["tools"] = [t for t in bad_orphan["profiles"]["minimal"]["tools"] if t != "seancer"]
        res_orphan = bootstrap.verify_manifest_data(bad_orphan, skills_index=self.skills_idx, check_urls=False)
        self.assertFalse(res_orphan["ok"])
        self.assertTrue(any("seancer" in e and "not assigned to any toolbox" in e for e in res_orphan["errors"]))

        # Profile tools diverging from union of profile toolboxes must fail verify-manifest
        bad_union = copy.deepcopy(self.manifest)
        bad_union["profiles"]["core"]["tools"] = ["toa", "rnl", "laylark"]
        res_union = bootstrap.verify_manifest_data(bad_union, skills_index=self.skills_idx, check_urls=False)
        self.assertFalse(res_union["ok"])
        self.assertTrue(any("Profile 'core'.tools" in e and "does not match" in e for e in res_union["errors"]))

    def test_list_toolboxes_cli_json_output(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "bootstrap.py"), "list-toolboxes", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["schema"], "plain-analog-toolboxes/1")
        self.assertEqual(data["default_profile"], "core")
        tb_ids = [t["id"] for t in data["toolboxes"]]
        self.assertEqual(tb_ids, ["plain-core", "open-sim", "open-pv", "remote-eda", "viewers", "toolbox-adc"])
        self.assertTrue(data["toolboxes"][0]["required"])
        adc_tb = next(t for t in data["toolboxes"] if t["id"] == "toolbox-adc")
        self.assertTrue(adc_tb["online_only"])
        self.assertEqual(adc_tb["min_python"], "3.10")
        profiles_by_id = {p["id"]: p for p in data["profiles"]}
        self.assertEqual(profiles_by_id["minimal"]["alias_of"], "core")
        self.assertEqual(len(data["pdks"]), 9)

    def test_toolbox_resolution_auto_core_overlay_pdk_none_and_incremental_upgrade(self) -> None:
        # 1. --toolbox remote-eda auto-enforces required plain-core
        plan_re = bootstrap.resolve_toolbox_and_profile(
            self.manifest, explicit_profile=None, explicit_toolboxes=["remote-eda"], is_upgrade=False, quiet=True
        )
        self.assertEqual(plan_re["profile"], "custom")
        self.assertEqual(plan_re["toolboxes"], ["plain-core", "remote-eda"])
        self.assertEqual(plan_re["auto_added_required"], ["plain-core"])

        # 2. --toolbox all selects all 5 toolboxes
        plan_all = bootstrap.resolve_toolbox_and_profile(
            self.manifest, explicit_profile=None, explicit_toolboxes=["all"], is_upgrade=False, quiet=True
        )
        self.assertEqual(plan_all["toolboxes"], ["plain-core", "open-sim", "open-pv", "remote-eda", "viewers"])

        # 3. --profile core --toolbox viewers overlays viewers while keeping core PDKs (mock180 only)
        plan_ov = bootstrap.resolve_toolbox_and_profile(
            self.manifest, explicit_profile="core", explicit_toolboxes=["viewers"], is_upgrade=False, quiet=True
        )
        self.assertEqual(plan_ov["profile"], "custom")
        self.assertEqual(plan_ov["pdk_base_profile"], "core")
        self.assertEqual(plan_ov["toolboxes"], ["plain-core", "open-sim", "open-pv", "remote-eda", "viewers"])
        self.assertEqual(bootstrap._resolve_pdk_selection(self.manifest, plan_ov["pdk_base_profile"], []), ["mock180"])

        # 4. --pdk none yields [] and combining none with another PDK errors
        self.assertEqual(bootstrap._resolve_pdk_selection(self.manifest, "core", ["none"]), [])
        with self.assertRaises(RuntimeError):
            bootstrap._resolve_pdk_selection(self.manifest, "core", ["none", "mock180"])

        # 5. Upgrade on legacy installed.json (no 'toolboxes', profile='minimal') maps to core smoothly
        leg_prefix = self.root / "legacy-min-prefix"
        bootstrap.write_installed_ledger(
            leg_prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "minimal",
                "skills_installed": True,
                "path_config": {"action": "skipped"},
            },
        )
        upg_leg = bootstrap.resolve_upgrade_options(
            leg_prefix,
            self.manifest,
            explicit_profile=None,
            explicit_pdk="",
            explicit_skills_targets=[],
            explicit_skills_dirs=[],
            explicit_skip_skills=False,
            explicit_no_path=True,
            explicit_shell_profile=None,
            local_skills={},
            quiet=True,
        )
        self.assertEqual(upg_leg["profile"], "core")
        self.assertEqual(upg_leg["toolboxes"], ["plain-core", "open-sim", "open-pv", "remote-eda"])

        # 6. Incremental upgrade --toolbox open-sim,open-pv on custom plain-core,remote-eda (--pdk none) prefix
        cust_prefix = self.root / "custom-prefix"
        bootstrap.write_installed_ledger(
            cust_prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "custom",
                "toolboxes": ["plain-core", "remote-eda"],
                "pdks_selected": [],
                "installed_pdks": {},
                "skills_installed": True,
                "path_config": {"action": "skipped"},
            },
        )
        upg_inc = bootstrap.resolve_upgrade_options(
            cust_prefix,
            self.manifest,
            explicit_profile=None,
            explicit_pdk="",
            explicit_skills_targets=[],
            explicit_skills_dirs=[],
            explicit_skip_skills=False,
            explicit_no_path=True,
            explicit_shell_profile=None,
            local_skills={},
            explicit_toolboxes=["open-sim,open-pv"],
            quiet=True,
        )
        self.assertEqual(upg_inc["profile"], "custom")
        self.assertEqual(upg_inc["toolboxes"], ["plain-core", "open-sim", "open-pv", "remote-eda"])
        self.assertEqual(upg_inc["requested_pdks"], ["none"])

    def test_doctor_strict_skips_unselected_toolboxes_skills_and_pdks_schema_valid(self) -> None:
        prefix = self.root / "plain-core-only"
        bootstrap.write_installed_ledger(
            prefix,
            {
                "schema": "plain-analog-install/1",
                "ok": True,
                "profile": "custom",
                "toolboxes": ["plain-core"],
                "pdks_selected": [],
                "installed_pdks": {},
                "skills_installed": True,
                "path_config": {"action": "skipped"},
            },
        )
        # Seed only plain-core skills (plain-analog, toa, rnl, laylark — intentionally NO seancer-client)
        for sname in ("plain-analog", "toa", "rnl", "laylark"):
            sdir = prefix / "skills" / sname
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "SKILL.md").write_text(f"---\nname: {sname}\n---\n", encoding="utf-8")

        def _fake_find(bin_name, pfx, plat):
            if bin_name in ("toa", "rnl", "laylark"):
                return (pfx / "bin" / bin_name, "prefix")
            return (None, "none")

        def _fake_run(cmd, timeout=20, env=None):
            exe_name = Path(cmd[0]).name
            if exe_name == "toa":
                return (
                    0,
                    json.dumps({"kind": "version", "version": "0.3.4", "toa": "0.3", "tools": [{"prefix": f"t{i}"} for i in range(9)]}),
                    "",
                )
            if exe_name == "rnl":
                return (0, "rnl 0.7.1", "")
            if exe_name == "laylark":
                return (0, "laylark 0.2.4 (language 0.2)", "")
            return (1, "", "unexpected tool")

        with (
            mock.patch.object(bootstrap, "find_tool_binary", side_effect=_fake_find),
            mock.patch.object(bootstrap, "run_cmd", side_effect=_fake_run),
        ):
            rep = bootstrap.run_doctor(self.manifest, prefix, strict=True, skills_index=self.skills_idx)

        self.assertTrue(rep["ok"], f"Unexpected doctor errors: {rep['errors']}")
        self.assertEqual(rep["profile"], "custom")
        self.assertEqual(rep["toolboxes"], ["plain-core"])
        for tid in ("toa", "rnl", "laylark"):
            self.assertEqual(rep["tools"][tid]["status"], "ok")
        for tid in ("ngspice", "pa-verify", "seancer", "toa-viewer", "rnl-viewer", "laylark-viewer"):
            self.assertEqual(rep["tools"][tid]["status"], "skipped")
        for sid in ("plain-analog", "toa", "rnl", "laylark"):
            self.assertEqual(rep["skills"][sid]["status"], "ok")
        self.assertEqual(rep["skills"]["seancer"]["status"], "skipped")
        self.assertEqual(rep["pdks"]["mock180"]["status"], "skipped")

        try:
            import jsonschema  # type: ignore

            schema = json.loads((REPO_ROOT / "schemas" / "doctor-v1.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=rep, schema=schema)
        except ImportError:
            pass

    def test_two_tier_bundle_reuses_cache_skips_arm64_full_and_core_rejects_full_offline(self) -> None:
        plat = bootstrap.detect_platform()
        dl = self.root / "tier_dl"
        dl.mkdir(parents=True, exist_ok=True)
        url_map: dict[str, Path] = {}
        dl_counts: dict[str, int] = {}

        # Create synthetic toa binary + 3 viewers on host plat, plus 0 viewers on linux-aarch64
        toa_arc = _make_zip(dl / "toa-test.zip", {"toa": "toa-stub", "toa.exe": "toa-stub"})
        toa_url = "https://example.invalid/toa-test.zip"
        url_map[toa_url] = toa_arc

        tools_cfg: dict[str, dict] = {
            "toa": {
                "name": "toa",
                "role": "core",
                "category": "plain-text-core",
                "status": "available",
                "required": True,
                "license": "MIT",
                "version": "0.3.4",
                "binaries": ["toa"],
                "artifacts": {
                    plat: {
                        "url": toa_url,
                        "filename": toa_arc.name,
                        "archive_type": "zip",
                        "size": toa_arc.stat().st_size,
                        "sha256": _sha256_bytes(toa_arc.read_bytes()),
                    },
                    "linux-aarch64": {
                        "url": toa_url,
                        "filename": toa_arc.name,
                        "archive_type": "zip",
                        "size": toa_arc.stat().st_size,
                        "sha256": _sha256_bytes(toa_arc.read_bytes()),
                    },
                },
            },
            "rnl": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
            "laylark": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
            "seancer": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
        }
        for vid in ("toa-viewer", "rnl-viewer", "laylark-viewer"):
            vfile = dl / f"{vid}-test.bin"
            vfile.write_bytes(f"viewer-{vid}".encode("utf-8"))
            vurl = f"https://example.invalid/{vfile.name}"
            url_map[vurl] = vfile
            tools_cfg[vid] = {
                "name": vid,
                "role": "viewer",
                "category": "viewer",
                "status": "available",
                "required": False,
                "optional": True,
                "license": "MIT",
                "version": "0.1.0",
                "artifacts": {
                    plat: {
                        "url": vurl,
                        "filename": vfile.name,
                        "archive_type": "raw",
                        "size": vfile.stat().st_size,
                        "sha256": _sha256_bytes(vfile.read_bytes()),
                    }
                },
            }

        fake_manifest = {
            "schema": "plain-analog-tools/1",
            "distribution": {"name": "plain-analog-tools", "version": "0.1.0"},
            "platforms": list({plat, "linux-aarch64"}),
            "toolboxes": {
                "plain-core": {"name": "Core", "description": "Core", "required": True, "tools": ["toa"]},
                "viewers": {
                    "name": "Viewers",
                    "description": "Viewers",
                    "required": False,
                    "tools": ["toa-viewer", "rnl-viewer", "laylark-viewer"],
                },
            },
            "profiles": {
                "core": {"toolboxes": ["plain-core"], "tools": ["toa"], "pdks": []},
                "full": {
                    "toolboxes": ["plain-core", "viewers"],
                    "tools": ["toa", "toa-viewer", "rnl-viewer", "laylark-viewer"],
                    "pdks": [],
                },
            },
            "tools": tools_cfg,
            "pdks": {},
        }
        fake_skills = {"schema": "plain-analog-skills/1", "skills": {}}

        def _counting_dl(url, sha256, cache_dir, filename, quiet=False, expected_size=None):
            dl_counts[url] = dl_counts.get(url, 0) + 1
            return url_map[url]

        # 1. --tier both on host platform emits lite + -core + -full, downloading toa ONLY ONCE
        out_both = self.root / "dist-both"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_counting_dl):
            res_both = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform=plat,
                out_dir=out_both,
                version_override="0.1.0-t2",
                include_engines=False,
                include_viewers=True,
                include_skills=False,
                include_default_pdks=False,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
                tier="both",
            )
        self.assertEqual([a["tier"] for a in res_both["artifacts"]], ["lite", "core", "full"])
        self.assertEqual(dl_counts[toa_url], 1, "Shared non-viewer tool must be downloaded only once for --tier both")
        core_path = Path([a["path"] for a in res_both["artifacts"] if a["tier"] == "core"][0])
        full_path = Path([a["path"] for a in res_both["artifacts"] if a["tier"] == "full"][0])
        self.assertIn(f"-{plat}-core.", core_path.name)
        self.assertIn(f"-{plat}-full.", full_path.name)

        # 2. Requesting --profile full OR --toolbox viewers against -core bundle MUST fail loudly
        for bad_kwargs in (
            {"profile_name": "full", "selected_toolboxes": ["plain-core", "viewers"]},
            {"profile_name": "custom", "selected_toolboxes": ["plain-core", "viewers"]},
        ):
            with self.assertRaises(RuntimeError) as ctx:
                bootstrap.cmd_install_offline(
                    manifest=fake_manifest,
                    skills_index=fake_skills,
                    bundle_path=core_path,
                    auto_detected=False,
                    prefix=self.root / "pfx-reject",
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
                    requested_pdks=[],
                    **bad_kwargs,
                )
            msg = str(ctx.exception)
            self.assertIn("core", msg.lower())
            self.assertIn("toa-viewer", msg)
            self.assertIn("-full", msg)

        # 3. --tier both on viewer-less linux-aarch64 produces lite + -core ONLY and records skipped_tiers
        out_arm = self.root / "dist-arm64"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_counting_dl):
            res_arm = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform="linux-aarch64",
                out_dir=out_arm,
                version_override="0.1.0-t2",
                include_engines=False,
                include_viewers=True,
                include_skills=False,
                include_default_pdks=False,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
                tier="both",
            )
        self.assertEqual([a["tier"] for a in res_arm["artifacts"]], ["lite", "core"])
        self.assertTrue(res_arm.get("skipped_tiers"))
        self.assertEqual(res_arm["skipped_tiers"][0]["tier"], "full")


class NgspiceOsdiPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-osdi-unit-")
        self.root = Path(self._td.name).resolve()
        self.prefix = self.root / "prefix"

    def tearDown(self) -> None:
        self._td.cleanup()

    def _make_osdi_tar(self, plat: str) -> Path:
        src = self.root / f"osdi_src_{plat}"
        (src / "lib" / "ngspice").mkdir(parents=True, exist_ok=True)
        for name in ("psp103.osdi", "psp103_nqs.osdi", "r3_cmc.osdi", "mosvar.osdi"):
            (src / "lib" / "ngspice" / name).write_bytes(f"stub-{plat}-{name}\n".encode("utf-8"))
        (src / "LICENSES-OSDI.txt").write_text("Si2 CMC / Apache-2.0 / ECL-2.0\n", encoding="utf-8")
        tar_path = self.root / f"ngspice-osdi-v0.4.0-{plat}.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(src, arcname=f"ngspice-osdi-v0.4.0-{plat}")
        return tar_path

    def test_env_scripts_and_unix_wrapper_export_ngspice_osdi_dir(self) -> None:
        self.assertIn(
            'export NGSPICE_OSDI_DIR="${NGSPICE_OSDI_DIR:-${PREFIX}/lib/ngspice}"',
            bootstrap.NGSPICE_UNIX_WRAPPER,
        )
        scripts = bootstrap.write_env_scripts(self.prefix)
        sh_txt = Path(scripts["sh"]).read_text(encoding="utf-8")
        ps1_txt = Path(scripts["ps1"]).read_text(encoding="utf-8")
        cmd_txt = Path(scripts["cmd"]).read_text(encoding="utf-8")

        self.assertIn('export NGSPICE_OSDI_DIR="${NGSPICE_OSDI_DIR:-${PLAIN_ANALOG_HOME}/lib/ngspice}"', sh_txt)
        self.assertIn('if (-not $env:NGSPICE_OSDI_DIR)', ps1_txt)
        self.assertIn('Join-Path $env:PLAIN_ANALOG_HOME "lib\\ngspice"', ps1_txt)
        self.assertIn('if not defined NGSPICE_OSDI_DIR set "NGSPICE_OSDI_DIR=%PLAIN_ANALOG_HOME%\\lib\\ngspice"', cmd_txt)

    def test_install_osdi_archive_doctor_reporting_and_manifest_validation(self) -> None:
        tar_path = self._make_osdi_tar("linux-x86_64")
        info = bootstrap.install_ngspice_osdi_archive(tar_path, "tar.gz", self.prefix, quiet=True)
        expected = ["mosvar.osdi", "psp103.osdi", "psp103_nqs.osdi", "r3_cmc.osdi"]
        self.assertEqual(info["count"], 4)
        self.assertEqual(info["models"], expected)
        for name in expected:
            self.assertTrue((self.prefix / "lib" / "ngspice" / name).is_file())
        self.assertTrue((self.prefix / "share" / "ngspice" / "LICENSES-OSDI.txt").is_file())

        # Doctor reports osdi_count, osdi_models, osdi_dir for both prefix AND system ngspice
        manifest = bootstrap.load_manifest(bootstrap.DEFAULT_MANIFEST)
        skills_idx = bootstrap.load_skills_index()
        (self.prefix / "share" / "ngspice" / "scripts").mkdir(parents=True, exist_ok=True)
        (self.prefix / "share" / "ngspice" / "scripts" / "spinit").write_text("unset osdi_enabled\n", encoding="utf-8")
        for src_kind in ("prefix", "system_path"):
            with (
                mock.patch.object(
                    bootstrap,
                    "find_tool_binary",
                    side_effect=lambda b, p, pl, sk=src_kind: (
                        (p / "bin" / "ngspice", sk) if b == "ngspice" else (None, "none")
                    ),
                ),
                mock.patch.object(bootstrap, "run_cmd", return_value=(0, "ngspice-47", "")),
            ):
                rep = bootstrap.run_doctor(manifest, self.prefix, strict=False, skills_index=skills_idx, ignore_skills=True)
            ng_det = rep["tools"]["ngspice"]["details"]
            self.assertEqual(ng_det["osdi_count"], 4)
            self.assertEqual(ng_det["osdi_models"], expected)
            self.assertEqual(ng_det["osdi_dir"], str(self.prefix / "lib" / "ngspice"))
            try:
                import jsonschema  # type: ignore

                schema = json.loads((REPO_ROOT / "schemas" / "doctor-v1.schema.json").read_text(encoding="utf-8"))
                jsonschema.validate(instance=rep, schema=schema)
            except ImportError:
                pass

        # verify_manifest_data validates osdi_artifacts entries and rejects bad digests
        import copy

        bad_m = copy.deepcopy(manifest)
        bad_m["tools"]["ngspice"]["osdi_artifacts"] = {
            "linux-x86_64": {
                "url": "https://example.invalid/ngspice-osdi.tar.gz",
                "filename": "ngspice-osdi.tar.gz",
                "archive_type": "tar.gz",
                "size": 123,
                "sha256": "not-a-valid-sha",
            }
        }
        vres = bootstrap.verify_manifest_data(bad_m, skills_index=skills_idx, check_urls=False)
        self.assertFalse(vres["ok"])
        self.assertTrue(any("osdi_artifacts.linux-x86_64" in e for e in vres["errors"]))

    def test_online_unix_install_and_bundle_stage_osdi_artifacts(self) -> None:
        tar_path = self._make_osdi_tar("linux-x86_64")
        tar_sha = _sha256_bytes(tar_path.read_bytes())
        tar_url = "https://example.invalid/ngspice-osdi-v0.4.0-linux-x86_64.tar.gz"
        fake_manifest = {
            "schema": "plain-analog-tools/1",
            "distribution": {"name": "plain-analog-tools", "version": "0.1.0"},
            "platforms": ["linux-x86_64"],
            "toolboxes": {
                "plain-core": {"name": "Core", "description": "Core", "required": True, "tools": ["toa"]},
                "open-sim": {"name": "Sim", "description": "Sim", "required": False, "tools": ["ngspice"]},
            },
            "profiles": {
                "core": {"toolboxes": ["plain-core", "open-sim"], "tools": ["toa", "ngspice"], "pdks": []},
                "full": {"toolboxes": ["plain-core", "open-sim"], "tools": ["toa", "ngspice"], "pdks": []},
            },
            "tools": {
                "toa": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
                "rnl": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
                "laylark": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
                "seancer": {"status": "upcoming", "version": "0.0.0", "artifacts": {}},
                "ngspice": {
                    "name": "ngspice",
                    "role": "sim",
                    "category": "open-engine",
                    "status": "available",
                    "required": True,
                    "license": "BSD-3-Clause",
                    "version": "47",
                    "artifacts": {"linux-x86_64": {"acquisition": "bundle_or_source_or_system"}},
                    "osdi_artifacts": {
                        "linux-x86_64": {
                            "url": tar_url,
                            "filename": tar_path.name,
                            "archive_type": "tar.gz",
                            "size": tar_path.stat().st_size,
                            "sha256": tar_sha,
                        }
                    },
                },
                "pa-verify": {
                    "status": "available",
                    "version": "0.30.14",
                    "python_wheels": {"linux-x86_64": {}},
                },
            },
            "pdks": {},
        }
        fake_skills = {"schema": "plain-analog-skills/1", "skills": {}}

        def _fake_dl(url, sha256, cache_dir, filename, quiet=False, expected_size=None):
            if url == tar_url:
                return tar_path
            raise AssertionError(f"Unexpected URL: {url}")

        # 1. Online install on Unix (system ngspice on PATH) installs all 4 .osdi into prefix/lib/ngspice/
        pfx_on = self.root / "pfx-unix-online"
        with (
            mock.patch.object(bootstrap, "detect_platform", return_value="linux-x86_64"),
            mock.patch.object(bootstrap, "download_verified", side_effect=_fake_dl),
            mock.patch.object(bootstrap.shutil, "which", return_value="/usr/bin/ngspice"),
        ):
            r_on = bootstrap.cmd_install_online(
                manifest=fake_manifest,
                skills_index=fake_skills,
                prefix=pfx_on,
                profile_name="core",
                requested_pdks=["none"],
                local_bins={},
                local_pdks={},
                local_skills={},
                skip_skills=True,
                skills_targets=["none"],
                skills_dirs=[],
                configure_path=False,
                shell_profile=None,
                build_ngspice=False,
                dry_run=False,
                quiet=True,
                selected_toolboxes=["plain-core", "open-sim"],
            )
        self.assertTrue(r_on["ok"])
        self.assertEqual(
            sorted(p.name for p in (pfx_on / "lib" / "ngspice").glob("*.osdi")),
            ["mosvar.osdi", "psp103.osdi", "psp103_nqs.osdi", "r3_cmc.osdi"],
        )
        self.assertTrue((pfx_on / "share" / "ngspice" / "LICENSES-OSDI.txt").is_file())

        # 2. Bundle build on linux-x86_64 stages all 4 .osdi into the -core tarball
        out_dist = self.root / "dist-unix-osdi"
        with mock.patch.object(bootstrap, "download_verified", side_effect=_fake_dl):
            r_bun = bootstrap.cmd_bundle(
                manifest=fake_manifest,
                skills_index=fake_skills,
                target_platform="linux-x86_64",
                out_dir=out_dist,
                version_override="0.1.0-osdi",
                include_engines=True,
                include_viewers=False,
                include_skills=False,
                include_default_pdks=False,
                include_pdks={},
                local_bins={},
                local_skills={},
                python_tags=None,
                lite_only=False,
                quiet=True,
                tier="core",
            )
        core_art = [a for a in r_bun["artifacts"] if a["tier"] == "core"][0]
        with tarfile.open(core_art["path"], "r:gz") as tf:
            names = set(tf.getnames())
        root_p = "plainanalog-tools-0.1.0-osdi-linux-x86_64-core"
        for name in ("psp103.osdi", "psp103_nqs.osdi", "r3_cmc.osdi", "mosvar.osdi"):
            self.assertIn(f"{root_p}/lib/ngspice/{name}", names)
        self.assertIn(f"{root_p}/share/ngspice/LICENSES-OSDI.txt", names)


if __name__ == "__main__":
    unittest.main()
