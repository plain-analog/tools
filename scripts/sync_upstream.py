#!/usr/bin/env python3
"""PlainAnalog Tools upstream release sync engine.

Checks tracked upstream GitHub Releases and PyPI wheels, verifies checksums and
asset completeness, updates manifest.json, skills/index.json, and COMPATIBILITY.md,
bumps distribution SemVer patch version without colliding with existing Git tags,
and emits machine-readable JSON, workflow summaries, and release notes.

Uses Python 3.9+ standard library ONLY (zero third-party pip dependencies).
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bootstrap  # noqa: E402

SYNC_SCHEMA = "plain-analog-sync/1"
PRUNE_SCHEMA = "plain-analog-prune/1"
USER_AGENT = "plain-analog-tools-sync/0.1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
STABLE_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
ROLLING_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)-(\d{8})(?:\.(\d+))?$")
DATE_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
STABLE_PYPI_VER_RE = re.compile(r"^\d+(?:\.\d+)+$")
PV_ENGINE_TAG_RE = re.compile(r"^pv-engine-v(\d+\.\d+\.\d+)(?:-r([1-9]\d*))?$")
PV_ENGINE_URL_TAG_RE = re.compile(r"/releases/download/(pv-engine-v\d+\.\d+\.\d+(?:-r[1-9]\d*)?)/")

PY_TAGS = ("cp310", "cp311", "cp312", "cp313", "cp314")
ALL_PLATFORMS = (
    "windows-x86_64",
    "linux-x86_64",
    "linux-aarch64",
    "macos-arm64",
    "macos-x86_64",
)


class ChecksumMismatchError(RuntimeError):
    """Raised when an upstream asset digest contradicts its published SHA256SUMS."""


class HttpClient:
    """Minimal stdlib HTTP client supporting optional GitHub bearer token."""

    def __init__(self, gh_token: Optional[str] = None, timeout: int = 30) -> None:
        self.gh_token = gh_token if gh_token is not None else (
            os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        )
        self.timeout = timeout

    def _headers(self, url: str) -> Dict[str, str]:
        headers = {"User-Agent": USER_AGENT}
        if self.gh_token and "api.github.com" in url:
            headers["Authorization"] = f"Bearer {self.gh_token}"
            headers["Accept"] = "application/vnd.github+json"
        return headers

    def fetch_json(self, url: str) -> Any:
        req = urllib.request.Request(url, headers=self._headers(url))
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def fetch_text(self, url: str) -> str:
        req = urllib.request.Request(url, headers=self._headers(url))
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return resp.read().decode("utf-8")

    def stream_sha256_and_size(self, url: str) -> Tuple[str, int]:
        req = urllib.request.Request(url, headers=self._headers(url))
        h = hashlib.sha256()
        total = 0
        with urllib.request.urlopen(req, timeout=max(self.timeout, 120)) as resp:
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                h.update(chunk)
                total += len(chunk)
        return h.hexdigest(), total


def parse_version_tuple(version: str) -> Tuple[int, ...]:
    core = version.strip().split("-", 1)[0]
    parts = core.split(".")
    return tuple(int(p) for p in parts)


def parse_pv_engine_tag(tag: str) -> Optional[Tuple[str, int]]:
    """Parse immutable pv-engine tag `pv-engine-v<ver>(-r<N>)?` into (ver, revision)."""
    m = PV_ENGINE_TAG_RE.match(tag.strip())
    if not m:
        return None
    ver = m.group(1)
    rev = int(m.group(2)) if m.group(2) else 1
    return ver, rev


def extract_pinned_pv_engine_tag(spec: Dict[str, Any]) -> Tuple[str, int]:
    """Extract currently pinned pv-engine release tag and revision number from manifest."""
    candidates: List[str] = []
    cs_url = spec.get("engine_checksums_url")
    if isinstance(cs_url, str):
        candidates.append(cs_url)
    eng_arts = spec.get("engine_artifacts")
    if isinstance(eng_arts, dict):
        for art in eng_arts.values():
            if isinstance(art, dict) and isinstance(art.get("url"), str):
                candidates.append(art["url"])
    for url in candidates:
        m = PV_ENGINE_URL_TAG_RE.search(url)
        if m:
            tag = m.group(1)
            parsed = parse_pv_engine_tag(tag)
            if parsed:
                return tag, parsed[1]
    ver = str(spec.get("version") or "")
    return f"pv-engine-v{ver}", 1


def parse_sha256sums(text: str) -> Dict[str, str]:
    """Parse GNU sha256sum / BSD checksum text into {basename: lowercase_sha256}."""
    sums: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest = parts[0].strip().lower()
        if not SHA256_RE.match(digest):
            continue
        fname = parts[1].strip().lstrip("*")
        base = Path(fname.replace("\\", "/")).name
        sums[base] = digest
        sums[fname] = digest
    return sums


def archive_type_for_filename(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    if lower.endswith(".tgz"):
        return "tgz"
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".whl"):
        return "whl"
    if lower.endswith(".7z"):
        return "7z"
    return "raw"


def select_latest_github_release(
    releases: Sequence[Dict[str, Any]], tag_pattern: re.Pattern[str]
) -> Optional[Tuple[Dict[str, Any], str, Tuple[int, ...]]]:
    """Pick the highest non-draft, non-prerelease GitHub release matching tag_pattern."""
    best: Optional[Tuple[Dict[str, Any], str, Tuple[int, ...]]] = None
    for rel in releases:
        if not isinstance(rel, dict):
            continue
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        m = tag_pattern.match(tag)
        if not m:
            continue
        ver_str = m.group(1)
        ver_tuple = parse_version_tuple(ver_str)
        if best is None or ver_tuple > best[2]:
            best = (rel, ver_str, ver_tuple)
    return best


def index_release_assets(release: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    for asset in release.get("assets") or []:
        name = asset.get("name")
        if name:
            result[str(name)] = asset
    return result


def verify_asset_with_sums(
    component: str,
    asset: Dict[str, Any],
    sums_map: Dict[str, str],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Return (artifact_entry, defer_reason). Raises ChecksumMismatchError on digest mismatch."""
    filename = str(asset.get("name") or "")
    url = str(asset.get("browser_download_url") or "")
    size = asset.get("size")
    if not filename or not url.startswith("https://") or not isinstance(size, int) or size <= 0:
        return None, f"{component}: invalid asset metadata for {filename!r}"

    sha = sums_map.get(filename)
    if not sha or not SHA256_RE.match(sha):
        return None, f"{component}: checksum missing in SHA256SUMS for {filename}"

    gh_digest = asset.get("digest")
    if isinstance(gh_digest, str) and gh_digest.startswith("sha256:"):
        api_sha = gh_digest.split(":", 1)[1].strip().lower()
        if SHA256_RE.match(api_sha) and api_sha != sha:
            raise ChecksumMismatchError(
                f"{component}: SHA-256 mismatch for {filename}: "
                f"GitHub asset digest={api_sha}, SHA256SUMS={sha}"
            )

    return {
        "url": url,
        "filename": filename,
        "archive_type": archive_type_for_filename(filename),
        "size": size,
        "sha256": sha,
    }, None


def fetch_checksums_asset(
    component: str,
    assets_by_name: Dict[str, Dict[str, Any]],
    candidate_names: Sequence[str],
    http: HttpClient,
) -> Tuple[Optional[str], Optional[Dict[str, str]], Optional[str]]:
    for cname in candidate_names:
        asset = assets_by_name.get(cname)
        if asset and asset.get("browser_download_url"):
            url = str(asset["browser_download_url"])
            text = http.fetch_text(url)
            sums = parse_sha256sums(text)
            if not sums:
                return None, None, f"{component}: checksum asset {cname} parsed 0 entries"
            return url, sums, None
    return (
        None,
        None,
        f"{component}: missing checksum asset ({' or '.join(candidate_names)})",
    )


def get_existing_git_tags(repo_root: Path) -> List[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "tag", "-l", "v*"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    except Exception:
        pass
    return []


def compute_rolling_version(
    base_version: str,
    existing_tags: Sequence[str],
    today: Optional[str] = None,
    force_version: Optional[str] = None,
) -> Tuple[str, str]:
    """Compute dated rolling bundle version & Git tag without inflating base SemVer.

    Returns (bundle_version, release_tag), e.g. ('0.1.0-20261227', 'v0.1.0-20261227'),
    or ('0.1.0-20261227.2', 'v0.1.0-20261227.2') when same-day tag already exists.
    """
    tag_set = {t.strip() for t in existing_tags if t.strip()}
    if force_version:
        fv = force_version.strip().lstrip("v")
        if not re.match(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?$", fv):
            raise ValueError(f"--force-version must be SemVer (X.Y.Z or X.Y.Z-suffix), got {force_version!r}")
        tag = f"v{fv}"
        if tag in tag_set:
            raise ValueError(f"Requested --force-version {tag} already exists in Git tags")
        return fv, tag

    base_core = base_version.strip().split("-", 1)[0]
    if not STABLE_SEMVER_RE.match(base_core):
        raise ValueError(f"Cannot parse base SemVer from distribution.version={base_version!r}")

    date_iso = today or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    if not DATE_ISO_RE.match(date_iso):
        raise ValueError(f"Expected YYYY-MM-DD date string, got {date_iso!r}")
    date_compact = date_iso.replace("-", "")

    cand_ver = f"{base_core}-{date_compact}"
    cand_tag = f"v{cand_ver}"
    if cand_tag not in tag_set:
        return cand_ver, cand_tag

    seq = 2
    while True:
        cand_ver = f"{base_core}-{date_compact}.{seq}"
        cand_tag = f"v{cand_ver}"
        if cand_tag not in tag_set:
            return cand_ver, cand_tag
        seq += 1


def select_rolling_releases_to_prune(
    releases: Sequence[Dict[str, Any]],
    keep: int = 3,
    protect_tags: Sequence[str] = (),
) -> Dict[str, Any]:
    """Select older dated rolling releases to prune while preserving milestones and drafts.

    Matches ONLY dated rolling tags (`^vX.Y.Z-YYYYMMDD(.N)?$`). Milestone tags
    (`v0.1.0`, `v0.2.0`), permanent auxiliary runtime tags (`pv-engine-v*`,
    `ngspice-osdi-v*`, `snp2le-headless-v*`), drafts, and non-matching tags are
    NEVER deleted.
    """
    if keep < 1:
        raise ValueError(f"--keep must be >= 1, got {keep}")

    protected = {t.strip() for t in protect_tags if t and t.strip()}
    rolling_items: List[Tuple[Tuple[int, int, int, int, int, str], str]] = []
    preserved_non_rolling: List[str] = []

    for rel in releases:
        if not isinstance(rel, dict):
            continue
        tag = str(rel.get("tag_name") or rel.get("tagName") or "").strip()
        if not tag:
            continue
        if rel.get("draft"):
            preserved_non_rolling.append(tag)
            continue
        m = ROLLING_TAG_RE.match(tag)
        if not m:
            preserved_non_rolling.append(tag)
            continue
        major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
        date_int = int(m.group(4))
        seq_int = int(m.group(5)) if m.group(5) else 1
        pub_at = str(rel.get("published_at") or rel.get("publishedAt") or "")
        rolling_items.append(((date_int, seq_int, major, minor, patch, pub_at), tag))

    # Newest first by (date, sequence_number, base_semver, published_at)
    rolling_items.sort(key=lambda item: item[0], reverse=True)

    kept_rolling: List[str] = []
    delete_rolling: List[str] = []
    for idx, (_, tag) in enumerate(rolling_items):
        if idx < keep or tag in protected:
            kept_rolling.append(tag)
        else:
            delete_rolling.append(tag)

    return {
        "schema": PRUNE_SCHEMA,
        "keep": keep,
        "protected_tags": sorted(protected),
        "kept_rolling": kept_rolling,
        "delete_rolling": delete_rolling,
        "preserved_non_rolling": preserved_non_rolling,
    }


def prune_rolling_releases(
    repo: str,
    http: HttpClient,
    keep: int = 3,
    protect_tags: Sequence[str] = (),
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Fetch GitHub Releases for repo and delete older dated rolling releases beyond `keep`."""
    releases: List[Dict[str, Any]] = []
    for page in (1, 2, 3):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        batch = http.fetch_json(url)
        if not isinstance(batch, list) or not batch:
            break
        releases.extend(batch)
        if len(batch) < 100:
            break

    plan = select_rolling_releases_to_prune(releases, keep=keep, protect_tags=protect_tags)
    deleted: List[str] = []
    if not dry_run:
        for tag in plan["delete_rolling"]:
            subprocess.run(
                ["gh", "release", "delete", tag, "--repo", repo, "--yes", "--cleanup-tag"],
                check=True,
            )
            deleted.append(tag)

    return {
        **plan,
        "ok": True,
        "repo": repo,
        "dry_run": dry_run,
        "deleted": deleted,
    }


class SyncEngine:
    """Evaluates all tracked upstream releases and builds updated manifest + skills."""

    def __init__(self, http: HttpClient) -> None:
        self.http = http
        self._gh_releases_cache: Dict[str, List[Dict[str, Any]]] = {}

    def _get_gh_releases(self, repo: str) -> List[Dict[str, Any]]:
        if repo not in self._gh_releases_cache:
            url = f"https://api.github.com/repos/{repo}/releases?per_page=30"
            data = self.http.fetch_json(url)
            self._gh_releases_cache[repo] = data if isinstance(data, list) else []
        return self._gh_releases_cache[repo]

    def _sync_toa(
        self,
        manifest: Dict[str, Any],
        skills_index: Dict[str, Any],
        apply_changes: bool,
    ) -> Dict[str, Any]:
        spec = manifest["tools"]["toa"]
        pinned_tag = str(spec.get("release_tag") or "")
        pinned_ver = str(spec["version"])
        repo = str(spec["upstream_repo"])
        rels = self._get_gh_releases(repo)
        picked = select_latest_github_release(rels, re.compile(r"^v(\d+\.\d+\.\d+)$"))
        if not picked:
            return {"component": "toa", "pinned": pinned_tag, "latest": None, "status": "deferred", "note": "no stable release found"}
        rel, latest_ver, latest_tuple = picked
        latest_tag = str(rel["tag_name"])
        if latest_tuple <= parse_version_tuple(pinned_ver):
            return {"component": "toa", "pinned": pinned_tag, "latest": latest_tag, "status": "up-to-date"}

        assets = index_release_assets(rel)
        cs_url, sums, err = fetch_checksums_asset("toa", assets, ("SHA256SUMS", "SHA256SUMS.txt"), self.http)
        if err or not cs_url or not sums:
            return {"component": "toa", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": err}

        cli_expected = {
            "windows-x86_64": f"toa-{latest_tag}-x86_64-pc-windows-msvc.zip",
            "linux-x86_64": f"toa-{latest_tag}-x86_64-unknown-linux-musl.tar.gz",
            "linux-aarch64": f"toa-{latest_tag}-aarch64-unknown-linux-musl.tar.gz",
            "macos-arm64": f"toa-{latest_tag}-aarch64-apple-darwin.tar.gz",
            "macos-x86_64": f"toa-{latest_tag}-x86_64-apple-darwin.tar.gz",
        }
        skill_expected = {
            "windows-x86_64": "toa-skill-x86_64-pc-windows-msvc.zip",
            "linux-x86_64": "toa-skill-x86_64-unknown-linux-musl.zip",
            "linux-aarch64": "toa-skill-aarch64-unknown-linux-musl.zip",
            "macos-arm64": "toa-skill-aarch64-apple-darwin.zip",
            "macos-x86_64": "toa-skill-x86_64-apple-darwin.zip",
        }
        new_cli: Dict[str, Any] = {}
        new_skill_arts: Dict[str, Any] = {}
        for plat, fname in cli_expected.items():
            asset = assets.get(fname)
            if not asset:
                return {"component": "toa", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": f"missing CLI asset {fname}"}
            entry, verr = verify_asset_with_sums("toa", asset, sums)
            if verr or not entry:
                return {"component": "toa", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
            new_cli[plat] = entry

        for plat, fname in skill_expected.items():
            asset = assets.get(fname)
            if not asset:
                return {"component": "toa", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": f"missing skill asset {fname}"}
            entry, verr = verify_asset_with_sums("toa", asset, sums)
            if verr or not entry:
                return {"component": "toa", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
            new_skill_arts[plat] = entry

        if apply_changes:
            src_url = f"https://github.com/{repo}/archive/refs/tags/{latest_tag}.tar.gz"
            src_sha, src_size = self.http.stream_sha256_and_size(src_url)
            spec["version"] = latest_ver
            spec["release_tag"] = latest_tag
            spec["checksums_url"] = cs_url
            spec["artifacts"] = new_cli
            spec["skill_artifacts"] = new_skill_arts

            sk = skills_index["skills"]["toa"]
            sk["tool_version"] = latest_ver
            sk["release_tag"] = latest_tag
            sk["source_archive"] = {
                "url": src_url,
                "filename": f"toa-{latest_tag}-src.tar.gz",
                "archive_type": "tar.gz",
                "size": src_size,
                "sha256": src_sha,
                "extract_subdir": f"toa-{latest_ver}/skills/toa",
            }
            sk["release_archives"] = {
                plat: {
                    "url": item["url"],
                    "filename": item["filename"],
                    "sha256": item["sha256"],
                }
                for plat, item in new_skill_arts.items()
            }

        return {
            "component": "toa",
            "pinned": pinned_tag,
            "latest": latest_tag,
            "status": "updated" if apply_changes else "update-available",
            "release_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
        }

    def _sync_core_rust_cli(
        self,
        tool_id: str,
        repo_name_prefix: str,
        manifest: Dict[str, Any],
        skills_index: Dict[str, Any],
        apply_changes: bool,
    ) -> Dict[str, Any]:
        spec = manifest["tools"][tool_id]
        pinned_tag = str(spec.get("release_tag") or "")
        pinned_ver = str(spec["version"])
        repo = str(spec["upstream_repo"])
        rels = self._get_gh_releases(repo)
        picked = select_latest_github_release(rels, re.compile(r"^core-v(\d+\.\d+\.\d+)$"))
        if not picked:
            return {"component": tool_id, "pinned": pinned_tag, "latest": None, "status": "deferred", "note": "no stable core-v release found"}
        rel, latest_ver, latest_tuple = picked
        latest_tag = str(rel["tag_name"])
        if latest_tuple <= parse_version_tuple(pinned_ver):
            return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "up-to-date"}

        assets = index_release_assets(rel)
        cs_url, sums, err = fetch_checksums_asset(tool_id, assets, ("SHA256SUMS.txt", "SHA256SUMS"), self.http)
        if err or not cs_url or not sums:
            return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": err}

        required_map = {
            "windows-x86_64": f"{tool_id}-x86_64-pc-windows-msvc.zip",
            "linux-x86_64": f"{tool_id}-x86_64-unknown-linux-musl.tar.gz",
            "macos-arm64": f"{tool_id}-aarch64-apple-darwin.tar.gz",
            "macos-x86_64": f"{tool_id}-x86_64-apple-darwin.tar.gz",
        }
        optional_arm64 = f"{tool_id}-aarch64-unknown-linux-musl.tar.gz"

        new_arts: Dict[str, Any] = {}
        for plat in ALL_PLATFORMS:
            if plat == "linux-aarch64":
                asset = assets.get(optional_arm64)
                if asset:
                    entry, verr = verify_asset_with_sums(tool_id, asset, sums)
                    if verr or not entry:
                        return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
                    new_arts[plat] = entry
                continue
            fname = required_map[plat]
            asset = assets.get(fname)
            if not asset:
                return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": f"missing asset {fname}"}
            entry, verr = verify_asset_with_sums(tool_id, asset, sums)
            if verr or not entry:
                return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
            new_arts[plat] = entry

        if apply_changes:
            src_url = f"https://github.com/{repo}/archive/refs/tags/{latest_tag}.tar.gz"
            src_sha, src_size = self.http.stream_sha256_and_size(src_url)
            spec["version"] = latest_ver
            spec["release_tag"] = latest_tag
            spec["checksums_url"] = cs_url
            spec["artifacts"] = new_arts
            if "linux-aarch64" in new_arts:
                spec["notes"] = (
                    f"Upstream {latest_tag} publishes prebuilt binaries across all 5 platforms "
                    "(windows-x86_64, linux-x86_64, linux-aarch64, macos-arm64, and macos-x86_64)."
                )
            else:
                spec["notes"] = (
                    f"Upstream {latest_tag} publishes prebuilt binaries for windows-x86_64, linux-x86_64, "
                    f"macos-arm64, and macos-x86_64. On linux-aarch64, supply a locally built binary via "
                    f"--local-bin {tool_id}=/path/to/{tool_id}."
                )

            sk = skills_index["skills"][tool_id]
            sk["tool_version"] = latest_ver
            sk["release_tag"] = latest_tag
            sk["source_archive"] = {
                "url": src_url,
                "filename": f"{tool_id}-{latest_tag}-src.tar.gz",
                "archive_type": "tar.gz",
                "size": src_size,
                "sha256": src_sha,
                "extract_subdir": f"{repo_name_prefix}-{latest_tag}/skills/{tool_id}",
            }

        return {
            "component": tool_id,
            "pinned": pinned_tag,
            "latest": latest_tag,
            "status": "updated" if apply_changes else "update-available",
            "release_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
        }

    def _sync_viewer(
        self,
        tool_id: str,
        filename_templates: Dict[str, str],
        optional_arm64_template: str,
        manifest: Dict[str, Any],
        apply_changes: bool,
    ) -> Dict[str, Any]:
        spec = manifest["tools"][tool_id]
        pinned_tag = str(spec.get("release_tag") or "")
        pinned_ver = str(spec["version"])
        repo = str(spec["upstream_repo"])
        rels = self._get_gh_releases(repo)
        picked = select_latest_github_release(rels, re.compile(r"^viewer-v(\d+\.\d+\.\d+)$"))
        if not picked:
            return {"component": tool_id, "pinned": pinned_tag, "latest": None, "status": "deferred", "note": "no stable viewer-v release found"}
        rel, latest_ver, latest_tuple = picked
        latest_tag = str(rel["tag_name"])
        if latest_tuple <= parse_version_tuple(pinned_ver):
            return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "up-to-date"}

        assets = index_release_assets(rel)
        cs_url, sums, err = fetch_checksums_asset(tool_id, assets, ("SHA256SUMS.txt", "SHA256SUMS"), self.http)
        if err or not cs_url or not sums:
            return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": err}

        new_arts: Dict[str, Any] = {}
        for plat in ALL_PLATFORMS:
            if plat == "linux-aarch64":
                arm_name = optional_arm64_template.format(ver=latest_ver)
                asset = assets.get(arm_name)
                if asset:
                    entry, verr = verify_asset_with_sums(tool_id, asset, sums)
                    if verr or not entry:
                        return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
                    new_arts[plat] = entry
                continue
            fname = filename_templates[plat].format(ver=latest_ver)
            asset = assets.get(fname)
            if not asset:
                return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": f"missing viewer asset {fname}"}
            entry, verr = verify_asset_with_sums(tool_id, asset, sums)
            if verr or not entry:
                return {"component": tool_id, "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
            new_arts[plat] = entry

        if apply_changes:
            spec["version"] = latest_ver
            spec["release_tag"] = latest_tag
            spec["checksums_url"] = cs_url
            spec["artifacts"] = new_arts

        return {
            "component": tool_id,
            "pinned": pinned_tag,
            "latest": latest_tag,
            "status": "updated" if apply_changes else "update-available",
            "release_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
        }

    def _sync_seancer(
        self,
        manifest: Dict[str, Any],
        skills_index: Dict[str, Any],
        apply_changes: bool,
    ) -> Dict[str, Any]:
        spec = manifest["tools"]["seancer"]
        pinned_tag = str(spec.get("release_tag") or "")
        pinned_ver = str(spec["version"])
        repo = str(spec["upstream_repo"])
        rels = self._get_gh_releases(repo)
        picked = select_latest_github_release(rels, re.compile(r"^client/v(\d+\.\d+\.\d+)$"))
        if not picked:
            return {"component": "seancer", "pinned": pinned_tag, "latest": None, "status": "deferred", "note": "no stable client/v release found"}
        rel, latest_ver, latest_tuple = picked
        latest_tag = str(rel["tag_name"])
        if latest_tuple <= parse_version_tuple(pinned_ver):
            return {"component": "seancer", "pinned": pinned_tag, "latest": latest_tag, "status": "up-to-date"}

        assets = index_release_assets(rel)
        cs_url, sums, err = fetch_checksums_asset("seancer", assets, ("SHA256SUMS.txt", "SHA256SUMS"), self.http)
        if err or not cs_url or not sums:
            return {"component": "seancer", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": err}

        expected = {
            "windows-x86_64": f"seancer-v{latest_ver}-windows-amd64.zip",
            "linux-x86_64": f"seancer-v{latest_ver}-linux-amd64.tar.gz",
            "linux-aarch64": f"seancer-v{latest_ver}-linux-arm64.tar.gz",
            "macos-arm64": f"seancer-v{latest_ver}-darwin-arm64.tar.gz",
            "macos-x86_64": f"seancer-v{latest_ver}-darwin-amd64.tar.gz",
        }
        new_arts: Dict[str, Any] = {}
        for plat, fname in expected.items():
            asset = assets.get(fname)
            if not asset:
                return {"component": "seancer", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": f"missing asset {fname}"}
            entry, verr = verify_asset_with_sums("seancer", asset, sums)
            if verr or not entry:
                return {"component": "seancer", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
            new_arts[plat] = entry

        skill_fname = f"seancer-client-skill-v{latest_ver}.tar.gz"
        skill_asset = assets.get(skill_fname)
        if not skill_asset:
            return {"component": "seancer", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": f"missing skill asset {skill_fname}"}
        skill_entry, sverr = verify_asset_with_sums("seancer", skill_asset, sums)
        if sverr or not skill_entry:
            return {"component": "seancer", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": sverr}

        if apply_changes:
            spec["version"] = latest_ver
            spec["release_tag"] = latest_tag
            spec["checksums_url"] = cs_url
            spec["artifacts"] = new_arts

            sk = skills_index["skills"]["seancer"]
            sk["tool_version"] = latest_ver
            sk["release_tag"] = latest_tag
            sk["source_archive"] = {
                **skill_entry,
                "extract_subdir": f"seancer-client-skill-v{latest_ver}/seancer-client",
            }

        return {
            "component": "seancer",
            "pinned": pinned_tag,
            "latest": latest_tag,
            "status": "updated" if apply_changes else "update-available",
            "release_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
        }

    def _sync_pa_verify(
        self,
        manifest: Dict[str, Any],
        apply_changes: bool,
    ) -> Dict[str, Any]:
        spec = manifest["tools"]["pa-verify"]
        pinned_ver = str(spec["version"])
        pinned_tuple = parse_version_tuple(pinned_ver)
        tools_repo = "plain-analog/tools"
        repo_url = str((manifest.get("distribution") or {}).get("repository") or "")
        m_repo = re.match(r"^https://github\.com/([^/]+/[^/]+)/?$", repo_url)
        if m_repo:
            tools_repo = m_repo.group(1)

        pypi = self.http.fetch_json("https://pypi.org/pypi/klayout/json")
        releases = pypi.get("releases") or {}
        stable_candidates: List[Tuple[Tuple[int, ...], str]] = []
        for ver_str, files in releases.items():
            if not STABLE_PYPI_VER_RE.match(str(ver_str)):
                continue
            if not isinstance(files, list) or not files:
                continue
            stable_candidates.append((parse_version_tuple(str(ver_str)), str(ver_str)))

        if not stable_candidates:
            return {"component": "pa-verify", "pinned": pinned_ver, "latest": None, "status": "deferred", "note": "no stable PyPI klayout releases found"}

        stable_candidates.sort(key=lambda x: x[0], reverse=True)
        latest_tuple, latest_ver = stable_candidates[0]

        existing_eng = spec.get("engine_artifacts") if isinstance(spec.get("engine_artifacts"), dict) else {}
        needs_engine_backfill = not all(p in existing_eng for p in ALL_PLATFORMS)
        is_version_bump = latest_tuple > pinned_tuple
        pinned_eng_tag, pinned_eng_rev = extract_pinned_pv_engine_tag(spec)

        target_ver = latest_ver if is_version_bump else pinned_ver

        # Inspect published immutable pv-engine-v<target_ver>(-r<N>)? releases on tools_repo
        tools_rels = self._get_gh_releases(tools_repo)
        matching_eng_rels: List[Tuple[int, str, Dict[str, Any]]] = []
        for r in tools_rels:
            if not isinstance(r, dict) or r.get("draft") or r.get("prerelease"):
                continue
            rtag = str(r.get("tag_name") or "")
            parsed = parse_pv_engine_tag(rtag)
            if parsed and parsed[0] == target_ver:
                matching_eng_rels.append((parsed[1], rtag, r))
        matching_eng_rels.sort(key=lambda item: item[0], reverse=True)

        has_engine_rev_bump = (
            not is_version_bump
            and bool(matching_eng_rels)
            and matching_eng_rels[0][0] > pinned_eng_rev
        )

        if not is_version_bump and not needs_engine_backfill and not has_engine_rev_bump:
            return {"component": "pa-verify", "pinned": pinned_ver, "latest": latest_ver, "status": "up-to-date"}

        # 1. Verify PyPI wheels for target_ver when bumping version
        new_wheels: Optional[Dict[str, Dict[str, Any]]] = None
        if is_version_bump:
            files = [
                f for f in releases[target_ver]
                if isinstance(f, dict) and f.get("packagetype") == "bdist_wheel" and not f.get("yanked")
            ]

            plat_patterns = {
                "windows-x86_64": lambda cp: re.compile(rf"^klayout-{re.escape(target_ver)}-{cp}-{cp}-win_amd64\.whl$"),
                "linux-x86_64": lambda cp: re.compile(rf"^klayout-{re.escape(target_ver)}-{cp}-{cp}-manylinux.*x86_64\.whl$"),
                "linux-aarch64": lambda cp: re.compile(rf"^klayout-{re.escape(target_ver)}-{cp}-{cp}-manylinux.*aarch64\.whl$"),
                "macos-arm64": lambda cp: re.compile(rf"^klayout-{re.escape(target_ver)}-{cp}-{cp}-macosx_.*_arm64\.whl$"),
                "macos-x86_64": lambda cp: re.compile(rf"^klayout-{re.escape(target_ver)}-{cp}-{cp}-macosx_.*_x86_64\.whl$"),
            }

            wheels_map: Dict[str, Dict[str, Any]] = {}
            missing: List[str] = []
            for plat in ALL_PLATFORMS:
                wheels_map[plat] = {}
                for cp in PY_TAGS:
                    pat = plat_patterns[plat](cp)
                    matched = [f for f in files if pat.match(str(f.get("filename") or ""))]
                    if not matched:
                        missing.append(f"{plat}/{cp}")
                        continue
                    chosen = sorted(matched, key=lambda x: str(x["filename"]))[-1]
                    sha = str((chosen.get("digests") or {}).get("sha256") or "").lower()
                    size = chosen.get("size")
                    url = str(chosen.get("url") or "")
                    if not SHA256_RE.match(sha) or not isinstance(size, int) or size <= 0 or not url.startswith("https://"):
                        missing.append(f"{plat}/{cp}(invalid-meta)")
                        continue
                    wheels_map[plat][cp] = {
                        "url": url,
                        "filename": str(chosen["filename"]),
                        "archive_type": "whl",
                        "size": size,
                        "sha256": sha,
                    }

            if missing:
                return {
                    "component": "pa-verify",
                    "pinned": pinned_ver,
                    "latest": target_ver,
                    "status": "deferred",
                    "note": f"incomplete klayout=={target_ver} PyPI wheels (missing: {', '.join(missing[:6])})",
                }
            new_wheels = wheels_map

        # 2. Verify matching headless pv-engine-v<target_ver>(-r<N>)? release assets across all 5 OS platforms
        if not matching_eng_rels:
            if not is_version_bump:
                return {"component": "pa-verify", "pinned": pinned_ver, "latest": pinned_ver, "status": "up-to-date"}
            return {
                "component": "pa-verify",
                "pinned": pinned_ver,
                "latest": target_ver,
                "status": "deferred",
                "note": f"waiting for pv-engine-v{target_ver} release on {tools_repo} (PyPI klayout=={target_ver} is ready)",
            }

        _, engine_tag, eng_rel = matching_eng_rels[0]
        pinned_label = pinned_eng_tag if has_engine_rev_bump else pinned_ver
        latest_label = engine_tag if has_engine_rev_bump else target_ver

        eng_assets = index_release_assets(eng_rel)
        eng_cs_url, eng_sums, eng_err = fetch_checksums_asset(
            f"pa-verify({engine_tag})", eng_assets, ("SHA256SUMS", "SHA256SUMS.txt"), self.http
        )
        if eng_err or not eng_cs_url or not eng_sums:
            if not is_version_bump and not has_engine_rev_bump:
                return {"component": "pa-verify", "pinned": pinned_ver, "latest": pinned_ver, "status": "up-to-date"}
            return {
                "component": "pa-verify",
                "pinned": pinned_label,
                "latest": latest_label,
                "status": "deferred",
                "note": eng_err or f"missing SHA256SUMS in {engine_tag}",
            }

        new_engine_arts: Dict[str, Any] = {}
        missing_eng: List[str] = []
        for plat in ALL_PLATFORMS:
            ext = "zip" if plat.startswith("windows-") else "tar.gz"
            fname = f"{engine_tag}-{plat}.{ext}"
            asset = eng_assets.get(fname)
            if not asset:
                # Backward fallback for revision releases whose archive omitted -rN suffix
                legacy_fname = f"pv-engine-v{target_ver}-{plat}.{ext}"
                asset = eng_assets.get(legacy_fname)
            if not asset:
                missing_eng.append(plat)
                continue
            entry, verr = verify_asset_with_sums(f"pa-verify.engine.{plat}", asset, eng_sums)
            if verr or not entry:
                return {
                    "component": "pa-verify",
                    "pinned": pinned_label,
                    "latest": latest_label,
                    "status": "deferred",
                    "note": verr,
                }
            new_engine_arts[plat] = entry

        if missing_eng:
            if not is_version_bump and not has_engine_rev_bump:
                return {"component": "pa-verify", "pinned": pinned_ver, "latest": pinned_ver, "status": "up-to-date"}
            return {
                "component": "pa-verify",
                "pinned": pinned_label,
                "latest": latest_label,
                "status": "deferred",
                "note": f"incomplete {engine_tag} release assets (missing: {', '.join(missing_eng)})",
            }

        if apply_changes:
            if is_version_bump or not isinstance(spec.get("source"), dict):
                klayout_repo = str(spec.get("upstream_repo") or "KLayout/klayout")
                src_url = f"https://github.com/{klayout_repo}/archive/refs/tags/v{target_ver}.tar.gz"
                src_sha, src_size = self.http.stream_sha256_and_size(src_url)
                spec["source"] = {
                    "url": src_url,
                    "filename": f"klayout-v{target_ver}.tar.gz",
                    "archive_type": "tar.gz",
                    "size": src_size,
                    "sha256": src_sha,
                }
            spec["version"] = target_ver
            spec["release_tag"] = f"v{target_ver}"
            if new_wheels is not None:
                spec["python_wheels"] = new_wheels
            spec["engine_checksums_url"] = eng_cs_url
            spec["engine_artifacts"] = new_engine_arts
            if isinstance(spec.get("notes"), str):
                notes = re.sub(r"klayout==[0-9]+(?:\.[0-9]+)+", f"klayout=={target_ver}", spec["notes"])
                notes = re.sub(r"pv-engine-v[0-9]+(?:\.[0-9]+)+(?:-r[1-9]\d*)?", engine_tag, notes)
                spec["notes"] = notes

        return {
            "component": "pa-verify",
            "pinned": pinned_label,
            "latest": latest_label,
            "status": "updated" if apply_changes else "update-available",
            "release_url": f"https://github.com/{tools_repo}/releases/tag/{engine_tag}",
        }

    def _sync_pdks(
        self,
        manifest: Dict[str, Any],
        apply_changes: bool,
    ) -> Dict[str, Any]:
        pdks = manifest["pdks"]
        ref_spec = pdks["mock180"]
        pinned_tag = str(ref_spec.get("release_tag") or "")
        pinned_ver = str(ref_spec["version"])
        repo = str(ref_spec.get("upstream_repo") or "plain-analog/pdks")
        rels = self._get_gh_releases(repo)
        picked = select_latest_github_release(rels, re.compile(r"^v(\d+\.\d+\.\d+)$"))
        if not picked:
            return {"component": "pdks", "pinned": pinned_tag, "latest": None, "status": "deferred", "note": "no stable release found"}
        rel, latest_ver, latest_tuple = picked
        latest_tag = str(rel["tag_name"])
        if latest_tuple <= parse_version_tuple(pinned_ver):
            return {"component": "pdks", "pinned": pinned_tag, "latest": latest_tag, "status": "up-to-date"}

        assets = index_release_assets(rel)
        _, sums, err = fetch_checksums_asset("pdks", assets, ("SHA256SUMS", "SHA256SUMS.txt"), self.http)
        if err or not sums:
            return {"component": "pdks", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": err}

        new_pdk_arts: Dict[str, Any] = {}
        new_pdk_kinds: Dict[str, str] = {}
        for pid, pspec in pdks.items():
            complete_fname = f"{pid}-{latest_ver}-complete.tar.gz"
            adapter_fname = f"{pid}-{latest_ver}-adapter.tar.gz"
            if complete_fname in assets:
                kind = "complete"
                asset = assets[complete_fname]
            elif adapter_fname in assets:
                kind = "adapter"
                asset = assets[adapter_fname]
            else:
                return {
                    "component": "pdks",
                    "pinned": pinned_tag,
                    "latest": latest_tag,
                    "status": "deferred",
                    "note": f"missing PDK archive {complete_fname} (or {adapter_fname})",
                }
            entry, verr = verify_asset_with_sums(f"pdks.{pid}", asset, sums)
            if verr or not entry:
                return {"component": "pdks", "pinned": pinned_tag, "latest": latest_tag, "status": "deferred", "note": verr}
            new_pdk_arts[pid] = entry
            new_pdk_kinds[pid] = kind

        if apply_changes:
            for pid, pspec in pdks.items():
                pspec["status"] = "available"
                pspec["version"] = latest_ver
                pspec["release_tag"] = latest_tag
                pspec["artifact"] = new_pdk_arts[pid]
                if new_pdk_kinds.get(pid) == "complete":
                    if isinstance(pspec.get("name"), str) and "Adapter Pack" in pspec["name"]:
                        pspec["name"] = pspec["name"].replace("Adapter Pack", "Complete Pack")
                    if isinstance(pspec.get("notes"), str):
                        notes = pspec["notes"].replace("adapter pack", "complete pack")
                        notes = notes.replace(
                            "Upstream SPICE models declared in upstream.json.",
                            "Pre-bundled with SHA-256-verified Apache-2.0 SPICE models for offline ngspice simulation.",
                        )
                        pspec["notes"] = notes

        return {
            "component": "pdks",
            "pinned": pinned_tag,
            "latest": latest_tag,
            "status": "updated" if apply_changes else "update-available",
            "release_url": f"https://github.com/{repo}/releases/tag/{latest_tag}",
        }

    def run(
        self,
        manifest: Dict[str, Any],
        skills_index: Dict[str, Any],
        existing_tags: Sequence[str],
        apply_changes: bool = False,
        force_bump: bool = False,
        force_version: Optional[str] = None,
        today: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        new_manifest = copy.deepcopy(manifest)
        new_skills = copy.deepcopy(skills_index)

        toa_viewer_tpls = {
            "windows-x86_64": "TOA-Viewer-{ver}-windows-x64.exe",
            "linux-x86_64": "TOA-Viewer-{ver}-linux-x86_64.AppImage",
            "macos-arm64": "TOA-Viewer-{ver}-macos-arm64.dmg",
            "macos-x86_64": "TOA-Viewer-{ver}-macos-x86_64.dmg",
        }
        rnl_viewer_tpls = {
            "windows-x86_64": "RNL-Viewer-{ver}-with-packages-windows-x64.zip",
            "linux-x86_64": "RNL-Viewer-{ver}-with-packages-linux-x86_64.AppImage",
            "macos-arm64": "RNL-Viewer-{ver}-with-packages-macos-arm64.dmg",
            "macos-x86_64": "RNL-Viewer-{ver}-with-packages-macos-x86_64.dmg",
        }
        laylark_viewer_tpls = {
            "windows-x86_64": "Laylark-Viewer-{ver}-windows-x64.exe",
            "linux-x86_64": "Laylark-Viewer-{ver}-linux-x86_64.AppImage",
            "macos-arm64": "Laylark-Viewer-{ver}-macos-arm64.dmg",
            "macos-x86_64": "Laylark-Viewer-{ver}-macos-x86_64.dmg",
        }

        checks = [
            self._sync_toa(new_manifest, new_skills, apply_changes),
            self._sync_viewer("toa-viewer", toa_viewer_tpls, "TOA-Viewer-{ver}-linux-aarch64.AppImage", new_manifest, apply_changes),
            self._sync_core_rust_cli("rnl", "rnl", new_manifest, new_skills, apply_changes),
            self._sync_viewer("rnl-viewer", rnl_viewer_tpls, "RNL-Viewer-{ver}-with-packages-linux-aarch64.AppImage", new_manifest, apply_changes),
            self._sync_core_rust_cli("laylark", "laylark", new_manifest, new_skills, apply_changes),
            self._sync_viewer("laylark-viewer", laylark_viewer_tpls, "Laylark-Viewer-{ver}-linux-aarch64.AppImage", new_manifest, apply_changes),
            self._sync_seancer(new_manifest, new_skills, apply_changes),
            self._sync_pa_verify(new_manifest, apply_changes),
            self._sync_pdks(new_manifest, apply_changes),
            {
                "component": "ngspice",
                "pinned": str(new_manifest["tools"]["ngspice"]["version"]),
                "latest": str(new_manifest["tools"]["ngspice"]["version"]),
                "status": "pinned-manual",
                "note": "Read-only audit: major SourceForge ngspice upgrades are reviewed manually.",
            },
        ]

        updates = [c for c in checks if c["status"] in ("updated", "update-available")]
        deferred = [c for c in checks if c["status"] == "deferred"]
        has_updates = len(updates) > 0
        should_release = bool(has_updates or force_bump or force_version)

        date_str = today or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        base_ver = str(new_manifest["distribution"]["version"]).strip().split("-", 1)[0]
        next_ver, next_tag = compute_rolling_version(
            base_ver, existing_tags, today=date_str, force_version=force_version
        )

        if apply_changes and should_release:
            # Scheme A: keep base SemVer unchanged; record build_date & dated release_tag
            new_manifest["distribution"]["version"] = base_ver
            new_manifest["distribution"]["updated_at"] = date_str
            new_manifest["distribution"]["build_date"] = date_str
            new_manifest["distribution"]["release_tag"] = next_tag
            new_skills["distribution_version"] = base_ver
            new_skills["updated_at"] = date_str
            if "plain-analog" in new_skills.get("skills", {}):
                new_skills["skills"]["plain-analog"]["tool_version"] = base_ver
                new_skills["skills"]["plain-analog"]["release_tag"] = next_tag

        report = {
            "schema": SYNC_SCHEMA,
            "ok": True,
            "has_updates": has_updates,
            "should_release": should_release,
            "force_bump": bool(force_bump or force_version),
            "base_version": base_ver,
            "current_version": base_ver,
            "build_date": date_str,
            "next_version": next_ver,
            "next_tag": next_tag,
            "updates": updates,
            "deferred": deferred,
            "components": checks,
        }
        return report, new_manifest, new_skills


def render_summary_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "## PlainAnalog Upstream Release Sync Summary",
        "",
        f"- **Base SemVer**: `{report['base_version']}`",
        f"- **Candidate Rolling Tag**: `{report['next_tag']}` (`{report['next_version']}`)",
        f"- **Has Upstream Updates**: `{str(report['has_updates']).lower()}`",
        f"- **Should Release**: `{str(report['should_release']).lower()}`",
    ]
    if report["should_release"]:
        lines.append(f"- **Action**: Staging dated rolling release `{report['next_tag']}`.")
    else:
        lines.append("- **Action**: All tracked upstreams are up to date — skipping rebuild and release.")

    lines.extend([
        "",
        "| Component | Pinned | Latest Upstream | Status | Notes |",
        "|---|---|---|---|---|",
    ])
    for c in report["components"]:
        note = c.get("note") or ""
        latest = c.get("latest") or "—"
        lines.append(f"| `{c['component']}` | `{c['pinned']}` | `{latest}` | **{c['status']}** | {note} |")
    lines.append("")
    return "\n".join(lines)


def render_release_notes_markdown(report: Dict[str, Any], repo_slug: str = "plain-analog/tools") -> str:
    ver = report["next_version"]
    tag = report["next_tag"]
    lines = [
        f"# PlainAnalog Tools {tag}",
        "",
    ]
    if report["updates"]:
        lines.extend([
            "## Upstream Component Updates",
            "",
            "| Component | Previous | Updated | Upstream Release |",
            "|---|---|---|---|",
        ])
        for u in report["updates"]:
            rurl = u.get("release_url")
            link = f"[{u['latest']}]({rurl})" if rurl else f"`{u['latest']}`"
            lines.append(f"| `{u['component']}` | `{u['pinned']}` | `{u['latest']}` | {link} |")
        lines.append("")
    else:
        lines.extend([
            "Manual rebuild/re-release using the currently pinned upstream versions.",
            "",
        ])

    if report["deferred"]:
        lines.extend([
            "## Deferred Upstream Releases",
            "",
        ])
        for d in report["deferred"]:
            lines.append(f"- `{d['component']}` (`{d.get('latest') or 'unknown'}`): {d.get('note')}")
        lines.append("")

    lines.extend([
        "## Offline Bundle Tiers",
        "",
        "| Tier | Filename Pattern | Contents |",
        "|---|---|---|",
        f"| **Lite** | `plainanalog-tools-{ver}-lite.zip` | Scripts, `manifest.json`, and `skills/index.json` only (downloads selected toolboxes online with SHA-256 verification). |",
        f"| **Core Offline** | `plainanalog-tools-{ver}-<platform>-core.{{zip,tar.gz}}` | Self-contained headless offline bundle (`plain-core`, `open-sim` + 4 OSDI plugins, `open-pv`, `remote-eda`, all 5 skills, all 9 open PDKs incl. `sky130A`, `gf180mcuD`, `ihp_sg13g2`; zero desktop viewers). |",
        f"| **Full Offline** | `plainanalog-tools-{ver}-<platform>-full.{{zip,tar.gz}}` | Core Offline bundle plus platform desktop viewers (`toa-viewer`, `rnl-viewer`, `laylark-viewer`); omitted on `linux-aarch64` while upstream viewers are unavailable. |",
        "",
        "## Cryptographic Verification",
        "",
        "Every release publishes `SHA256SUMS`, a keyless Sigstore Cosign bundle (`SHA256SUMS.sigstore.json`), and GitHub SLSA Build Provenance Attestations.",
        "",
        "```bash",
        "# 1. Verify archive SHA-256 digest",
        f"sha256sum -c --ignore-missing SHA256SUMS",
        "",
        "# 2. Verify keyless Sigstore signature on SHA256SUMS (requires cosign)",
        "cosign verify-blob \\",
        "  --bundle SHA256SUMS.sigstore.json \\",
        f"  --certificate-identity-regexp '^https://github\\.com/{repo_slug}/\\.github/workflows/(release-bundle|rolling-release)\\.yml@' \\",
        "  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \\",
        "  SHA256SUMS",
        "",
        "# 3. Verify GitHub SLSA Build Provenance Attestation (requires gh CLI)",
        f"gh attestation verify plainanalog-tools-{ver}-<platform>-core.tar.gz --repo {repo_slug}",
        "```",
        "",
    ])
    return "\n".join(lines)


def write_synced_files(
    dest_root: Path,
    manifest: Dict[str, Any],
    skills_index: Dict[str, Any],
) -> None:
    dest_root.mkdir(parents=True, exist_ok=True)
    bootstrap._write_text(dest_root / "manifest.json", json.dumps(manifest, indent=2) + "\n")
    skills_dir = dest_root / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    bootstrap._write_text(skills_dir / "index.json", json.dumps(skills_index, indent=2) + "\n")
    compat_md = bootstrap.render_compatibility_markdown(manifest)
    bootstrap._write_text(dest_root / "COMPATIBILITY.md", compat_md)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sync_upstream.py",
        description="Check and sync tracked PlainAnalog upstream releases into manifest.json, skills/index.json, and COMPATIBILITY.md.",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Read-only audit (default; writes no manifest files)")
    mode.add_argument("--apply", action="store_true", help="Write updated manifest.json, skills/index.json, and COMPATIBILITY.md when updates exist")
    mode.add_argument("--prune-rolling", action="store_true", help="Prune older dated rolling GitHub Releases beyond --keep (never deletes milestones)")
    p.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Path to plain-analog/tools repository root")
    p.add_argument("--out-dir", type=Path, help="Stage updated files into DIR instead of modifying repo in-place")
    p.add_argument("--force-bump", action="store_true", help="Stage a dated rolling release even when no upstream version changed")
    p.add_argument("--force-version", help="Explicit release version override (X.Y.Z or X.Y.Z-YYYYMMDD)")
    p.add_argument("--summary-md", type=Path, help="Write Markdown audit summary to PATH")
    p.add_argument("--release-notes-md", type=Path, help="Write Markdown release notes to PATH")
    p.add_argument("--keep", type=int, default=3, help="Number of newest dated rolling releases to keep with --prune-rolling (default: 3)")
    p.add_argument("--repo", default="plain-analog/tools", help="GitHub owner/repo for --prune-rolling (default: plain-analog/tools)")
    p.add_argument("--protect-tag", action="append", default=[], help="Tag(s) to never prune during --prune-rolling (repeatable)")
    p.add_argument("--dry-run", action="store_true", help="Preview --prune-rolling deletions without deleting releases")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON on stdout")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.prune_rolling:
        prune_res = prune_rolling_releases(
            repo=args.repo,
            http=HttpClient(),
            keep=args.keep,
            protect_tags=args.protect_tag,
            dry_run=bool(args.dry_run),
        )
        if args.as_json:
            print(json.dumps(prune_res, indent=2))
        else:
            print(
                f"Prune rolling ({prune_res['repo']}, keep={prune_res['keep']}, dry_run={prune_res['dry_run']}): "
                f"kept={len(prune_res['kept_rolling'])}, delete={len(prune_res['delete_rolling'])}, "
                f"preserved_non_rolling={len(prune_res['preserved_non_rolling'])}"
            )
        return 0

    repo_root = args.repo_root.expanduser().resolve()
    manifest_path = repo_root / "manifest.json"
    skills_path = repo_root / "skills" / "index.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    skills_index = json.loads(skills_path.read_text(encoding="utf-8"))
    existing_tags = get_existing_git_tags(repo_root)

    engine = SyncEngine(HttpClient())
    report, new_manifest, new_skills = engine.run(
        manifest=manifest,
        skills_index=skills_index,
        existing_tags=existing_tags,
        apply_changes=bool(args.apply),
        force_bump=bool(args.force_bump),
        force_version=args.force_version,
    )

    if args.apply and report["should_release"]:
        dest = args.out_dir.expanduser().resolve() if args.out_dir else repo_root
        write_synced_files(dest, new_manifest, new_skills)
        report["written_dir"] = str(dest)

    summary_md = render_summary_markdown(report)
    if args.summary_md:
        args.summary_md.parent.mkdir(parents=True, exist_ok=True)
        bootstrap._write_text(args.summary_md, summary_md)

    if args.release_notes_md:
        notes_md = render_release_notes_markdown(report)
        args.release_notes_md.parent.mkdir(parents=True, exist_ok=True)
        bootstrap._write_text(args.release_notes_md, notes_md)

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(summary_md)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
