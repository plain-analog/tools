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


if __name__ == "__main__":
    unittest.main()
