#!/usr/bin/env python3
"""Isolated unit regression tests for PlainAnalog skill target resolution.

Uses Python 3.9+ stdlib only, zero network access, and writes strictly inside
temporary directories (never touches real ~/.codex, ~/.claude, ~/.agents, or user PATH).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bootstrap  # noqa: E402


class SkillTargetResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="pa-skill-targets-test-")
        self.root = Path(self._td.name).resolve()
        self.fake_home = self.root / "home"
        self.fake_cwd = self.root / "work"
        self.custom_dir = self.root / "custom-skills"
        for d in (
            self.fake_home / ".codex",
            self.fake_home / ".claude",
            self.fake_home / ".agents",
            self.fake_cwd / ".agents",
        ):
            d.mkdir(parents=True, exist_ok=True)
        self.expected_auto = [
            (self.fake_home / ".codex" / "skills").resolve(),
            (self.fake_home / ".claude" / "skills").resolve(),
            (self.fake_home / ".agents" / "skills").resolve(),
            (self.fake_cwd / ".agents" / "skills").resolve(),
        ]

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_skills_dir_alone_disables_implicit_auto(self) -> None:
        eff = bootstrap.resolve_effective_skill_targets([], [self.custom_dir], dry_run=False)
        self.assertEqual(eff, ["none"])
        resolved = bootstrap.resolve_skill_target_dirs(
            eff, [self.custom_dir], cwd=self.fake_cwd, home=self.fake_home
        )
        self.assertEqual(resolved, [self.custom_dir.resolve()])

    def test_skills_dir_plus_explicit_auto_resolves_both(self) -> None:
        eff = bootstrap.resolve_effective_skill_targets(["auto"], [self.custom_dir], dry_run=False)
        self.assertEqual(eff, ["auto"])
        resolved = bootstrap.resolve_skill_target_dirs(
            eff, [self.custom_dir], cwd=self.fake_cwd, home=self.fake_home
        )
        self.assertEqual(resolved, [*self.expected_auto, self.custom_dir.resolve()])

    def test_skills_dir_plus_explicit_named_target_resolves_both(self) -> None:
        eff = bootstrap.resolve_effective_skill_targets(["codex"], [self.custom_dir], dry_run=False)
        self.assertEqual(eff, ["codex"])
        resolved = bootstrap.resolve_skill_target_dirs(
            eff, [self.custom_dir], cwd=self.fake_cwd, home=self.fake_home
        )
        self.assertEqual(
            resolved,
            [(self.fake_home / ".codex" / "skills").resolve(), self.custom_dir.resolve()],
        )

    def test_default_neither_flag_uses_auto_and_dry_run_uses_none(self) -> None:
        eff_live = bootstrap.resolve_effective_skill_targets([], [], dry_run=False)
        self.assertEqual(eff_live, ["auto"])
        resolved_live = bootstrap.resolve_skill_target_dirs(
            eff_live, [], cwd=self.fake_cwd, home=self.fake_home
        )
        self.assertEqual(resolved_live, self.expected_auto)

        eff_dry = bootstrap.resolve_effective_skill_targets([], [], dry_run=True)
        self.assertEqual(eff_dry, ["none"])
        resolved_dry = bootstrap.resolve_skill_target_dirs(
            eff_dry, [], cwd=self.fake_cwd, home=self.fake_home
        )
        self.assertEqual(resolved_dry, [])

        eff_dry_custom = bootstrap.resolve_effective_skill_targets([], [self.custom_dir], dry_run=True)
        self.assertEqual(eff_dry_custom, ["none"])
        resolved_dry_custom = bootstrap.resolve_skill_target_dirs(
            eff_dry_custom, [self.custom_dir], cwd=self.fake_cwd, home=self.fake_home
        )
        self.assertEqual(resolved_dry_custom, [self.custom_dir.resolve()])

    def test_install_skills_into_prefix_isolated_writes(self) -> None:
        """Verify real filesystem writes honor --skills-dir alone vs. --skills-dir + --skills-target auto."""
        local_only_index = {
            "schema": "plain-analog-skills/1",
            "skills": {
                "plain-analog": {
                    "tool": None,
                    "tool_version": "0.1.0",
                    "status": "available",
                    "required": True,
                    "source_type": "bundled_local",
                    "local_path": "skills/plain-analog",
                }
            },
        }
        prefix = self.root / "prefix"
        orig_resolve = bootstrap.resolve_skill_target_dirs

        def _fake_resolve(targets, custom_dirs, cwd=None, home=None):
            return orig_resolve(targets, custom_dirs, cwd=self.fake_cwd, home=self.fake_home)

        with mock.patch.object(bootstrap, "resolve_skill_target_dirs", side_effect=_fake_resolve):
            # 1. --skills-dir alone must write ONLY to custom_dir and never touch fake_home auto dirs
            res1 = bootstrap.install_skills_into_prefix(
                skills_index=local_only_index,
                prefix=prefix,
                mode="online",
                bundle_root=None,
                local_skills={},
                skills_targets=[],
                skills_dirs=[self.custom_dir],
                cache_dir=prefix / ".cache",
                dry_run=False,
                quiet=True,
            )
            self.assertEqual(res1["target_dirs"], [str(self.custom_dir.resolve())])
            self.assertTrue((self.custom_dir / "plain-analog" / "SKILL.md").is_file())
            for auto_dir in self.expected_auto:
                self.assertFalse((auto_dir / "plain-analog").exists())

            # 2. --skills-dir + --skills-target auto must deploy to both auto dirs and custom_dir
            res2 = bootstrap.install_skills_into_prefix(
                skills_index=local_only_index,
                prefix=prefix,
                mode="online",
                bundle_root=None,
                local_skills={},
                skills_targets=["auto"],
                skills_dirs=[self.custom_dir],
                cache_dir=prefix / ".cache",
                dry_run=False,
                quiet=True,
            )
            self.assertEqual(
                res2["target_dirs"],
                [str(p) for p in [*self.expected_auto, self.custom_dir.resolve()]],
            )
            self.assertTrue((self.custom_dir / "plain-analog" / "SKILL.md").is_file())
            for auto_dir in self.expected_auto:
                self.assertTrue((auto_dir / "plain-analog" / "SKILL.md").is_file())

    def test_cli_install_skills_dry_run_with_skills_dir_only(self) -> None:
        prefix = self.root / "cli-prefix"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "bootstrap.py"),
                "install-skills",
                "--prefix",
                str(prefix),
                "--skills-dir",
                str(self.custom_dir),
                "--dry-run",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["target_dirs"], [str(self.custom_dir.resolve())])
        self.assertFalse(self.custom_dir.exists())
        seancer_actions = [a for a in payload["actions"] if a["skill"] == "seancer"]
        self.assertEqual(len(seancer_actions), 1)
        self.assertEqual(seancer_actions[0]["install_name"], "seancer-client")
        self.assertEqual(
            payload["deployed_targets"]["seancer"],
            [str((self.custom_dir / "seancer-client" / "SKILL.md").resolve())],
        )

    def _make_seancer_fixture(self) -> tuple[dict, Path]:
        src_skill = self.root / "src-seancer-client"
        src_skill.mkdir(parents=True, exist_ok=True)
        (src_skill / "SKILL.md").write_text(
            "---\nname: seancer-client\ndescription: fixture\n---\n# Seancer Client\n",
            encoding="utf-8",
        )
        idx = {
            "schema": "plain-analog-skills/1",
            "skills": {
                "seancer": {
                    "tool": "seancer",
                    "install_name": "seancer-client",
                    "tool_version": "0.3.1",
                    "status": "available",
                    "required": False,
                    "source_type": "upstream_archive",
                }
            },
        }
        return idx, src_skill

    def test_install_name_deploys_to_seancer_client_and_migrates_managed_legacy_dir(self) -> None:
        idx, src_skill = self._make_seancer_fixture()
        prefix = self.root / "prefix-migrate"
        target_dir = self.root / "agent-skills"

        # Pre-seed stale PlainAnalog-managed `seancer/` directories in both prefix and target
        for legacy_dir in (prefix / "skills" / "seancer", target_dir / "seancer"):
            legacy_dir.mkdir(parents=True, exist_ok=True)
            (legacy_dir / "SKILL.md").write_text("---\nname: seancer-client\n---\nold\n", encoding="utf-8")
            bootstrap.write_skill_marker(legacy_dir, "seancer", "0.2.0", source="upstream-archive")

        res = bootstrap.install_skills_into_prefix(
            skills_index=idx,
            prefix=prefix,
            mode="online",
            bundle_root=None,
            local_skills={"seancer": src_skill},
            skills_targets=[],
            skills_dirs=[target_dir],
            cache_dir=prefix / ".cache",
            dry_run=False,
            quiet=True,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["warnings"], [])

        # New directory name matches frontmatter `seancer-client`; legacy managed `seancer/` is removed
        self.assertTrue((prefix / "skills" / "seancer-client" / "SKILL.md").is_file())
        self.assertFalse((prefix / "skills" / "seancer").exists())
        self.assertTrue((target_dir / "seancer-client" / "SKILL.md").is_file())
        self.assertFalse((target_dir / "seancer").exists())

        marker = json.loads((target_dir / "seancer-client" / bootstrap.SKILL_MARKER_NAME).read_text(encoding="utf-8"))
        self.assertEqual(marker["skill"], "seancer")
        self.assertEqual(marker["install_name"], "seancer-client")

        # doctor probe_skills resolves `seancer` -> `seancer-client/SKILL.md` with no duplicate key
        warnings: list[str] = []
        errors: list[str] = []
        probe = bootstrap.probe_skills(idx, prefix, strict=True, warnings=warnings, errors=errors)
        self.assertEqual(errors, [])
        self.assertEqual(list(probe.keys()), ["seancer"])
        self.assertEqual(probe["seancer"]["status"], "ok")
        self.assertEqual(probe["seancer"]["path"], str(prefix / "skills" / "seancer-client" / "SKILL.md"))
        self.assertEqual(probe["seancer"]["details"]["install_name"], "seancer-client")
        self.assertEqual(probe["seancer"]["deployed_targets"], [str((target_dir / "seancer-client" / "SKILL.md").resolve())])

        # uninstall cleanly removes managed deployed `seancer-client/`
        bootstrap.write_installed_ledger(prefix, {"schema": "plain-analog-install/1", "skills_installed": True})
        ures = bootstrap.cmd_uninstall(prefix, keep_path=True, shell_profile=None, force=False, dry_run=False, quiet=True)
        self.assertTrue(ures["ok"])
        self.assertFalse((target_dir / "seancer-client").exists())

    def test_existing_unmanaged_seancer_client_preserved_and_legacy_managed_duplicate_removed(self) -> None:
        idx, src_skill = self._make_seancer_fixture()
        prefix = self.root / "prefix-dogfood"
        target_dir = self.root / "repo-skills"

        # User/repo already owns an unmanaged `seancer-client/` skill directory
        user_dir = target_dir / "seancer-client"
        user_dir.mkdir(parents=True, exist_ok=True)
        (user_dir / "SKILL.md").write_text("USER-OWNED-SEANCER-CLIENT\n", encoding="utf-8")

        # Older PlainAnalog run left a managed duplicate at `seancer/`
        legacy_dir = target_dir / "seancer"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "SKILL.md").write_text("OLD-MANAGED-DUPLICATE\n", encoding="utf-8")
        bootstrap.write_skill_marker(legacy_dir, "seancer", "0.2.0", source="upstream-archive")

        res = bootstrap.install_skills_into_prefix(
            skills_index=idx,
            prefix=prefix,
            mode="online",
            bundle_root=None,
            local_skills={"seancer-client": src_skill},
            skills_targets=[],
            skills_dirs=[target_dir],
            cache_dir=prefix / ".cache",
            dry_run=False,
            quiet=True,
        )
        self.assertTrue(res["ok"])
        # Unmanaged user skill is untouched, warning emitted, and managed legacy duplicate is gone
        self.assertEqual((user_dir / "SKILL.md").read_text(encoding="utf-8"), "USER-OWNED-SEANCER-CLIENT\n")
        self.assertFalse((user_dir / bootstrap.SKILL_MARKER_NAME).exists())
        self.assertFalse(legacy_dir.exists())
        self.assertTrue(any("seancer-client" in w and "refusing to overwrite" in w for w in res["warnings"]))

    def test_unmanaged_legacy_seancer_dir_is_never_removed(self) -> None:
        idx, src_skill = self._make_seancer_fixture()
        prefix = self.root / "prefix-unmanaged-legacy"
        target_dir = self.root / "user-skills"

        # User has an unmanaged directory named `seancer/` (no PlainAnalog marker)
        unmanaged_legacy = target_dir / "seancer"
        unmanaged_legacy.mkdir(parents=True, exist_ok=True)
        (unmanaged_legacy / "SKILL.md").write_text("USER-CUSTOM-SEANCER\n", encoding="utf-8")

        res = bootstrap.install_skills_into_prefix(
            skills_index=idx,
            prefix=prefix,
            mode="online",
            bundle_root=None,
            local_skills={"seancer": src_skill},
            skills_targets=[],
            skills_dirs=[target_dir],
            cache_dir=prefix / ".cache",
            dry_run=False,
            quiet=True,
        )
        self.assertTrue(res["ok"])
        self.assertTrue((target_dir / "seancer-client" / "SKILL.md").is_file())
        # Unmanaged user `seancer/` directory must remain completely untouched
        self.assertEqual((unmanaged_legacy / "SKILL.md").read_text(encoding="utf-8"), "USER-CUSTOM-SEANCER\n")

    def test_offline_bundle_legacy_seancer_dir_installs_as_seancer_client(self) -> None:
        idx, src_skill = self._make_seancer_fixture()
        prefix = self.root / "prefix-offline"
        bundle_root = self.root / "legacy-bundle"
        legacy_bundled = bundle_root / "skills" / "seancer"
        legacy_bundled.mkdir(parents=True, exist_ok=True)
        (legacy_bundled / "SKILL.md").write_text((src_skill / "SKILL.md").read_text(encoding="utf-8"), encoding="utf-8")

        res = bootstrap.install_skills_into_prefix(
            skills_index=idx,
            prefix=prefix,
            mode="offline",
            bundle_root=bundle_root,
            local_skills={},
            skills_targets=["none"],
            skills_dirs=[],
            cache_dir=prefix / ".cache",
            dry_run=False,
            quiet=True,
        )
        self.assertTrue(res["ok"])
        self.assertTrue((prefix / "skills" / "seancer-client" / "SKILL.md").is_file())
        self.assertFalse((prefix / "skills" / "seancer").exists())


if __name__ == "__main__":
    unittest.main()
