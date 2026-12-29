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
import tempfile
import unittest
import zipfile
from pathlib import Path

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


def _write_bundle_dir(bundle_dir: Path, pdk_version: str, pdk_files: dict[str, str], skill_body: str) -> Path:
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
    (bundle_dir / "bundle-meta.json").write_text(
        json.dumps(
            {
                "schema": "plain-analog-bundle/1",
                "version": f"0.1.0-test-{pdk_version}",
                "platform": bootstrap.detect_platform(),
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

        # Run real `bootstrap.py upgrade` CLI against a newer offline bundle with --no-path
        bundle_dir = _write_bundle_dir(
            self.root / "new-bundle",
            pdk_version="0.2.1",
            pdk_files={"notes.txt": "fresh-bundle\n"},
            skill_body="---\nname: plain-analog\n---\n# NEW-UPGRADED-SKILL\n",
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
        self.assertIn("rnl-viewer", action_tools)
        self.assertIn("laylark-viewer", action_tools)

        # Explicit --profile minimal overrides prior profile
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
        self.assertEqual(p_min["profile"], "minimal")
        self.assertEqual(p_min["upgrade"]["profile"], "minimal")
        min_tools = {a.get("tool") for a in p_min.get("actions", []) if "tool" in a}
        self.assertNotIn("rnl-viewer", min_tools)
        self.assertNotIn("laylark-viewer", min_tools)

        # Without installed.json, upgrade defaults cleanly to minimal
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
        self.assertEqual(p_fresh["profile"], "minimal")
        self.assertFalse(p_fresh["upgrade"]["preserved_from_ledger"])


if __name__ == "__main__":
    unittest.main()
