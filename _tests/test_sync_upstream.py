#!/usr/bin/env python3
"""Offline unit tests for scripts/sync_upstream.py.

Uses Python 3.9+ stdlib only with mocked HTTP/API fixtures (zero network access).
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (REPO_ROOT, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import bootstrap  # noqa: E402
import sync_upstream  # noqa: E402


def _hex64(seed: str) -> str:
    import hashlib
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _bump_patch(ver: str) -> str:
    parts = [int(x) for x in str(ver).strip().split("-")[0].split(".")]
    while len(parts) < 3:
        parts.append(0)
    parts[-1] += 1
    return ".".join(str(x) for x in parts)


def _make_asset(repo: str, tag: str, name: str, size: int, sha: str, include_digest: bool = True, digest_override: str = "") -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "name": name,
        "size": size,
        "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
    }
    if include_digest:
        item["digest"] = f"sha256:{digest_override or sha}"
    return item


class MockHttpClient(sync_upstream.HttpClient):
    def __init__(self, json_map: Dict[str, Any], text_map: Dict[str, str], stream_map: Dict[str, Tuple[str, int]]) -> None:
        super().__init__(gh_token="", timeout=5)
        self.json_map = json_map
        self.text_map = text_map
        self.stream_map = stream_map
        self.stream_calls: List[str] = []

    def fetch_json(self, url: str) -> Any:
        if url not in self.json_map:
            raise AssertionError(f"Unexpected JSON URL: {url}")
        return copy.deepcopy(self.json_map[url])

    def fetch_text(self, url: str) -> str:
        if url not in self.text_map:
            raise AssertionError(f"Unexpected text URL: {url}")
        return self.text_map[url]

    def stream_sha256_and_size(self, url: str) -> Tuple[str, int]:
        self.stream_calls.append(url)
        if url not in self.stream_map:
            raise AssertionError(f"Unexpected stream URL: {url}")
        return self.stream_map[url]


def _baseline_fixtures(manifest: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str], Dict[str, Tuple[str, int]]]:
    """Return mocked API responses matching current manifest.json versions (zero updates)."""
    toa_tag = manifest["tools"]["toa"]["release_tag"]
    toa_v_tag = manifest["tools"]["toa-viewer"]["release_tag"]
    rnl_tag = manifest["tools"]["rnl"]["release_tag"]
    rnl_v_tag = manifest["tools"]["rnl-viewer"]["release_tag"]
    ll_tag = manifest["tools"]["laylark"]["release_tag"]
    ll_v_tag = manifest["tools"]["laylark-viewer"]["release_tag"]
    sea_tag = manifest["tools"]["seancer"]["release_tag"]
    kl_ver = manifest["tools"]["pa-verify"]["version"]
    pdk_tag = manifest["pdks"]["mock180"]["release_tag"]

    json_map: Dict[str, Any] = {
        "https://api.github.com/repos/true-openaccess/toa/releases?per_page=30": [
            {"tag_name": toa_tag, "draft": False, "prerelease": False, "assets": []},
            {"tag_name": toa_v_tag, "draft": False, "prerelease": False, "assets": []},
            {"tag_name": "v9.9.9-rc1", "draft": False, "prerelease": True, "assets": []},
            {"tag_name": "v9.9.9", "draft": True, "prerelease": False, "assets": []},
        ],
        "https://api.github.com/repos/rich-netlist/rnl/releases?per_page=30": [
            {"tag_name": rnl_tag, "draft": False, "prerelease": False, "assets": []},
            {"tag_name": rnl_v_tag, "draft": False, "prerelease": False, "assets": []},
        ],
        "https://api.github.com/repos/layout-lark/laylark/releases?per_page=30": [
            {"tag_name": ll_tag, "draft": False, "prerelease": False, "assets": []},
            {"tag_name": ll_v_tag, "draft": False, "prerelease": False, "assets": []},
        ],
        "https://api.github.com/repos/many-question/seancer/releases?per_page=30": [
            {"tag_name": sea_tag, "draft": False, "prerelease": False, "assets": []},
        ],
        "https://pypi.org/pypi/klayout/json": {
            "info": {"version": kl_ver},
            "releases": {
                kl_ver: [{"packagetype": "bdist_wheel", "yanked": False}],
                "9.9.9rc1": [{"packagetype": "bdist_wheel", "yanked": False}],
            },
        },
        "https://api.github.com/repos/plain-analog/pdks/releases?per_page=30": [
            {"tag_name": pdk_tag, "draft": False, "prerelease": False, "assets": []},
        ],
        "https://api.github.com/repos/plain-analog/tools/releases?per_page=30": [
            {"tag_name": "v0.1.0", "draft": False, "prerelease": False, "assets": []},
        ],
    }
    return json_map, {}, {}


def _build_pv_engine_release(
    ver: str,
    platforms: Tuple[str, ...] = sync_upstream.ALL_PLATFORMS,
    revision: str = "",
) -> Tuple[Dict[str, Any], str, str]:
    tag = f"pv-engine-v{ver}-{revision}" if revision else f"pv-engine-v{ver}"
    repo = "plain-analog/tools"
    sums_lines: List[str] = []
    assets: List[Dict[str, Any]] = []
    for idx, plat in enumerate(platforms):
        ext = "zip" if plat.startswith("windows-") else "tar.gz"
        fn = f"{tag}-{plat}.{ext}"
        sha = _hex64(f"{tag}:{plat}")
        sums_lines.append(f"{sha}  {fn}")
        assets.append(_make_asset(repo, tag, fn, 18000000 + idx, sha))
    cs_url = f"https://github.com/{repo}/releases/download/{tag}/SHA256SUMS"
    assets.append({"name": "SHA256SUMS", "size": 500, "browser_download_url": cs_url})
    rel = {"tag_name": tag, "draft": False, "prerelease": False, "assets": assets}
    return rel, cs_url, "\n".join(sums_lines) + "\n"


def _build_full_pypi_wheels(ver: str) -> List[Dict[str, Any]]:
    suffixes = {
        "windows-x86_64": "win_amd64",
        "linux-x86_64": "manylinux_2_27_x86_64.manylinux_2_28_x86_64",
        "linux-aarch64": "manylinux_2_27_aarch64.manylinux_2_28_aarch64",
        "macos-arm64": "macosx_11_0_arm64",
        "macos-x86_64": "macosx_10_13_x86_64",
    }
    wheels: List[Dict[str, Any]] = []
    for plat, suf in suffixes.items():
        for cp in sync_upstream.PY_TAGS:
            fname = f"klayout-{ver}-{cp}-{cp}-{suf}.whl"
            sha = _hex64(f"pypi:{fname}")
            wheels.append({
                "filename": fname,
                "packagetype": "bdist_wheel",
                "yanked": False,
                "size": 15000000 + len(fname),
                "url": f"https://files.pythonhosted.org/packages/mock/{fname}",
                "digests": {"sha256": sha},
            })
    return wheels


class SyncUpstreamTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = json.loads((REPO_ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.skills = json.loads((REPO_ROOT / "skills" / "index.json").read_text(encoding="utf-8"))

    def test_no_upstream_changes_keeps_everything_untouched(self) -> None:
        jmap, tmap, smap = _baseline_fixtures(self.manifest)
        http = MockHttpClient(jmap, tmap, smap)
        engine = sync_upstream.SyncEngine(http)
        report, new_m, new_s = engine.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
            today="2026-12-28",
        )
        self.assertTrue(report["ok"])
        self.assertFalse(report["has_updates"])
        self.assertFalse(report["should_release"])
        self.assertEqual(report["updates"], [])
        self.assertEqual(report["deferred"], [])
        self.assertEqual(new_m, self.manifest)
        self.assertEqual(new_s, self.skills)
        self.assertEqual(http.stream_calls, [])

    def test_upstream_bumps_update_manifest_skills_compat_and_notes(self) -> None:
        jmap, tmap, smap = _baseline_fixtures(self.manifest)
        base_ver = str(self.manifest["distribution"]["version"]).split("-", 1)[0]
        old_toa_tag = str(self.manifest["tools"]["toa"]["release_tag"])

        # 1. Bump toa -> next patch
        toa_ver = _bump_patch(self.manifest["tools"]["toa"]["version"])
        toa_tag = f"v{toa_ver}"
        toa_files = [
            f"toa-{toa_tag}-x86_64-pc-windows-msvc.zip",
            f"toa-{toa_tag}-x86_64-unknown-linux-musl.tar.gz",
            f"toa-{toa_tag}-aarch64-unknown-linux-musl.tar.gz",
            f"toa-{toa_tag}-aarch64-apple-darwin.tar.gz",
            f"toa-{toa_tag}-x86_64-apple-darwin.tar.gz",
            "toa-skill-x86_64-pc-windows-msvc.zip",
            "toa-skill-x86_64-unknown-linux-musl.zip",
            "toa-skill-aarch64-unknown-linux-musl.zip",
            "toa-skill-aarch64-apple-darwin.zip",
            "toa-skill-x86_64-apple-darwin.zip",
        ]
        toa_sums_lines = []
        toa_assets = []
        for idx, fn in enumerate(toa_files):
            sha = _hex64(f"toa:{fn}")
            toa_sums_lines.append(f"{sha}  {fn}")
            toa_assets.append(_make_asset("true-openaccess/toa", toa_tag, fn, 14000000 + idx, sha))
        toa_cs_url = f"https://github.com/true-openaccess/toa/releases/download/{toa_tag}/SHA256SUMS"
        toa_assets.append({"name": "SHA256SUMS", "size": 500, "browser_download_url": toa_cs_url})
        tmap[toa_cs_url] = "\n".join(toa_sums_lines) + "\n"
        jmap["https://api.github.com/repos/true-openaccess/toa/releases?per_page=30"].insert(
            0, {"tag_name": toa_tag, "draft": False, "prerelease": False, "assets": toa_assets}
        )
        smap[f"https://github.com/true-openaccess/toa/archive/refs/tags/{toa_tag}.tar.gz"] = (
            _hex64(f"toa-src-{toa_ver}"),
            2601234,
        )

        # 1b. Bump toa-viewer -> next patch (4 platforms + SHA256SUMS.txt)
        toa_v_ver = _bump_patch(self.manifest["tools"]["toa-viewer"]["version"])
        toa_v_tag = f"viewer-v{toa_v_ver}"
        toa_v_files = [
            f"TOA-Viewer-{toa_v_ver}-windows-x64.exe",
            f"TOA-Viewer-{toa_v_ver}-linux-x86_64.AppImage",
            f"TOA-Viewer-{toa_v_ver}-macos-arm64.dmg",
            f"TOA-Viewer-{toa_v_ver}-macos-x86_64.dmg",
        ]
        toa_v_sums_lines = []
        toa_v_assets = []
        for idx, fn in enumerate(toa_v_files):
            sha = _hex64(f"toa-viewer:{toa_v_ver}:{fn}")
            toa_v_sums_lines.append(f"{sha}  {fn}")
            toa_v_assets.append(_make_asset("true-openaccess/toa", toa_v_tag, fn, 3000000 + idx, sha))
        toa_v_cs_url = f"https://github.com/true-openaccess/toa/releases/download/{toa_v_tag}/SHA256SUMS.txt"
        toa_v_assets.append({"name": "SHA256SUMS.txt", "size": 500, "browser_download_url": toa_v_cs_url})
        tmap[toa_v_cs_url] = "\n".join(toa_v_sums_lines) + "\n"
        jmap["https://api.github.com/repos/true-openaccess/toa/releases?per_page=30"].insert(
            0, {"tag_name": toa_v_tag, "draft": False, "prerelease": False, "assets": toa_v_assets}
        )

        # 2. Bump rnl -> next patch INCLUDING newly added linux-aarch64!
        rnl_ver = _bump_patch(self.manifest["tools"]["rnl"]["version"])
        rnl_tag = f"core-v{rnl_ver}"
        rnl_files = [
            "rnl-x86_64-pc-windows-msvc.zip",
            "rnl-x86_64-unknown-linux-musl.tar.gz",
            "rnl-aarch64-unknown-linux-musl.tar.gz",
            "rnl-aarch64-apple-darwin.tar.gz",
            "rnl-x86_64-apple-darwin.tar.gz",
        ]
        rnl_sums_lines = []
        rnl_assets = []
        for idx, fn in enumerate(rnl_files):
            sha = _hex64(f"rnl:{rnl_ver}:{fn}")
            rnl_sums_lines.append(f"{sha}  {fn}")
            rnl_assets.append(_make_asset("rich-netlist/rnl", rnl_tag, fn, 11000000 + idx, sha))
        rnl_cs_url = f"https://github.com/rich-netlist/rnl/releases/download/{rnl_tag}/SHA256SUMS.txt"
        rnl_assets.append({"name": "SHA256SUMS.txt", "size": 400, "browser_download_url": rnl_cs_url})
        tmap[rnl_cs_url] = "\n".join(rnl_sums_lines) + "\n"
        jmap["https://api.github.com/repos/rich-netlist/rnl/releases?per_page=30"].insert(
            0, {"tag_name": rnl_tag, "draft": False, "prerelease": False, "assets": rnl_assets}
        )
        smap[f"https://github.com/rich-netlist/rnl/archive/refs/tags/{rnl_tag}.tar.gz"] = (
            _hex64(f"rnl-src-{rnl_ver}"),
            13300000,
        )

        # 3. Bump pa-verify (PyPI klayout + matching pv-engine across all 5 OSes) -> next patch
        kl_new = _bump_patch(self.manifest["tools"]["pa-verify"]["version"])
        jmap["https://pypi.org/pypi/klayout/json"]["releases"][kl_new] = _build_full_pypi_wheels(kl_new)
        eng_rel, eng_cs_url, eng_sums_txt = _build_pv_engine_release(kl_new)
        jmap["https://api.github.com/repos/plain-analog/tools/releases?per_page=30"].insert(0, eng_rel)
        tmap[eng_cs_url] = eng_sums_txt
        smap[f"https://github.com/KLayout/klayout/archive/refs/tags/v{kl_new}.tar.gz"] = (
            _hex64(f"klayout-src-{kl_new}"),
            98000000,
        )

        # 4. Bump plain-analog/pdks -> next patch (all 8 PDKs)
        pdk_ver = _bump_patch(self.manifest["pdks"]["mock180"]["version"])
        pdk_tag = f"v{pdk_ver}"
        pdk_sums_lines = []
        pdk_assets = []
        for idx, pid in enumerate(self.manifest["pdks"].keys()):
            kind = "adapter" if pid in ("sky130A", "gf180mcuD") else "complete"
            fn = f"{pid}-{pdk_ver}-{kind}.tar.gz"
            sha = _hex64(f"pdk:{fn}")
            pdk_sums_lines.append(f"{sha}  {fn}")
            pdk_assets.append(_make_asset("plain-analog/pdks", pdk_tag, fn, 28000 + idx, sha))
        pdk_cs_url = f"https://github.com/plain-analog/pdks/releases/download/{pdk_tag}/SHA256SUMS"
        pdk_assets.append({"name": "SHA256SUMS", "size": 600, "browser_download_url": pdk_cs_url})
        tmap[pdk_cs_url] = "\n".join(pdk_sums_lines) + "\n"
        jmap["https://api.github.com/repos/plain-analog/pdks/releases?per_page=30"].insert(
            0, {"tag_name": pdk_tag, "draft": False, "prerelease": False, "assets": pdk_assets}
        )

        http = MockHttpClient(jmap, tmap, smap)
        engine = sync_upstream.SyncEngine(http)
        report, new_m, new_s = engine.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=[f"v{base_ver}"],
            apply_changes=True,
            today="2026-12-28",
        )

        self.assertTrue(report["has_updates"])
        self.assertTrue(report["should_release"])
        self.assertEqual(report["base_version"], base_ver)
        self.assertEqual(report["build_date"], "2026-12-28")
        self.assertEqual(report["next_version"], f"{base_ver}-20261228")
        self.assertEqual(report["next_tag"], f"v{base_ver}-20261228")
        updated_ids = [u["component"] for u in report["updates"]]
        self.assertEqual(updated_ids, ["toa", "toa-viewer", "rnl", "pa-verify", "pdks"])
        self.assertEqual(new_m["tools"]["toa-viewer"]["version"], toa_v_ver)
        self.assertEqual(new_m["tools"]["toa-viewer"]["release_tag"], toa_v_tag)
        self.assertEqual(
            set(new_m["tools"]["toa-viewer"]["artifacts"].keys()),
            {"windows-x86_64", "linux-x86_64", "macos-arm64", "macos-x86_64"},
        )

        # Scheme A: base SemVer stays unchanged while build_date and dated release_tag update
        self.assertEqual(new_m["distribution"]["version"], base_ver)
        self.assertEqual(new_m["distribution"]["updated_at"], "2026-12-28")
        self.assertEqual(new_m["distribution"]["build_date"], "2026-12-28")
        self.assertEqual(new_m["distribution"]["release_tag"], f"v{base_ver}-20261228")
        self.assertEqual(new_s["distribution_version"], base_ver)
        self.assertEqual(new_s["updated_at"], "2026-12-28")
        self.assertEqual(new_s["skills"]["plain-analog"]["tool_version"], base_ver)
        self.assertEqual(new_s["skills"]["plain-analog"]["release_tag"], f"v{base_ver}-20261228")

        # Validate updated manifest against schemas/manifest-v1.schema.json when jsonschema is available
        try:
            import jsonschema  # type: ignore
            schema = json.loads((REPO_ROOT / "schemas" / "manifest-v1.schema.json").read_text(encoding="utf-8"))
            jsonschema.validate(instance=new_m, schema=schema)
        except ImportError:
            pass

        # Auto-adopted linux-aarch64 for rnl!
        self.assertIn("linux-aarch64", new_m["tools"]["rnl"]["artifacts"])
        self.assertEqual(new_s["skills"]["rnl"]["source_archive"]["extract_subdir"], f"rnl-{rnl_tag}/skills/rnl")
        self.assertEqual(new_s["skills"]["toa"]["source_archive"]["extract_subdir"], f"toa-{toa_ver}/skills/toa")

        # PyPI klayout wheels AND headless pv-engine updated across all 5 platforms
        self.assertEqual(new_m["tools"]["pa-verify"]["version"], kl_new)
        self.assertIn(f"klayout=={kl_new}", new_m["tools"]["pa-verify"]["notes"])
        self.assertEqual(
            new_m["tools"]["pa-verify"]["source"]["url"],
            f"https://github.com/KLayout/klayout/archive/refs/tags/v{kl_new}.tar.gz",
        )
        for plat in sync_upstream.ALL_PLATFORMS:
            self.assertEqual(set(new_m["tools"]["pa-verify"]["python_wheels"][plat].keys()), set(sync_upstream.PY_TAGS))
            self.assertIn(plat, new_m["tools"]["pa-verify"]["engine_artifacts"])
            self.assertIn(f"pv-engine-v{kl_new}-", new_m["tools"]["pa-verify"]["engine_artifacts"][plat]["filename"])

        # All 9 PDKs bumped to pdk_ver
        self.assertEqual(len(new_m["pdks"]), 9)
        for pid, pspec in new_m["pdks"].items():
            self.assertEqual(pspec["version"], pdk_ver)
            self.assertEqual(pspec["release_tag"], pdk_tag)
            self.assertIn(f"{pid}-{pdk_ver}-", pspec["artifact"]["filename"])

        # Updated manifest passes bootstrap.verify_manifest_data with 0 errors and 0 warnings
        v_res = bootstrap.verify_manifest_data(new_m, skills_index=new_s, check_urls=False)
        self.assertTrue(v_res["ok"], f"manifest verify errors: {v_res['errors']}")
        self.assertEqual(v_res["warnings"], [])

        # Write staged files and verify COMPATIBILITY.md renders base version + rolling tag + build date cleanly
        with tempfile.TemporaryDirectory(prefix="pa-sync-stage-") as td:
            dest = Path(td)
            sync_upstream.write_synced_files(dest, new_m, new_s)
            compat = (dest / "COMPATIBILITY.md").read_text(encoding="utf-8")
            self.assertIn(f"`{base_ver}`", compat)
            self.assertIn(f"`v{base_ver}-20261228`", compat)
            self.assertIn("`2026-12-28`", compat)
            self.assertIn(f"`{toa_ver}`", compat)
            self.assertIn(f"`{rnl_ver}`", compat)
            self.assertIn(f"`{kl_new}`", compat)

        notes = sync_upstream.render_release_notes_markdown(report)
        self.assertIn(f"# PlainAnalog Tools v{base_ver}-20261228", notes)
        self.assertIn(f"| `toa` | `{old_toa_tag}` | `{toa_tag}` |", notes)
        self.assertIn(f"plainanalog-tools-{base_ver}-20261228-<platform>-core.{{zip,tar.gz}}", notes)
        self.assertIn(f"plainanalog-tools-{base_ver}-20261228-<platform>-full.{{zip,tar.gz}}", notes)
        self.assertIn(f"plainanalog-tools-{base_ver}-20261228-<platform>-core.tar.gz", notes)
        self.assertIn("cosign verify-blob", notes)
        self.assertIn("gh attestation verify", notes)

    def test_incomplete_release_is_deferred_without_corrupting_manifest(self) -> None:
        jmap, tmap, smap = _baseline_fixtures(self.manifest)
        # Publish toa next patch with only 1 platform asset (missing the other 4 + skill zips)
        toa_ver = _bump_patch(self.manifest["tools"]["toa"]["version"])
        toa_tag = f"v{toa_ver}"
        fn = f"toa-{toa_tag}-x86_64-pc-windows-msvc.zip"
        sha = _hex64(f"partial:{fn}")
        cs_url = f"https://github.com/true-openaccess/toa/releases/download/{toa_tag}/SHA256SUMS"
        tmap[cs_url] = f"{sha}  {fn}\n"
        jmap["https://api.github.com/repos/true-openaccess/toa/releases?per_page=30"].insert(
            0,
            {
                "tag_name": toa_tag,
                "draft": False,
                "prerelease": False,
                "assets": [
                    _make_asset("true-openaccess/toa", toa_tag, fn, 14000000, sha),
                    {"name": "SHA256SUMS", "size": 100, "browser_download_url": cs_url},
                ],
            },
        )
        # Also publish PyPI klayout next patch missing cp314 wheels
        kl_new = _bump_patch(self.manifest["tools"]["pa-verify"]["version"])
        partial_wheels = [w for w in _build_full_pypi_wheels(kl_new) if "-cp314-" not in w["filename"]]
        jmap["https://pypi.org/pypi/klayout/json"]["releases"][kl_new] = partial_wheels

        engine = sync_upstream.SyncEngine(MockHttpClient(jmap, tmap, smap))
        report, new_m, new_s = engine.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
        )
        self.assertFalse(report["has_updates"])
        self.assertFalse(report["should_release"])
        deferred_ids = {d["component"] for d in report["deferred"]}
        self.assertEqual(deferred_ids, {"toa", "pa-verify"})
        self.assertEqual(new_m, self.manifest)
        self.assertEqual(new_s, self.skills)

    def test_pa_verify_dual_gate_defers_when_pv_engine_missing_or_partial(self) -> None:
        # Case 1: PyPI klayout next patch is complete, but pv-engine has not been published yet
        kl_new = _bump_patch(self.manifest["tools"]["pa-verify"]["version"])
        jmap, tmap, smap = _baseline_fixtures(self.manifest)
        jmap["https://pypi.org/pypi/klayout/json"]["releases"][kl_new] = _build_full_pypi_wheels(kl_new)
        engine = sync_upstream.SyncEngine(MockHttpClient(jmap, tmap, smap))
        report, new_m, _ = engine.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
        )
        self.assertFalse(report["has_updates"])
        self.assertEqual([d["component"] for d in report["deferred"]], ["pa-verify"])
        self.assertIn(f"pv-engine-v{kl_new}", report["deferred"][0]["note"])
        self.assertEqual(new_m["tools"]["pa-verify"]["version"], self.manifest["tools"]["pa-verify"]["version"])

        # Case 2: pv-engine published with only 4/5 platforms (missing macos-x86_64)
        partial_plats = tuple(p for p in sync_upstream.ALL_PLATFORMS if p != "macos-x86_64")
        eng_rel, eng_cs_url, eng_sums_txt = _build_pv_engine_release(kl_new, platforms=partial_plats)
        jmap["https://api.github.com/repos/plain-analog/tools/releases?per_page=30"].insert(0, eng_rel)
        tmap[eng_cs_url] = eng_sums_txt
        engine2 = sync_upstream.SyncEngine(MockHttpClient(jmap, tmap, smap))
        report2, new_m2, _ = engine2.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
        )
        self.assertFalse(report2["has_updates"])
        self.assertEqual([d["component"] for d in report2["deferred"]], ["pa-verify"])
        self.assertIn("macos-x86_64", report2["deferred"][0]["note"])
        self.assertEqual(new_m2["tools"]["pa-verify"]["version"], self.manifest["tools"]["pa-verify"]["version"])

    def test_pa_verify_adopts_pv_engine_revision_tag_without_pypi_bump(self) -> None:
        kl_cur = self.manifest["tools"]["pa-verify"]["version"]
        pinned_tag, pinned_rev = sync_upstream.extract_pinned_pv_engine_tag(self.manifest["tools"]["pa-verify"])
        next_rev = f"r{pinned_rev + 1}"
        next_tag = f"pv-engine-v{kl_cur}-{next_rev}"

        # Case 1: Incomplete revision release defers safely without corrupting manifest
        jmap1, tmap1, smap1 = _baseline_fixtures(self.manifest)
        partial_plats = tuple(p for p in sync_upstream.ALL_PLATFORMS if p != "linux-aarch64")
        eng_rel1, eng_cs1, eng_sums1 = _build_pv_engine_release(kl_cur, platforms=partial_plats, revision=next_rev)
        jmap1["https://api.github.com/repos/plain-analog/tools/releases?per_page=30"].insert(0, eng_rel1)
        tmap1[eng_cs1] = eng_sums1
        rep1, m1, _ = sync_upstream.SyncEngine(MockHttpClient(jmap1, tmap1, smap1)).run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
        )
        self.assertFalse(rep1["has_updates"])
        self.assertEqual([d["component"] for d in rep1["deferred"]], ["pa-verify"])
        self.assertIn(next_tag, rep1["deferred"][0]["note"])
        self.assertEqual(m1, self.manifest)

        # Case 2: Complete 5-platform revision release is adopted cleanly without re-streaming KLayout source
        jmap2, tmap2, smap2 = _baseline_fixtures(self.manifest)
        eng_rel2, eng_cs2, eng_sums2 = _build_pv_engine_release(kl_cur, revision=next_rev)
        jmap2["https://api.github.com/repos/plain-analog/tools/releases?per_page=30"].insert(0, eng_rel2)
        tmap2[eng_cs2] = eng_sums2
        http2 = MockHttpClient(jmap2, tmap2, smap2)
        rep2, m2, s2 = sync_upstream.SyncEngine(http2).run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
            today="2027-01-01",
        )
        self.assertTrue(rep2["has_updates"])
        self.assertEqual([u["component"] for u in rep2["updates"]], ["pa-verify"])
        self.assertEqual(rep2["updates"][0]["pinned"], pinned_tag)
        self.assertEqual(rep2["updates"][0]["latest"], next_tag)
        self.assertEqual(http2.stream_calls, [])
        pv = m2["tools"]["pa-verify"]
        self.assertEqual(pv["version"], kl_cur)
        self.assertEqual(pv["engine_checksums_url"], eng_cs2)
        self.assertIn(next_tag, pv["notes"])
        for plat in sync_upstream.ALL_PLATFORMS:
            self.assertTrue(pv["engine_artifacts"][plat]["filename"].startswith(f"{next_tag}-{plat}."))
        vres = bootstrap.verify_manifest_data(m2, skills_index=s2, check_urls=False)
        self.assertTrue(vres["ok"], vres["errors"])
        self.assertEqual(vres["warnings"], [])

    def test_checksum_mismatch_raises_loudly(self) -> None:
        jmap, tmap, smap = _baseline_fixtures(self.manifest)
        rnl_ver = _bump_patch(self.manifest["tools"]["rnl"]["version"])
        rnl_tag = f"core-v{rnl_ver}"
        fn = "rnl-x86_64-pc-windows-msvc.zip"
        good_sha = _hex64("good")
        bad_sha = _hex64("tampered")
        cs_url = f"https://github.com/rich-netlist/rnl/releases/download/{rnl_tag}/SHA256SUMS.txt"
        tmap[cs_url] = f"{good_sha}  {fn}\n"
        jmap["https://api.github.com/repos/rich-netlist/rnl/releases?per_page=30"].insert(
            0,
            {
                "tag_name": rnl_tag,
                "draft": False,
                "prerelease": False,
                "assets": [
                    _make_asset("rich-netlist/rnl", rnl_tag, fn, 11000000, good_sha, digest_override=bad_sha),
                    {"name": "SHA256SUMS.txt", "size": 100, "browser_download_url": cs_url},
                ],
            },
        )
        engine = sync_upstream.SyncEngine(MockHttpClient(jmap, tmap, smap))
        with self.assertRaises(sync_upstream.ChecksumMismatchError):
            engine.run(
                manifest=self.manifest,
                skills_index=self.skills,
                existing_tags=["v0.1.0"],
                apply_changes=True,
            )

    def test_dated_rolling_version_and_same_day_collision_guard(self) -> None:
        self.assertEqual(
            sync_upstream.compute_rolling_version("0.1.0", ["v0.1.0"], today="2026-12-27"),
            ("0.1.0-20261227", "v0.1.0-20261227"),
        )
        self.assertEqual(
            sync_upstream.compute_rolling_version("0.1.0", ["v0.1.0", "v0.1.0-20261227"], today="2026-12-27"),
            ("0.1.0-20261227.2", "v0.1.0-20261227.2"),
        )
        self.assertEqual(
            sync_upstream.compute_rolling_version(
                "0.1.0", ["v0.1.0", "v0.1.0-20261227", "v0.1.0-20261227.2"], today="2026-12-27"
            ),
            ("0.1.0-20261227.3", "v0.1.0-20261227.3"),
        )
        with self.assertRaises(ValueError):
            sync_upstream.compute_rolling_version(
                "0.1.0", ["v0.1.0", "v0.1.0-20261227"], force_version="0.1.0-20261227"
            )

    def test_hyphenated_rolling_version_bundle_and_self_detection(self) -> None:
        import zipfile

        with tempfile.TemporaryDirectory(prefix="pa-rolling-bundle-") as td:
            out_dir = Path(td) / "dist"
            res = bootstrap.cmd_bundle(
                manifest=self.manifest,
                skills_index=self.skills,
                target_platform="linux-x86_64",
                out_dir=out_dir,
                version_override="0.1.0-20261227",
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
            self.assertTrue(res["ok"])
            lite = res["artifacts"][0]
            self.assertEqual(lite["filename"], "plainanalog-tools-0.1.0-20261227-lite.zip")
            lite_path = Path(lite["path"])
            self.assertTrue(lite_path.is_file())
            with zipfile.ZipFile(lite_path, "r") as zf:
                names = zf.namelist()
            self.assertIn("plainanalog-tools-0.1.0-20261227-lite/bootstrap.py", names)
            self.assertIn("plainanalog-tools-0.1.0-20261227-lite/manifest.json", names)

            # Verify offline bundle self-detection works cleanly for hyphenated bundle dir names
            bundle_dir = Path(td) / "plainanalog-tools-0.1.0-20261227-linux-x86_64"
            (bundle_dir / "bin").mkdir(parents=True, exist_ok=True)
            (bundle_dir / "bundle-meta.json").write_text(
                json.dumps({"schema": "plain-analog-bundle/1", "version": "0.1.0-20261227"}),
                encoding="utf-8",
            )
            (bundle_dir / "BUNDLE-SHA256SUMS").write_text("", encoding="utf-8")
            self.assertEqual(bootstrap.detect_self_bundle_root(bundle_dir), bundle_dir)
            mode, bpath, auto = bootstrap.resolve_install_mode("auto", None, script_dir=bundle_dir)
            self.assertEqual((mode, bpath, auto), ("offline", bundle_dir, True))

    def test_prune_rolling_keeps_milestones_and_latest_three_rolling_only(self) -> None:
        releases = [
            {"tag_name": "v0.1.0", "draft": False, "published_at": "2026-12-20T00:00:00Z"},
            {"tag_name": "v0.2.0", "draft": False, "published_at": "2026-12-25T00:00:00Z"},
            {"tag_name": "pv-engine-v0.30.14", "draft": False, "published_at": "2026-12-21T01:00:00Z"},
            {"tag_name": "pv-engine-v0.30.14-r2", "draft": False, "published_at": "2027-01-01T16:00:00Z"},
            {"tag_name": "pv-engine-v0.30.15", "draft": False, "published_at": "2026-12-26T01:00:00Z"},
            {"tag_name": "ngspice-osdi-v0.4.0", "draft": False, "published_at": "2027-01-01T13:45:00Z"},
            {"tag_name": "snp2le-headless-v0.2.2", "draft": False, "published_at": "2027-01-02T03:00:00Z"},
            {"tag_name": "snp2le-headless-v0.2.2-r2", "draft": False, "published_at": "2027-01-02T04:00:00Z"},
            {"tag_name": "v0.1.0-20261201", "draft": True, "published_at": ""},
            {"tag_name": "custom-preview", "draft": False, "published_at": "2026-12-21T00:00:00Z"},
            {"tag_name": "v0.1.0-20261220", "draft": False, "published_at": "2026-12-20T03:00:00Z"},
            {"tag_name": "v0.1.0-20261225", "draft": False, "published_at": "2026-12-25T03:00:00Z"},
            {"tag_name": "v0.1.0-20261226", "draft": False, "published_at": "2026-12-26T03:00:00Z"},
            {"tag_name": "v0.1.0-20261227", "draft": False, "published_at": "2026-12-27T03:00:00Z"},
            {"tag_name": "v0.1.0-20261227.2", "draft": False, "published_at": "2026-12-27T08:00:00Z"},
        ]
        plan = sync_upstream.select_rolling_releases_to_prune(releases, keep=3)
        self.assertEqual(
            plan["kept_rolling"],
            ["v0.1.0-20261227.2", "v0.1.0-20261227", "v0.1.0-20261226"],
        )
        self.assertEqual(
            plan["delete_rolling"],
            ["v0.1.0-20261225", "v0.1.0-20261220"],
        )
        self.assertEqual(
            set(plan["preserved_non_rolling"]),
            {
                "v0.1.0",
                "v0.2.0",
                "pv-engine-v0.30.14",
                "pv-engine-v0.30.14-r2",
                "pv-engine-v0.30.15",
                "ngspice-osdi-v0.4.0",
                "snp2le-headless-v0.2.2",
                "snp2le-headless-v0.2.2-r2",
                "v0.1.0-20261201",
                "custom-preview",
            },
        )

        # Explicitly protected tag is never marked for deletion even if older than keep window
        plan_prot = sync_upstream.select_rolling_releases_to_prune(
            releases, keep=3, protect_tags=["v0.1.0-20261220"]
        )
        self.assertIn("v0.1.0-20261220", plan_prot["kept_rolling"])
        self.assertEqual(plan_prot["delete_rolling"], ["v0.1.0-20261225"])

        # Dry-run prune_rolling_releases over mocked API
        api_url = "https://api.github.com/repos/plain-analog/tools/releases?per_page=100&page=1"
        res = sync_upstream.prune_rolling_releases(
            repo="plain-analog/tools",
            http=MockHttpClient({api_url: releases}, {}, {}),
            keep=3,
            protect_tags=["v0.1.0-20261227.2"],
            dry_run=True,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["delete_rolling"], ["v0.1.0-20261225", "v0.1.0-20261220"])
        self.assertEqual(res["deleted"], [])

    def test_pdks_prefers_complete_archive_and_falls_back_to_adapter(self) -> None:
        pdk_ver = _bump_patch(self.manifest["pdks"]["mock180"]["version"])
        pdk_tag = f"v{pdk_ver}"

        # Case 1: Release publishes -complete.tar.gz for ALL 9 PDKs (including sky130A, gf180mcuD & ihp_sg13g2)
        jmap1, tmap1, smap1 = _baseline_fixtures(self.manifest)
        sums1: List[str] = []
        assets1: List[Dict[str, Any]] = []
        for idx, pid in enumerate(self.manifest["pdks"].keys()):
            fn = f"{pid}-{pdk_ver}-complete.tar.gz"
            sha = _hex64(f"pdk-complete:{fn}")
            sums1.append(f"{sha}  {fn}")
            assets1.append(_make_asset("plain-analog/pdks", pdk_tag, fn, 500000 + idx, sha))
        # Also include an adapter tarball for sky130A to confirm -complete is strictly preferred
        adapt_fn = f"sky130A-{pdk_ver}-adapter.tar.gz"
        adapt_sha = _hex64(f"pdk-adapter:{adapt_fn}")
        sums1.append(f"{adapt_sha}  {adapt_fn}")
        assets1.append(_make_asset("plain-analog/pdks", pdk_tag, adapt_fn, 220000, adapt_sha))

        cs_url1 = f"https://github.com/plain-analog/pdks/releases/download/{pdk_tag}/SHA256SUMS"
        assets1.append({"name": "SHA256SUMS", "size": 900, "browser_download_url": cs_url1})
        tmap1[cs_url1] = "\n".join(sums1) + "\n"
        jmap1["https://api.github.com/repos/plain-analog/pdks/releases?per_page=30"].insert(
            0, {"tag_name": pdk_tag, "draft": False, "prerelease": False, "assets": assets1}
        )

        engine1 = sync_upstream.SyncEngine(MockHttpClient(jmap1, tmap1, smap1))
        rep1, m1, s1 = engine1.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
            today="2026-12-30",
        )
        self.assertTrue(rep1["has_updates"])
        self.assertEqual([u["component"] for u in rep1["updates"]], ["pdks"])
        for open_pid in ("sky130A", "gf180mcuD", "ihp_sg13g2"):
            pspec = m1["pdks"][open_pid]
            self.assertEqual(pspec["artifact"]["filename"], f"{open_pid}-{pdk_ver}-complete.tar.gz")
            self.assertIn("Complete Pack", pspec["name"])
            self.assertNotIn("Adapter Pack", pspec["name"])
            self.assertIn("Pre-bundled with SHA-256-verified Apache-2.0 SPICE models", pspec["notes"])
            self.assertNotIn("Upstream SPICE models declared in upstream.json.", pspec["notes"])
        v1 = bootstrap.verify_manifest_data(m1, skills_index=s1, check_urls=False)
        self.assertTrue(v1["ok"], f"manifest verify errors: {v1['errors']}")
        self.assertEqual(v1["warnings"], [])

        # Case 2: Release publishes ONLY -adapter.tar.gz for sky130A, gf180mcuD & ihp_sg13g2 -> graceful fallback
        jmap2, tmap2, smap2 = _baseline_fixtures(self.manifest)
        sums2: List[str] = []
        assets2: List[Dict[str, Any]] = []
        for idx, pid in enumerate(self.manifest["pdks"].keys()):
            kind = "adapter" if pid in ("sky130A", "gf180mcuD", "ihp_sg13g2") else "complete"
            fn = f"{pid}-{pdk_ver}-{kind}.tar.gz"
            sha = _hex64(f"pdk-fallback:{fn}")
            sums2.append(f"{sha}  {fn}")
            assets2.append(_make_asset("plain-analog/pdks", pdk_tag, fn, 210000 + idx, sha))
        cs_url2 = f"https://github.com/plain-analog/pdks/releases/download/{pdk_tag}/SHA256SUMS"
        assets2.append({"name": "SHA256SUMS", "size": 800, "browser_download_url": cs_url2})
        tmap2[cs_url2] = "\n".join(sums2) + "\n"
        jmap2["https://api.github.com/repos/plain-analog/pdks/releases?per_page=30"].insert(
            0, {"tag_name": pdk_tag, "draft": False, "prerelease": False, "assets": assets2}
        )

        engine2 = sync_upstream.SyncEngine(MockHttpClient(jmap2, tmap2, smap2))
        rep2, m2, _ = engine2.run(
            manifest=self.manifest,
            skills_index=self.skills,
            existing_tags=["v0.1.0"],
            apply_changes=True,
            today="2026-12-30",
        )
        self.assertTrue(rep2["has_updates"])
        for open_pid in ("sky130A", "gf180mcuD", "ihp_sg13g2"):
            pspec = m2["pdks"][open_pid]
            self.assertEqual(pspec["artifact"]["filename"], f"{open_pid}-{pdk_ver}-adapter.tar.gz")
            self.assertEqual(pspec["name"], self.manifest["pdks"][open_pid]["name"])
            self.assertEqual(pspec["notes"], self.manifest["pdks"][open_pid]["notes"])


if __name__ == "__main__":
    unittest.main()
