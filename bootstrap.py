#!/usr/bin/env python3
"""PlainAnalog Tools bootstrapper, skills installer, doctor, and bundle builder.

Uses Python 3.9+ standard library ONLY (zero third-party pip dependencies).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import platform as py_platform
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_MANIFEST = SCRIPT_DIR / "manifest.json"
DEFAULT_COMPATIBLE = SCRIPT_DIR / "compatible.json"
DEFAULT_SKILLS_INDEX = SCRIPT_DIR / "skills" / "index.json"
DEFAULT_PROFILE = "core"
TOOLBOXES_SCHEMA = "plain-analog-toolboxes/1"
MANIFEST_SCHEMA = "plain-analog-tools/1"
COMPATIBLE_SCHEMA = "plain-analog-compatible/1"
COMPATIBLE_LIST_SCHEMA = "plain-analog-compatible-list/1"
UPDATES_SCHEMA = "plain-analog-updates/1"
DEFAULT_UPDATES_REPO = "plain-analog/tools"
DEFAULT_UPDATES_REF = "main"
DOCTOR_SCHEMA = "plain-analog-doctor/1"
PDK_SCHEMA = "plain-analog-pdk/1"
SKILLS_SCHEMA = "plain-analog-skills/1"
SKILL_MARKER_NAME = ".plain-analog-skill.json"
SKILL_MANAGED_BY = "plain-analog-tools"
PATH_BLOCK_START = "# >>> plain-analog >>>"
PATH_BLOCK_END = "# <<< plain-analog <<<"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
USER_AGENT = "plain-analog-tools-bootstrap/0.1"

SKILL_SKIP_DIRS = {"bin", "__pycache__", ".git", "node_modules"}
SKILL_SKIP_EXTS = {
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".vsix",
    ".whl",
    ".pyc",
}

PA_VERIFY_LAUNCHER = r'''#!/usr/bin/env python3
"""PlainAnalog read-only physical verification CLI launcher."""

import runpy
import sys
from pathlib import Path

_CLI = Path(__file__).resolve().parent.parent / "engines" / "pv-runtime" / "pa_verify_cli.py"
if not _CLI.is_file():
    print(f"error: pa-verify runtime not found at {_CLI}", file=sys.stderr)
    sys.exit(2)

sys.argv[0] = str(_CLI)
runpy.run_path(str(_CLI), run_name="__main__")
'''

NGSPICE_UNIX_WRAPPER = r'''#!/usr/bin/env sh
# Relocatable PlainAnalog headless ngspice wrapper
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PREFIX="$(CDPATH= cd -- "${SCRIPT_DIR}/.." && pwd)"
export SPICE_SCRIPTS="${SPICE_SCRIPTS:-${PREFIX}/share/ngspice/scripts}"
export NGSPICE_OSDI_DIR="${NGSPICE_OSDI_DIR:-${PREFIX}/lib/ngspice}"
exec "${PREFIX}/lib/ngspice/bin/ngspice" "$@"
'''


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_text(path: Path, text: str, newline: str = "\n") -> None:
    """Python 3.9-compatible UTF-8 text writer with explicit newline control."""
    with path.open("w", encoding="utf-8", newline=newline) as fh:
        fh.write(text)


def detect_platform() -> str:
    sys_name = py_platform.system().lower()
    machine = py_platform.machine().lower()
    if machine in ("x86_64", "amd64", "x64"):
        arch = "x86_64"
    elif machine in ("aarch64", "arm64"):
        arch = "aarch64"
    else:
        arch = machine

    if sys_name == "windows":
        return f"windows-{arch}"
    if sys_name == "linux":
        return f"linux-{arch}"
    if sys_name == "darwin":
        mac_arch = "arm64" if arch == "aarch64" else arch
        return f"macos-{mac_arch}"
    return f"{sys_name}-{arch}"


def python_cp_tag() -> str:
    return f"cp{sys.version_info.major}{sys.version_info.minor}"


def resolve_prefix(prefix_arg: Optional[str]) -> Path:
    if prefix_arg:
        return Path(prefix_arg).expanduser().resolve()
    env_home = os.environ.get("PLAIN_ANALOG_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".plain-analog").resolve()


def detect_self_bundle_root(script_dir: Path = SCRIPT_DIR) -> Optional[Path]:
    """Return script_dir if bootstrap.py is running inside an extracted Full Offline Bundle."""
    if (
        (script_dir / "bundle-meta.json").is_file()
        and (script_dir / "BUNDLE-SHA256SUMS").is_file()
        and (script_dir / "bin").is_dir()
    ):
        return script_dir
    return None


def resolve_install_mode(
    requested_mode: str, bundle_arg: Optional[Path], script_dir: Path = SCRIPT_DIR
) -> Tuple[str, Optional[Path], bool]:
    """Resolve effective install mode ('online'|'offline'), bundle path, and whether bundle was self-detected."""
    if bundle_arg is not None:
        return "offline", bundle_arg.expanduser().resolve(), False
    self_bundle = detect_self_bundle_root(script_dir)
    if requested_mode == "auto":
        if self_bundle is not None:
            return "offline", self_bundle, True
        return "online", None, False
    if requested_mode == "offline":
        if self_bundle is not None:
            return "offline", self_bundle, True
        raise RuntimeError(
            "--mode offline requires --bundle PATH when not running inside an extracted offline bundle directory"
        )
    return "online", None, False


def is_windows_platform(plat: str) -> bool:
    return plat.startswith("windows-")


def exe_name(base: str, plat: Optional[str] = None) -> str:
    p = plat or detect_platform()
    if is_windows_platform(p) and not base.lower().endswith((".exe", ".cmd", ".bat")):
        return base + ".exe"
    return base


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_skills_index(path: Path = DEFAULT_SKILLS_INDEX) -> Dict[str, Any]:
    if not path.is_file():
        return {"schema": SKILLS_SCHEMA, "skills": {}}
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def log_info(msg: str, quiet: bool) -> None:
    if not quiet:
        print(msg, file=sys.stderr)


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> List[Path]:
    extracted: List[Path] = []
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if not name or name.endswith("/"):
                continue
            target = (dest_resolved / name).resolve()
            if not (target == dest_resolved or dest_resolved in target.parents):
                raise RuntimeError(f"Unsafe zip entry path traversal: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            unix_mode = (info.external_attr >> 16) & 0o777
            if unix_mode and os.name != "nt":
                os.chmod(target, unix_mode)
            extracted.append(target)
    return extracted


def safe_extract_tar(tar_path: Path, dest_dir: Path) -> List[Path]:
    extracted: List[Path] = []
    dest_resolved = dest_dir.resolve()
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                continue
            if not member.isfile():
                continue
            target = (dest_resolved / member.name).resolve()
            if not (target == dest_resolved or dest_resolved in target.parents):
                raise RuntimeError(f"Unsafe tar entry path traversal: {member.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            if os.name != "nt" and member.mode:
                os.chmod(target, member.mode & 0o777)
            if member.mtime:
                try:
                    os.utime(target, (member.mtime, member.mtime))
                except OSError:
                    pass
            extracted.append(target)
    return extracted


def safe_extract_tar_preserve_rel_symlinks(tar_path: Path, dest_dir: Path) -> List[Path]:
    """Extract tar archive preserving safe in-tree relative symlinks (needed for Unix shared libraries)."""
    extracted: List[Path] = []
    dest_resolved = dest_dir.resolve()
    symlinks: List[Tuple[Path, str]] = []
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf.getmembers():
            target = (dest_resolved / member.name).resolve()
            if not (target == dest_resolved or dest_resolved in target.parents):
                raise RuntimeError(f"Unsafe tar entry path traversal: {member.name}")
            if member.issym():
                link_target = member.linkname
                if os.path.isabs(link_target):
                    raise RuntimeError(f"Unsafe absolute symlink in tar: {member.name} -> {link_target}")
                resolved_link = (target.parent / link_target).resolve()
                if not (resolved_link == dest_resolved or dest_resolved in resolved_link.parents):
                    raise RuntimeError(f"Unsafe escaping symlink in tar: {member.name} -> {link_target}")
                symlinks.append((target, link_target))
                continue
            if not member.isfile():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            if os.name != "nt" and member.mode:
                os.chmod(target, member.mode & 0o777)
            if member.mtime:
                try:
                    os.utime(target, (member.mtime, member.mtime))
                except OSError:
                    pass
            extracted.append(target)

    for link_path, link_target in symlinks:
        link_path.parent.mkdir(parents=True, exist_ok=True)
        if link_path.exists() or link_path.is_symlink():
            link_path.unlink()
        if os.name == "nt":
            # Windows fallback: copy target file if symlinks are unavailable
            src_file = (link_path.parent / link_target).resolve()
            if src_file.is_file():
                shutil.copy2(src_file, link_path)
        else:
            os.symlink(link_target, link_path)
        extracted.append(link_path)
    return extracted


def mark_executable(path: Path) -> None:
    if os.name != "nt" and path.is_file():
        st = path.stat()
        os.chmod(path, st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def download_verified(
    url: str,
    expected_sha256: str,
    cache_dir: Path,
    filename: str,
    quiet: bool = False,
    expected_size: Optional[int] = None,
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / filename
    if cached.is_file():
        actual = sha256_file(cached)
        if actual == expected_sha256.lower():
            log_info(f"  [cache hit] {filename} (sha256 verified)", quiet)
            return cached
        log_info(f"  [cache mismatch] re-downloading {filename}", quiet)
        cached.unlink()

    log_info(f"  [download] {filename} <- {url}", quiet)
    tmp_path = cache_dir / (filename + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, tmp_path.open("wb") as out:
            shutil.copyfileobj(resp, out, length=262144)
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink()
        raise RuntimeError(f"Failed to download {url}: {exc}") from exc

    actual = sha256_file(tmp_path)
    if actual != expected_sha256.lower():
        tmp_path.unlink()
        raise RuntimeError(
            f"SHA-256 verification failed for {filename}: "
            f"expected {expected_sha256.lower()}, got {actual}"
        )
    if expected_size is not None and tmp_path.stat().st_size != expected_size:
        log_info(
            f"  [warn] size difference for {filename}: expected {expected_size}, got {tmp_path.stat().st_size}",
            quiet,
        )
    os.replace(tmp_path, cached)
    log_info(f"  [verified] {filename} sha256={actual[:16]}...", quiet)
    return cached


# ---------------------------------------------------------------------------
# Environment activation scripts & idempotent PATH / shell profile management
# ---------------------------------------------------------------------------


VIEWER_ENV_SPECS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("toa-viewer", "TOA_VIEWER", ("toa-viewer", "toa_viewer", "toa")),
    ("rnl-viewer", "RNL_VIEWER", ("rnl-viewer", "rnl_viewer", "rnl")),
    ("laylark-viewer", "LAYLARK_VIEWER", ("laylark-viewer", "laylark_viewer", "laylark")),
)
_VIEWER_EXE_EXCLUDE_TOKENS = (
    "unins",
    "uninstall",
    "setup",
    "installer",
    "updater",
    "crashpad",
    "crashreporter",
    "squirrel",
    "vc_redist",
    "webview2",
    "elevat",
)
_VIEWER_MACOS_SKIP_EXTS = {".dylib", ".so", ".json", ".plist", ".txt", ".md", ".icns", ".png"}


def _find_viewer_executable(viewer_dir: Path, name_hints: Tuple[str, ...]) -> Optional[Path]:
    """Locate a directly runnable portable viewer executable under <prefix>/engines/<viewer_id>/.

    Never returns disk images (.dmg) or installers/uninstallers.
    """
    if not viewer_dir.is_dir():
        return None

    app_bins: List[Tuple[int, int, str, Path]] = []
    appimages: List[Tuple[int, int, str, Path]] = []
    win_exes: List[Tuple[int, int, str, Path]] = []
    posix_bins: List[Tuple[int, int, str, Path]] = []

    for f in sorted(viewer_dir.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(viewer_dir)
        parts = rel.parts
        if any(p.startswith(".") or p.lower() in ("__pycache__", "node_modules") for p in parts):
            continue
        fname_lower = f.name.lower()
        stem_lower = f.stem.lower()
        depth = len(parts)
        hint_rank = 0 if any(h in stem_lower or h in fname_lower for h in name_hints) else 1

        # 1. macOS .app bundle executable (<App>.app/Contents/MacOS/<bin>), excluding Frameworks/Helper apps
        parts_lower = [p.lower() for p in parts]
        if (
            depth >= 4
            and parts_lower[-3] == "contents"
            and parts_lower[-2] == "macos"
            and parts_lower[-4].endswith(".app")
            and "frameworks" not in parts_lower[:-3]
            and "helper" not in parts_lower[-4]
            and f.suffix.lower() not in _VIEWER_MACOS_SKIP_EXTS
        ):
            app_bins.append((hint_rank, depth, fname_lower, f))
            continue

        # 2. Linux AppImage
        if fname_lower.endswith(".appimage"):
            appimages.append((hint_rank, depth, fname_lower, f))
            continue

        # 3. Windows portable .exe (skip uninstallers, setups, and helper binaries)
        if fname_lower.endswith(".exe"):
            if any(tok in fname_lower for tok in _VIEWER_EXE_EXCLUDE_TOKENS):
                continue
            if depth <= 4:
                win_exes.append((hint_rank, depth, fname_lower, f))
            continue

        # 4. Bare POSIX executable (only on non-Windows hosts; excludes .dmg and non-binary files)
        if os.name != "nt" and f.suffix == "" and depth <= 2:
            if any(tok in fname_lower for tok in _VIEWER_EXE_EXCLUDE_TOKENS):
                continue
            if any(p in ("resources", "packages", "locales") for p in parts_lower[:-1]):
                continue
            try:
                if (f.stat().st_mode & 0o111) != 0:
                    posix_bins.append((hint_rank, depth, fname_lower, f))
            except OSError:
                pass

    for bucket in (app_bins, appimages, win_exes, posix_bins):
        if bucket:
            bucket.sort(key=lambda item: (item[0], item[1], item[2]))
            return bucket[0][3]
    return None


def discover_installed_viewer_envs(prefix: Path) -> List[Tuple[str, Path]]:
    """Return ordered [(ENV_VAR, relative_path_from_prefix), ...] for runnable portable viewers under prefix/engines/."""
    engines_dir = prefix / "engines"
    if not engines_dir.is_dir():
        return []
    found: List[Tuple[str, Path]] = []
    for viewer_id, env_var, name_hints in VIEWER_ENV_SPECS:
        exe = _find_viewer_executable(engines_dir / viewer_id, name_hints)
        if exe is not None:
            found.append((env_var, exe.relative_to(prefix)))
    return found


def write_env_scripts(prefix: Path) -> Dict[str, str]:
    """Write <prefix>/env.sh, <prefix>/env.ps1, and <prefix>/env.cmd for immediate shell activation."""
    prefix.mkdir(parents=True, exist_ok=True)
    posix_prefix = prefix.as_posix()
    viewer_envs = discover_installed_viewer_envs(prefix)

    sh_lines = [
        f'# PlainAnalog environment activation (run: . "{posix_prefix}/env.sh")',
        f'export PLAIN_ANALOG_HOME="{posix_prefix}"',
        'export SPICE_SCRIPTS="${SPICE_SCRIPTS:-${PLAIN_ANALOG_HOME}/share/ngspice/scripts}"',
        'export NGSPICE_OSDI_DIR="${NGSPICE_OSDI_DIR:-${PLAIN_ANALOG_HOME}/lib/ngspice}"',
    ]
    for env_var, rel in viewer_envs:
        sh_lines.append(f'export {env_var}="${{PLAIN_ANALOG_HOME}}/{rel.as_posix()}"')
    sh_lines.extend([
        'case ":${PATH}:" in',
        '  *":${PLAIN_ANALOG_HOME}/bin:"*) ;;',
        '  *) export PATH="${PLAIN_ANALOG_HOME}/bin:${PATH}" ;;',
        'esac',
    ])
    sh_path = prefix / "env.sh"
    _write_text(sh_path, "\n".join(sh_lines) + "\n", newline="\n")
    mark_executable(sh_path)

    win_prefix = str(prefix)
    ps_lines = [
        f'# PlainAnalog environment activation (dot-source: . "{win_prefix}\\env.ps1")',
        f'$env:PLAIN_ANALOG_HOME = "{win_prefix}"',
        'if (-not $env:SPICE_SCRIPTS) {',
        '    $env:SPICE_SCRIPTS = Join-Path $env:PLAIN_ANALOG_HOME "share\\ngspice\\scripts"',
        '}',
        'if (-not $env:NGSPICE_OSDI_DIR) {',
        '    $env:NGSPICE_OSDI_DIR = Join-Path $env:PLAIN_ANALOG_HOME "lib\\ngspice"',
        '}',
    ]
    for env_var, rel in viewer_envs:
        win_rel = "\\".join(rel.parts)
        ps_lines.append(f'$env:{env_var} = Join-Path $env:PLAIN_ANALOG_HOME "{win_rel}"')
    ps_lines.extend([
        '$paBin = Join-Path $env:PLAIN_ANALOG_HOME "bin"',
        'if (($env:Path -split ";") -notcontains $paBin) {',
        '    $env:Path = "$paBin;$env:Path"',
        '}',
    ])
    ps_path = prefix / "env.ps1"
    _write_text(ps_path, "\r\n".join(ps_lines) + "\r\n", newline="")

    cmd_lines = [
        "@echo off",
        f'REM PlainAnalog environment activation (run: call "{win_prefix}\\env.cmd")',
        f'set "PLAIN_ANALOG_HOME={win_prefix}"',
        'if not defined SPICE_SCRIPTS set "SPICE_SCRIPTS=%PLAIN_ANALOG_HOME%\\share\\ngspice\\scripts"',
        'if not defined NGSPICE_OSDI_DIR set "NGSPICE_OSDI_DIR=%PLAIN_ANALOG_HOME%\\lib\\ngspice"',
    ]
    for env_var, rel in viewer_envs:
        win_rel = "\\".join(rel.parts)
        cmd_lines.append(f'set "{env_var}=%PLAIN_ANALOG_HOME%\\{win_rel}"')
    cmd_lines.append(
        'echo ;%PATH%; | findstr /I /C:";%PLAIN_ANALOG_HOME%\\bin;" >nul || set "PATH=%PLAIN_ANALOG_HOME%\\bin;%PATH%"'
    )
    cmd_path = prefix / "env.cmd"
    _write_text(cmd_path, "\r\n".join(cmd_lines) + "\r\n", newline="")
    return {"sh": str(sh_path), "ps1": str(ps_path), "cmd": str(cmd_path)}


def detect_posix_shell_profile(home: Optional[Path] = None) -> Path:
    h = (home or Path.home()).expanduser().resolve()
    shell_name = Path(os.environ.get("SHELL", "")).name.lower()
    if shell_name == "zsh":
        return h / ".zshrc"
    if shell_name == "bash":
        if sys.platform == "darwin" and (h / ".bash_profile").is_file() and not (h / ".bashrc").is_file():
            return h / ".bash_profile"
        return h / ".bashrc"
    for cand in (".zshrc", ".bashrc", ".profile"):
        p = h / cand
        if p.is_file():
            return p
    return h / ".profile"


def _render_posix_profile_block(prefix: Path) -> str:
    posix_prefix = prefix.as_posix()
    return (
        f"{PATH_BLOCK_START}\n"
        f'export PLAIN_ANALOG_HOME="{posix_prefix}"\n'
        'export PATH="$PLAIN_ANALOG_HOME/bin:$PATH"\n'
        f"{PATH_BLOCK_END}\n"
    )


def update_posix_profile(profile_path: Path, prefix: Path, dry_run: bool = False) -> Dict[str, Any]:
    block = _render_posix_profile_block(prefix)
    existing = profile_path.read_text(encoding="utf-8") if profile_path.is_file() else ""
    norm = existing.replace("\r\n", "\n")

    pat = re.compile(
        re.escape(PATH_BLOCK_START) + r".*?" + re.escape(PATH_BLOCK_END) + r"\n?",
        re.DOTALL,
    )
    if pat.search(norm):
        updated = pat.sub(block, norm, count=1)
        action = "unchanged" if updated == norm else "updated"
    else:
        sep = "" if (not norm or norm.endswith("\n\n")) else ("\n" if norm.endswith("\n") else "\n\n")
        updated = norm + sep + block
        action = "added"

    if not dry_run and action != "unchanged":
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        _write_text(profile_path, updated, newline="\n")

    return {"method": "posix_profile", "target": str(profile_path), "action": action}


def remove_posix_profile_block(profile_path: Path, dry_run: bool = False) -> Dict[str, Any]:
    if not profile_path.is_file():
        return {"method": "posix_profile", "target": str(profile_path), "removed": False}
    norm = profile_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    pat = re.compile(
        r"\n?" + re.escape(PATH_BLOCK_START) + r".*?" + re.escape(PATH_BLOCK_END) + r"\n?",
        re.DOTALL,
    )
    if not pat.search(norm):
        return {"method": "posix_profile", "target": str(profile_path), "removed": False}
    cleaned = pat.sub("\n", norm, count=1)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    if cleaned.strip() == "":
        cleaned = ""
    elif not cleaned.endswith("\n"):
        cleaned += "\n"
    if not dry_run:
        _write_text(profile_path, cleaned, newline="\n")
    return {"method": "posix_profile", "target": str(profile_path), "removed": True}


def _broadcast_windows_env_change() -> None:
    try:
        import ctypes  # type: ignore

        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        result = ctypes.c_long(0)
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            "Environment",
            SMTO_ABORTIFHUNG,
            2000,
            ctypes.byref(result),
        )
    except Exception:
        pass


def _norm_win_path(p: str) -> str:
    return os.path.normcase(os.path.normpath(p.strip().rstrip("\\/")))


def update_windows_user_path(prefix: Path, dry_run: bool = False) -> Dict[str, Any]:
    import winreg  # type: ignore

    bin_dir = str((prefix / "bin").resolve())
    norm_bin = _norm_win_path(bin_dir)
    prefix_str = str(prefix.resolve())

    access = winreg.KEY_READ if dry_run else (winreg.KEY_READ | winreg.KEY_WRITE)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, access) as key:
        try:
            cur_path, path_type = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            cur_path, path_type = "", winreg.REG_EXPAND_SZ
        try:
            cur_home, _ = winreg.QueryValueEx(key, "PLAIN_ANALOG_HOME")
        except FileNotFoundError:
            cur_home = ""

        segments = [s for s in str(cur_path).split(";") if s.strip()]
        has_bin = any(_norm_win_path(s) == norm_bin for s in segments)
        home_matches = _norm_win_path(str(cur_home)) == _norm_win_path(prefix_str) if cur_home else False

        if has_bin and home_matches:
            return {
                "method": "windows_hkcu_environment",
                "target": r"HKCU\Environment",
                "action": "unchanged",
                "bin_dir": bin_dir,
            }

        new_segments = segments if has_bin else [bin_dir, *segments]
        new_path = ";".join(new_segments)
        action = "updated" if (has_bin or bool(cur_home)) else "added"
        if not dry_run:
            winreg.SetValueEx(
                key,
                "Path",
                0,
                path_type if path_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ,
                new_path,
            )
            winreg.SetValueEx(key, "PLAIN_ANALOG_HOME", 0, winreg.REG_SZ, prefix_str)
            _broadcast_windows_env_change()
        return {
            "method": "windows_hkcu_environment",
            "target": r"HKCU\Environment",
            "action": action,
            "bin_dir": bin_dir,
        }


def remove_windows_user_path(prefix: Path, dry_run: bool = False) -> Dict[str, Any]:
    import winreg  # type: ignore

    bin_dir = str((prefix / "bin").resolve())
    norm_bin = _norm_win_path(bin_dir)
    norm_prefix = _norm_win_path(str(prefix.resolve()))

    access = winreg.KEY_READ if dry_run else (winreg.KEY_READ | winreg.KEY_WRITE)
    removed_path = False
    removed_home = False
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, access) as key:
        try:
            cur_path, path_type = winreg.QueryValueEx(key, "Path")
            segments = [s for s in str(cur_path).split(";") if s.strip()]
            filtered = [s for s in segments if _norm_win_path(s) != norm_bin]
            if len(filtered) != len(segments):
                removed_path = True
                if not dry_run:
                    winreg.SetValueEx(
                        key,
                        "Path",
                        0,
                        path_type if path_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ,
                        ";".join(filtered),
                    )
        except FileNotFoundError:
            pass

        try:
            cur_home, _ = winreg.QueryValueEx(key, "PLAIN_ANALOG_HOME")
            if _norm_win_path(str(cur_home)) == norm_prefix:
                removed_home = True
                if not dry_run:
                    winreg.DeleteValue(key, "PLAIN_ANALOG_HOME")
        except FileNotFoundError:
            pass

    if (removed_path or removed_home) and not dry_run:
        _broadcast_windows_env_change()
    return {
        "method": "windows_hkcu_environment",
        "target": r"HKCU\Environment",
        "removed": removed_path or removed_home,
        "removed_path_entry": removed_path,
        "removed_plain_analog_home": removed_home,
    }


def configure_environment_path(
    prefix: Path, shell_profile: Optional[Path] = None, dry_run: bool = False
) -> Dict[str, Any]:
    if shell_profile is not None:
        return update_posix_profile(shell_profile.expanduser().resolve(), prefix, dry_run=dry_run)
    if os.name == "nt":
        return update_windows_user_path(prefix, dry_run=dry_run)
    return update_posix_profile(detect_posix_shell_profile(), prefix, dry_run=dry_run)


def remove_environment_path(
    prefix: Path, shell_profile: Optional[Path] = None, dry_run: bool = False
) -> Dict[str, Any]:
    if shell_profile is not None:
        return remove_posix_profile_block(shell_profile.expanduser().resolve(), dry_run=dry_run)
    if os.name == "nt":
        return remove_windows_user_path(prefix, dry_run=dry_run)
    return remove_posix_profile_block(detect_posix_shell_profile(), dry_run=dry_run)


# ---------------------------------------------------------------------------
# Engine extraction & binary installation helpers
# ---------------------------------------------------------------------------


def find_7z_binary() -> Optional[str]:
    for cand in ("7z", "7za", "7zz"):
        found = shutil.which(cand)
        if found:
            return found
    if os.name == "nt":
        for p in (
            Path(r"C:\Program Files\7-Zip\7z.exe"),
            Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
            Path.home() / "scoop" / "shims" / "7z.exe",
        ):
            if p.is_file():
                return str(p)
    return None


def extract_ngspice_windows_minimal(archive_7z: Path, dest_prefix: Path, quiet: bool) -> Dict[str, Any]:
    """Extract only minimal headless ngspice runtime from official ngspice-47_64.7z."""
    seven_z = find_7z_binary()
    with tempfile.TemporaryDirectory(prefix="pa-ngspice-") as td:
        tmp = Path(td)
        if seven_z:
            patterns = [
                "Spice64/bin/ngspice_con.exe",
                "Spice64/bin/libomp140.x86_64.dll",
                "Spice64/bin/sndfile.dll",
                "Spice64/bin/samplerate.dll",
                "Spice64/lib/ngspice/*.cm",
                "Spice64/lib/ngspice/*.osdi",
                "Spice64/share/ngspice/scripts/spinit",
                "Spice64/share/ngspice/scripts/ciderinit",
                "Spice64/share/ngspice/scripts/devload",
                "Spice64/share/ngspice/scripts/setplot",
                "Spice64/share/ngspice/scripts/spectrum",
            ]
            cmd = [seven_z, "x", "-y", f"-o{tmp}", str(archive_7z), *patterns]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"7z extraction failed: {proc.stderr or proc.stdout}")
        else:
            try:
                import py7zr  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "Extracting upstream ngspice-47_64.7z in online mode requires `7z` on PATH "
                    "(e.g. `winget install 7zip.7zip`) or using the PlainAnalog Windows Full Offline Bundle (.zip)."
                ) from exc
            with py7zr.SevenZipFile(archive_7z, mode="r") as sz:
                sz.extractall(path=tmp)

        spice_root = tmp / "Spice64"
        if not (spice_root / "bin" / "ngspice_con.exe").is_file():
            raise RuntimeError("Extracted ngspice archive missing Spice64/bin/ngspice_con.exe")

        return copy_ngspice_minimal_tree(spice_root, dest_prefix, is_windows=True, quiet=quiet)


def install_ngspice_osdi_archive(
    archive_path: Path, archive_type: str, dest_prefix: Path, quiet: bool
) -> Dict[str, Any]:
    """Install prebuilt *.osdi compact model plugins into <dest_prefix>/lib/ngspice/."""
    lib_dir = dest_prefix / "lib" / "ngspice"
    share_dir = dest_prefix / "share" / "ngspice"
    lib_dir.mkdir(parents=True, exist_ok=True)
    share_dir.mkdir(parents=True, exist_ok=True)

    installed_models: List[str] = []
    license_dest: Optional[Path] = None
    with tempfile.TemporaryDirectory(prefix="pa-ngspice-osdi-") as td:
        tmp = Path(td)
        if archive_type == "zip":
            safe_extract_zip(archive_path, tmp)
        elif archive_type in ("tar.gz", "tgz"):
            safe_extract_tar(archive_path, tmp)
        else:
            raise RuntimeError(f"Unsupported OSDI archive format: {archive_type}")

        for f in sorted(tmp.rglob("*")):
            if not f.is_file():
                continue
            if f.suffix.lower() == ".osdi":
                dst = lib_dir / f.name
                shutil.copy2(f, dst)
                mark_executable(dst)
                if f.name not in installed_models:
                    installed_models.append(f.name)
            elif f.name == "LICENSES-OSDI.txt":
                license_dest = share_dir / "LICENSES-OSDI.txt"
                shutil.copy2(f, license_dest)

    if not installed_models:
        raise RuntimeError(f"OSDI archive {archive_path.name} contained no *.osdi plugin files")

    installed_models.sort()
    log_info(
        f"  [installed] ngspice OSDI plugins ({len(installed_models)}): {', '.join(installed_models)}",
        quiet,
    )
    info: Dict[str, Any] = {
        "models": installed_models,
        "count": len(installed_models),
        "dir": str(lib_dir),
    }
    if license_dest is not None:
        info["license_file"] = str(license_dest)
    return info


def relocate_ngspice_unix(prefix: Path) -> None:
    """Rewrite absolute codemodel/osdi paths in Unix spinit to match <prefix>/lib/ngspice."""
    spinit = prefix / "share" / "ngspice" / "scripts" / "spinit"
    if not spinit.is_file():
        return
    lib_ng = (prefix / "lib" / "ngspice").resolve().as_posix()
    text = spinit.read_text(encoding="utf-8", errors="replace")

    def _repl(match: re.Match) -> str:
        kw = match.group(1)
        fname = match.group(2)
        target = f"{lib_ng}/{fname}"
        if " " in target:
            target = f'"{target}"'
        return f"{kw} {target}"

    updated = re.sub(
        r'(?im)\b(codemodel|osdi)\s+["\']?[^\s"\']*lib/ngspice/([^\s"\']+\.(?:cm|osdi))["\']?',
        _repl,
        text,
    )
    if updated != text:
        _write_text(spinit, updated, newline="\n")


def copy_ngspice_minimal_tree(
    src_root: Path, dest_prefix: Path, is_windows: bool, quiet: bool
) -> Dict[str, Any]:
    """Install stripped minimal ngspice runtime into <dest_prefix>/{bin,lib/ngspice,share/ngspice/scripts}."""
    bin_dir = dest_prefix / "bin"
    lib_dir = dest_prefix / "lib" / "ngspice"
    scripts_dir = dest_prefix / "share" / "ngspice" / "scripts"
    bin_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)
    scripts_dir.mkdir(parents=True, exist_ok=True)

    installed_files: List[str] = []
    if is_windows:
        con_exe = src_root / "bin" / "ngspice_con.exe"
        alt_exe = src_root / "bin" / "ngspice.exe"
        src_exe = con_exe if con_exe.is_file() else alt_exe
        if not src_exe.is_file():
            raise RuntimeError(f"ngspice executable not found under {src_root / 'bin'}")
        dst_exe = bin_dir / "ngspice.exe"
        shutil.copy2(src_exe, dst_exe)
        installed_files.append("bin/ngspice.exe")
        for dll in ("libomp140.x86_64.dll", "sndfile.dll", "samplerate.dll"):
            src_dll = src_root / "bin" / dll
            if src_dll.is_file():
                shutil.copy2(src_dll, bin_dir / dll)
                installed_files.append(f"bin/{dll}")
    else:
        # Preserve real binary under lib/ngspice/bin/ngspice (keeping basename 'ngspice' for spinit $program)
        # and install a relocatable wrapper at bin/ngspice that sets SPICE_SCRIPTS dynamically.
        staged_real = src_root / "lib" / "ngspice" / "bin" / "ngspice"
        src_exe = staged_real if staged_real.is_file() else (src_root / "bin" / "ngspice")
        if not src_exe.is_file():
            raise RuntimeError(f"ngspice executable not found under {src_root / 'bin'}")
        real_dir = lib_dir / "bin"
        real_dir.mkdir(parents=True, exist_ok=True)
        dst_real = real_dir / "ngspice"
        shutil.copy2(src_exe, dst_real)
        mark_executable(dst_real)
        installed_files.append("lib/ngspice/bin/ngspice")

        dst_wrapper = bin_dir / "ngspice"
        _write_text(dst_wrapper, NGSPICE_UNIX_WRAPPER, newline="\n")
        mark_executable(dst_wrapper)
        installed_files.append("bin/ngspice")

    src_lib = src_root / "lib" / "ngspice"
    cm_count = 0
    osdi_count = 0
    rt_lib_count = 0
    if src_lib.is_dir():
        for f in sorted(src_lib.iterdir()):
            if not f.is_file():
                continue
            if f.suffix.lower() in (".cm", ".osdi"):
                shutil.copy2(f, lib_dir / f.name)
                installed_files.append(f"lib/ngspice/{f.name}")
                if f.suffix.lower() == ".cm":
                    cm_count += 1
                else:
                    osdi_count += 1
            elif not is_windows and ".so" in f.name:
                dst_so = lib_dir / f.name
                shutil.copy2(f, dst_so)
                mark_executable(dst_so)
                installed_files.append(f"lib/ngspice/{f.name}")
                rt_lib_count += 1

    src_scripts = src_root / "share" / "ngspice" / "scripts"
    script_names = ("spinit", "ciderinit", "devload", "setplot", "spectrum", "devaxis")
    if src_scripts.is_dir():
        for name in script_names:
            sf = src_scripts / name
            if sf.is_file():
                shutil.copy2(sf, scripts_dir / name)
                installed_files.append(f"share/ngspice/scripts/{name}")

    if not is_windows:
        relocate_ngspice_unix(dest_prefix)

    log_info(
        f"  [installed] ngspice minimal runtime ({cm_count} XSPICE .cm, {osdi_count} OSDI models)",
        quiet,
    )
    return {
        "files": installed_files,
        "codemodels": cm_count,
        "osdi_models": osdi_count,
    }


def build_ngspice_unix_from_source(
    source_tarball: Path, dest_prefix: Path, configure_flags: List[str], quiet: bool
) -> Dict[str, Any]:
    """Compile minimal headless ngspice on Linux/macOS from verified source tarball."""
    with tempfile.TemporaryDirectory(prefix="pa-ngspice-build-") as td:
        tmp = Path(td)
        safe_extract_tar(source_tarball, tmp)
        src_dirs = [p for p in tmp.iterdir() if p.is_dir() and p.name.startswith("ngspice")]
        if not src_dirs:
            raise RuntimeError("Unexpected ngspice source archive structure")
        src_dir = src_dirs[0]
        build_dir = tmp / "build"
        stage_dir = tmp / "stage"
        build_dir.mkdir()
        stage_dir.mkdir()

        # Ensure pre-generated autotools files are newer than configure.ac/Makefile.am so
        # make never attempts to invoke version-pinned aclocal-1.16/automake-1.16 on macOS/Linux.
        base_ts = max(
            (p.stat().st_mtime for p in (src_dir / "configure.ac", src_dir / "Makefile.am") if p.is_file()),
            default=0.0,
        )
        if base_ts > 0:
            for offset, rels in (
                (1.0, [src_dir / "aclocal.m4"]),
                (2.0, [src_dir / "src" / "include" / "ngspice" / "config.h.in"]),
                (3.0, [src_dir / "configure"]),
                (4.0, list(src_dir.rglob("Makefile.in"))),
            ):
                for p in rels:
                    if p.is_file():
                        os.utime(p, (base_ts + offset, base_ts + offset))

        eff_flags = list(configure_flags)
        if sys.platform == "darwin":
            eff_flags = ["--disable-openmp" if f == "--enable-openmp" else f for f in eff_flags]
            if "--disable-openmp" not in eff_flags and "--enable-openmp=no" not in eff_flags:
                eff_flags.append("--disable-openmp")

        cmd_cfg = [str(src_dir / "configure"), f"--prefix={dest_prefix}", *eff_flags]
        log_info(f"  [build] configuring ngspice: {' '.join(eff_flags)}", quiet)
        subprocess.run(cmd_cfg, cwd=build_dir, check=True)
        jobs = str(os.cpu_count() or 2)
        make_no_autotools = ["ACLOCAL=:", "AUTOCONF=:", "AUTOMAKE=:", "AUTOHEADER=:"]
        subprocess.run(["make", f"-j{jobs}", *make_no_autotools], cwd=build_dir, check=True)
        subprocess.run(["make", f"DESTDIR={stage_dir}", *make_no_autotools, "install"], cwd=build_dir, check=True)

        staged_prefix = stage_dir / str(dest_prefix).lstrip("/")
        return copy_ngspice_minimal_tree(staged_prefix, dest_prefix, is_windows=False, quiet=quiet)


def install_pa_verify_cli(prefix: Path, plat: str) -> Path:
    """Install read-only pa-verify CLI under engines/pv-runtime/ and thin launchers under bin/."""
    bin_dir = prefix / "bin"
    runtime_dir = prefix / "engines" / "pv-runtime"
    bin_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    # Clean up legacy klayout-py shims if upgrading an older prefix
    for legacy in ("klayout-py", "klayout-py.cmd"):
        leg_path = bin_dir / legacy
        if leg_path.is_file():
            leg_path.unlink()

    src_cli_py = SCRIPT_DIR / "scripts" / "pa_verify_cli.py"
    if not src_cli_py.is_file():
        raise RuntimeError(f"Missing pa-verify CLI implementation at {src_cli_py}")
    cli_py = runtime_dir / "pa_verify_cli.py"
    shutil.copy2(src_cli_py, cli_py)
    mark_executable(cli_py)

    posix_launcher = bin_dir / "pa-verify"
    _write_text(posix_launcher, PA_VERIFY_LAUNCHER, newline="\n")
    mark_executable(posix_launcher)

    if is_windows_platform(plat):
        cmd_shim = bin_dir / "pa-verify.cmd"
        cmd_content = (
            "@echo off\r\n"
            "setlocal\r\n"
            "set \"PA_PY=python\"\r\n"
            "where python >nul 2>nul || set \"PA_PY=py -3\"\r\n"
            "%PA_PY% \"%~dp0..\\engines\\pv-runtime\\pa_verify_cli.py\" %*\r\n"
            "exit /b %ERRORLEVEL%\r\n"
        )
        _write_text(cmd_shim, cmd_content, newline="")
        return cmd_shim
    return posix_launcher


def install_pv_engine_archive(
    archive_path: Path, archive_type: str, prefix: Path, quiet: bool
) -> Dict[str, Any]:
    """Extract headless pv-engine (strmrun + Ruby runtime) strictly under <prefix>/engines/pv-runtime/.

    Never exposes `strmrun` or `klayout` in `<prefix>/bin/`.
    """
    runtime_dir = prefix / "engines" / "pv-runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="pa-pv-engine-") as td:
        tmp = Path(td)
        if archive_type == "zip":
            safe_extract_zip(archive_path, tmp)
        elif archive_type in ("tar.gz", "tgz"):
            safe_extract_tar_preserve_rel_symlinks(archive_path, tmp)
        else:
            raise RuntimeError(f"Unsupported pv-engine archive type: {archive_type}")

        if (tmp / "engine-meta.json").is_file():
            src_root = tmp
        else:
            subdirs = [d for d in tmp.iterdir() if d.is_dir() and (d / "engine-meta.json").is_file()]
            if len(subdirs) == 1:
                src_root = subdirs[0]
            else:
                raise RuntimeError(f"pv-engine archive {archive_path.name} missing engine-meta.json")

        # Replace engine runtime subdirectories without touching site-packages/ or pa_verify_cli.py
        for sub in ("bin", "lib"):
            dst_sub = runtime_dir / sub
            if dst_sub.exists():
                shutil.rmtree(dst_sub)
            src_sub = src_root / sub
            if src_sub.is_dir():
                shutil.copytree(src_sub, dst_sub, symlinks=(os.name != "nt"))

        for fname in ("engine-meta.json", "pa_strmrun_compat.rb", "LICENSE.klayout-gpl3.txt", "THIRD-PARTY-LICENSES.txt"):
            sf = src_root / fname
            if sf.is_file():
                shutil.copy2(sf, runtime_dir / fname)

    meta = json.loads((runtime_dir / "engine-meta.json").read_text(encoding="utf-8"))
    strmrun_path = runtime_dir / str(meta.get("strmrun_rel") or ("bin/strmrun.exe" if os.name == "nt" else "bin/strmrun"))
    if strmrun_path.is_file():
        mark_executable(strmrun_path)
    log_info(
        f"  [installed] pv-engine {meta.get('klayout_version')} (ruby {meta.get('ruby_version')}) -> {runtime_dir}",
        quiet,
    )
    return {
        "engine_archive": archive_path.name,
        "klayout_version": meta.get("klayout_version"),
        "ruby_version": meta.get("ruby_version"),
        "strmrun": str(strmrun_path),
    }


def install_pv_runtime_wheel(wheel_path: Path, prefix: Path, plat: str, quiet: bool) -> Dict[str, Any]:
    sp_dir = prefix / "engines" / "pv-runtime" / "site-packages"
    if sp_dir.exists():
        shutil.rmtree(sp_dir)
    sp_dir.mkdir(parents=True, exist_ok=True)
    extracted = safe_extract_zip(wheel_path, sp_dir)
    cli_bin = install_pa_verify_cli(prefix, plat)
    log_info(
        f"  [installed] pa-verify runtime -> {sp_dir} ({len(extracted)} files) + CLI {cli_bin.name}",
        quiet,
    )
    return {
        "site_packages": str(sp_dir),
        "cli": str(cli_bin),
        "wheel": wheel_path.name,
        "file_count": len(extracted),
    }


def install_binaries_from_archive(
    archive_path: Path, archive_type: str, expected_bins: List[str], bin_dir: Path, plat: str
) -> List[str]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    wanted = {exe_name(b, plat).lower(): exe_name(b, plat) for b in expected_bins}
    found_names: List[str] = []
    with tempfile.TemporaryDirectory(prefix="pa-extract-") as td:
        tmp = Path(td)
        if archive_type == "zip":
            files = safe_extract_zip(archive_path, tmp)
        elif archive_type in ("tar.gz", "tgz"):
            files = safe_extract_tar(archive_path, tmp)
        else:
            raise RuntimeError(f"Unsupported binary archive type: {archive_type}")

        for f in files:
            key = f.name.lower()
            if key in wanted:
                dst = bin_dir / wanted[key]
                shutil.copy2(f, dst)
                mark_executable(dst)
                found_names.append(dst.name)

    missing = [v for v in wanted.values() if v not in found_names]
    if missing:
        raise RuntimeError(
            f"Archive {archive_path.name} did not contain expected binaries: {', '.join(missing)}"
        )
    return sorted(found_names)


def parse_kv_overrides(items: Optional[List[str]]) -> Dict[str, Path]:
    result: Dict[str, Path] = {}
    for raw in items or []:
        if "=" not in raw:
            raise ValueError(f"Expected NAME=PATH override, got: {raw!r}")
        name, val = raw.split("=", 1)
        name = name.strip()
        path = Path(val.strip()).expanduser().resolve()
        if not name:
            raise ValueError(f"Empty key in override: {raw!r}")
        result[name] = path
    return result


def install_local_bin_override(
    tool_id: str,
    tool_spec: Dict[str, Any],
    src_path: Path,
    prefix: Path,
    plat: str,
    quiet: bool,
) -> Dict[str, Any]:
    if not src_path.exists():
        raise RuntimeError(f"--local-bin {tool_id}={src_path} does not exist")

    if tool_spec.get("category") == "viewer":
        if src_path.is_file():
            art_meta = {"filename": src_path.name, "archive_type": _viewer_archive_type(src_path.name)}
            vdir = install_viewer_artifact(tool_id, art_meta, src_path, prefix, quiet)
            return {
                "source": "local-bin",
                "origin": str(src_path),
                "path": str(vdir),
                "filename": src_path.name,
                "sha256": sha256_file(src_path),
            }
        if src_path.is_dir():
            engines_dir = prefix / "engines"
            engines_dir.mkdir(parents=True, exist_ok=True)
            vdir = engines_dir / tool_id
            stage_dir = Path(tempfile.mkdtemp(prefix=f".{tool_id}.stage-", dir=str(engines_dir)))
            try:
                shutil.copytree(src_path, stage_dir, dirs_exist_ok=True)
            except Exception:
                shutil.rmtree(stage_dir, ignore_errors=True)
                raise
            _replace_dir_atomically(stage_dir, vdir)
            log_info(f"  [local-bin] {tool_id} copied dir -> {vdir}", quiet)
            return {"source": "local-dir", "origin": str(src_path), "path": str(vdir)}
        raise RuntimeError(f"Unsupported --local-bin viewer path for {tool_id}: {src_path}")

    bin_dir = prefix / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    expected_bins = tool_spec.get("binaries") or [tool_id]

    if tool_id == "ngspice" and src_path.is_dir() and (src_path / "bin").is_dir():
        info = copy_ngspice_minimal_tree(src_path, prefix, is_windows_platform(plat), quiet)
        return {"source": "local-dir", "origin": str(src_path), **info}

    if src_path.is_file():
        lower = src_path.name.lower()
        if lower.endswith(".zip"):
            bins = install_binaries_from_archive(src_path, "zip", expected_bins, bin_dir, plat)
            log_info(f"  [local-bin] {tool_id} extracted from {src_path.name} -> {', '.join(bins)}", quiet)
            return {"source": "local-archive", "origin": str(src_path), "binaries": bins}
        if lower.endswith(".tar.gz") or lower.endswith(".tgz"):
            bins = install_binaries_from_archive(src_path, "tar.gz", expected_bins, bin_dir, plat)
            log_info(f"  [local-bin] {tool_id} extracted from {src_path.name} -> {', '.join(bins)}", quiet)
            return {"source": "local-archive", "origin": str(src_path), "binaries": bins}
        target_name = exe_name(expected_bins[0], plat)
        dst = bin_dir / target_name
        shutil.copy2(src_path, dst)
        mark_executable(dst)
        log_info(f"  [local-bin] {tool_id} copied -> {dst}", quiet)
        return {
            "source": "local-bin",
            "origin": str(src_path),
            "binaries": [dst.name],
            "sha256": sha256_file(dst),
        }

    if src_path.is_dir():
        wanted = {exe_name(b, plat).lower(): exe_name(b, plat) for b in expected_bins}
        copied: List[str] = []
        for f in src_path.iterdir():
            if f.is_file() and f.name.lower() in wanted:
                dst = bin_dir / wanted[f.name.lower()]
                shutil.copy2(f, dst)
                mark_executable(dst)
                copied.append(dst.name)
        if not copied:
            raise RuntimeError(
                f"--local-bin {tool_id}={src_path} directory contains none of: {', '.join(wanted.values())}"
            )
        log_info(f"  [local-bin] {tool_id} copied {len(copied)} binary(ies) from {src_path}", quiet)
        return {"source": "local-dir", "origin": str(src_path), "binaries": sorted(copied)}

    raise RuntimeError(f"Unsupported --local-bin path for {tool_id}: {src_path}")


def _replace_dir_atomically(stage_dir: Path, target_dir: Path) -> None:
    """Atomically swap `stage_dir` into `target_dir` (same parent) without wiping `target_dir` on failure."""
    if not target_dir.exists():
        stage_dir.rename(target_dir)
        return
    parent = target_dir.parent
    suffix = f"{os.getpid()}-{int(time.time() * 1_000_000)}"
    backup_dir = parent / f".{target_dir.name}.old-{suffix}"
    counter = 0
    while backup_dir.exists():
        counter += 1
        backup_dir = parent / f".{target_dir.name}.old-{suffix}-{counter}"
    target_dir.rename(backup_dir)
    try:
        stage_dir.rename(target_dir)
    except Exception:
        try:
            backup_dir.rename(target_dir)
        except Exception:
            pass
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    shutil.rmtree(backup_dir, ignore_errors=True)


def _viewer_archive_type(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".tar.gz"):
        return "tar.gz"
    if lower.endswith(".tgz"):
        return "tgz"
    return "raw"


def install_viewer_artifact(
    tid: str, art: Dict[str, Any], arc_path: Path, prefix: Path, quiet: bool
) -> Path:
    """Stage and atomically replace `<prefix>/engines/<tid>/` so old viewer files never linger on upgrade.

    If extraction or copy fails, any existing `<prefix>/engines/<tid>/` installation is preserved intact.
    """
    engines_dir = prefix / "engines"
    engines_dir.mkdir(parents=True, exist_ok=True)
    vdir = engines_dir / tid
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{tid}.stage-", dir=str(engines_dir)))
    try:
        arc_type = str(art.get("archive_type") or "").lower()
        if arc_type == "zip":
            safe_extract_zip(arc_path, stage_dir)
        elif arc_type in ("tar.gz", "tgz"):
            safe_extract_tar(arc_path, stage_dir)
        else:
            dst = stage_dir / art["filename"]
            shutil.copy2(arc_path, dst)
            mark_executable(dst)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    _replace_dir_atomically(stage_dir, vdir)
    log_info(f"  [installed] {tid} -> {vdir}", quiet)
    return vdir


def _dir_has_real_files(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any(p.is_file() and p.name not in (".gitkeep", ".keep") for p in path.rglob("*"))


def _external_pdk_overlay_relpaths(pdk_dir: Path, pmeta: Optional[Dict[str, Any]] = None) -> List[str]:
    """Return overlay target relative paths (e.g. ['frontend/models']) when a PDK declares external models."""
    meta = pmeta
    if meta is None:
        pjson = pdk_dir / "pdk.json"
        if not pjson.is_file():
            return []
        try:
            meta = json.loads(pjson.read_text(encoding="utf-8"))
        except Exception:
            return []
    if not isinstance(meta, dict):
        return []
    caps = meta.get("capabilities")
    models_cap = caps.get("models") if isinstance(caps, dict) else None
    if not isinstance(models_cap, dict) or str(models_cap.get("status") or "").lower() != "external":
        return []

    upstream_rel = str(meta.get("upstream") or "upstream.json")
    upstream_path = pdk_dir / upstream_rel
    target_rels: List[str] = []
    if upstream_path.is_file():
        try:
            up_meta = json.loads(upstream_path.read_text(encoding="utf-8"))
            for ov in up_meta.get("overlays") or []:
                if isinstance(ov, dict) and isinstance(ov.get("target_path"), str) and ov["target_path"].strip():
                    rel = ov["target_path"].strip()
                    if rel not in target_rels:
                        target_rels.append(rel)
        except Exception:
            pass
    return target_rels or ["frontend/models"]


def _preserve_external_pdk_overlays(
    pdk_id: str, existing_dir: Path, staged_dir: Path, quiet: bool
) -> List[str]:
    """Copy populated user-fetched external overlays from existing_dir into staged_dir when absent/empty in staged_dir."""
    if not existing_dir.is_dir():
        return []
    relpaths: List[str] = []
    for cand_dir in (staged_dir, existing_dir):
        for rel in _external_pdk_overlay_relpaths(cand_dir):
            if rel not in relpaths:
                relpaths.append(rel)
    if not relpaths:
        return []

    preserved: List[str] = []
    existing_root = existing_dir.resolve()
    staged_root = staged_dir.resolve()
    for rel in relpaths:
        src = (existing_dir / rel).resolve()
        dst = (staged_dir / rel).resolve()
        if existing_root not in src.parents or staged_root not in dst.parents:
            continue
        if not _dir_has_real_files(src) or _dir_has_real_files(dst):
            continue
        if dst.exists():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
        preserved.append(rel)
        log_info(f"  [preserve] pdk {pdk_id}: kept existing external overlay '{rel}'", quiet)
    return preserved


def _install_staged_pdk_dir(
    pdk_id: str, src_root: Path, prefix: Path, quiet: bool
) -> Tuple[Path, List[str]]:
    """Stage a PDK directory under <prefix>/pdks/, preserve external model overlays, and swap atomically."""
    dst_pdks = prefix / "pdks"
    dst_pdks.mkdir(parents=True, exist_ok=True)
    dst_dir = dst_pdks / pdk_id
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{pdk_id}.stage-", dir=str(dst_pdks)))
    try:
        shutil.copytree(
            src_root,
            stage_dir,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        preserved = _preserve_external_pdk_overlays(pdk_id, dst_dir, stage_dir, quiet)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise
    _replace_dir_atomically(stage_dir, dst_dir)
    return dst_dir, preserved


def install_local_pdk(pdk_id: str, src_dir: Path, prefix: Path, quiet: bool) -> Dict[str, Any]:
    if not src_dir.is_dir():
        raise RuntimeError(f"--local-pdk {pdk_id}={src_dir} is not a directory")
    meta_file = src_dir / "pdk.json"
    if not meta_file.is_file():
        raise RuntimeError(f"--local-pdk {pdk_id}={src_dir} missing pdk.json")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    if meta.get("schema") != PDK_SCHEMA:
        raise RuntimeError(
            f"PDK {pdk_id} has invalid schema {meta.get('schema')!r}; expected {PDK_SCHEMA!r}"
        )
    dst_dir, preserved = _install_staged_pdk_dir(pdk_id, src_dir, prefix, quiet)
    log_info(f"  [local-pdk] {pdk_id} -> {dst_dir}", quiet)
    out: Dict[str, Any] = {
        "source": "local-pdk",
        "origin": str(src_dir),
        "path": str(dst_dir),
        "version": meta.get("version"),
        "schema": meta.get("schema"),
    }
    if preserved:
        out["preserved_overlays"] = preserved
    return out


def extract_pdk_archive(
    archive_path: Path, archive_type: str, pdk_id: str, prefix: Path, quiet: bool, sha256: Optional[str] = None
) -> Dict[str, Any]:
    """Extract a release PDK archive cleanly into <prefix>/pdks/<pdk_id>/ without double-nesting."""
    with tempfile.TemporaryDirectory(prefix=f"pa-pdk-{pdk_id}-") as td:
        tmp = Path(td)
        if archive_type == "zip":
            safe_extract_zip(archive_path, tmp)
        elif archive_type in ("tar.gz", "tgz"):
            safe_extract_tar(archive_path, tmp)
        else:
            raise RuntimeError(f"Unsupported PDK archive type: {archive_type}")

        if (tmp / pdk_id / "pdk.json").is_file():
            src_root = tmp / pdk_id
        elif (tmp / "pdk.json").is_file():
            src_root = tmp
        else:
            subdirs = [d for d in tmp.iterdir() if d.is_dir() and (d / "pdk.json").is_file()]
            if len(subdirs) == 1:
                src_root = subdirs[0]
            else:
                raise RuntimeError(f"PDK archive {archive_path.name} missing pdk.json at expected root")

        meta = json.loads((src_root / "pdk.json").read_text(encoding="utf-8"))
        if meta.get("schema") != PDK_SCHEMA:
            raise RuntimeError(
                f"PDK {pdk_id} archive has invalid schema {meta.get('schema')!r}; expected {PDK_SCHEMA!r}"
            )
        dst_dir, preserved = _install_staged_pdk_dir(pdk_id, src_root, prefix, quiet)

    log_info(f"  [installed] pdk {pdk_id} {meta.get('version')} -> {dst_dir}", quiet)
    out: Dict[str, Any] = {
        "source": "github-release",
        "version": meta.get("version"),
        "schema": meta.get("schema"),
        "sha256": sha256,
        "path": str(dst_dir),
    }
    if preserved:
        out["preserved_overlays"] = preserved
    return out


def _load_pdk_json_dict(pdk_dir: Path) -> Optional[Dict[str, Any]]:
    pjson = pdk_dir / "pdk.json"
    if not pjson.is_file():
        return None
    try:
        data = json.loads(pjson.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _entry_from_pdk_json_toa(
    pdk_dir: Path, pmeta: Optional[Dict[str, Any]], pdks_root_resolved: Path
) -> Optional[Dict[str, Any]]:
    """Build a TOA source/2 object entry directly from pdk.json -> toa (pdks v0.3.0+ single-root format)."""
    if not isinstance(pmeta, dict):
        return None
    toa_meta = pmeta.get("toa")
    if not isinstance(toa_meta, dict):
        return None
    obj_id = str(toa_meta.get("laylark_tech") or "").strip()
    if not obj_id:
        return None

    raw_obj_path = str(toa_meta.get("object_path") or "").strip().replace("\\", "/")
    if raw_obj_path:
        obj_rel = raw_obj_path
    else:
        lib_root = str(toa_meta.get("library_root") or "toa").strip().replace("\\", "/").strip("/")
        obj_rel = f"{lib_root}/{obj_id}" if lib_root else obj_id

    if obj_rel.startswith("/") or re.match(r"^[A-Za-z]:/", obj_rel):
        return None
    norm_rel = posixpath.normpath(obj_rel)
    if norm_rel in (".", "..") or norm_rel.startswith("../"):
        return None

    pdk_root = pdk_dir.resolve()
    target_dir = (pdk_root / norm_rel).resolve()
    if pdk_root not in target_dir.parents or not target_dir.is_dir():
        return None

    local_posix = target_dir.relative_to(pdks_root_resolved).as_posix()
    label = str(toa_meta.get("label") or f"{pdk_dir.name}-tech").strip() or f"{pdk_dir.name}-tech"
    entry: Dict[str, Any] = {
        "object": obj_id,
        "sources": [{"local": local_posix}],
        "label": label,
        "latest": True,
    }
    lic = pmeta.get("license")
    if isinstance(lic, str) and lic.strip():
        entry["license"] = lic.strip()
    return entry


def _resolve_pdk_toa_source_list_path(pdk_dir: Path, pmeta: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    """Return a legacy PDK's nested TOA source/2 list file if present, honoring pdk.json -> toa.source_list."""
    pdk_root = pdk_dir.resolve()
    meta = pmeta if pmeta is not None else _load_pdk_json_dict(pdk_dir)
    if isinstance(meta, dict):
        toa_meta = meta.get("toa")
        rel = toa_meta.get("source_list") if isinstance(toa_meta, dict) else None
        if isinstance(rel, str) and rel.strip():
            cand = (pdk_dir / rel.strip()).resolve()
            if pdk_root in cand.parents and cand.is_file():
                return cand
    default_list = pdk_dir / "toa" / "library.source.jsonl"
    return default_list if default_list.is_file() else None


def _rewrite_toa_source_entry(entry: Dict[str, Any], base_rel_posix: str) -> Dict[str, Any]:
    """Return a copy of a TOA source/2 object entry with relative local paths rewritten to <prefix>/pdks/."""
    rewritten = dict(entry)
    new_sources: List[Any] = []
    for src in entry.get("sources") or []:
        if not isinstance(src, dict):
            new_sources.append(src)
            continue
        item = dict(src)
        local_val = item.get("local")
        if isinstance(local_val, str) and local_val.strip():
            raw_loc = local_val.strip().replace("\\", "/")
            if raw_loc.startswith("/") or re.match(r"^[A-Za-z]:/", raw_loc):
                item["local"] = raw_loc
            else:
                norm = posixpath.normpath(f"{base_rel_posix}/{raw_loc}")
                if norm == ".." or norm.startswith("../"):
                    raise ValueError(f"Unsafe relative TOA local path {local_val!r} under {base_rel_posix!r}")
                item["local"] = norm
        new_sources.append(item)
    rewritten["sources"] = new_sources
    return rewritten


def _merge_toa_source_entry(entries_by_obj: Dict[str, Dict[str, Any]], rec: Dict[str, Any]) -> None:
    obj_id = rec["object"]
    existing = entries_by_obj.get(obj_id)
    if existing is None:
        entries_by_obj[obj_id] = rec
        return
    merged_sources = list(existing.get("sources") or [])
    for s in rec.get("sources") or []:
        if s not in merged_sources:
            merged_sources.append(s)
    existing["sources"] = merged_sources


def rebuild_pdks_toa_source_list(prefix: Path, quiet: bool = False) -> Optional[Dict[str, Any]]:
    """Aggregate installed PDK TOA objects into <prefix>/pdks/library.source.jsonl (source/2).

    Prefers pdk.json -> toa metadata (pdks v0.3.0+ single-root format, verifying the target object
    directory exists), with backward-compatible fallback to legacy nested <pdk_id>/toa/library.source.jsonl
    files and zero-error no-op behavior for older PDKs (v0.2.2) without TOA metadata.
    """
    pdks_root = prefix / "pdks"
    if not pdks_root.is_dir():
        return None

    out_path = pdks_root / "library.source.jsonl"
    entries_by_obj: Dict[str, Dict[str, Any]] = {}
    pdks_root_resolved = pdks_root.resolve()

    for pdk_dir in sorted(pdks_root.iterdir(), key=lambda p: p.name):
        if not pdk_dir.is_dir() or pdk_dir.name.startswith("."):
            continue
        pmeta = _load_pdk_json_dict(pdk_dir)

        # 1. Primary (pdks v0.3.0+): derive directly from pdk.json -> toa
        primary_rec = _entry_from_pdk_json_toa(pdk_dir, pmeta, pdks_root_resolved)
        if primary_rec is not None:
            _merge_toa_source_entry(entries_by_obj, primary_rec)
            continue

        # 2. Fallback: legacy nested <pdk_id>/toa/library.source.jsonl
        src_list = _resolve_pdk_toa_source_list_path(pdk_dir, pmeta)
        if src_list is None:
            continue
        base_rel_posix = src_list.resolve().parent.relative_to(pdks_root_resolved).as_posix()
        for raw_line in src_list.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if "toa" in rec and "object" not in rec:
                continue
            obj_id = rec.get("object")
            if not isinstance(obj_id, str) or not obj_id.strip():
                continue
            if not isinstance(rec.get("sources"), list):
                continue
            rewritten = _rewrite_toa_source_entry(rec, base_rel_posix)
            _merge_toa_source_entry(entries_by_obj, rewritten)

    if not entries_by_obj:
        if out_path.is_file():
            out_path.unlink()
        return None

    sorted_ids = sorted(entries_by_obj.keys())
    lines = ['{"toa":"source/2"}']
    for obj_id in sorted_ids:
        lines.append(json.dumps(entries_by_obj[obj_id], ensure_ascii=False))
    content = "\n".join(lines) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".library.source.jsonl.", suffix=".tmp", dir=str(pdks_root))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(str(tmp_path), str(out_path))
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    log_info(f"  [toa-index] {out_path} ({len(sorted_ids)} object(s))", quiet)
    return {
        "path": str(out_path),
        "schema": "source/2",
        "object_count": len(sorted_ids),
        "objects": sorted_ids,
    }


# ---------------------------------------------------------------------------
# Real Skills installation, verification, bundling, and agent harness syncing
# ---------------------------------------------------------------------------


def _should_skip_skill_relpath(rel_parts: Tuple[str, ...]) -> bool:
    if not rel_parts:
        return True
    for part in rel_parts[:-1]:
        if part.lower() in SKILL_SKIP_DIRS:
            return True
    fname = rel_parts[-1]
    if fname == SKILL_MARKER_NAME:
        return True
    if Path(fname).suffix.lower() in SKILL_SKIP_EXTS:
        return True
    return False


def copy_skill_tree(src_dir: Path, dst_dir: Path) -> int:
    if not (src_dir / "SKILL.md").is_file():
        raise RuntimeError(f"Skill directory missing SKILL.md: {src_dir}")
    if src_dir.resolve() == dst_dir.resolve():
        return sum(1 for f in dst_dir.rglob("*") if f.is_file() and f.name != SKILL_MARKER_NAME)
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for f in sorted(src_dir.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(src_dir)
        if _should_skip_skill_relpath(rel.parts):
            continue
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, target)
        count += 1
    if not (dst_dir / "SKILL.md").is_file():
        raise RuntimeError(f"Copied skill missing SKILL.md: {dst_dir}")
    return count


def extract_skill_subdir_from_archive(
    archive_path: Path, archive_type: str, subdir: Optional[str], dst_dir: Path
) -> int:
    with tempfile.TemporaryDirectory(prefix="pa-skill-extract-") as td:
        tmp = Path(td)
        if archive_type == "zip":
            safe_extract_zip(archive_path, tmp)
        elif archive_type in ("tar.gz", "tgz"):
            safe_extract_tar(archive_path, tmp)
        else:
            raise RuntimeError(f"Unsupported skill archive type: {archive_type}")

        if subdir:
            skill_root = (tmp / subdir).resolve()
            if not (skill_root / "SKILL.md").is_file():
                raise RuntimeError(f"Archive {archive_path.name} missing {subdir}/SKILL.md")
        else:
            candidates = sorted(tmp.rglob("SKILL.md"))
            if not candidates:
                raise RuntimeError(f"Archive {archive_path.name} contains no SKILL.md")
            skill_root = candidates[0].parent
        return copy_skill_tree(skill_root, dst_dir)


def skill_install_name(skill_id: str, spec: Optional[Dict[str, Any]] = None) -> str:
    """Return the deployed directory name for a skill under `<prefix>/skills/` and agent targets.

    Defaults to `skill_id` unless `spec["install_name"]` is set (e.g. `seancer` -> `seancer-client`)
    so the directory name matches the upstream SKILL.md frontmatter `name:`.
    """
    if isinstance(spec, dict):
        custom = spec.get("install_name")
        if custom is not None:
            if not isinstance(custom, str) or not custom.strip():
                raise ValueError(f"Invalid install_name {custom!r} for skill {skill_id!r}")
            name = custom.strip()
            if "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError(f"Invalid install_name {name!r} for skill {skill_id!r}")
            return name
    return skill_id


def write_skill_marker(
    skill_dir: Path,
    skill_name: str,
    version: str,
    source: str,
    sha256: Optional[str] = None,
    install_name: Optional[str] = None,
    release_tag: Optional[str] = None,
) -> None:
    marker: Dict[str, Any] = {
        "schema": "plain-analog-skill-marker/1",
        "managed_by": SKILL_MANAGED_BY,
        "skill": skill_name,
        "install_name": install_name or skill_name,
        "version": version,
        "source": source,
        "sha256": sha256,
        "installed_at": utc_now_iso(),
    }
    if release_tag:
        marker["release_tag"] = release_tag
    _write_text(skill_dir / SKILL_MARKER_NAME, json.dumps(marker, indent=2) + "\n", newline="\n")


def is_managed_skill_dir(skill_dir: Path, expected_skill: Optional[str] = None) -> bool:
    marker_path = skill_dir / SKILL_MARKER_NAME
    if not marker_path.is_file():
        return False
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
        if data.get("managed_by") != SKILL_MANAGED_BY:
            return False
        if expected_skill is not None:
            recorded = data.get("skill")
            if recorded is not None and recorded != expected_skill:
                return False
        return True
    except Exception:
        return False


def cleanup_legacy_managed_skill_dir(
    parent_dir: Path,
    legacy_name: str,
    install_name: str,
    dry_run: bool,
    quiet: bool,
) -> Optional[Path]:
    """Remove a stale PlainAnalog-managed `<parent_dir>/<legacy_name>` dir when renamed to `install_name`.

    Strictly requires a matching `.plain-analog-skill.json` provenance marker so unmanaged user
    directories are never modified or deleted.
    """
    if legacy_name == install_name:
        return None
    legacy_dir = parent_dir / legacy_name
    target_dir = parent_dir / install_name
    if not legacy_dir.is_dir():
        return None
    if legacy_dir.resolve() == target_dir.resolve():
        return None
    if not is_managed_skill_dir(legacy_dir, expected_skill=legacy_name):
        return None
    if not dry_run:
        shutil.rmtree(legacy_dir)
    log_info(
        f"  [migrate-skill] removed legacy managed dir {legacy_dir} (replaced by '{install_name}')",
        quiet,
    )
    return legacy_dir


def install_local_skill_override(
    skill_name: str,
    src_path: Path,
    dst_dir: Path,
    version: str,
    quiet: bool,
    install_name: Optional[str] = None,
) -> Dict[str, Any]:
    dir_name = install_name or dst_dir.name
    if not src_path.exists():
        raise RuntimeError(f"--local-skill {skill_name}={src_path} does not exist")
    if src_path.is_dir():
        count = copy_skill_tree(src_path, dst_dir)
        write_skill_marker(
            dst_dir, skill_name, version, source=f"local-dir:{src_path}", install_name=dir_name
        )
        log_info(f"  [local-skill] {skill_name} -> {dst_dir} ({count} files)", quiet)
        return {
            "source": "local-dir",
            "origin": str(src_path),
            "install_name": dir_name,
            "path": str(dst_dir / "SKILL.md"),
            "version": version,
            "file_count": count,
        }
    if src_path.is_file():
        lower = src_path.name.lower()
        arc_type = "zip" if lower.endswith(".zip") else ("tar.gz" if lower.endswith((".tar.gz", ".tgz")) else "")
        if not arc_type:
            raise RuntimeError(f"Unsupported --local-skill archive format: {src_path}")
        digest = sha256_file(src_path)
        count = extract_skill_subdir_from_archive(src_path, arc_type, None, dst_dir)
        write_skill_marker(
            dst_dir,
            skill_name,
            version,
            source=f"local-archive:{src_path.name}",
            sha256=digest,
            install_name=dir_name,
        )
        log_info(f"  [local-skill] {skill_name} extracted -> {dst_dir} ({count} files)", quiet)
        return {
            "source": "local-archive",
            "origin": str(src_path),
            "install_name": dir_name,
            "path": str(dst_dir / "SKILL.md"),
            "version": version,
            "sha256": digest,
            "file_count": count,
        }
    raise RuntimeError(f"Unsupported --local-skill path for {skill_name}: {src_path}")


def resolve_effective_skill_targets(
    skills_targets: List[str], skills_dirs: List[Path], dry_run: bool
) -> List[str]:
    """Determine effective --skills-target values when omitted.

    Defaults to ['none'] on dry-run or when explicit --skills-dir path(s) are
    provided without --skills-target; otherwise defaults to ['auto'].
    """
    if skills_targets:
        return list(skills_targets)
    if dry_run or skills_dirs:
        return ["none"]
    return ["auto"]


def resolve_skill_target_dirs(
    targets: List[str],
    custom_dirs: List[Path],
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
) -> List[Path]:
    h = (home or Path.home()).expanduser().resolve()
    work = (cwd or Path.cwd()).resolve()
    resolved: List[Path] = []

    def _add(p: Path) -> None:
        rp = p.expanduser().resolve()
        if rp not in resolved:
            resolved.append(rp)

    tokens: List[str] = []
    for raw in targets:
        for tok in raw.split(","):
            t = tok.strip().lower()
            if t:
                tokens.append(t)

    for tok in tokens:
        if tok == "none":
            continue
        if tok == "auto":
            for parent, skills_sub in (
                (h / ".codex", h / ".codex" / "skills"),
                (h / ".claude", h / ".claude" / "skills"),
                (h / ".agents", h / ".agents" / "skills"),
                (work / ".agents", work / ".agents" / "skills"),
            ):
                if parent.is_dir():
                    _add(skills_sub)
        elif tok == "codex":
            _add(h / ".codex" / "skills")
        elif tok == "claude":
            _add(h / ".claude" / "skills")
        elif tok == "agents":
            _add(h / ".agents" / "skills")
        elif tok == "project":
            _add(work / ".agents" / "skills")
        else:
            raise ValueError(
                f"Unknown --skills-target {tok!r}; expected one of auto, none, codex, claude, agents, project"
            )

    for cdir in custom_dirs:
        _add(cdir)

    return resolved


def sync_skills_to_targets(
    prefix: Path,
    skill_names: List[str],
    target_dirs: List[Path],
    dry_run: bool,
    quiet: bool,
    skill_dir_names: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, List[str]], List[str]]:
    deployed: Dict[str, List[str]] = {name: [] for name in skill_names}
    warnings: List[str] = []
    skills_root = prefix / "skills"

    for tdir in target_dirs:
        for name in skill_names:
            dir_name = (skill_dir_names or {}).get(name, name)
            src_dir = skills_root / dir_name
            if not dry_run and not (src_dir / "SKILL.md").is_file():
                continue
            dst_dir = tdir / dir_name
            if dst_dir.exists() and not is_managed_skill_dir(dst_dir):
                msg = (
                    f"Skipping skill sync '{dir_name}' -> {dst_dir}: directory already exists without "
                    f"PlainAnalog marker ({SKILL_MARKER_NAME}); refusing to overwrite user skill"
                )
                warnings.append(msg)
                log_info(f"  [warn] {msg}", quiet)
                # Still retire any stale PlainAnalog-managed legacy dir (e.g. `seancer/`) so no duplicate lingers
                cleanup_legacy_managed_skill_dir(tdir, name, dir_name, dry_run=dry_run, quiet=quiet)
                continue
            if not dry_run:
                tdir.mkdir(parents=True, exist_ok=True)
                if dst_dir.exists():
                    shutil.rmtree(dst_dir)
                shutil.copytree(src_dir, dst_dir)
                log_info(f"  [sync-skill] {dir_name} -> {dst_dir}", quiet)
            cleanup_legacy_managed_skill_dir(tdir, name, dir_name, dry_run=dry_run, quiet=quiet)
            deployed[name].append(str(dst_dir / "SKILL.md"))

    if not dry_run:
        deployed_file = skills_root / "deployed.json"
        skills_root.mkdir(parents=True, exist_ok=True)
        prev_skills: Dict[str, List[str]] = {}
        if deployed_file.is_file():
            try:
                prev_data = json.loads(deployed_file.read_text(encoding="utf-8"))
                prev_skills = prev_data.get("skills", {})
            except Exception:
                prev_skills = {}
        merged: Dict[str, List[str]] = {}
        for k in set(prev_skills) | set(deployed):
            seen: List[str] = []
            for p in prev_skills.get(k, []) + deployed.get(k, []):
                if p not in seen and Path(p).is_file():
                    seen.append(p)
            if seen:
                merged[k] = seen
        ledger = {
            "schema": "plain-analog-skills-deployed/1",
            "updated_at": utc_now_iso(),
            "targets": [str(t) for t in target_dirs],
            "skills": merged,
        }
        _write_text(deployed_file, json.dumps(ledger, indent=2) + "\n", newline="\n")

    return deployed, warnings


def install_skills_into_prefix(
    skills_index: Dict[str, Any],
    prefix: Path,
    mode: str,
    bundle_root: Optional[Path],
    local_skills: Dict[str, Path],
    skills_targets: List[str],
    skills_dirs: List[Path],
    cache_dir: Path,
    dry_run: bool,
    quiet: bool,
    selected_tools: Optional[List[str]] = None,
    remote_bundled_skills: Optional[Dict[str, str]] = None,
    write_skills_index_payload: bool = False,
) -> Dict[str, Any]:
    skills_root = prefix / "skills"
    installed: Dict[str, Any] = {}
    actions: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if not dry_run:
        skills_root.mkdir(parents=True, exist_ok=True)
        src_skills_meta_dir = (bundle_root / "skills") if (bundle_root and (bundle_root / "skills").is_dir()) else (SCRIPT_DIR / "skills")
        if write_skills_index_payload:
            _write_text(skills_root / "index.json", json.dumps(skills_index, indent=2) + "\n", newline="\n")
            readme_f = src_skills_meta_dir / "README.md"
            if readme_f.is_file() and readme_f.resolve() != (skills_root / "README.md").resolve():
                shutil.copy2(readme_f, skills_root / "README.md")
        else:
            for meta_name in ("index.json", "README.md"):
                mf = src_skills_meta_dir / meta_name
                if mf.is_file() and mf.resolve() != (skills_root / meta_name).resolve():
                    shutil.copy2(mf, skills_root / meta_name)

    skill_entries = skills_index.get("skills", {})
    install_name_to_id: Dict[str, str] = {
        skill_install_name(k, v): k for k, v in skill_entries.items()
    }
    normalized_local_skills: Dict[str, Path] = {}
    for raw_k, raw_v in local_skills.items():
        canonical_k = raw_k if raw_k in skill_entries else install_name_to_id.get(raw_k, raw_k)
        normalized_local_skills[canonical_k] = raw_v

    ordered_names = list(skill_entries.keys())
    for extra in normalized_local_skills:
        if extra not in ordered_names:
            ordered_names.append(extra)

    selected_tools_set = set(selected_tools) if selected_tools is not None else None
    skill_dir_names: Dict[str, str] = {}
    for sname in ordered_names:
        spec = skill_entries.get(sname, {})
        ver = str(spec.get("tool_version") or "local")
        dir_name = skill_install_name(sname, spec)
        skill_dir_names[sname] = dir_name
        dst_dir = skills_root / dir_name

        bound_tool = spec.get("tool")
        if (
            selected_tools_set is not None
            and isinstance(bound_tool, str)
            and bound_tool.strip()
            and bound_tool not in selected_tools_set
            and sname not in normalized_local_skills
        ):
            actions.append({
                "skill": sname,
                "install_name": dir_name,
                "action": "skip_unselected_toolbox",
                "tool": bound_tool,
            })
            continue

        if sname in normalized_local_skills:
            actions.append({
                "skill": sname,
                "install_name": dir_name,
                "action": "local-skill",
                "source": str(normalized_local_skills[sname]),
            })
            if not dry_run:
                installed[sname] = install_local_skill_override(
                    sname, normalized_local_skills[sname], dst_dir, ver, quiet, install_name=dir_name
                )
                cleanup_legacy_managed_skill_dir(skills_root, sname, dir_name, dry_run=False, quiet=quiet)
            continue

        if mode == "offline" and bundle_root is not None:
            bundled_skill_dir = bundle_root / "skills" / dir_name
            if not (bundled_skill_dir / "SKILL.md").is_file() and dir_name != sname:
                # Backwards compatibility with older offline bundles staged under legacy skill key
                legacy_bundled = bundle_root / "skills" / sname
                if (legacy_bundled / "SKILL.md").is_file():
                    bundled_skill_dir = legacy_bundled
            if (bundled_skill_dir / "SKILL.md").is_file():
                actions.append({
                    "skill": sname,
                    "install_name": dir_name,
                    "action": "install_from_bundle",
                    "source": str(bundled_skill_dir),
                })
                if not dry_run:
                    count = copy_skill_tree(bundled_skill_dir, dst_dir)
                    write_skill_marker(
                        dst_dir,
                        sname,
                        ver,
                        source="offline-bundle",
                        install_name=dir_name,
                        release_tag=spec.get("release_tag"),
                    )
                    cleanup_legacy_managed_skill_dir(skills_root, sname, dir_name, dry_run=False, quiet=quiet)
                    log_info(f"  [skill] {dir_name} ({ver}) <- bundle ({count} files)", quiet)
                    installed[sname] = {
                        "source": "offline-bundle",
                        "install_name": dir_name,
                        "path": str(dst_dir / "SKILL.md"),
                        "version": ver,
                        "release_tag": spec.get("release_tag"),
                        "file_count": count,
                    }
                continue
            if spec.get("status") == "upcoming":
                msg = f"Skipping skill '{sname}' (status=upcoming; not in bundle; pass --local-skill {sname}=<dir>)"
                warnings.append(msg)
                actions.append({"skill": sname, "install_name": dir_name, "action": "skip_upcoming", "note": msg})
                log_info(f"  [skip] {msg}", quiet)
                continue
            msg = f"Skill '{sname}' not present inside offline bundle {bundle_root}"
            warnings.append(msg)
            actions.append({"skill": sname, "install_name": dir_name, "action": "missing_in_bundle", "note": msg})
            log_info(f"  [warn] {msg}", quiet)
            continue

        # Online mode
        if spec.get("status") == "upcoming":
            msg = f"Skipping skill '{sname}' (status=upcoming). Supply --local-skill {sname}=<dir> to install locally."
            warnings.append(msg)
            actions.append({"skill": sname, "install_name": dir_name, "action": "skip_upcoming", "note": msg})
            log_info(f"  [skip] {msg}", quiet)
            continue

        stype = spec.get("source_type")
        if stype == "bundled_local":
            remote_src = (remote_bundled_skills or {}).get(sname)
            if isinstance(remote_src, str) and remote_src.strip():
                if _is_url(remote_src):
                    actions.append({
                        "skill": sname,
                        "install_name": dir_name,
                        "action": "download_remote_bundled_skill",
                        "url": remote_src,
                    })
                    if dry_run:
                        continue
                    try:
                        skill_text = _fetch_text_from_url(remote_src, timeout=30)
                        if dst_dir.exists():
                            shutil.rmtree(dst_dir)
                        dst_dir.mkdir(parents=True, exist_ok=True)
                        _write_text(dst_dir / "SKILL.md", skill_text, newline="\n")
                        write_skill_marker(
                            dst_dir,
                            sname,
                            ver,
                            source="remote-latest",
                            install_name=dir_name,
                            release_tag=spec.get("release_tag"),
                        )
                        cleanup_legacy_managed_skill_dir(skills_root, sname, dir_name, dry_run=False, quiet=quiet)
                        log_info(f"  [skill] {dir_name} ({ver}) <- {remote_src}", quiet)
                        installed[sname] = {
                            "source": "remote-latest",
                            "install_name": dir_name,
                            "path": str(dst_dir / "SKILL.md"),
                            "version": ver,
                            "release_tag": spec.get("release_tag"),
                            "file_count": 1,
                        }
                        continue
                    except Exception as exc:
                        warnings.append(
                            f"Could not fetch remote skill '{sname}' from {remote_src} ({exc}); falling back to local copy"
                        )
                else:
                    rpath = Path(remote_src).expanduser().resolve()
                    if (rpath / "SKILL.md").is_file():
                        actions.append({
                            "skill": sname,
                            "install_name": dir_name,
                            "action": "install_bundled_local",
                            "source": str(rpath),
                        })
                        if not dry_run:
                            count = copy_skill_tree(rpath, dst_dir)
                            write_skill_marker(
                                dst_dir,
                                sname,
                                ver,
                                source="remote-latest",
                                install_name=dir_name,
                                release_tag=spec.get("release_tag"),
                            )
                            cleanup_legacy_managed_skill_dir(skills_root, sname, dir_name, dry_run=False, quiet=quiet)
                            log_info(f"  [skill] {dir_name} ({ver}) -> {dst_dir} ({count} files)", quiet)
                            installed[sname] = {
                                "source": "remote-latest",
                                "install_name": dir_name,
                                "path": str(dst_dir / "SKILL.md"),
                                "version": ver,
                                "release_tag": spec.get("release_tag"),
                                "file_count": count,
                            }
                        continue
            local_rel = spec.get("local_path") or f"skills/{sname}"
            src_dir = (SCRIPT_DIR / local_rel).resolve()
            actions.append({
                "skill": sname,
                "install_name": dir_name,
                "action": "install_bundled_local",
                "source": str(src_dir),
            })
            if not dry_run:
                count = copy_skill_tree(src_dir, dst_dir)
                write_skill_marker(
                    dst_dir,
                    sname,
                    ver,
                    source="bundled-local",
                    install_name=dir_name,
                    release_tag=spec.get("release_tag"),
                )
                cleanup_legacy_managed_skill_dir(skills_root, sname, dir_name, dry_run=False, quiet=quiet)
                log_info(f"  [skill] {dir_name} ({ver}) -> {dst_dir} ({count} files)", quiet)
                installed[sname] = {
                    "source": "bundled-local",
                    "install_name": dir_name,
                    "path": str(dst_dir / "SKILL.md"),
                    "version": ver,
                    "release_tag": spec.get("release_tag"),
                    "file_count": count,
                }
            continue

        src_arc = spec.get("source_archive")
        if isinstance(src_arc, dict) and src_arc.get("url"):
            actions.append({
                "skill": sname,
                "install_name": dir_name,
                "action": "download_and_extract_skill",
                "url": src_arc["url"],
                "sha256": src_arc["sha256"],
            })
            if not dry_run:
                arc_file = download_verified(
                    src_arc["url"],
                    src_arc["sha256"],
                    cache_dir,
                    src_arc["filename"],
                    quiet=quiet,
                    expected_size=src_arc.get("size"),
                )
                count = extract_skill_subdir_from_archive(
                    arc_file, src_arc["archive_type"], src_arc.get("extract_subdir"), dst_dir
                )
                write_skill_marker(
                    dst_dir,
                    sname,
                    ver,
                    source="upstream-archive",
                    sha256=src_arc["sha256"],
                    install_name=dir_name,
                    release_tag=spec.get("release_tag"),
                )
                cleanup_legacy_managed_skill_dir(skills_root, sname, dir_name, dry_run=False, quiet=quiet)
                log_info(f"  [skill] {dir_name} ({ver}) verified & installed -> {dst_dir} ({count} files)", quiet)
                installed[sname] = {
                    "source": "upstream-archive",
                    "install_name": dir_name,
                    "path": str(dst_dir / "SKILL.md"),
                    "version": ver,
                    "release_tag": spec.get("release_tag"),
                    "sha256": src_arc["sha256"],
                    "file_count": count,
                }
            continue

        msg = f"No installable archive defined for skill '{sname}'"
        warnings.append(msg)
        actions.append({"skill": sname, "install_name": dir_name, "action": "skip_no_source", "note": msg})

    # Target sync
    effective_targets = resolve_effective_skill_targets(skills_targets, skills_dirs, dry_run)
    target_dirs = resolve_skill_target_dirs(effective_targets, skills_dirs)
    installed_names = list(installed.keys()) if not dry_run else [
        a["skill"] for a in actions if a["action"] not in ("skip_upcoming", "missing_in_bundle", "skip_no_source", "skip_unselected_toolbox")
    ]
    deployed_map, sync_warnings = sync_skills_to_targets(
        prefix,
        installed_names,
        target_dirs,
        dry_run=dry_run,
        quiet=quiet,
        skill_dir_names=skill_dir_names,
    )
    warnings.extend(sync_warnings)

    return {
        "schema": "plain-analog-skills-install/1",
        "ok": True,
        "mode": mode,
        "dry_run": dry_run,
        "prefix": str(prefix),
        "actions": actions,
        "installed_skills": installed,
        "target_dirs": [str(t) for t in target_dirs],
        "deployed_targets": deployed_map,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Toolboxes & profile resolution helpers
# ---------------------------------------------------------------------------


def normalize_profile_name(manifest: Dict[str, Any], profile_name: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Resolve profile aliases (e.g. 'minimal' -> 'core'). Returns (canonical_name, alias_from)."""
    if not profile_name:
        return None, None
    profiles = manifest.get("profiles") or {}
    if profile_name == "custom":
        return "custom", None
    spec = profiles.get(profile_name)
    if not isinstance(spec, dict):
        raise RuntimeError(f"Unknown profile {profile_name!r}; expected one of {list(profiles.keys())}")
    alias_of = spec.get("alias_of")
    if isinstance(alias_of, str) and alias_of in profiles:
        return alias_of, profile_name
    return profile_name, None


def default_profile_name(manifest: Dict[str, Any]) -> str:
    profiles = manifest.get("profiles") or {}
    if DEFAULT_PROFILE in profiles:
        return DEFAULT_PROFILE
    if "minimal" in profiles:
        return "minimal"
    return next(iter(profiles.keys()), DEFAULT_PROFILE)


def parse_toolbox_tokens(raw_items: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for raw in raw_items or []:
        for tok in str(raw).split(","):
            t = tok.strip()
            if t and t not in out:
                out.append(t)
    return out


def tool_to_toolbox_map(manifest: Dict[str, Any]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for tb_id, tb_spec in (manifest.get("toolboxes") or {}).items():
        if isinstance(tb_spec, dict):
            for tid in tb_spec.get("tools") or []:
                mapping.setdefault(tid, tb_id)
    return mapping


def get_required_toolboxes(manifest: Dict[str, Any]) -> List[str]:
    return [
        tb_id
        for tb_id, tb_spec in (manifest.get("toolboxes") or {}).items()
        if isinstance(tb_spec, dict) and bool(tb_spec.get("required", False))
    ]


def get_profile_toolboxes(manifest: Dict[str, Any], profile_name: str) -> List[str]:
    profiles = manifest.get("profiles") or {}
    canon, _ = normalize_profile_name(manifest, profile_name)
    prof = profiles.get(canon or profile_name) or {}
    if isinstance(prof.get("toolboxes"), list) and prof["toolboxes"]:
        return list(prof["toolboxes"])
    # Fallback for minimal synthetic manifests in unit tests lacking a top-level toolboxes block
    tmap = tool_to_toolbox_map(manifest)
    derived: List[str] = []
    for tid in prof.get("tools") or []:
        tb = tmap.get(tid)
        if tb and tb not in derived:
            derived.append(tb)
    return derived


def expand_toolboxes_to_tools(manifest: Dict[str, Any], toolbox_ids: List[str]) -> List[str]:
    toolboxes = manifest.get("toolboxes") or {}
    tool_set: set = set()
    for tb_id in toolbox_ids:
        tb_spec = toolboxes.get(tb_id)
        if not isinstance(tb_spec, dict):
            raise RuntimeError(f"Unknown toolbox {tb_id!r}; expected one of {list(toolboxes.keys())}")
        for tid in tb_spec.get("tools") or []:
            tool_set.add(tid)
    # Emit in manifest['tools'] declaration order for deterministic output
    ordered = [tid for tid in (manifest.get("tools") or {}) if tid in tool_set]
    for tid in sorted(tool_set):
        if tid not in ordered:
            ordered.append(tid)
    return ordered


def _order_toolboxes(manifest: Dict[str, Any], toolbox_ids: List[str]) -> List[str]:
    known = list((manifest.get("toolboxes") or {}).keys())
    selected = set(toolbox_ids)
    ordered = [tb for tb in known if tb in selected]
    for tb in toolbox_ids:
        if tb not in ordered:
            ordered.append(tb)
    return ordered


def resolve_toolbox_and_profile(
    manifest: Dict[str, Any],
    explicit_profile: Optional[str],
    explicit_toolboxes: Optional[List[str]],
    *,
    prior_profile: Optional[str] = None,
    prior_toolboxes: Optional[List[str]] = None,
    is_upgrade: bool = False,
    quiet: bool = False,
) -> Dict[str, Any]:
    """Resolve effective (profile, pdk_base_profile, toolboxes, tools) for install or upgrade."""
    toolboxes_cfg = manifest.get("toolboxes") or {}
    profiles_cfg = manifest.get("profiles") or {}
    def_prof = default_profile_name(manifest)
    req_tbs = get_required_toolboxes(manifest)

    tokens = parse_toolbox_tokens(explicit_toolboxes)
    expanded_explicit: List[str] = []
    for tok in tokens:
        if tok.lower() == "all":
            for tb_id, tb_spec in toolboxes_cfg.items():
                if isinstance(tb_spec, dict) and tb_spec.get("online_only"):
                    continue
                if tb_id not in expanded_explicit:
                    expanded_explicit.append(tb_id)
        else:
            if tok not in toolboxes_cfg:
                raise RuntimeError(
                    f"Unknown --toolbox {tok!r}; expected 'all' or one of: {', '.join(toolboxes_cfg.keys())}"
                )
            if tok not in expanded_explicit:
                expanded_explicit.append(tok)

    canon_explicit_profile, alias_from = normalize_profile_name(manifest, explicit_profile)
    auto_added: List[str] = []

    if canon_explicit_profile and not expanded_explicit:
        # Pure profile install/upgrade
        eff_profile = canon_explicit_profile
        pdk_base_profile = canon_explicit_profile
        if toolboxes_cfg:
            eff_tbs = get_profile_toolboxes(manifest, canon_explicit_profile)
            eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
        else:
            eff_tbs = []
            eff_tools = list((profiles_cfg.get(canon_explicit_profile) or {}).get("tools") or [])
    elif canon_explicit_profile and expanded_explicit:
        # Overlay mode: --profile <p> + --toolbox <tb>
        base_tbs = get_profile_toolboxes(manifest, canon_explicit_profile)
        merged = list(base_tbs)
        for tb in expanded_explicit:
            if tb not in merged:
                merged.append(tb)
        for rtb in req_tbs:
            if rtb not in merged:
                merged.insert(0, rtb)
                auto_added.append(rtb)
        eff_tbs = _order_toolboxes(manifest, merged)
        eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
        pdk_base_profile = canon_explicit_profile
        eff_profile = canon_explicit_profile if set(eff_tbs) == set(base_tbs) else "custom"
    elif expanded_explicit:
        # Toolbox-only mode: on upgrade, incrementally append to prior toolboxes; on install, start from explicit only
        base_list: List[str] = []
        if is_upgrade:
            if prior_toolboxes:
                base_list = [tb for tb in prior_toolboxes if tb in toolboxes_cfg]
            elif prior_profile and prior_profile in profiles_cfg:
                base_list = get_profile_toolboxes(manifest, prior_profile)
            else:
                base_list = get_profile_toolboxes(manifest, def_prof)
        merged = list(base_list)
        for tb in expanded_explicit:
            if tb not in merged:
                merged.append(tb)
        for rtb in req_tbs:
            if rtb not in merged:
                merged.insert(0, rtb)
                auto_added.append(rtb)
        eff_tbs = _order_toolboxes(manifest, merged)
        eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
        eff_profile = "custom"
        pdk_base_profile = def_prof
    else:
        # Neither --profile nor --toolbox passed
        if is_upgrade:
            if prior_toolboxes and toolboxes_cfg:
                valid_prior = [tb for tb in prior_toolboxes if tb in toolboxes_cfg]
                for rtb in req_tbs:
                    if rtb not in valid_prior:
                        valid_prior.insert(0, rtb)
                eff_tbs = _order_toolboxes(manifest, valid_prior)
                eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
                if prior_profile in profiles_cfg:
                    canon_p, _ = normalize_profile_name(manifest, prior_profile)
                    eff_profile = canon_p or def_prof
                    pdk_base_profile = eff_profile
                else:
                    eff_profile = "custom"
                    pdk_base_profile = def_prof
            elif prior_profile and prior_profile in profiles_cfg:
                canon_p, _ = normalize_profile_name(manifest, prior_profile)
                eff_profile = canon_p or def_prof
                pdk_base_profile = eff_profile
                if toolboxes_cfg:
                    eff_tbs = get_profile_toolboxes(manifest, eff_profile)
                    eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
                else:
                    eff_tbs = []
                    eff_tools = list((profiles_cfg.get(eff_profile) or {}).get("tools") or [])
            else:
                eff_profile = def_prof
                pdk_base_profile = def_prof
                if toolboxes_cfg:
                    eff_tbs = get_profile_toolboxes(manifest, eff_profile)
                    eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
                else:
                    eff_tbs = []
                    eff_tools = list((profiles_cfg.get(eff_profile) or {}).get("tools") or [])
        else:
            eff_profile = def_prof
            pdk_base_profile = def_prof
            if toolboxes_cfg:
                eff_tbs = get_profile_toolboxes(manifest, eff_profile)
                eff_tools = expand_toolboxes_to_tools(manifest, eff_tbs)
            else:
                eff_tbs = []
                eff_tools = list((profiles_cfg.get(eff_profile) or {}).get("tools") or [])

    for rtb in auto_added:
        log_info(f"  [toolbox] auto-included required foundation toolbox '{rtb}'", quiet)
    if alias_from:
        log_info(f"  [profile] mapped compatibility alias '{alias_from}' -> '{eff_profile}'", quiet)

    return {
        "profile": eff_profile,
        "pdk_base_profile": pdk_base_profile,
        "toolboxes": eff_tbs,
        "tools": eff_tools,
        "auto_added_required": auto_added,
        "alias_from": alias_from,
    }


def _estimate_tool_platform_bytes(spec: Dict[str, Any], plat: str, cp: str) -> Tuple[int, bool]:
    """Return (approx_bytes, available_on_platform) for a tool on (plat, cp)."""
    total = 0
    avail = False
    arts = spec.get("artifacts") or {}
    if plat in arts and isinstance(arts[plat], dict):
        art = arts[plat]
        if isinstance(art.get("size"), int) and art["size"] > 0:
            total += art["size"]
            avail = True
        elif art.get("acquisition") in ("bundle_or_source_or_system", "system"):
            src = spec.get("source") or {}
            if isinstance(src.get("size"), int) and src["size"] > 0:
                total += src["size"]
            avail = True
    wheels = (spec.get("python_wheels") or {}).get(plat) or {}
    if wheels:
        w = wheels.get(cp) or next(iter(wheels.values()), None)
        if isinstance(w, dict) and isinstance(w.get("size"), int):
            total += w["size"]
            avail = True
    eng = (spec.get("engine_artifacts") or {}).get(plat)
    if isinstance(eng, dict) and isinstance(eng.get("size"), int):
        total += eng["size"]
        avail = True
    osdi = (spec.get("osdi_artifacts") or {}).get(plat)
    if isinstance(osdi, dict) and isinstance(osdi.get("size"), int):
        total += osdi["size"]
        avail = True
    if spec.get("packaging") == "python-venv":
        avail = True
    return total, avail


def parse_min_python(ver_str: str) -> Tuple[int, int]:
    parts = [int(p) for p in str(ver_str).strip().split(".")[:2]]
    if len(parts) < 2:
        raise ValueError(f"Invalid min_python specification: {ver_str!r}")
    return parts[0], parts[1]


def check_selected_min_python(
    manifest: Dict[str, Any],
    eff_toolboxes: Optional[Sequence[str]],
    selected_tools: Optional[Sequence[str]],
    current_version: Optional[Tuple[int, int]] = None,
) -> None:
    """Enforce min_python only when a selected toolbox or tool requires a newer Python."""
    cur = current_version or (sys.version_info.major, sys.version_info.minor)
    tb_cfg = manifest.get("toolboxes") or {}
    tools_cfg = manifest.get("tools") or {}
    for tb_id in eff_toolboxes or []:
        tb_spec = tb_cfg.get(tb_id)
        if isinstance(tb_spec, dict) and tb_spec.get("min_python"):
            req = parse_min_python(str(tb_spec["min_python"]))
            if cur < req:
                raise RuntimeError(
                    f"Toolbox '{tb_id}' requires Python >= {req[0]}.{req[1]}, "
                    f"but current interpreter is Python {cur[0]}.{cur[1]}. "
                    f"Re-run with Python {req[0]}.{req[1]}+ or omit '--toolbox {tb_id}'."
                )
    for tid in selected_tools or []:
        tspec = tools_cfg.get(tid)
        if isinstance(tspec, dict) and tspec.get("min_python"):
            req = parse_min_python(str(tspec["min_python"]))
            if cur < req:
                raise RuntimeError(
                    f"Tool '{tid}' requires Python >= {req[0]}.{req[1]}, "
                    f"but current interpreter is Python {cur[0]}.{cur[1]}."
                )


def check_offline_online_only_guard(
    manifest: Dict[str, Any],
    eff_toolboxes: Optional[Sequence[str]],
    selected_tools: Optional[Sequence[str]],
) -> None:
    """Hard-reject online-only toolboxes/tools in offline mode before mutating disk or ledgers."""
    tb_cfg = manifest.get("toolboxes") or {}
    tools_cfg = manifest.get("tools") or {}
    t2tb = tool_to_toolbox_map(manifest)
    bad_tbs: List[str] = []
    for tb_id in eff_toolboxes or []:
        tb_spec = tb_cfg.get(tb_id)
        if isinstance(tb_spec, dict) and tb_spec.get("online_only"):
            if tb_id not in bad_tbs:
                bad_tbs.append(tb_id)
    for tid in selected_tools or []:
        tspec = tools_cfg.get(tid)
        if isinstance(tspec, dict) and tspec.get("online_only"):
            owner = t2tb.get(tid) or tid
            if owner not in bad_tbs:
                bad_tbs.append(owner)
    if bad_tbs:
        names = ", ".join(bad_tbs)
        raise RuntimeError(
            f"Online-only toolbox(es) [{names}] are never bundled in offline bundles and cannot be "
            f"installed in '--mode offline'. Install or upgrade them online via "
            f"'--mode online --toolbox {','.join(bad_tbs)}' (requires network access)."
        )


def venv_python_path(venv_dir: Path, plat: str) -> Path:
    if is_windows_platform(plat):
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def install_venv_wrapper(prefix: Path, venv_name: str, wrapper_name: str, plat: str) -> Path:
    bin_dir = prefix / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    posix_path = bin_dir / wrapper_name
    posix_content = (
        "#!/usr/bin/env sh\n"
        f"# PlainAnalog managed Python venv launcher for {venv_name}\n"
        'SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
        'PREFIX="$(CDPATH= cd -- "${SCRIPT_DIR}/.." && pwd)"\n'
        f'exec "${{PREFIX}}/engines/{venv_name}/venv/bin/python" "$@"\n'
    )
    _write_text(posix_path, posix_content, newline="\n")
    mark_executable(posix_path)
    if is_windows_platform(plat):
        cmd_path = bin_dir / f"{wrapper_name}.cmd"
        cmd_content = (
            "@echo off\r\n"
            "setlocal\r\n"
            f'"%~dp0..\\engines\\{venv_name}\\venv\\Scripts\\python.exe" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
        )
        _write_text(cmd_path, cmd_content, newline="")
        return cmd_path
    return posix_path


def install_python_venv_tool(
    tid: str,
    spec: Dict[str, Any],
    prefix: Path,
    plat: str,
    cache_dir: Path,
    quiet: bool,
) -> Dict[str, Any]:
    """Create/reuse an isolated managed venv under <prefix>/engines/<venv_name>/venv/ and pip-install pinned packages."""
    venv_name = str(spec.get("venv_name") or tool_to_toolbox_map({"toolboxes": {}}).get(tid) or tid)
    pip_packages = [str(p) for p in (spec.get("pip_packages") or []) if str(p).strip()]
    if not pip_packages:
        raise RuntimeError(f"Tool '{tid}' uses packaging=python-venv but declares no pip_packages")
    only_binary = bool(spec.get("pip_only_binary", True))

    venv_dir = prefix / "engines" / venv_name / "venv"
    venv_py = venv_python_path(venv_dir, plat)
    if not venv_py.is_file():
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        log_info(f"  [venv] creating managed Python environment -> {venv_dir}", quiet)
        proc_v = subprocess.run(
            [sys.executable, "-m", "venv", str(venv_dir)],
            capture_output=True,
            text=True,
        )
        if proc_v.returncode != 0 or not venv_py.is_file():
            raise RuntimeError(
                f"Failed to create managed venv for '{tid}' at {venv_dir}: "
                f"{(proc_v.stderr or proc_v.stdout).strip()}"
            )

    pip_cache = cache_dir / "pip"
    pip_cache.mkdir(parents=True, exist_ok=True)
    pip_cmd = [
        str(venv_py),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--cache-dir",
        str(pip_cache),
    ]
    if only_binary:
        pip_cmd.append("--only-binary=:all:")
    pip_cmd.extend(pip_packages)

    log_info(f"  [pip] installing {', '.join(pip_packages)} into {venv_dir}", quiet)
    proc_p = subprocess.run(pip_cmd, capture_output=True, text=True)
    if proc_p.returncode != 0:
        tail = (proc_p.stderr or proc_p.stdout).strip()[-1200:]
        raise RuntimeError(f"pip install failed for '{tid}' ({', '.join(pip_packages)}):\n{tail}")

    detected_ver: Optional[str] = spec.get("version")
    ic = spec.get("import_check")
    if isinstance(ic, dict) and ic.get("module"):
        mod = str(ic["module"])
        vattr = str(ic.get("version_attr") or "__version__")
        probe_code = (
            f"import importlib, json; m = importlib.import_module({mod!r}); "
            f"print(json.dumps({{'version': str(getattr(m, {vattr!r}, ''))}}))"
        )
        proc_i = subprocess.run([str(venv_py), "-c", probe_code], capture_output=True, text=True, timeout=60)
        if proc_i.returncode != 0:
            raise RuntimeError(
                f"Post-install import check failed for '{tid}' ({mod}): "
                f"{(proc_i.stderr or proc_i.stdout).strip()}"
            )
        try:
            payload = json.loads(proc_i.stdout.strip().splitlines()[-1])
            if payload.get("version"):
                detected_ver = str(payload["version"])
        except Exception:
            pass

    wrapper_path: Optional[Path] = None
    wrapper_name = spec.get("venv_wrapper")
    if isinstance(wrapper_name, str) and wrapper_name.strip():
        wrapper_path = install_venv_wrapper(prefix, venv_name, wrapper_name.strip(), plat)

    log_info(
        f"  [installed] {tid} {detected_ver or spec['version']} -> {venv_dir}"
        + (f" (launcher: {wrapper_path.name})" if wrapper_path else ""),
        quiet,
    )
    info: Dict[str, Any] = {
        "version": detected_ver or spec["version"],
        "source": "pypi-venv",
        "venv": str(venv_dir),
        "python": str(venv_py),
        "pip_packages": pip_packages,
    }
    if wrapper_path is not None:
        info["wrapper"] = str(wrapper_path)
    return info


def probe_python_venv_tool(
    tid: str,
    spec: Dict[str, Any],
    prefix: Path,
    plat: str,
    toolbox_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Probe a managed Python venv tool for `doctor --json`."""
    venv_name = str(spec.get("venv_name") or toolbox_id or tid)
    venv_dir = prefix / "engines" / venv_name / "venv"
    venv_py = venv_python_path(venv_dir, plat)
    expected_ver = spec.get("version")
    required = bool(spec.get("required", False))
    m_status = spec.get("status", "available")
    details: Dict[str, Any] = {
        "venv": str(venv_dir),
        "toolbox": toolbox_id,
        "online_only": bool(spec.get("online_only", False)),
    }
    wrapper_name = spec.get("venv_wrapper")
    wrapper_path: Optional[Path] = None
    if isinstance(wrapper_name, str) and wrapper_name.strip():
        cand = prefix / "bin" / (f"{wrapper_name}.cmd" if is_windows_platform(plat) else wrapper_name)
        if cand.is_file():
            wrapper_path = cand
            details["wrapper"] = str(cand)
        else:
            details["wrapper_missing"] = str(cand)

    if not venv_py.is_file():
        return {
            "status": "missing",
            "required": required,
            "manifest_status": m_status,
            "source": "none",
            "path": None,
            "version": None,
            "expected_version": expected_ver,
            "details": details,
        }

    ic = spec.get("import_check") or {}
    mod = str(ic.get("module") or tid)
    vattr = str(ic.get("version_attr") or "__version__")
    details["module"] = mod
    probe_code = (
        f"import importlib, json; m = importlib.import_module({mod!r}); "
        f"print(json.dumps({{'version': str(getattr(m, {vattr!r}, '')), 'file': str(getattr(m, '__file__', ''))}}))"
    )
    rc, out, err = run_cmd([str(venv_py), "-c", probe_code], timeout=30)
    if rc != 0:
        details["returncode"] = rc
        details["stderr"] = (err or out)[:400]
        return {
            "status": "error",
            "required": required,
            "manifest_status": m_status,
            "source": "python_env",
            "path": str(venv_py),
            "version": None,
            "expected_version": expected_ver,
            "details": details,
        }

    parsed_ver: Optional[str] = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                if obj.get("version"):
                    parsed_ver = str(obj["version"])
                if obj.get("file"):
                    details["module_file"] = str(obj["file"])
                break
            except json.JSONDecodeError:
                pass
    return {
        "status": "ok",
        "required": required,
        "manifest_status": m_status,
        "source": "python_env",
        "path": str(venv_py),
        "version": parsed_ver,
        "expected_version": expected_ver,
        "details": details,
    }


def load_compatible_catalog(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    cpath = path or DEFAULT_COMPATIBLE
    if not cpath.is_file():
        return None
    return json.loads(cpath.read_text(encoding="utf-8"))


def verify_compatible_data(
    compatible: Dict[str, Any],
    repo_root: Optional[Path] = None,
    valid_platforms: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Static offline validation of compatible.json (never downloads external tools)."""
    errors: List[str] = []
    warnings: List[str] = []
    allowed_top = {"schema", "tools"}
    allowed_entry = {
        "name",
        "domain",
        "upstream_repo",
        "homepage",
        "license",
        "interop_format",
        "use_when",
        "install_hint",
        "platforms",
        "interop_test",
        "status",
        "verified_against",
        "notes",
    }
    plat_set = set(valid_platforms or ("windows-x86_64", "linux-x86_64", "linux-aarch64", "macos-arm64", "macos-x86_64"))

    if not isinstance(compatible, dict):
        return {"ok": False, "compatible_count": 0, "errors": ["compatible.json root must be an object"], "warnings": []}

    extra_top = set(compatible.keys()) - allowed_top
    if extra_top:
        errors.append(f"compatible.json: unexpected top-level keys: {sorted(extra_top)}")
    if compatible.get("schema") != COMPATIBLE_SCHEMA:
        errors.append(f"compatible.json: expected schema {COMPATIBLE_SCHEMA!r}, got {compatible.get('schema')!r}")

    tools = compatible.get("tools")
    if not isinstance(tools, dict):
        errors.append("compatible.json: 'tools' must be an object")
        tools = {}

    check_interop_files = bool(repo_root and (repo_root / "interop").is_dir())
    for tid, spec in tools.items():
        if not isinstance(spec, dict):
            errors.append(f"compatible.tools.{tid}: must be an object")
            continue
        extra_keys = set(spec.keys()) - allowed_entry
        if extra_keys:
            errors.append(f"compatible.tools.{tid}: unexpected keys: {sorted(extra_keys)}")
        for req in ("name", "domain", "upstream_repo", "homepage", "license", "interop_format", "use_when", "install_hint", "interop_test"):
            val = spec.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"compatible.tools.{tid}.{req} must be a non-empty string")
        hp = spec.get("homepage")
        if isinstance(hp, str) and not hp.startswith("https://"):
            errors.append(f"compatible.tools.{tid}.homepage must start with https://")
        ur = spec.get("upstream_repo")
        if isinstance(ur, str) and not re.match(r"^[^/\s]+/[^/\s]+$", ur):
            errors.append(f"compatible.tools.{tid}.upstream_repo must be 'owner/repo', got {ur!r}")
        if spec.get("status") not in ("verified", "needs-recheck", "candidate"):
            errors.append(f"compatible.tools.{tid}.status invalid: {spec.get('status')!r}")
        plats = spec.get("platforms")
        if not isinstance(plats, list) or not plats:
            errors.append(f"compatible.tools.{tid}.platforms must be a non-empty list")
        else:
            for p in plats:
                if p not in plat_set:
                    errors.append(f"compatible.tools.{tid}.platforms contains unknown platform {p!r}")
        itest = spec.get("interop_test")
        if isinstance(itest, str):
            if not itest.startswith("interop/"):
                errors.append(f"compatible.tools.{tid}.interop_test must reside under 'interop/' (got {itest!r})")
            elif check_interop_files and repo_root is not None and not (repo_root / itest).is_file():
                errors.append(f"compatible.tools.{tid}.interop_test not found at {repo_root / itest}")
        va = spec.get("verified_against")
        if not isinstance(va, dict):
            errors.append(f"compatible.tools.{tid}.verified_against must be an object")
        else:
            extra_va = set(va.keys()) - {"plain_analog_release", "upstream_ref"}
            if extra_va:
                errors.append(f"compatible.tools.{tid}.verified_against has unexpected keys: {sorted(extra_va)}")
            for rk in ("plain_analog_release", "upstream_ref"):
                if not isinstance(va.get(rk), str) or not va[rk].strip():
                    errors.append(f"compatible.tools.{tid}.verified_against.{rk} must be a non-empty string")

    return {
        "ok": len(errors) == 0,
        "compatible_count": len(tools),
        "errors": errors,
        "warnings": warnings,
    }


def cmd_list_compatible(compatible: Dict[str, Any]) -> Dict[str, Any]:
    tools_out: List[Dict[str, Any]] = []
    for tid, spec in (compatible.get("tools") or {}).items():
        if not isinstance(spec, dict):
            continue
        tools_out.append({
            "id": tid,
            "bundled": False,
            "distribution_tier": "External · Not bundled in core/full",
            **spec,
        })
    return {
        "schema": COMPATIBLE_LIST_SCHEMA,
        "catalog_schema": compatible.get("schema"),
        "ok": True,
        "bundled": False,
        "note": "External · Not bundled in core/full. Install on demand from upstream only when explicitly needed.",
        "tools": tools_out,
    }


def print_compatible_human(payload: Dict[str, Any]) -> None:
    print("PlainAnalog Compatible External Tools (External · Not bundled in core/full)")
    print("These tools are verified for format interoperability but are NEVER bundled in -core or -full offline bundles.")
    tools = payload.get("tools") or []
    if not tools:
        print("\n  (no external compatible tools registered)")
        return
    print("")
    for item in tools:
        va = item.get("verified_against") or {}
        plats = ", ".join(item.get("platforms") or [])
        print(
            f"  - {item['id']} ({item['name']}) [{item['status']}] "
            f"— domain={item['domain']}, interop={item['interop_format']}, license={item['license']}"
        )
        print(f"      Tier        : External · Not bundled in core/full")
        print(f"      Use when    : {item['use_when']}")
        print(f"      Upstream    : {item['homepage']} ({item['upstream_repo']} @ {va.get('upstream_ref', '?')})")
        print(f"      Verified vs : {va.get('plain_analog_release', '?')} (platforms: {plats})")
        print(f"      Install     : {item['install_hint']}")


def cmd_list_toolboxes(
    manifest: Dict[str, Any], plat: Optional[str] = None, cp: Optional[str] = None
) -> Dict[str, Any]:
    target_plat = plat or detect_platform()
    target_cp = cp or python_cp_tag()
    tools_cfg = manifest.get("tools") or {}
    profiles_cfg = manifest.get("profiles") or {}
    toolboxes_cfg = manifest.get("toolboxes") or {}
    pdks_cfg = manifest.get("pdks") or {}

    canonical_profiles = [p for p, spec in profiles_cfg.items() if not spec.get("alias_of")]
    tb_list: List[Dict[str, Any]] = []
    for tb_id, tb_spec in toolboxes_cfg.items():
        tids = list(tb_spec.get("tools") or [])
        approx_bytes = 0
        avail_tools: List[str] = []
        missing_tools: List[str] = []
        for tid in tids:
            tspec = tools_cfg.get(tid) or {}
            sz, is_av = _estimate_tool_platform_bytes(tspec, target_plat, target_cp)
            approx_bytes += sz
            if is_av:
                avail_tools.append(tid)
            else:
                missing_tools.append(tid)
        in_profs = [
            p for p in canonical_profiles if tb_id in (profiles_cfg[p].get("toolboxes") or [])
        ]
        tb_list.append({
            "id": tb_id,
            "name": tb_spec.get("name", tb_id),
            "description": tb_spec.get("description", ""),
            "required": bool(tb_spec.get("required", False)),
            "online_only": bool(tb_spec.get("online_only", False)),
            "min_python": tb_spec.get("min_python"),
            "tools": tids,
            "in_profiles": in_profs,
            "approx_download_bytes": approx_bytes,
            "approx_download_mb": round(approx_bytes / (1024 * 1024), 1),
            "platform_available_tools": avail_tools,
            "platform_missing_tools": missing_tools,
        })

    prof_list: List[Dict[str, Any]] = []
    for pname, pspec in profiles_cfg.items():
        item: Dict[str, Any] = {
            "id": pname,
            "description": pspec.get("description", ""),
            "toolboxes": list(pspec.get("toolboxes") or []),
            "tools": list(pspec.get("tools") or []),
            "pdks": list(pspec.get("pdks") or []),
        }
        if pspec.get("alias_of"):
            item["alias_of"] = pspec["alias_of"]
        prof_list.append(item)

    pdk_list: List[Dict[str, Any]] = []
    for pid, pspec in pdks_cfg.items():
        art = pspec.get("artifact") or {}
        sz = art.get("size") if isinstance(art, dict) and isinstance(art.get("size"), int) else 0
        in_profs = [p for p in canonical_profiles if pid in (profiles_cfg[p].get("pdks") or [])]
        pdk_list.append({
            "id": pid,
            "name": pspec.get("name", pid),
            "version": pspec.get("version"),
            "status": pspec.get("status"),
            "license": pspec.get("license"),
            "default": bool(pspec.get("default", False)),
            "in_profiles": in_profs,
            "size_bytes": sz,
            "size_mb": round(sz / (1024 * 1024), 2),
        })

    return {
        "schema": TOOLBOXES_SCHEMA,
        "ok": True,
        "platform": target_plat,
        "python_cp": target_cp,
        "default_profile": default_profile_name(manifest),
        "toolboxes": tb_list,
        "profiles": prof_list,
        "pdks": pdk_list,
    }


def print_toolboxes_human(payload: Dict[str, Any]) -> None:
    print(
        f"PlainAnalog Toolboxes & Profiles "
        f"(platform={payload['platform']}, python={payload['python_cp']}, default_profile={payload['default_profile']})"
    )
    print("\nToolboxes:")
    for tb in payload["toolboxes"]:
        req_tag = " [required]" if tb["required"] else (" [online-only]" if tb.get("online_only") else "")
        profs = ",".join(tb["in_profiles"]) or ("online-only" if tb.get("online_only") else "optional")
        if tb.get("online_only"):
            py_s = f"py>={tb['min_python']}" if tb.get("min_python") else "PyPI venv"
            sz = f"venv ({py_s})"
        else:
            sz = f"~{tb['approx_download_mb']:.1f} MiB" if tb["approx_download_bytes"] > 0 else "n/a on host"
        print(f"  - {tb['id']:12s}{req_tag:14s} ({profs:11s}, {sz:14s}) tools={','.join(tb['tools'])}")
        print(f"      {tb['description']}")
    print("\nProfiles:")
    for prof in payload["profiles"]:
        alias = f" (alias of '{prof['alias_of']}')" if prof.get("alias_of") else ""
        print(
            f"  - {prof['id']}{alias}: toolboxes=[{', '.join(prof['toolboxes'])}] "
            f"pdks=[{', '.join(prof['pdks'])}]"
        )
    print("\nOpen PDK Packs:")
    for pdk in payload["pdks"]:
        profs = ",".join(pdk["in_profiles"]) or "--pdk"
        print(
            f"  - {pdk['id']:10s} v{pdk['version']:6s} ({pdk['license']:10s}, {pdk['size_mb']:5.2f} MiB, {profs})"
        )
    print("\nExamples:")
    print("  python bootstrap.py install --profile core")
    print("  python bootstrap.py install --profile full")
    print("  python bootstrap.py install --toolbox plain-core,remote-eda --pdk none")
    print("  python bootstrap.py install --toolbox plain-core,toolbox-adc --pdk none")
    print("  python bootstrap.py upgrade --toolbox viewers")
    print("\nExternal Compatible Tools (External · Not bundled in core/full):")
    print("  python bootstrap.py list-compatible")


# ---------------------------------------------------------------------------
# Manifest verification & compatibility matrix rendering
# ---------------------------------------------------------------------------


def verify_manifest_data(
    manifest: Dict[str, Any],
    skills_index: Optional[Dict[str, Any]] = None,
    check_urls: bool = False,
    compatible: Optional[Dict[str, Any]] = None,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    checked_artifacts = 0
    urls_to_check: List[Tuple[str, str]] = []

    if manifest.get("schema") != MANIFEST_SCHEMA:
        errors.append(f"Invalid schema: expected {MANIFEST_SCHEMA!r}, got {manifest.get('schema')!r}")

    dist = manifest.get("distribution")
    if not isinstance(dist, dict):
        errors.append("Missing or invalid 'distribution' object")
    else:
        for req in ("name", "version", "channel", "updated_at", "default_prefix"):
            if not dist.get(req):
                errors.append(f"distribution.{req} is required")

    platforms = manifest.get("platforms")
    if not isinstance(platforms, list) or not platforms:
        errors.append("Missing or empty 'platforms' list")
        platforms = []

    tools = manifest.get("tools")
    if not isinstance(tools, dict) or not tools:
        errors.append("Missing or empty 'tools' object")
        tools = {}

    pdks = manifest.get("pdks")
    if not isinstance(pdks, dict) or not pdks:
        errors.append("Missing or empty 'pdks' object")
        pdks = {}

    toolboxes = manifest.get("toolboxes")
    if not isinstance(toolboxes, dict) or not toolboxes:
        errors.append("Missing or empty 'toolboxes' object")
        toolboxes = {}
    else:
        covered_tools: set = set()
        for tb_id, tb_spec in toolboxes.items():
            if not isinstance(tb_spec, dict):
                errors.append(f"toolboxes.{tb_id}: must be an object")
                continue
            for req in ("name", "description"):
                if not tb_spec.get(req):
                    errors.append(f"toolboxes.{tb_id}.{req} is required")
            if not isinstance(tb_spec.get("required"), bool):
                errors.append(f"toolboxes.{tb_id}.required must be a boolean")
            tb_tools = tb_spec.get("tools")
            if not isinstance(tb_tools, list) or not tb_tools:
                errors.append(f"toolboxes.{tb_id}.tools must be a non-empty list")
                continue
            for t in tb_tools:
                if t not in tools:
                    errors.append(f"Toolbox '{tb_id}' references unknown tool '{t}'")
                else:
                    covered_tools.add(t)
        for tid in tools:
            if tid not in covered_tools:
                errors.append(f"Tool '{tid}' is not assigned to any toolbox in 'toolboxes'")

    profiles = manifest.get("profiles")
    if not isinstance(profiles, dict):
        errors.append("Missing or invalid 'profiles' object")
    else:
        for prof_name in ("core", "full"):
            if prof_name not in profiles:
                errors.append(f"Missing required profile '{prof_name}'")
        for prof_name, prof in profiles.items():
            alias_of = prof.get("alias_of")
            if alias_of is not None and alias_of not in profiles:
                errors.append(f"Profile '{prof_name}' alias_of references unknown profile '{alias_of}'")
            for t in prof.get("tools", []):
                if t not in tools:
                    errors.append(f"Profile '{prof_name}' references unknown tool '{t}'")
            for p in prof.get("pdks", []):
                if p not in pdks:
                    errors.append(f"Profile '{prof_name}' references unknown PDK '{p}'")
            prof_tbs = prof.get("toolboxes")
            if prof_tbs is not None:
                if not isinstance(prof_tbs, list) or not prof_tbs:
                    errors.append(f"Profile '{prof_name}'.toolboxes must be a non-empty list")
                else:
                    expanded_set: set = set()
                    tb_ok = True
                    for tb_id in prof_tbs:
                        if tb_id not in toolboxes:
                            errors.append(f"Profile '{prof_name}' references unknown toolbox '{tb_id}'")
                            tb_ok = False
                        elif isinstance(toolboxes[tb_id], dict):
                            if toolboxes[tb_id].get("online_only"):
                                errors.append(
                                    f"Profile '{prof_name}' must not include online_only toolbox '{tb_id}'"
                                )
                            expanded_set.update(toolboxes[tb_id].get("tools") or [])
                    if tb_ok:
                        declared_set = set(prof.get("tools") or [])
                        if declared_set != expanded_set:
                            errors.append(
                                f"Profile '{prof_name}'.tools {sorted(declared_set)} does not match "
                                f"union of toolboxes {sorted(expanded_set)}"
                            )

    def _validate_artifact(label: str, art: Dict[str, Any]) -> None:
        nonlocal checked_artifacts
        if "url" not in art and art.get("acquisition") in ("bundle_or_source_or_system", "system"):
            return
        checked_artifacts += 1
        url = art.get("url", "")
        if not isinstance(url, str) or not url.startswith("https://"):
            errors.append(f"{label}: URL must start with https:// (got {url!r})")
        sha = art.get("sha256", "")
        if not isinstance(sha, str) or not SHA256_RE.match(sha):
            errors.append(f"{label}: invalid sha256 digest {sha!r}")
        size = art.get("size")
        if not isinstance(size, int) or size <= 0:
            errors.append(f"{label}: size must be a positive integer")
        if not art.get("filename"):
            errors.append(f"{label}: missing filename")
        if check_urls and isinstance(url, str) and url.startswith("https://"):
            urls_to_check.append((label, url))

    for tid, tspec in tools.items():
        status = tspec.get("status")
        if status not in ("available", "upcoming", "deprecated"):
            errors.append(f"tools.{tid}: invalid status {status!r}")
        for req in ("name", "role", "category", "license", "version"):
            if not tspec.get(req):
                errors.append(f"tools.{tid}.{req} is required")

        if isinstance(tspec.get("source"), dict):
            _validate_artifact(f"tools.{tid}.source", tspec["source"])

        artifacts = tspec.get("artifacts", {})
        if isinstance(artifacts, dict):
            for p_key, art in artifacts.items():
                if p_key not in platforms:
                    errors.append(f"tools.{tid}.artifacts.{p_key}: unknown platform")
                if isinstance(art, dict):
                    _validate_artifact(f"tools.{tid}.artifacts.{p_key}", art)
            is_venv_pkg = tspec.get("packaging") == "python-venv"
            if is_venv_pkg:
                pips = tspec.get("pip_packages")
                if not isinstance(pips, list) or not pips or not all(isinstance(x, str) and x.strip() for x in pips):
                    errors.append(f"tools.{tid}: packaging=python-venv requires non-empty pip_packages list")
            elif status == "available" and not artifacts and not tspec.get("python_wheels"):
                errors.append(f"tools.{tid}: marked available but defines neither artifacts nor python_wheels")

        skill_artifacts = tspec.get("skill_artifacts", {})
        if isinstance(skill_artifacts, dict):
            for p_key, art in skill_artifacts.items():
                if p_key not in platforms:
                    errors.append(f"tools.{tid}.skill_artifacts.{p_key}: unknown platform")
                if isinstance(art, dict):
                    _validate_artifact(f"tools.{tid}.skill_artifacts.{p_key}", art)

        engine_artifacts = tspec.get("engine_artifacts", {})
        if isinstance(engine_artifacts, dict):
            for p_key, art in engine_artifacts.items():
                if p_key not in platforms:
                    errors.append(f"tools.{tid}.engine_artifacts.{p_key}: unknown platform")
                if isinstance(art, dict):
                    _validate_artifact(f"tools.{tid}.engine_artifacts.{p_key}", art)

        osdi_artifacts = tspec.get("osdi_artifacts", {})
        if isinstance(osdi_artifacts, dict):
            for p_key, art in osdi_artifacts.items():
                if p_key not in platforms:
                    errors.append(f"tools.{tid}.osdi_artifacts.{p_key}: unknown platform")
                if isinstance(art, dict):
                    _validate_artifact(f"tools.{tid}.osdi_artifacts.{p_key}", art)

        wheels = tspec.get("python_wheels", {})
        if isinstance(wheels, dict):
            for p_key, py_map in wheels.items():
                if p_key not in platforms:
                    errors.append(f"tools.{tid}.python_wheels.{p_key}: unknown platform")
                if isinstance(py_map, dict):
                    for py_tag, art in py_map.items():
                        _validate_artifact(f"tools.{tid}.python_wheels.{p_key}.{py_tag}", art)

        if status == "upcoming":
            warnings.append(f"tools.{tid} is marked 'upcoming' (local override supported via --local-bin)")

    for pid, pspec in pdks.items():
        if pspec.get("pdk_schema") != PDK_SCHEMA:
            errors.append(f"pdks.{pid}: pdk_schema must be {PDK_SCHEMA!r}")
        if pspec.get("status") == "available" and not isinstance(pspec.get("artifact"), dict):
            errors.append(f"pdks.{pid}: marked available but artifact is null")
        if isinstance(pspec.get("artifact"), dict):
            _validate_artifact(f"pdks.{pid}.artifact", pspec["artifact"])
        if pspec.get("status") == "upcoming":
            warnings.append(f"pdks.{pid} is marked 'upcoming' (local override supported via --local-pdk)")

    # Validate skills/index.json entries if present
    skill_count = 0
    if isinstance(skills_index, dict) and skills_index.get("skills"):
        if skills_index.get("schema") != SKILLS_SCHEMA:
            errors.append(f"skills/index.json: invalid schema {skills_index.get('schema')!r}")
        seen_install_names: Dict[str, str] = {}
        for sname, sspec in skills_index["skills"].items():
            skill_count += 1
            try:
                dir_name = skill_install_name(sname, sspec)
                if dir_name in seen_install_names:
                    errors.append(
                        f"skills.{sname}: install_name {dir_name!r} collides with skills.{seen_install_names[dir_name]}"
                    )
                else:
                    seen_install_names[dir_name] = sname
            except ValueError as exc:
                errors.append(f"skills.{sname}: {exc}")
            if sspec.get("source_type") == "bundled_local":
                lpath = SCRIPT_DIR / (sspec.get("local_path") or f"skills/{sname}") / "SKILL.md"
                if not lpath.is_file():
                    errors.append(f"skills.{sname}: bundled local SKILL.md missing at {lpath}")
            if isinstance(sspec.get("source_archive"), dict):
                _validate_artifact(f"skills.{sname}.source_archive", sspec["source_archive"])

    checked_urls = 0
    if check_urls and urls_to_check:
        def _probe_url(item: Tuple[str, str]) -> Optional[str]:
            label, url = item
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    if resp.status >= 400:
                        return f"{label}: HTTP {resp.status} for {url}"
                    return None
            except Exception as exc:
                return f"{label}: URL check failed for {url}: {exc}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for err_msg in pool.map(_probe_url, urls_to_check):
                checked_urls += 1
                if err_msg:
                    errors.append(err_msg)

    # Statically validate compatible.json when present (never downloads external tools)
    compatible_count = 0
    eff_compat = compatible
    if eff_compat is None and (repo_root or SCRIPT_DIR).joinpath("compatible.json").is_file():
        eff_compat = load_compatible_catalog((repo_root or SCRIPT_DIR) / "compatible.json")
    if eff_compat is not None:
        c_res = verify_compatible_data(
            eff_compat, repo_root=repo_root or SCRIPT_DIR, valid_platforms=platforms
        )
        compatible_count = c_res["compatible_count"]
        errors.extend(c_res["errors"])
        warnings.extend(c_res["warnings"])

    return {
        "schema": "plain-analog-manifest-verify/1",
        "ok": len(errors) == 0,
        "manifest_schema": manifest.get("schema"),
        "distribution_version": (dist or {}).get("version"),
        "toolbox_count": len(toolboxes),
        "tool_count": len(tools),
        "pdk_count": len(pdks),
        "skill_count": skill_count,
        "compatible_count": compatible_count,
        "verified_artifact_entries": checked_artifacts,
        "checked_urls": checked_urls,
        "warnings": warnings,
        "errors": errors,
    }


def render_compatibility_markdown(manifest: Dict[str, Any]) -> str:
    dist = manifest["distribution"]
    platforms = manifest["platforms"]
    tools = manifest["tools"]
    pdks = manifest["pdks"]

    lines: List[str] = [
        "# PlainAnalog Toolchain Compatibility Matrix",
        "",
        "<!-- Auto-generated from manifest.json via `python bootstrap.py render-compat`. Do not hand-edit. -->",
        "",
        f"- **Manifest Schema**: `{manifest['schema']}`",
        f"- **Distribution**: `{dist['name']}` `{dist['version']}` (`{dist['channel']}`)",
    ]
    if dist.get("release_tag"):
        lines.append(f"- **Release Tag**: `{dist['release_tag']}`")
    if dist.get("build_date"):
        lines.append(f"- **Build Date**: `{dist['build_date']}`")
    lines.extend([
        f"- **Updated**: `{dist['updated_at']}`",
        f"- **Default Prefix**: `{dist['default_prefix']}`",
        "",
        "## Core Tools & Minimal Execution Engines",
        "",
        "| Tool | Category | Version | Format | Status | License | Upstream |",
        "|---|---|---|---|---|---|---|",
    ])
    for tid, spec in tools.items():
        fmt = spec.get("format_version") or "—"
        repo = spec.get("upstream_repo") or spec.get("homepage") or "—"
        if "/" in repo and not repo.startswith("http"):
            repo_col = f"[`{repo}`](https://github.com/{repo})"
        elif repo.startswith("http"):
            repo_col = f"[{repo}]({repo})"
        else:
            repo_col = repo
        lines.append(
            f"| `{tid}` | {spec['category']} | `{spec['version']}` | `{fmt}` | **{spec['status']}** | `{spec['license']}` | {repo_col} |"
        )

    lines.extend([
        "",
        "## Platform Support Matrix",
        "",
        "| Tool | " + " | ".join(f"`{p}`" for p in platforms) + " |",
        "|---|" + "|".join("---" for _ in platforms) + "|",
    ])
    for tid, spec in tools.items():
        cells = []
        wheels = spec.get("python_wheels", {})
        eng_arts = spec.get("engine_artifacts", {})
        arts = spec.get("artifacts", {})
        for p in platforms:
            if spec["status"] == "upcoming":
                cells.append("Upcoming (`--local-bin`)")
            elif spec.get("packaging") == "python-venv":
                mp = spec.get("min_python")
                py_note = f", Python >={mp}" if mp else ""
                cells.append(f"Online venv (PyPI{py_note})")
            elif p in wheels and wheels[p]:
                tags = sorted(wheels[p].keys())
                if p in eng_arts and eng_arts[p]:
                    cells.append(f"PyPI ({tags[0]}–{tags[-1]}) + `pv-engine`")
                else:
                    cells.append(f"PyPI wheel ({tags[0]}–{tags[-1]})")
            elif p in arts:
                art = arts[p]
                acq = art.get("acquisition", "")
                if acq == "bundle_or_source_or_system":
                    cells.append("Offline bundle / source / system")
                elif acq == "strip_7z":
                    cells.append("Stripped minimal `.7z` / bundle")
                else:
                    cells.append(f"Prebuilt (`{art.get('archive_type', 'bin')}`)")
            else:
                cells.append("`--local-bin`")
        lines.append(f"| `{tid}` | " + " | ".join(cells) + " |")

    lines.extend([
        "",
        "## Open PDK Packs (`plain-analog-pdk/1`)",
        "",
        "| PDK ID | Default Profile | Version | Status | License | Upstream |",
        "|---|---|---|---|---|---|",
    ])
    full_pdks = set(manifest.get("profiles", {}).get("full", {}).get("pdks", []))
    for pid, spec in pdks.items():
        repo = spec.get("upstream_repo", "plain-analog/pdks")
        if spec.get("default"):
            is_def = "Yes (`core`)"
        elif pid in full_pdks:
            is_def = "Optional (`full`)"
        else:
            is_def = "Optional (`--pdk`)"
        lines.append(
            f"| `{pid}` | {is_def} | `{spec['version']}` | **{spec['status']}** | `{spec['license']}` | [`{repo}`](https://github.com/{repo}) |"
        )

    toolboxes = manifest.get("toolboxes") or {}
    if toolboxes:
        lines.extend([
            "",
            "## Toolboxes",
            "",
            "| Toolbox | Required | Tools | Description |",
            "|---|---|---|---|",
        ])
        for tb_id, tb_spec in toolboxes.items():
            req_s = "Yes" if tb_spec.get("required") else ("Optional (online-only)" if tb_spec.get("online_only") else "Optional")
            tlist = ", ".join(f"`{t}`" for t in tb_spec.get("tools") or [])
            lines.append(f"| `{tb_id}` | {req_s} | {tlist} | {tb_spec.get('description', '')} |")

    lines.extend([
        "",
        "## Profiles",
        "",
        "| Profile | Toolboxes | Tools | PDKs | Notes |",
        "|---|---|---|---|---|",
    ])
    for pname, pspec in manifest["profiles"].items():
        tblist = ", ".join(f"`{tb}`" for tb in pspec.get("toolboxes") or []) or "—"
        tlist = ", ".join(f"`{t}`" for t in pspec["tools"])
        plist = ", ".join(f"`{p}`" for p in pspec["pdks"])
        note = f"Alias of `{pspec['alias_of']}`" if pspec.get("alias_of") else ("Default profile" if pname == "core" else "Includes desktop viewers & open foundry PDKs")
        lines.append(f"| `{pname}` | {tblist} | {tlist} | {plist} | {note} |")

    lines.extend([
        "",
        "## Offline Bundle Tiers",
        "",
        "- **Lite (`plainanalog-tools-<ver>-lite.zip`)**: Manifest, `bootstrap.py`, installers, and schemas only; downloads verified upstream binaries on demand.",
        "- **Core Offline Bundle (`plainanalog-tools-<ver>-<platform>-core.{zip,tar.gz}`)**: Self-contained headless offline bundle (`plain-core`, `open-sim`, `open-pv`, `remote-eda`, all 5 skills, and all 9 complete open PDKs; excludes desktop GUI viewers).",
        "- **Full Offline Bundle (`plainanalog-tools-<ver>-<platform>-full.{zip,tar.gz}`)**: Everything in `core` plus all platform-available desktop viewers (`toa-viewer`, `rnl-viewer`, `laylark-viewer`) for air-gapped `--profile full` installation (omitted on platforms without upstream desktop viewer builds such as `linux-aarch64`).",
    ])

    lines.extend([
        "",
        "## Minimal Engine Packaging Notes",
        "",
        "- **ngspice (`47`)**: Strips GUI executables, PDF manuals, and example trees. Keeps only the headless simulator binary (`ngspice`), `spinit` scripts, XSPICE code models (`*.cm`), and OSDI compact model plugins (`*.osdi`: 19 bundled on Windows; portable `--target_cpu generic` OSDI 0.4 `psp103`, `psp103_nqs`, `r3_cmc`, `mosvar` plugins installed to `<prefix>/lib/ngspice/` on Linux and macOS with `NGSPICE_OSDI_DIR` exported by the wrapper and `env.*`). Linux and macOS Offline Bundles compile relocatable minimal headless `ngspice-47` from verified `ngspice-47.tar.gz`.",
        "- **`pa-verify` (Headless Physical Verification CLI, runtime `"
        + str(tools.get("pa-verify", {}).get("version", "0.30.14"))
        + "`)**: Read-only DRC/LVS/2.5D-PEX CLI (`pa-verify drc|lvs|pex|self-test|version`) powered by unmodified official zero-dependency PyPI `klayout` wheels (`GPL-3.0-or-later`, 13–28 MiB) plus the auto-tracked Qt-less headless `pv-engine` (`strmrun` + bundled Ruby) encapsulated under `<prefix>/engines/pv-runtime/`. Layout authoring uses Laylark 0.2 (`laylark`); verification engines remain swappable with external tools such as Magic/Netgen or commercial verifiers.",
        "- **`toolbox-adc` (`adctoolbox` `"
        + str(tools.get("adctoolbox", {}).get("version", "0.9.4"))
        + "`, optional online-only)**: Installed on demand into an isolated managed Python `venv` under `<prefix>/engines/toolbox-adc/venv/` via `pip --only-binary=:all:` (requires `Python >= 3.10`; exposed via `<prefix>/bin/pa-adc-python` and paired with the upstream `adctoolbox-user-guide` skill). Never bundled in `-core` or `-full` offline archives.",
        "",
    ])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Doctor diagnostics
# ---------------------------------------------------------------------------


def find_tool_binary(bin_name: str, prefix: Path, plat: str) -> Tuple[Optional[Path], str]:
    target = exe_name(bin_name, plat)
    if is_windows_platform(plat) and bin_name == "pa-verify":
        cand_cmd = prefix / "bin" / "pa-verify.cmd"
        if cand_cmd.is_file():
            return cand_cmd, "prefix"
    cand = prefix / "bin" / target
    if cand.is_file():
        return cand, "prefix"
    found = shutil.which(bin_name)
    if found:
        return Path(found), "system_path"
    return None, "none"


def run_cmd(cmd: List[str], timeout: int = 20, env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return -1, "", str(exc)


def probe_pa_verify(prefix: Path, plat: str) -> Dict[str, Any]:
    """Probe read-only pa-verify CLI and its encapsulated headless DRC/LVS runtime."""
    cli_path, cli_src = find_tool_binary("pa-verify", prefix, plat)
    prefix_cli_py = prefix / "engines" / "pv-runtime" / "pa_verify_cli.py"

    if cli_path:
        if cli_src == "prefix" and prefix_cli_py.is_file():
            cmd = [sys.executable, str(prefix_cli_py), "self-test", "--json"]
        else:
            cmd = [str(cli_path), "self-test", "--json"]
        rc, out, err = run_cmd(cmd, timeout=20)
        if rc == 0 and out:
            try:
                info = json.loads(out)
                drc_ok = bool(info.get("drc_region_engine"))
                lvs_ok = bool(info.get("lvs_layout_to_netlist") and info.get("lvs_netlist_comparer"))
                healthy = bool(info.get("ok") and drc_ok and lvs_ok)
                return {
                    "status": "ok" if healthy else "error",
                    "source": cli_src,
                    "path": str(cli_path),
                    "version": info.get("version"),
                    "details": {
                        "cli_version": info.get("cli_version"),
                        "runtime": info.get("runtime"),
                        "site_packages": info.get("site_packages"),
                        "drc_region_engine": drc_ok,
                        "lvs_layout_to_netlist": bool(info.get("lvs_layout_to_netlist")),
                        "lvs_netlist_comparer": bool(info.get("lvs_netlist_comparer")),
                        "pex_engine_available": bool(info.get("pex_engine_available", False)),
                        "strmrun": info.get("strmrun", {}),
                        "checks": info.get("checks", {}),
                    },
                }
            except Exception as exc:
                return {
                    "status": "error",
                    "source": cli_src,
                    "path": str(cli_path),
                    "version": None,
                    "details": {"error": f"Failed to parse pa-verify self-test JSON: {exc}", "stderr": err},
                }
        return {
            "status": "error",
            "source": cli_src,
            "path": str(cli_path),
            "version": None,
            "details": {"returncode": rc, "stderr": err[:400], "stdout": out[:400]},
        }

    return {
        "status": "missing",
        "source": "none",
        "path": None,
        "version": None,
        "details": {},
    }


def load_installed_ledger(prefix: Path) -> Dict[str, Any]:
    ledger = prefix / "installed.json"
    if not ledger.is_file():
        return {}
    try:
        data = json.loads(ledger.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def probe_skills(
    skills_index: Dict[str, Any],
    prefix: Path,
    strict: bool,
    warnings: List[str],
    errors: List[str],
    ignore_skills: bool = False,
    skills_skipped_in_ledger: bool = False,
    selected_tools: Optional[set] = None,
) -> Dict[str, Any]:
    skills_root = prefix / "skills"
    deployed_file = skills_root / "deployed.json"
    deployed_map: Dict[str, List[str]] = {}
    if deployed_file.is_file():
        try:
            deployed_map = json.loads(deployed_file.read_text(encoding="utf-8")).get("skills", {})
        except Exception:
            deployed_map = {}

    skip_missing_skills = bool(ignore_skills or (skills_skipped_in_ledger and not strict))
    skip_reason = "ignored_by_flag" if ignore_skills else "installed_with_no_skills"

    report: Dict[str, Any] = {}
    entries = skills_index.get("skills", {})
    install_dir_map: Dict[str, str] = {
        k: skill_install_name(k, v) for k, v in entries.items()
    }
    known_names = list(entries.keys())
    known_dirs = set(known_names) | set(install_dir_map.values())
    if skills_root.is_dir():
        for child in sorted(skills_root.iterdir()):
            if child.is_dir() and (child / "SKILL.md").is_file() and child.name not in known_dirs:
                known_names.append(child.name)
                known_dirs.add(child.name)

    for sname in known_names:
        spec = entries.get(sname, {})
        required = bool(spec.get("required", False))
        m_status = str(spec.get("status", "local"))
        dir_name = install_dir_map.get(sname, sname)
        skill_dir = skills_root / dir_name
        legacy_dir = False
        if dir_name != sname and not (skill_dir / "SKILL.md").is_file() and (skills_root / sname / "SKILL.md").is_file():
            skill_dir = skills_root / sname
            legacy_dir = True
        skill_md = skill_dir / "SKILL.md"
        marker_file = skill_dir / SKILL_MARKER_NAME
        active_targets = [p for p in deployed_map.get(sname, []) if Path(p).is_file()]

        if skill_md.is_file():
            ver = spec.get("tool_version")
            source = "prefix"
            if marker_file.is_file():
                try:
                    mdata = json.loads(marker_file.read_text(encoding="utf-8"))
                    ver = mdata.get("version") or ver
                    source = mdata.get("source") or source
                except Exception:
                    pass
            details: Dict[str, Any] = {
                "source": source,
                "managed_marker": marker_file.is_file(),
                "install_name": dir_name,
            }
            if legacy_dir:
                details["legacy_dir"] = True
            report[sname] = {
                "status": "ok",
                "required": required,
                "manifest_status": m_status,
                "version": str(ver) if ver else None,
                "path": str(skill_md),
                "deployed_targets": active_targets,
                "details": details,
            }
        elif skip_missing_skills:
            report[sname] = {
                "status": "skipped",
                "required": required,
                "manifest_status": m_status,
                "version": None,
                "path": None,
                "deployed_targets": active_targets,
                "details": {"reason": skip_reason, "install_name": dir_name},
            }
        elif (
            selected_tools is not None
            and isinstance(spec.get("tool"), str)
            and spec["tool"].strip()
            and spec["tool"] not in selected_tools
        ):
            report[sname] = {
                "status": "skipped",
                "required": False,
                "manifest_status": m_status,
                "version": None,
                "path": None,
                "deployed_targets": active_targets,
                "details": {
                    "reason": "unselected_toolbox",
                    "tool": spec["tool"],
                    "install_name": dir_name,
                },
            }
        else:
            if not required:
                status = "optional_missing"
            elif m_status == "upcoming":
                status = "missing_upcoming"
                msg = f"Skill '{sname}' is marked 'upcoming' and not yet installed (pass --local-skill {sname}=<dir>)"
                if strict:
                    errors.append(msg)
                else:
                    warnings.append(msg)
            else:
                status = "missing"
                errors.append(f"Required skill '{sname}' missing from {skills_root} (run `bootstrap.py install-skills`)")
            report[sname] = {
                "status": status,
                "required": required,
                "manifest_status": m_status,
                "version": None,
                "path": None,
                "deployed_targets": active_targets,
                "details": {"install_name": dir_name},
            }
    return report


def _probe_pdk_models_overlay(
    pid: str, pdir: Path, pmeta: Dict[str, Any]
) -> Tuple[Optional[str], Dict[str, Any], Optional[str]]:
    """Inspect whether an adapter PDK declaring external device models has its models overlay populated."""
    target_rels = _external_pdk_overlay_relpaths(pdir, pmeta)
    if not target_rels:
        return None, {}, None

    upstream_rel = str(pmeta.get("upstream") or "upstream.json")
    upstream_path = pdir / upstream_rel
    populated = all(_dir_has_real_files(pdir / rel) for rel in target_rels)

    extra: Dict[str, Any] = {
        "models_overlay": "present" if populated else "missing",
        "upstream_manifest": str(upstream_path) if upstream_path.is_file() else upstream_rel,
    }
    if populated:
        return "present", extra, None

    ref_hint = str(upstream_path) if upstream_path.is_file() else f"{pdir / 'upstream.json'}"
    warn_msg = (
        f"PDK '{pid}' declares external device models (capabilities.models.status='external') but "
        f"{', '.join(target_rels)} is missing or empty; see {ref_hint} to fetch/overlay device models before running ngspice."
    )
    return "missing", extra, warn_msg


def run_doctor(
    manifest: Dict[str, Any],
    prefix: Path,
    strict: bool = False,
    skills_index: Optional[Dict[str, Any]] = None,
    ignore_skills: bool = False,
) -> Dict[str, Any]:
    plat = detect_platform()
    warnings: List[str] = []
    errors: List[str] = []
    tools_report: Dict[str, Any] = {}
    pdks_report: Dict[str, Any] = {}

    ledger = load_installed_ledger(prefix)
    t2tb = tool_to_toolbox_map(manifest)
    active_profile: Optional[str] = None
    active_toolboxes: List[str] = []
    selected_tools_set: Optional[set] = None

    raw_ledger_tbs = ledger.get("toolboxes")
    raw_ledger_prof = ledger.get("profile")
    if isinstance(raw_ledger_tbs, list) and raw_ledger_tbs and (manifest.get("toolboxes") or {}):
        valid_tbs = [tb for tb in raw_ledger_tbs if tb in (manifest.get("toolboxes") or {})]
        if valid_tbs:
            active_toolboxes = _order_toolboxes(manifest, valid_tbs)
            selected_tools_set = set(expand_toolboxes_to_tools(manifest, active_toolboxes))
            if isinstance(ledger.get("installed_tools"), dict):
                for it in ledger["installed_tools"]:
                    if it in (manifest.get("tools") or {}):
                        selected_tools_set.add(it)
            if isinstance(raw_ledger_prof, str) and raw_ledger_prof.strip():
                if raw_ledger_prof in (manifest.get("profiles") or {}):
                    canon_p, _ = normalize_profile_name(manifest, raw_ledger_prof)
                    active_profile = canon_p
                else:
                    active_profile = raw_ledger_prof
            else:
                active_profile = "custom"
    elif isinstance(raw_ledger_prof, str) and raw_ledger_prof in (manifest.get("profiles") or {}):
        canon_p, _ = normalize_profile_name(manifest, raw_ledger_prof)
        active_profile = canon_p
        if canon_p:
            active_toolboxes = get_profile_toolboxes(manifest, canon_p)
            if active_toolboxes:
                selected_tools_set = set(expand_toolboxes_to_tools(manifest, active_toolboxes))
            else:
                selected_tools_set = set((manifest["profiles"].get(canon_p) or {}).get("tools") or [])

    raw_pdks_selected = ledger.get("pdks_selected")
    selected_pdks_set: Optional[set] = (
        set(str(p) for p in raw_pdks_selected if isinstance(p, str))
        if isinstance(raw_pdks_selected, list)
        else None
    )

    for tid, spec in manifest["tools"].items():
        if selected_tools_set is not None and tid not in selected_tools_set:
            if spec.get("category") == "viewer":
                viewer_dir = prefix / "engines" / tid
                if viewer_dir.is_dir() and any(viewer_dir.iterdir()):
                    tools_report[tid] = {
                        "status": "ok",
                        "required": False,
                        "manifest_status": spec["status"],
                        "source": "prefix",
                        "path": str(viewer_dir),
                        "version": spec["version"],
                        "expected_version": spec["version"],
                        "details": {"optional": True, "toolbox": t2tb.get(tid)},
                    }
                    continue
            tools_report[tid] = {
                "status": "skipped",
                "required": False,
                "manifest_status": spec["status"],
                "source": "none",
                "path": None,
                "version": None,
                "expected_version": spec.get("version"),
                "details": {
                    "reason": "unselected_toolbox",
                    "toolbox": t2tb.get(tid),
                },
            }
            continue

        if spec.get("category") == "viewer":
            viewer_dir = prefix / "engines" / tid
            present = viewer_dir.is_dir() and any(viewer_dir.iterdir())
            viewer_selected = selected_tools_set is not None and tid in selected_tools_set
            viewer_status = "ok" if present else "optional_missing"
            tools_report[tid] = {
                "status": viewer_status,
                "required": False,
                "manifest_status": spec["status"],
                "source": "prefix" if present else "none",
                "path": str(viewer_dir) if present else None,
                "version": spec["version"] if present else None,
                "expected_version": spec["version"],
                "details": {"optional": not viewer_selected, "toolbox": t2tb.get(tid)},
            }
            continue

        required = bool(spec.get("required", False))
        m_status = spec["status"]
        expected_ver = spec.get("version")

        if tid == "pa-verify":
            pvres = probe_pa_verify(prefix, plat)
            entry = {
                "status": pvres["status"],
                "required": required,
                "manifest_status": m_status,
                "source": pvres["source"],
                "path": pvres["path"],
                "version": pvres["version"],
                "expected_version": expected_ver,
                "details": pvres.get("details", {}),
            }
            tools_report[tid] = entry
            if entry["status"] != "ok":
                errors.append("pa-verify headless physical verification runtime is missing or unhealthy")
            else:
                has_manifest_engine = bool((spec.get("engine_artifacts") or {}).get(plat))
                sr = (entry.get("details") or {}).get("strmrun") or {}
                if has_manifest_engine and not sr.get("installed"):
                    msg = "pa-verify headless Ruby engine (pv-engine/strmrun) is not installed under engines/pv-runtime/"
                    if strict:
                        errors.append(msg)
                    else:
                        warnings.append(msg)
                elif sr.get("installed") and not sr.get("ok"):
                    errors.append("pa-verify headless Ruby engine (pv-engine/strmrun) failed health probe")
            continue

        if spec.get("packaging") == "python-venv":
            explicitly_selected = selected_tools_set is not None and tid in selected_tools_set
            entry = probe_python_venv_tool(tid, spec, prefix, plat, toolbox_id=t2tb.get(tid))
            if entry["status"] == "missing" and not explicitly_selected and not required:
                entry["status"] = "optional_missing"
                tools_report[tid] = entry
            else:
                tools_report[tid] = entry
                if entry["status"] != "ok":
                    errors.append(
                        f"Selected Python venv tool '{tid}' is {entry['status']} under {entry['details'].get('venv')}"
                    )
            continue

        vc = spec.get("version_check") or {}
        bin_name = vc.get("binary") or (spec.get("binaries") or [tid])[0]
        bin_path, src = find_tool_binary(bin_name, prefix, plat)
        if bin_path is None:
            if not required:
                status = "optional_missing"
            elif m_status == "upcoming":
                status = "missing_upcoming"
                msg = f"{tid} is marked 'upcoming' and not yet installed (pass --local-bin {tid}=<path>)"
                if strict:
                    errors.append(msg)
                else:
                    warnings.append(msg)
            else:
                status = "missing"
                errors.append(f"Required tool '{tid}' not found in {prefix / 'bin'} or PATH")
            tools_report[tid] = {
                "status": status,
                "required": required,
                "manifest_status": m_status,
                "source": "none",
                "path": None,
                "version": None,
                "expected_version": expected_ver,
                "details": {},
            }
            continue

        env = os.environ.copy()
        prefix_bin = str(prefix / "bin")
        env["PATH"] = prefix_bin + os.pathsep + env.get("PATH", "")
        rc, out, err = run_cmd([str(bin_path), *(vc.get("args") or ["--version"])], timeout=20, env=env)
        combined = out or err
        parsed_ver: Optional[str] = None
        details: Dict[str, Any] = {}

        if rc != 0:
            tools_report[tid] = {
                "status": "error",
                "required": required,
                "manifest_status": m_status,
                "source": src,
                "path": str(bin_path),
                "version": None,
                "expected_version": expected_ver,
                "details": {"returncode": rc, "stderr": err[:400], "stdout": out[:400]},
            }
            if required or strict:
                errors.append(f"Tool '{tid}' failed version probe (rc={rc})")
            else:
                warnings.append(f"Optional tool '{tid}' failed version probe (rc={rc})")
            continue

        parse_mode = vc.get("parse", "stdout")
        if parse_mode == "json":
            for line in out.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if vc.get("field", "version") in obj:
                    parsed_ver = str(obj[vc.get("field", "version")])
                    if tid == "toa" and isinstance(obj.get("tools"), list):
                        details["subtools_found"] = len(obj["tools"])
                        details["subtools_prefixes"] = [t.get("prefix") for t in obj["tools"]]
                        details["format_version"] = obj.get("toa")
                    break
        elif parse_mode == "regex":
            m = re.search(vc.get("pattern", r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)"), combined)
            if m:
                parsed_ver = m.group(1)
            meaningful = [ln.strip() for ln in combined.splitlines() if ln.strip() and set(ln.strip()) != {"*"}]
            details["raw_version_line"] = meaningful[0] if meaningful else ""
        else:
            parsed_ver = combined.splitlines()[0] if combined else None

        if tid == "toa":
            expected_sub = len(spec.get("binaries", [])) - 1
            found_sub = details.get("subtools_found", 0)
            if found_sub < expected_sub:
                warnings.append(
                    f"toa reported {found_sub}/{expected_sub} sub-tools (expected all 9 toa-* binaries in prefix/bin)"
                )

        if tid == "ngspice":
            spinit = prefix / "share" / "ngspice" / "scripts" / "spinit"
            lib_dir = prefix / "lib" / "ngspice"
            cms = list(lib_dir.glob("*.cm")) if lib_dir.is_dir() else []
            osdi_names = sorted(p.name for p in lib_dir.glob("*.osdi")) if lib_dir.is_dir() else []
            if src == "prefix":
                details["spinit_present"] = spinit.is_file()
                details["codemodels_count"] = len(cms)
                details["osdi_count"] = len(osdi_names)
                details["osdi_models"] = osdi_names
                details["osdi_dir"] = str(lib_dir)
                if not spinit.is_file():
                    warnings.append("ngspice installed in prefix without share/ngspice/scripts/spinit")
            elif osdi_names:
                details["osdi_count"] = len(osdi_names)
                details["osdi_models"] = osdi_names
                details["osdi_dir"] = str(lib_dir)

        tools_report[tid] = {
            "status": "ok",
            "required": required,
            "manifest_status": m_status,
            "source": src,
            "path": str(bin_path),
            "version": parsed_ver,
            "expected_version": expected_ver,
            "details": details,
        }

    # Check skills (auto-skip if prefix was installed with --no-skills unless --strict demands them,
    # and auto-skip tool-bound skills for unselected toolboxes even under --strict)
    s_index = skills_index if skills_index is not None else load_skills_index()
    skills_skipped_in_ledger = ledger.get("skills_installed") is False
    skills_report = probe_skills(
        s_index,
        prefix,
        strict=strict,
        warnings=warnings,
        errors=errors,
        ignore_skills=ignore_skills,
        skills_skipped_in_ledger=skills_skipped_in_ledger,
        selected_tools=selected_tools_set,
    )

    # Check PDKs in manifest and any extra directories under <prefix>/pdks
    pdks_root = prefix / "pdks"
    known_pdk_ids = list(manifest["pdks"].keys())
    if pdks_root.is_dir():
        for child in sorted(pdks_root.iterdir()):
            if child.is_dir() and child.name not in known_pdk_ids:
                known_pdk_ids.append(child.name)

    for pid in known_pdk_ids:
        pspec = manifest["pdks"].get(pid, {})
        is_default = bool(pspec.get("default", False))
        m_status = pspec.get("status", "local")
        pdir = pdks_root / pid
        pjson = pdir / "pdk.json"
        if pjson.is_file():
            try:
                pmeta = json.loads(pjson.read_text(encoding="utf-8"))
                valid = pmeta.get("schema") == PDK_SCHEMA
                pdk_details: Dict[str, Any] = {"id": pmeta.get("id", pid)}
                if valid:
                    _, overlay_details, overlay_warn = _probe_pdk_models_overlay(pid, pdir, pmeta)
                    pdk_details.update(overlay_details)
                    if overlay_warn:
                        warnings.append(overlay_warn)
                pdks_report[pid] = {
                    "status": "ok" if valid else "invalid",
                    "default": is_default,
                    "path": str(pdir),
                    "schema": pmeta.get("schema"),
                    "version": pmeta.get("version"),
                    "details": pdk_details,
                }
                if not valid:
                    errors.append(f"PDK '{pid}' has unexpected schema {pmeta.get('schema')!r}")
            except Exception as exc:
                pdks_report[pid] = {
                    "status": "invalid",
                    "default": is_default,
                    "path": str(pdir),
                    "schema": None,
                    "version": None,
                    "details": {"error": str(exc)},
                }
                errors.append(f"PDK '{pid}' pdk.json failed to parse: {exc}")
        else:
            pdk_missing_details: Dict[str, Any] = {}
            if selected_pdks_set is not None and pid not in selected_pdks_set:
                if is_default:
                    status = "skipped"
                    pdk_missing_details["reason"] = (
                        "installed_with_pdk_none" if not selected_pdks_set else "not_in_selected_pdks"
                    )
                else:
                    status = "optional_missing"
            elif selected_pdks_set is not None and pid in selected_pdks_set:
                status = "missing"
                errors.append(f"Selected PDK '{pid}' is missing from {pdks_root}")
            elif not is_default:
                status = "optional_missing"
            elif m_status == "upcoming":
                status = "missing_upcoming"
                msg = f"Default PDK '{pid}' is marked 'upcoming' and not yet installed (pass --local-pdk {pid}=<dir>)"
                if strict:
                    errors.append(msg)
                else:
                    warnings.append(msg)
            else:
                status = "missing"
                errors.append(f"Default PDK '{pid}' is missing from {pdks_root}")
            pdks_report[pid] = {
                "status": status,
                "default": is_default,
                "path": None,
                "schema": None,
                "version": None,
                "details": pdk_missing_details,
            }

    env_sh = prefix / "env.sh"
    env_ps1 = prefix / "env.ps1"
    env_cmd = prefix / "env.cmd"
    report_out: Dict[str, Any] = {
        "schema": DOCTOR_SCHEMA,
        "ok": len(errors) == 0,
        "strict": strict,
        "timestamp": utc_now_iso(),
        "platform": plat,
        "python": {
            "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "cp_tag": python_cp_tag(),
            "executable": sys.executable,
        },
        "prefix": str(prefix),
        "profile": active_profile,
        "toolboxes": active_toolboxes,
        "env_scripts": {
            "sh": str(env_sh) if env_sh.is_file() else None,
            "ps1": str(env_ps1) if env_ps1.is_file() else None,
            "cmd": str(env_cmd) if env_cmd.is_file() else None,
        },
        "tools": tools_report,
        "skills": skills_report,
        "pdks": pdks_report,
        "warnings": warnings,
        "errors": errors,
    }
    return report_out


def load_deployed_managed_skill_dirs(prefix: Path) -> Optional[List[Path]]:
    """Read `<prefix>/skills/deployed.json` and return existing target dirs holding PlainAnalog-managed skills.

    Returns `None` when `deployed.json` does not exist (no prior sync ledger). Returns a list
    (possibly empty) when `deployed.json` exists, skipping any deleted or unmanaged directories
    so `upgrade` never recreates deleted folders or pollutes unmanaged user directories.
    """
    deployed_file = prefix / "skills" / "deployed.json"
    if not deployed_file.is_file():
        return None
    try:
        ddata = json.loads(deployed_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(ddata, dict):
        return None

    candidates: List[Path] = []
    seen: set = set()

    def _add_candidate(p: Path) -> None:
        try:
            rp = p.expanduser().resolve()
        except Exception:
            rp = p
        key = str(rp)
        if key not in seen:
            seen.add(key)
            candidates.append(rp)

    raw_targets = ddata.get("targets")
    if isinstance(raw_targets, list):
        for entry in raw_targets:
            if isinstance(entry, str) and entry.strip():
                _add_candidate(Path(entry))

    raw_skills = ddata.get("skills")
    if isinstance(raw_skills, dict):
        for paths in raw_skills.values():
            if not isinstance(paths, list):
                continue
            for p_str in paths:
                if isinstance(p_str, str) and p_str.strip():
                    # <target_dir>/<skill_dir>/SKILL.md -> parent.parent is <target_dir>
                    _add_candidate(Path(p_str).parent.parent)

    managed_dirs: List[Path] = []
    for tdir in candidates:
        if not tdir.is_dir():
            continue
        try:
            has_managed = any(child.is_dir() and is_managed_skill_dir(child) for child in tdir.iterdir())
        except OSError:
            has_managed = False
        if has_managed:
            managed_dirs.append(tdir)
    return managed_dirs


def resolve_upgrade_options(
    prefix: Path,
    manifest: Dict[str, Any],
    *,
    explicit_profile: Optional[str],
    explicit_pdk: str,
    explicit_skills_targets: List[str],
    explicit_skills_dirs: List[Path],
    explicit_skip_skills: bool,
    explicit_no_path: bool,
    explicit_shell_profile: Optional[Path],
    local_skills: Dict[str, Path],
    explicit_toolboxes: Optional[List[str]] = None,
    quiet: bool = False,
) -> Dict[str, Any]:
    """Derive smart in-place upgrade defaults from `<prefix>/installed.json` and `skills/deployed.json`."""
    ledger = load_installed_ledger(prefix)
    profiles = manifest.get("profiles") or {}

    prev_profile_raw = ledger.get("profile")
    prev_profile: Optional[str] = None
    if prev_profile_raw == "custom":
        prev_profile = "custom"
    elif isinstance(prev_profile_raw, str) and prev_profile_raw in profiles:
        prev_profile, _ = normalize_profile_name(manifest, prev_profile_raw)

    prev_toolboxes: Optional[List[str]] = None
    if isinstance(ledger.get("toolboxes"), list) and ledger["toolboxes"]:
        prev_toolboxes = [str(tb) for tb in ledger["toolboxes"] if isinstance(tb, str)]

    tb_plan = resolve_toolbox_and_profile(
        manifest,
        explicit_profile=explicit_profile,
        explicit_toolboxes=explicit_toolboxes,
        prior_profile=prev_profile,
        prior_toolboxes=prev_toolboxes,
        is_upgrade=True,
        quiet=quiet,
    )
    effective_profile = tb_plan["profile"]
    pdk_base_profile = tb_plan["pdk_base_profile"]
    effective_toolboxes = tb_plan["toolboxes"]

    if explicit_pdk:
        requested_pdks = [p.strip() for p in explicit_pdk.split(",") if p.strip()]
    elif explicit_profile is None and isinstance(ledger.get("pdks_selected"), list) and not ledger["pdks_selected"]:
        # Prior install explicitly passed --pdk none: preserve zero-PDK choice unless user passes --pdk or --profile
        requested_pdks = ["none"]
    elif explicit_profile is None and isinstance(ledger.get("installed_pdks"), dict):
        if not ledger["installed_pdks"] and ledger.get("profile") == "custom":
            requested_pdks = ["none"]
        else:
            prof_pdks = list((profiles.get(pdk_base_profile) or {}).get("pdks", []))
            if effective_profile == "custom":
                prior_manifest_pdks = [
                    pid
                    for pid, pinfo in ledger["installed_pdks"].items()
                    if pid in (manifest.get("pdks") or {})
                    and (not isinstance(pinfo, dict) or pinfo.get("source") != "local-pdk")
                ]
                requested_pdks = prior_manifest_pdks if prior_manifest_pdks else []
            else:
                merged_pdks = list(prof_pdks)
                for pid, pinfo in ledger["installed_pdks"].items():
                    if (
                        pid in (manifest.get("pdks") or {})
                        and pid not in merged_pdks
                        and (not isinstance(pinfo, dict) or pinfo.get("source") != "local-pdk")
                    ):
                        merged_pdks.append(pid)
                requested_pdks = merged_pdks if merged_pdks != prof_pdks else []
    else:
        requested_pdks = []

    refreshed_skill_dirs: List[Path] = []
    if explicit_skip_skills:
        skip_skills = True
        skills_targets: List[str] = []
        skills_dirs: List[Path] = []
    elif explicit_skills_targets or explicit_skills_dirs:
        skip_skills = False
        skills_targets = list(explicit_skills_targets)
        skills_dirs = list(explicit_skills_dirs)
    elif ledger.get("skills_installed") is False and not local_skills:
        skip_skills = True
        skills_targets = []
        skills_dirs = []
    else:
        skip_skills = False
        managed_dirs = load_deployed_managed_skill_dirs(prefix)
        if managed_dirs is not None:
            skills_targets = ["none"]
            skills_dirs = managed_dirs
            refreshed_skill_dirs = list(managed_dirs)
        else:
            skills_targets = []
            skills_dirs = []

    if explicit_no_path:
        configure_path = False
    elif explicit_shell_profile is not None:
        configure_path = True
    elif isinstance(ledger.get("path_config"), dict) and ledger["path_config"].get("action") == "skipped":
        configure_path = False
    else:
        configure_path = True

    return {
        "profile": effective_profile,
        "pdk_base_profile": pdk_base_profile,
        "toolboxes": effective_toolboxes,
        "requested_pdks": requested_pdks,
        "skip_skills": skip_skills,
        "skills_targets": skills_targets,
        "skills_dirs": skills_dirs,
        "configure_path": configure_path,
        "preserved_from_ledger": bool(ledger),
        "refreshed_skill_dirs": [str(p) for p in refreshed_skill_dirs],
    }


def write_installed_ledger(prefix: Path, payload: Dict[str, Any]) -> None:
    prefix.mkdir(parents=True, exist_ok=True)
    ledger = prefix / "installed.json"
    ledger.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Online & Offline install commands
# ---------------------------------------------------------------------------


def _resolve_pdk_selection(
    manifest: Dict[str, Any],
    profile_name: Optional[str],
    requested_pdks: Optional[List[str]],
    bundled_ids: Optional[List[str]] = None,
) -> List[str]:
    """Resolve the ordered list of PDK IDs to install for online or offline mode.

    Supports `--pdk all` (expands to all available manifest PDKs online, or all bundled PDKs offline),
    explicit comma-separated PDK IDs, or profile defaults (`core`/`minimal` -> `mock180`, `full` -> `mock180`,
    `sky130A`, `gf180mcuD`, `ihp_sg13g2`). In offline mode with no explicit `--pdk`, any custom non-manifest PDKs
    staged inside the bundle (via `--include-pdk`) are also installed automatically.
    """
    manifest_pdks = manifest.get("pdks") or {}
    req = [p.strip() for p in (requested_pdks or []) if p and p.strip()]

    def _dedup(items: List[str]) -> List[str]:
        out: List[str] = []
        for item in items:
            if item not in out:
                out.append(item)
        return out

    if req:
        lower_req = [item.lower() for item in req]
        if "none" in lower_req:
            if len(lower_req) > 1:
                raise RuntimeError("Cannot combine '--pdk none' with other PDK IDs")
            return []
        expanded: List[str] = []
        for item in req:
            if item.lower() == "all":
                if bundled_ids is not None:
                    # Manifest order first, then any extra custom bundled PDKs sorted
                    for pid in manifest_pdks:
                        if pid in bundled_ids:
                            expanded.append(pid)
                    for pid in sorted(bundled_ids):
                        if pid not in expanded:
                            expanded.append(pid)
                else:
                    for pid, pspec in manifest_pdks.items():
                        if isinstance(pspec, dict) and pspec.get("status") == "available":
                            expanded.append(pid)
            else:
                expanded.append(item)
        return _dedup(expanded)

    if profile_name is not None:
        lookup_profile = default_profile_name(manifest) if profile_name == "custom" else profile_name
        canon_p, _ = normalize_profile_name(manifest, lookup_profile)
        prof = (manifest.get("profiles") or {}).get(canon_p or lookup_profile)
        if not isinstance(prof, dict):
            raise RuntimeError(f"Unknown profile {profile_name!r}; expected one of {list(manifest.get('profiles') or {})}")
        selected = list(prof.get("pdks") or [])
        if bundled_ids is not None:
            for pid in sorted(bundled_ids):
                if pid not in manifest_pdks and pid not in selected:
                    selected.append(pid)
        return _dedup(selected)

    if bundled_ids is not None:
        return _dedup(list(bundled_ids))
    return []


def cmd_install_online(
    manifest: Dict[str, Any],
    skills_index: Dict[str, Any],
    prefix: Path,
    profile_name: str,
    requested_pdks: List[str],
    local_bins: Dict[str, Path],
    local_pdks: Dict[str, Path],
    local_skills: Dict[str, Path],
    skip_skills: bool,
    skills_targets: List[str],
    skills_dirs: List[Path],
    configure_path: bool,
    shell_profile: Optional[Path],
    build_ngspice: bool,
    dry_run: bool,
    quiet: bool,
    selected_toolboxes: Optional[List[str]] = None,
    pdk_base_profile: Optional[str] = None,
    remote_bundled_skills: Optional[Dict[str, str]] = None,
    write_skills_index_payload: bool = False,
) -> Dict[str, Any]:
    plat = detect_platform()
    cp = python_cp_tag()
    if selected_toolboxes is not None and (manifest.get("toolboxes") or {}):
        eff_toolboxes = _order_toolboxes(manifest, selected_toolboxes)
        selected_tools = expand_toolboxes_to_tools(manifest, eff_toolboxes)
        eff_profile = profile_name
        eff_pdk_profile = pdk_base_profile or (
            default_profile_name(manifest) if profile_name == "custom" else profile_name
        )
    else:
        canon_p, _ = normalize_profile_name(manifest, profile_name)
        eff_profile = canon_p or profile_name
        if eff_profile not in manifest["profiles"]:
            raise RuntimeError(f"Unknown profile {profile_name!r}; expected one of {list(manifest['profiles'])}")
        eff_pdk_profile = pdk_base_profile or eff_profile
        eff_toolboxes = get_profile_toolboxes(manifest, eff_profile)
        selected_tools = (
            expand_toolboxes_to_tools(manifest, eff_toolboxes)
            if eff_toolboxes and (manifest.get("toolboxes") or {})
            else list(manifest["profiles"][eff_profile]["tools"])
        )

    for extra_t in local_bins:
        if extra_t in manifest["tools"] and extra_t not in selected_tools:
            selected_tools.append(extra_t)

    # Enforce min_python only when a selected toolbox or tool requires a newer Python
    check_selected_min_python(manifest, eff_toolboxes, selected_tools)

    selected_pdks: List[str] = _resolve_pdk_selection(manifest, eff_pdk_profile, requested_pdks, bundled_ids=None)
    for extra_p in local_pdks:
        if extra_p not in selected_pdks:
            selected_pdks.append(extra_p)

    cache_dir = prefix / ".cache"
    actions: List[Dict[str, Any]] = []
    warnings: List[str] = []
    installed_tools: Dict[str, Any] = {}
    installed_pdks: Dict[str, Any] = {}

    tb_tag = f" toolboxes={','.join(eff_toolboxes)}" if eff_toolboxes else ""
    log_info(
        f"PlainAnalog online install -> prefix={prefix} platform={plat} python={cp} profile={eff_profile}{tb_tag}",
        quiet,
    )

    for tid in selected_tools:
        spec = manifest["tools"][tid]
        if tid in local_bins:
            src = local_bins[tid]
            actions.append({"tool": tid, "action": "local-bin", "source": str(src)})
            if not dry_run:
                installed_tools[tid] = install_local_bin_override(tid, spec, src, prefix, plat, quiet)
            continue

        if spec["status"] == "upcoming":
            msg = f"Skipping '{tid}' (status=upcoming). Supply --local-bin {tid}=<path> to install locally."
            warnings.append(msg)
            actions.append({"tool": tid, "action": "skip_upcoming", "note": msg})
            log_info(f"  [skip] {msg}", quiet)
            continue

        if tid == "pa-verify":
            wheels_for_plat = spec.get("python_wheels", {}).get(plat, {})
            wheel_art = wheels_for_plat.get(cp)
            eng_art = (spec.get("engine_artifacts") or {}).get(plat)
            if not wheel_art:
                msg = (
                    f"No pinned pa-verify runtime wheel for ({plat}, {cp}); "
                    f"supported Python tags: {', '.join(sorted(wheels_for_plat.keys()))}"
                )
                warnings.append(msg)
                actions.append({"tool": tid, "action": "skip_unsupported_python", "note": msg})
                log_info(f"  [warn] {msg}", quiet)
                continue
            actions.append({
                "tool": tid,
                "action": "download_and_extract_wheel",
                "url": wheel_art["url"],
                "sha256": wheel_art["sha256"],
            })
            if isinstance(eng_art, dict) and eng_art.get("url"):
                actions.append({
                    "tool": tid,
                    "action": "download_and_extract_pv_engine",
                    "url": eng_art["url"],
                    "sha256": eng_art["sha256"],
                })
            if not dry_run:
                whl = download_verified(
                    wheel_art["url"],
                    wheel_art["sha256"],
                    cache_dir,
                    wheel_art["filename"],
                    quiet=quiet,
                    expected_size=wheel_art.get("size"),
                )
                pv_info: Dict[str, Any] = {
                    "version": spec["version"],
                    "sha256": wheel_art["sha256"],
                    **install_pv_runtime_wheel(whl, prefix, plat, quiet),
                }
                if isinstance(eng_art, dict) and eng_art.get("url"):
                    eng_arc = download_verified(
                        eng_art["url"],
                        eng_art["sha256"],
                        cache_dir,
                        eng_art["filename"],
                        quiet=quiet,
                        expected_size=eng_art.get("size"),
                    )
                    pv_info["pv_engine"] = {
                        "sha256": eng_art["sha256"],
                        **install_pv_engine_archive(eng_arc, eng_art["archive_type"], prefix, quiet),
                    }
                installed_tools[tid] = pv_info
            continue

        if tid == "ngspice":
            art = spec.get("artifacts", {}).get(plat)
            if not art:
                warnings.append(f"No ngspice entry for platform {plat}")
                continue
            acq = art.get("acquisition", "")
            if acq == "strip_7z":
                actions.append({
                    "tool": tid,
                    "action": "download_and_strip_7z",
                    "url": art["url"],
                    "sha256": art["sha256"],
                })
                if not dry_run:
                    arc = download_verified(
                        art["url"],
                        art["sha256"],
                        cache_dir,
                        art["filename"],
                        quiet=quiet,
                        expected_size=art.get("size"),
                    )
                    res = extract_ngspice_windows_minimal(arc, prefix, quiet)
                    installed_tools[tid] = {
                        "version": spec["version"],
                        "source": "upstream-7z-stripped",
                        "sha256": art["sha256"],
                        **res,
                    }
            elif acq == "bundle_or_source_or_system":
                sys_ng = shutil.which("ngspice")
                if build_ngspice:
                    src_art = spec["source"]
                    actions.append({
                        "tool": tid,
                        "action": "build_from_source",
                        "url": src_art["url"],
                        "sha256": src_art["sha256"],
                    })
                    if not dry_run:
                        tar = download_verified(
                            src_art["url"],
                            src_art["sha256"],
                            cache_dir,
                            src_art["filename"],
                            quiet=quiet,
                            expected_size=src_art.get("size"),
                        )
                        flags = spec.get("minimal_strip_spec", {}).get("unix_configure_flags", [])
                        res = build_ngspice_unix_from_source(tar, prefix, flags, quiet)
                        installed_tools[tid] = {
                            "version": spec["version"],
                            "source": "source-build",
                            "sha256": src_art["sha256"],
                            **res,
                        }
                elif sys_ng:
                    actions.append({"tool": tid, "action": "use_system_path", "path": sys_ng})
                    log_info(f"  [system] ngspice found on PATH: {sys_ng}", quiet)
                    installed_tools[tid] = {"version": "system", "source": "system_path", "path": sys_ng}
                else:
                    hint = art.get("system_install_hint", "Install ngspice or use the Full Offline Bundle")
                    msg = f"ngspice not found on PATH for {plat}. Hint: {hint} (or pass --build-ngspice)"
                    warnings.append(msg)
                    actions.append({"tool": tid, "action": "missing_hint", "note": msg})
                    log_info(f"  [warn] {msg}", quiet)

            osdi_art = (spec.get("osdi_artifacts") or {}).get(plat)
            if isinstance(osdi_art, dict) and osdi_art.get("url"):
                actions.append({
                    "tool": tid,
                    "action": "download_osdi_plugins",
                    "url": osdi_art["url"],
                    "sha256": osdi_art["sha256"],
                })
                if not dry_run:
                    osdi_arc = download_verified(
                        osdi_art["url"],
                        osdi_art["sha256"],
                        cache_dir,
                        osdi_art["filename"],
                        quiet=quiet,
                        expected_size=osdi_art.get("size"),
                    )
                    osdi_info = install_ngspice_osdi_archive(osdi_arc, osdi_art["archive_type"], prefix, quiet)
                    ng_rec = installed_tools.setdefault(tid, {"version": spec["version"], "source": "osdi-only"})
                    if isinstance(ng_rec, dict):
                        ng_rec["osdi_models"] = osdi_info["count"]
                        ng_rec["osdi_plugins"] = {
                            "sha256": osdi_art["sha256"],
                            "filename": osdi_art.get("filename"),
                            **osdi_info,
                        }
            continue

        if spec.get("category") == "viewer":
            art = spec.get("artifacts", {}).get(plat)
            if not art:
                warnings.append(f"No {tid} artifact for platform {plat}")
                continue
            actions.append({"tool": tid, "action": "download_optional", "url": art["url"], "sha256": art["sha256"]})
            if not dry_run:
                arc = download_verified(
                    art["url"],
                    art["sha256"],
                    cache_dir,
                    art["filename"],
                    quiet=quiet,
                    expected_size=art.get("size"),
                )
                vdir = install_viewer_artifact(tid, art, arc, prefix, quiet)
                installed_tools[tid] = {
                    "version": spec["version"],
                    "release_tag": spec.get("release_tag"),
                    "path": str(vdir),
                    "sha256": art["sha256"],
                }
            continue

        if spec.get("packaging") == "python-venv":
            actions.append({
                "tool": tid,
                "action": "install_python_venv",
                "venv_name": spec.get("venv_name") or tid,
                "pip_packages": list(spec.get("pip_packages") or []),
            })
            if not dry_run:
                installed_tools[tid] = install_python_venv_tool(tid, spec, prefix, plat, cache_dir, quiet)
            continue

        art = spec.get("artifacts", {}).get(plat)
        if not art:
            msg = f"No prebuilt artifact for '{tid}' on {plat} (supply --local-bin {tid}=<path>)"
            warnings.append(msg)
            actions.append({"tool": tid, "action": "skip_unsupported_platform", "note": msg})
            log_info(f"  [warn] {msg}", quiet)
            continue

        actions.append({
            "tool": tid,
            "action": "download_and_extract",
            "url": art["url"],
            "sha256": art["sha256"],
        })
        if not dry_run:
            arc = download_verified(
                art["url"],
                art["sha256"],
                cache_dir,
                art["filename"],
                quiet=quiet,
                expected_size=art.get("size"),
            )
            bins = install_binaries_from_archive(
                arc, art["archive_type"], spec.get("binaries") or [tid], prefix / "bin", plat
            )
            log_info(f"  [installed] {tid} {spec['version']} -> {len(bins)} binary(ies)", quiet)
            installed_tools[tid] = {
                "version": spec["version"],
                "release_tag": spec.get("release_tag"),
                "source": "github-release",
                "sha256": art["sha256"],
                "binaries": bins,
            }

    # Skills installation & optional harness sync
    skills_res: Optional[Dict[str, Any]] = None
    if not skip_skills:
        skills_res = install_skills_into_prefix(
            skills_index=skills_index,
            prefix=prefix,
            mode="online",
            bundle_root=None,
            local_skills=local_skills,
            skills_targets=skills_targets,
            skills_dirs=skills_dirs,
            cache_dir=cache_dir,
            dry_run=dry_run,
            quiet=quiet,
            selected_tools=selected_tools,
            remote_bundled_skills=remote_bundled_skills,
            write_skills_index_payload=write_skills_index_payload,
        )
        warnings.extend(skills_res.get("warnings", []))

    # PDKs
    for pid in selected_pdks:
        if pid in local_pdks:
            actions.append({"pdk": pid, "action": "local-pdk", "source": str(local_pdks[pid])})
            if not dry_run:
                installed_pdks[pid] = install_local_pdk(pid, local_pdks[pid], prefix, quiet)
            continue
        pspec = manifest["pdks"].get(pid)
        if not pspec:
            warnings.append(f"Unknown PDK '{pid}' requested (supply --local-pdk {pid}=<dir>)")
            continue
        if pspec["status"] == "upcoming" or not pspec.get("artifact"):
            msg = f"Skipping PDK '{pid}' (status={pspec['status']}). Supply --local-pdk {pid}=<dir> to install locally."
            warnings.append(msg)
            actions.append({"pdk": pid, "action": "skip_upcoming", "note": msg})
            log_info(f"  [skip] {msg}", quiet)
            continue
        art = pspec["artifact"]
        actions.append({"pdk": pid, "action": "download_and_extract_pdk", "url": art["url"], "sha256": art["sha256"]})
        if not dry_run:
            arc = download_verified(
                art["url"], art["sha256"], cache_dir, art["filename"], quiet=quiet, expected_size=art.get("size")
            )
            pdk_rec = extract_pdk_archive(
                arc, art["archive_type"], pid, prefix, quiet, sha256=art["sha256"]
            )
            if pspec.get("release_tag"):
                pdk_rec["release_tag"] = pspec["release_tag"]
            installed_pdks[pid] = pdk_rec

    pdk_toa_index: Optional[Dict[str, Any]] = None
    env_scripts: Dict[str, str] = {}
    path_config: Dict[str, Any] = {"action": "skipped"}
    if not dry_run:
        pdk_toa_index = rebuild_pdks_toa_source_list(prefix, quiet=quiet)
        env_scripts = write_env_scripts(prefix)
    if configure_path:
        path_config = configure_environment_path(prefix, shell_profile=shell_profile, dry_run=dry_run)
        if not dry_run:
            log_info(f"  [path] {path_config['method']} ({path_config['action']}) -> {path_config['target']}", quiet)

    result: Dict[str, Any] = {
        "schema": "plain-analog-install/1",
        "ok": True,
        "mode": "online",
        "dry_run": dry_run,
        "timestamp": utc_now_iso(),
        "distribution_version": manifest["distribution"]["version"],
        "distribution_release_tag": manifest["distribution"].get("release_tag") or f"v{manifest['distribution']['version']}",
        "platform": plat,
        "python_cp": cp,
        "profile": eff_profile,
        "toolboxes": eff_toolboxes,
        "pdks_selected": selected_pdks,
        "prefix": str(prefix),
        "env_scripts": env_scripts,
        "path_config": path_config,
        "actions": actions,
        "installed_tools": installed_tools,
        "skills_installed": not skip_skills,
        "installed_skills": (skills_res or {}).get("installed_skills", {}),
        "skills_deployed_targets": (skills_res or {}).get("deployed_targets", {}),
        "installed_pdks": installed_pdks,
        "warnings": warnings,
    }
    if pdk_toa_index is not None:
        result["pdk_toa_source_list"] = pdk_toa_index
    if not dry_run:
        write_installed_ledger(prefix, result)
    return result


def verify_bundle_checksums(bundle_root: Path, quiet: bool) -> int:
    sums_file = bundle_root / "BUNDLE-SHA256SUMS"
    if not sums_file.is_file():
        return 0
    verified = 0
    for line in sums_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        expected, rel = parts[0].strip().lower(), parts[1].strip().lstrip("*")
        fpath = (bundle_root / rel).resolve()
        if not fpath.is_file():
            raise RuntimeError(f"Bundle integrity error: missing file {rel}")
        actual = sha256_file(fpath)
        if actual != expected:
            raise RuntimeError(f"Bundle integrity error for {rel}: expected {expected}, got {actual}")
        verified += 1
    log_info(f"  [verified] {verified} bundled files matched BUNDLE-SHA256SUMS", quiet)
    return verified


def _copy_selected_offline_trees(
    root: Path,
    prefix: Path,
    manifest: Dict[str, Any],
    selected_tools: Optional[List[str]],
    plat: str,
) -> None:
    """Copy bundled bin/, lib/, share/ trees into prefix, filtering by selected_tools when specified."""
    if selected_tools is None:
        for sub in ("bin", "lib", "share"):
            src_sub = root / sub
            if src_sub.is_dir():
                dst_sub = prefix / sub
                shutil.copytree(src_sub, dst_sub, dirs_exist_ok=True)
                if sub == "bin":
                    for f in dst_sub.iterdir():
                        if f.is_file():
                            mark_executable(f)
        return

    sel_set = set(selected_tools)
    ngspice_dlls = {"libomp140.x86_64.dll", "sndfile.dll", "samplerate.dll"}

    # Build lowercase excluded filename set for unselected manifest tools
    excluded_bins: set = set()
    for tid, tspec in (manifest.get("tools") or {}).items():
        if tid in sel_set:
            continue
        if tid == "ngspice":
            excluded_bins.update({"ngspice", "ngspice.exe", "ngspice_con.exe"} | ngspice_dlls)
        elif tid == "pa-verify":
            excluded_bins.update({"pa-verify", "pa-verify.cmd", "pa-verify.exe"})
        else:
            for b in tspec.get("binaries") or []:
                excluded_bins.add(b.lower())
                excluded_bins.add(f"{b.lower()}.exe")

    src_bin = root / "bin"
    if src_bin.is_dir():
        dst_bin = prefix / "bin"
        dst_bin.mkdir(parents=True, exist_ok=True)
        for f in sorted(src_bin.iterdir()):
            if not f.is_file():
                continue
            if f.name.lower() in excluded_bins:
                continue
            dst_f = dst_bin / f.name
            shutil.copy2(f, dst_f)
            mark_executable(dst_f)

    if "ngspice" in sel_set:
        for sub in ("lib", "share"):
            src_sub = root / sub
            if src_sub.is_dir():
                shutil.copytree(src_sub, prefix / sub, dirs_exist_ok=True)


def cmd_install_offline(
    manifest: Dict[str, Any],
    skills_index: Dict[str, Any],
    bundle_path: Path,
    auto_detected: bool,
    prefix: Path,
    local_bins: Dict[str, Path],
    local_pdks: Dict[str, Path],
    local_skills: Dict[str, Path],
    skip_skills: bool,
    skills_targets: List[str],
    skills_dirs: List[Path],
    configure_path: bool,
    shell_profile: Optional[Path],
    dry_run: bool,
    quiet: bool,
    profile_name: Optional[str] = None,
    requested_pdks: Optional[List[str]] = None,
    selected_toolboxes: Optional[List[str]] = None,
    pdk_base_profile: Optional[str] = None,
) -> Dict[str, Any]:
    plat = detect_platform()
    cp = python_cp_tag()
    if not bundle_path.exists():
        raise RuntimeError(f"Offline bundle not found: {bundle_path}")

    eff_profile: Optional[str] = None
    eff_pdk_profile: Optional[str] = None
    eff_toolboxes: Optional[List[str]] = None
    selected_tools: Optional[List[str]] = None

    if selected_toolboxes is not None and (manifest.get("toolboxes") or {}):
        eff_toolboxes = _order_toolboxes(manifest, selected_toolboxes)
        selected_tools = expand_toolboxes_to_tools(manifest, eff_toolboxes)
        eff_profile = profile_name or "custom"
        eff_pdk_profile = pdk_base_profile or (
            default_profile_name(manifest) if eff_profile == "custom" else eff_profile
        )
    elif profile_name is not None:
        canon_p, _ = normalize_profile_name(manifest, profile_name)
        eff_profile = canon_p or profile_name
        eff_pdk_profile = pdk_base_profile or (
            default_profile_name(manifest) if eff_profile == "custom" else eff_profile
        )
        if eff_profile in (manifest.get("profiles") or {}):
            eff_toolboxes = get_profile_toolboxes(manifest, eff_profile)
            selected_tools = (
                expand_toolboxes_to_tools(manifest, eff_toolboxes)
                if eff_toolboxes and (manifest.get("toolboxes") or {})
                else list(manifest["profiles"][eff_profile].get("tools") or [])
            )

    if selected_tools is not None:
        for extra_t in local_bins:
            if extra_t in manifest["tools"] and extra_t not in selected_tools:
                selected_tools.append(extra_t)

    # Hard offline rejection: never create prefix or fake installed.json for online-only toolboxes
    check_offline_online_only_guard(manifest, eff_toolboxes, selected_tools)

    tag = " (auto-detected self-bundle)" if auto_detected else ""
    log_info(f"PlainAnalog offline install{tag} <- bundle={bundle_path} -> prefix={prefix}", quiet)
    warnings: List[str] = []
    installed_tools: Dict[str, Any] = {}
    installed_pdks: Dict[str, Any] = {}
    selected_pdks: List[str] = []
    skills_res: Optional[Dict[str, Any]] = None

    with tempfile.TemporaryDirectory(prefix="pa-offline-") as td:
        if bundle_path.is_dir():
            root = bundle_path
        else:
            root = Path(td) / "bundle"
            root.mkdir()
            lower = bundle_path.name.lower()
            if lower.endswith(".zip"):
                safe_extract_zip(bundle_path, root)
            elif lower.endswith(".tar.gz") or lower.endswith(".tgz"):
                safe_extract_tar(bundle_path, root)
            else:
                raise RuntimeError(f"Unsupported offline bundle format: {bundle_path.name}")
            entries = list(root.iterdir())
            if len(entries) == 1 and entries[0].is_dir():
                root = entries[0]

        verified_files = verify_bundle_checksums(root, quiet)
        meta_path = root / "bundle-meta.json"
        bundle_meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        bundle_manifest = load_manifest(root / "manifest.json") if (root / "manifest.json").is_file() else manifest
        bundle_tier = str(bundle_meta.get("tier") or ("core" if bundle_meta.get("include_viewers") is False else ""))
        if bundle_meta.get("platform") and bundle_meta["platform"] != plat:
            warnings.append(
                f"Bundle platform is {bundle_meta['platform']}, current host is {plat}"
            )

        # Pre-flight validation: never silently half-install when a '-core' (or viewer-less) offline bundle
        # is asked for '--profile full' or '--toolbox viewers'.
        selected_viewers: List[str] = []
        if selected_tools is not None:
            for tid in selected_tools:
                if manifest.get("tools", {}).get(tid, {}).get("category") == "viewer":
                    selected_viewers.append(tid)
        if selected_viewers:
            missing_viewers: List[str] = []
            for tid in selected_viewers:
                if tid in local_bins:
                    continue
                vspec = manifest["tools"][tid]
                plat_art = (vspec.get("artifacts") or {}).get(plat)
                if not isinstance(plat_art, dict) or not plat_art.get("url"):
                    # Upstream does not publish a viewer binary for this platform (e.g. linux-aarch64)
                    continue
                v_src_dir = root / "engines" / "viewers" / tid
                staged_files = sorted(p for p in v_src_dir.iterdir() if p.is_file()) if v_src_dir.is_dir() else []
                if not staged_files:
                    missing_viewers.append(tid)
            if missing_viewers:
                tier_desc = f"'{bundle_tier}' tier" if bundle_tier else "viewer-less"
                raise RuntimeError(
                    f"Offline bundle '{bundle_path.name}' is a {tier_desc} bundle and does not include "
                    f"desktop viewers (missing: {', '.join(missing_viewers)}). "
                    f"Use '--profile core' with this bundle, switch to '--mode online', or download the "
                    f"'-full' offline bundle from GitHub Releases."
                )

        if not dry_run:
            _copy_selected_offline_trees(root, prefix, manifest, selected_tools, plat)

            # Replace selected bundled PDK subdirectories cleanly while preserving user-fetched external overlays
            src_pdks = root / "pdks"
            bundled_pdk_dirs: Dict[str, Path] = (
                {d.name: d for d in sorted(src_pdks.iterdir()) if d.is_dir()} if src_pdks.is_dir() else {}
            )
            selected_pdks = _resolve_pdk_selection(
                manifest,
                eff_pdk_profile,
                requested_pdks,
                bundled_ids=list(bundled_pdk_dirs.keys()),
            )
            for pid in selected_pdks:
                if pid in local_pdks:
                    continue
                src_pdk = bundled_pdk_dirs.get(pid)
                if src_pdk is not None:
                    _install_staged_pdk_dir(pid, src_pdk, prefix, quiet)
                else:
                    msg = f"PDK '{pid}' not present inside offline bundle {bundle_path}"
                    warnings.append(msg)
                    log_info(f"  [warn] {msg}", quiet)

            want_ngspice = selected_tools is None or "ngspice" in selected_tools
            if want_ngspice and not is_windows_platform(plat):
                ng_real = prefix / "lib" / "ngspice" / "bin" / "ngspice"
                if ng_real.is_file():
                    mark_executable(ng_real)
                relocate_ngspice_unix(prefix)

            want_pa_verify = selected_tools is None or "pa-verify" in selected_tools
            if want_pa_verify:
                wheels_dir = root / "wheels" / "pv-runtime"
                if not wheels_dir.is_dir():
                    wheels_dir = root / "wheels" / "klayout"
                if wheels_dir.is_dir():
                    matches = sorted(wheels_dir.glob(f"klayout-*-{cp}-*.whl"))
                    if matches:
                        pv_spec = bundle_manifest.get("tools", {}).get("pa-verify") or {}
                        pv_info = {
                            "version": pv_spec.get("version"),
                            "source": "bundle",
                            **install_pv_runtime_wheel(matches[0], prefix, plat, quiet),
                        }
                        installed_tools["pa-verify"] = pv_info
                    else:
                        avail = [p.name for p in sorted(wheels_dir.glob("*.whl"))]
                        warnings.append(
                            f"Offline bundle has no pa-verify runtime wheel for {cp}; available: {', '.join(avail) or 'none'}"
                        )

                pv_engine_dir = root / "engines" / "pv-engine"
                if pv_engine_dir.is_dir():
                    eng_archives = sorted(
                        p for p in pv_engine_dir.iterdir()
                        if p.is_file() and p.name.startswith("pv-engine-") and p.name.lower().endswith((".tar.gz", ".tgz", ".zip"))
                    )
                    if eng_archives:
                        earc = eng_archives[0]
                        etype = "zip" if earc.name.lower().endswith(".zip") else "tar.gz"
                        eng_info = install_pv_engine_archive(earc, etype, prefix, quiet)
                        eng_info["sha256"] = sha256_file(earc)
                        if isinstance(installed_tools.get("pa-verify"), dict):
                            installed_tools["pa-verify"]["pv_engine"] = eng_info
                        else:
                            pv_spec = bundle_manifest.get("tools", {}).get("pa-verify") or {}
                            installed_tools["pa-verify"] = {
                                "version": pv_spec.get("version"),
                                "source": "bundle",
                                "pv_engine": eng_info,
                            }

            # Optional desktop viewers (installed only when requested by the active profile or --toolbox viewers)
            for tid in selected_viewers:
                if tid in local_bins:
                    continue
                vspec = (bundle_manifest.get("tools") or {}).get(tid) or manifest["tools"][tid]
                v_src_dir = root / "engines" / "viewers" / tid
                staged_files = sorted(p for p in v_src_dir.iterdir() if p.is_file()) if v_src_dir.is_dir() else []
                if staged_files:
                    plat_art = (vspec.get("artifacts") or {}).get(plat) or {}
                    expected_fname = plat_art.get("filename")
                    chosen = next((p for p in staged_files if p.name == expected_fname), staged_files[0])
                    art_meta = {
                        "filename": chosen.name,
                        "archive_type": (
                            plat_art.get("archive_type")
                            if chosen.name == expected_fname and plat_art.get("archive_type")
                            else _viewer_archive_type(chosen.name)
                        ),
                    }
                    vdir = install_viewer_artifact(tid, art_meta, chosen, prefix, quiet)
                    installed_tools[tid] = {
                        "version": vspec["version"],
                        "release_tag": vspec.get("release_tag"),
                        "source": "bundle",
                        "path": str(vdir),
                        "filename": chosen.name,
                    }
                else:
                    msg = f"Optional viewer '{tid}' has no upstream artifact for {plat} (skipped)"
                    warnings.append(msg)
                    log_info(f"  [warn] {msg}", quiet)

            for tid, src in local_bins.items():
                if tid in manifest["tools"]:
                    installed_tools[tid] = install_local_bin_override(
                        tid, manifest["tools"][tid], src, prefix, plat, quiet
                    )
            for pid, src in local_pdks.items():
                installed_pdks[pid] = install_local_pdk(pid, src, prefix, quiet)
                if pid not in selected_pdks:
                    selected_pdks.append(pid)

            bin_dir = prefix / "bin"
            if bin_dir.is_dir():
                bundled_bin_names = sorted(f.name for f in bin_dir.iterdir() if f.is_file())
                installed_tools["_bundled_binaries"] = bundled_bin_names
                bundled_lower = {b.lower() for b in bundled_bin_names}
                for tid, tspec in (bundle_manifest.get("tools") or {}).items():
                    if tid in installed_tools:
                        continue
                    if selected_tools is not None and tid not in selected_tools:
                        continue
                    if tspec.get("category") == "viewer" or tspec.get("packaging") == "python-venv":
                        continue
                    if tid == "ngspice":
                        ng_cands = {"ngspice", "ngspice.exe", "ngspice_con.exe"}
                        if bundled_lower & ng_cands:
                            ng_entry: Dict[str, Any] = {
                                "version": tspec.get("version"),
                                "source": "bundle",
                            }
                            osdi_dir = prefix / "lib" / "ngspice"
                            osdi_files = sorted(p.name for p in osdi_dir.glob("*.osdi")) if osdi_dir.is_dir() else []
                            if osdi_files:
                                ng_entry["osdi_models"] = len(osdi_files)
                                osdi_art = (tspec.get("osdi_artifacts") or {}).get(plat)
                                if isinstance(osdi_art, dict):
                                    ng_entry["osdi_plugins"] = {
                                        "sha256": osdi_art.get("sha256"),
                                        "filename": osdi_art.get("filename"),
                                        "count": len(osdi_files),
                                        "models": osdi_files,
                                    }
                            installed_tools[tid] = ng_entry
                        continue
                    expected_bins = [exe_name(b, plat).lower() for b in (tspec.get("binaries") or [tid])]
                    if any(b in bundled_lower for b in expected_bins):
                        installed_tools[tid] = {
                            "version": tspec.get("version"),
                            "release_tag": tspec.get("release_tag"),
                            "source": "bundle",
                        }
            pdks_dir = prefix / "pdks"
            if pdks_dir.is_dir():
                for child in sorted(pdks_dir.iterdir()):
                    pjson = child / "pdk.json"
                    if child.is_dir() and pjson.is_file() and child.name not in installed_pdks:
                        try:
                            pmeta = json.loads(pjson.read_text(encoding="utf-8"))
                            pspec_m = (bundle_manifest.get("pdks") or {}).get(child.name) or {}
                            pdk_rec_b: Dict[str, Any] = {
                                "source": "bundle",
                                "path": str(child),
                                "version": pmeta.get("version"),
                                "schema": pmeta.get("schema"),
                            }
                            if pspec_m.get("release_tag"):
                                pdk_rec_b["release_tag"] = pspec_m["release_tag"]
                            installed_pdks[child.name] = pdk_rec_b
                        except Exception:
                            pass

        if not skip_skills:
            bundle_skills_idx = load_skills_index(root / "skills" / "index.json") if (root / "skills" / "index.json").is_file() else skills_index
            skills_res = install_skills_into_prefix(
                skills_index=bundle_skills_idx,
                prefix=prefix,
                mode="offline",
                bundle_root=root,
                local_skills=local_skills,
                skills_targets=skills_targets,
                skills_dirs=skills_dirs,
                cache_dir=prefix / ".cache",
                dry_run=dry_run,
                quiet=quiet,
                selected_tools=selected_tools,
            )
            warnings.extend(skills_res.get("warnings", []))

    pdk_toa_index: Optional[Dict[str, Any]] = None
    env_scripts: Dict[str, str] = {}
    path_config: Dict[str, Any] = {"action": "skipped"}
    if not dry_run:
        pdk_toa_index = rebuild_pdks_toa_source_list(prefix, quiet=quiet)
        env_scripts = write_env_scripts(prefix)
    if configure_path:
        path_config = configure_environment_path(prefix, shell_profile=shell_profile, dry_run=dry_run)
        if not dry_run:
            log_info(f"  [path] {path_config['method']} ({path_config['action']}) -> {path_config['target']}", quiet)

    bundle_ver_str = str(bundle_meta.get("version") or "").strip()
    b_dist = bundle_manifest.get("distribution") or manifest["distribution"]
    b_base_ver = str(b_dist.get("version") or manifest["distribution"]["version"])
    if bundle_ver_str and bundle_ver_str.lstrip("v") != b_base_ver.lstrip("v"):
        dist_release_tag = f"v{bundle_ver_str.lstrip('v')}"
    else:
        dist_release_tag = (
            b_dist.get("release_tag")
            or (f"v{bundle_ver_str.lstrip('v')}" if bundle_ver_str else None)
            or f"v{b_base_ver.lstrip('v')}"
        )
    result: Dict[str, Any] = {
        "schema": "plain-analog-install/1",
        "ok": True,
        "mode": "offline",
        "auto_detected_bundle": auto_detected,
        "dry_run": dry_run,
        "timestamp": utc_now_iso(),
        "distribution_version": manifest["distribution"]["version"],
        "distribution_release_tag": dist_release_tag,
        "bundle": str(bundle_path),
        "bundle_tier": bundle_tier or None,
        "bundle_verified_files": verified_files,
        "platform": plat,
        "python_cp": cp,
        "prefix": str(prefix),
        "env_scripts": env_scripts,
        "path_config": path_config,
        "installed_tools": installed_tools,
        "skills_installed": not skip_skills,
        "installed_skills": (skills_res or {}).get("installed_skills", {}),
        "skills_deployed_targets": (skills_res or {}).get("deployed_targets", {}),
        "installed_pdks": installed_pdks,
        "warnings": warnings,
    }
    if pdk_toa_index is not None:
        result["pdk_toa_source_list"] = pdk_toa_index
    if eff_profile is not None:
        result["profile"] = eff_profile
    if eff_toolboxes is not None:
        result["toolboxes"] = eff_toolboxes
    if eff_profile is not None or requested_pdks:
        result["pdks_selected"] = selected_pdks
    if not dry_run:
        write_installed_ledger(prefix, result)
    return result


# ---------------------------------------------------------------------------
# Uninstall & env management
# ---------------------------------------------------------------------------


def cmd_uninstall(
    prefix: Path,
    keep_path: bool,
    shell_profile: Optional[Path],
    force: bool,
    dry_run: bool,
    quiet: bool,
) -> Dict[str, Any]:
    resolved = prefix.resolve()
    home = Path.home().resolve()
    if resolved == home or resolved == resolved.anchor or str(resolved) == str(resolved.anchor):
        raise RuntimeError(f"Refusing to uninstall dangerous prefix path: {resolved}")

    if resolved.exists() and not force:
        if not ((resolved / "installed.json").is_file() or (resolved / "bin").is_dir()):
            raise RuntimeError(
                f"Directory {resolved} does not look like a PlainAnalog prefix (missing installed.json or bin/); "
                "pass --force to override"
            )

    path_result: Dict[str, Any] = {"action": "kept"}
    if not keep_path:
        path_result = remove_environment_path(resolved, shell_profile=shell_profile, dry_run=dry_run)
        log_info(f"  [path] removed={path_result.get('removed')} ({path_result.get('target')})", quiet)

    # Remove managed deployed skills recorded in <prefix>/skills/deployed.json
    removed_deployed: List[str] = []
    deployed_file = resolved / "skills" / "deployed.json"
    if deployed_file.is_file():
        try:
            ddata = json.loads(deployed_file.read_text(encoding="utf-8"))
            for paths in ddata.get("skills", {}).values():
                for skill_md_str in paths:
                    sdir = Path(skill_md_str).parent
                    if sdir.is_dir() and is_managed_skill_dir(sdir):
                        if not dry_run:
                            shutil.rmtree(sdir)
                        removed_deployed.append(str(sdir))
                        log_info(f"  [uninstall] removed managed deployed skill {sdir}", quiet)
        except Exception:
            pass

    removed_prefix = False
    if resolved.is_dir():
        removed_prefix = True
        if not dry_run:
            shutil.rmtree(resolved)
        log_info(f"  [uninstall] removed prefix {resolved}", quiet)

    return {
        "schema": "plain-analog-uninstall/1",
        "ok": True,
        "dry_run": dry_run,
        "prefix": str(resolved),
        "removed_prefix": removed_prefix,
        "removed_deployed_skills": removed_deployed,
        "path_config": path_result,
    }


# ---------------------------------------------------------------------------
# Bundle builder (Lite Edition + Full Offline Bundle)
# ---------------------------------------------------------------------------


def write_directory_zip(src_dir: Path, out_zip: Path, arc_root: str) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for f in sorted(src_dir.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src_dir).as_posix()
            zf.write(f, f"{arc_root}/{rel}")


def write_directory_targz(src_dir: Path, out_tgz: Path, arc_root: str) -> None:
    out_tgz.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_tgz, "w:gz", compresslevel=6) as tf:
        for f in sorted(src_dir.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src_dir).as_posix()
            tf.add(f, arcname=f"{arc_root}/{rel}")


def copy_lite_files(repo_root: Path, dest_dir: Path) -> None:
    lite_files = [
        "README.md",
        "LICENSE",
        "THIRD-PARTY-LICENSES.txt",
        "COMPATIBILITY.md",
        "INSTALL_FOR_AGENTS.md",
        "manifest.json",
        "compatible.json",
        "bootstrap.py",
        "install.sh",
        "install.ps1",
    ]
    for name in lite_files:
        src = repo_root / name
        if src.is_file():
            dst = dest_dir / name
            shutil.copy2(src, dst)
            if name in ("bootstrap.py", "install.sh"):
                mark_executable(dst)
    for sub in ("schemas", "skills"):
        src_sub = repo_root / sub
        if src_sub.is_dir():
            shutil.copytree(
                src_sub,
                dest_dir / sub,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
    pv_cli_src = repo_root / "scripts" / "pa_verify_cli.py"
    if pv_cli_src.is_file():
        (dest_dir / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy2(pv_cli_src, dest_dir / "scripts" / "pa_verify_cli.py")
        mark_executable(dest_dir / "scripts" / "pa_verify_cli.py")


def write_bundle_internal_sums(bundle_root: Path) -> None:
    lines: List[str] = []
    for f in sorted(bundle_root.rglob("*")):
        if not f.is_file() or f.name == "BUNDLE-SHA256SUMS":
            continue
        rel = f.relative_to(bundle_root).as_posix()
        lines.append(f"{sha256_file(f)}  {rel}")
    _write_text(bundle_root / "BUNDLE-SHA256SUMS", "\n".join(lines) + "\n", newline="\n")


def _platform_available_viewers(
    manifest: Dict[str, Any], target_platform: str, local_bins: Dict[str, Path]
) -> List[str]:
    out: List[str] = []
    for tid, spec in (manifest.get("tools") or {}).items():
        if spec.get("category") != "viewer":
            continue
        if tid in local_bins:
            out.append(tid)
            continue
        if spec.get("status") != "available":
            continue
        art = (spec.get("artifacts") or {}).get(target_platform)
        if isinstance(art, dict) and art.get("url"):
            out.append(tid)
    return out


def cmd_bundle(
    manifest: Dict[str, Any],
    skills_index: Dict[str, Any],
    target_platform: str,
    out_dir: Path,
    version_override: Optional[str],
    include_engines: bool,
    include_skills: bool,
    include_default_pdks: bool,
    include_pdks: Dict[str, Path],
    local_bins: Dict[str, Path],
    local_skills: Dict[str, Path],
    python_tags: Optional[List[str]],
    lite_only: bool,
    quiet: bool,
    include_viewers: bool = True,
    tier: Optional[str] = None,
) -> Dict[str, Any]:
    if target_platform not in manifest["platforms"]:
        raise RuntimeError(f"Unsupported platform {target_platform!r}; expected one of {manifest['platforms']}")

    eff_tier = (tier or ("full" if include_viewers else "core")).strip().lower()
    if eff_tier not in ("core", "full", "both"):
        raise RuntimeError(f"Unsupported bundle --tier {tier!r}; expected one of 'core', 'full', 'both'")

    ver = version_override or manifest["distribution"]["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    produced: List[Dict[str, Any]] = []
    skipped_tiers: List[Dict[str, str]] = []

    with tempfile.TemporaryDirectory(prefix="pa-bundle-") as td:
        tmp = Path(td)
        cache_dir = tmp / "cache"

        # 1. Lite Edition zip
        lite_stage = tmp / "lite"
        lite_stage.mkdir()
        copy_lite_files(SCRIPT_DIR, lite_stage)
        lite_name = f"plainanalog-tools-{ver}-lite.zip"
        lite_path = out_dir / lite_name
        write_directory_zip(lite_stage, lite_path, f"plainanalog-tools-{ver}-lite")
        produced.append({
            "kind": "lite",
            "tier": "lite",
            "filename": lite_name,
            "path": str(lite_path),
            "size": lite_path.stat().st_size,
            "sha256": sha256_file(lite_path),
        })
        log_info(f"[bundle] built {lite_name} ({lite_path.stat().st_size} bytes)", quiet)

        # 2. Platform Offline Bundle(s): core / full / both (reusing one staging tree & download cache)
        if not lite_only:
            stage = tmp / "stage"
            stage.mkdir()
            copy_lite_files(SCRIPT_DIR, stage)
            bundled_tools: Dict[str, Any] = {}
            bundled_pdks: Dict[str, Any] = {}
            bundled_skills: Dict[str, Any] = {}
            warnings: List[str] = []

            for tid in ("toa", "rnl", "laylark", "seancer"):
                spec = manifest["tools"][tid]
                if tid in local_bins:
                    bundled_tools[tid] = install_local_bin_override(
                        tid, spec, local_bins[tid], stage, target_platform, quiet
                    )
                    continue
                if spec["status"] != "available":
                    warnings.append(f"Tool '{tid}' is {spec['status']} and no --local-bin was provided")
                    continue
                art = spec.get("artifacts", {}).get(target_platform)
                if not art:
                    warnings.append(f"No upstream artifact for '{tid}' on {target_platform}")
                    continue
                arc = download_verified(
                    art["url"], art["sha256"], cache_dir, art["filename"], quiet=quiet, expected_size=art.get("size")
                )
                bins = install_binaries_from_archive(
                    arc, art["archive_type"], spec.get("binaries") or [tid], stage / "bin", target_platform
                )
                bundled_tools[tid] = {"version": spec["version"], "sha256": art["sha256"], "binaries": bins}

            if include_engines:
                ng_spec = manifest["tools"]["ngspice"]
                if "ngspice" in local_bins:
                    bundled_tools["ngspice"] = install_local_bin_override(
                        "ngspice", ng_spec, local_bins["ngspice"], stage, target_platform, quiet
                    )
                else:
                    ng_art = ng_spec.get("artifacts", {}).get(target_platform, {})
                    if ng_art.get("acquisition") == "strip_7z":
                        arc = download_verified(
                            ng_art["url"],
                            ng_art["sha256"],
                            cache_dir,
                            ng_art["filename"],
                            quiet=quiet,
                            expected_size=ng_art.get("size"),
                        )
                        bundled_tools["ngspice"] = {
                            "version": ng_spec["version"],
                            **extract_ngspice_windows_minimal(arc, stage, quiet),
                        }
                    else:
                        warnings.append(
                            f"ngspice for {target_platform} was not provided via --local-bin ngspice=<staged-dir>; "
                            "CI should compile ngspice-47.tar.gz and pass --local-bin ngspice=<dir>"
                        )

                osdi_art = (ng_spec.get("osdi_artifacts") or {}).get(target_platform)
                osdi_info: Optional[Dict[str, Any]] = None
                if "ngspice-osdi" in local_bins and local_bins["ngspice-osdi"].is_file():
                    lo_arc = local_bins["ngspice-osdi"]
                    lo_type = "zip" if lo_arc.name.lower().endswith(".zip") else "tar.gz"
                    osdi_info = {
                        "source": "local-bin",
                        **install_ngspice_osdi_archive(lo_arc, lo_type, stage, quiet),
                    }
                elif isinstance(osdi_art, dict) and osdi_art.get("url"):
                    osdi_arc = download_verified(
                        osdi_art["url"],
                        osdi_art["sha256"],
                        cache_dir,
                        osdi_art["filename"],
                        quiet=quiet,
                        expected_size=osdi_art.get("size"),
                    )
                    osdi_info = {
                        "sha256": osdi_art["sha256"],
                        **install_ngspice_osdi_archive(osdi_arc, osdi_art["archive_type"], stage, quiet),
                    }
                if osdi_info is not None:
                    ng_entry = bundled_tools.setdefault("ngspice", {"version": ng_spec["version"]})
                    if isinstance(ng_entry, dict):
                        ng_entry["osdi_models"] = osdi_info["count"]
                        ng_entry["osdi_plugins"] = osdi_info

                pv_spec = manifest["tools"]["pa-verify"]
                plat_wheels = pv_spec.get("python_wheels", {}).get(target_platform, {})
                tags = python_tags or sorted(plat_wheels.keys())
                wheels_out = stage / "wheels" / "pv-runtime"
                wheels_out.mkdir(parents=True, exist_ok=True)
                bundled_wheels: List[str] = []
                for tag in tags:
                    wart = plat_wheels.get(tag)
                    if not wart:
                        continue
                    whl = download_verified(
                        wart["url"], wart["sha256"], cache_dir, wart["filename"], quiet=quiet, expected_size=wart.get("size")
                    )
                    shutil.copy2(whl, wheels_out / whl.name)
                    bundled_wheels.append(whl.name)
                install_pa_verify_cli(stage, target_platform)
                pv_bundle_info: Dict[str, Any] = {
                    "version": pv_spec["version"],
                    "wheels": bundled_wheels,
                }
                eng_art = (pv_spec.get("engine_artifacts") or {}).get(target_platform)
                if "pv-engine" in local_bins and local_bins["pv-engine"].is_file():
                    eng_out = stage / "engines" / "pv-engine"
                    eng_out.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(local_bins["pv-engine"], eng_out / local_bins["pv-engine"].name)
                    pv_bundle_info["pv_engine"] = local_bins["pv-engine"].name
                elif isinstance(eng_art, dict) and eng_art.get("url"):
                    eng_arc = download_verified(
                        eng_art["url"],
                        eng_art["sha256"],
                        cache_dir,
                        eng_art["filename"],
                        quiet=quiet,
                        expected_size=eng_art.get("size"),
                    )
                    eng_out = stage / "engines" / "pv-engine"
                    eng_out.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(eng_arc, eng_out / eng_arc.name)
                    pv_bundle_info["pv_engine"] = eng_arc.name
                bundled_tools["pa-verify"] = pv_bundle_info

            # Stage verified offline skills inside the offline bundle (excluding online_only toolbox skills)
            if include_skills:
                offline_bundle_tools = [
                    tid for tid, tspec in (manifest.get("tools") or {}).items()
                    if not (isinstance(tspec, dict) and tspec.get("online_only"))
                ]
                sres = install_skills_into_prefix(
                    skills_index=skills_index,
                    prefix=stage,
                    mode="online",
                    bundle_root=None,
                    local_skills=local_skills,
                    skills_targets=["none"],
                    skills_dirs=[],
                    cache_dir=cache_dir,
                    dry_run=False,
                    quiet=quiet,
                    selected_tools=offline_bundle_tools,
                )
                bundled_skills = sres.get("installed_skills", {})
                dep_f = stage / "skills" / "deployed.json"
                if dep_f.is_file():
                    dep_f.unlink()
                warnings.extend(sres.get("warnings", []))

            # Stage all available open PDK packs from manifest.json (unless overridden by --include-pdk or disabled via --no-pdks)
            if include_default_pdks:
                for pid, pspec in (manifest.get("pdks") or {}).items():
                    if pid in include_pdks:
                        continue
                    art = pspec.get("artifact")
                    if pspec.get("status") == "available" and isinstance(art, dict) and art.get("url"):
                        arc = download_verified(
                            art["url"], art["sha256"], cache_dir, art["filename"], quiet=quiet, expected_size=art.get("size")
                        )
                        bundled_pdks[pid] = extract_pdk_archive(
                            arc, art["archive_type"], pid, stage, quiet, sha256=art["sha256"]
                        )

            for pid, pdir in include_pdks.items():
                bundled_pdks[pid] = install_local_pdk(pid, pdir, stage, quiet)

            core_toolboxes = ["plain-core"]
            if include_engines:
                core_toolboxes.extend(["open-sim", "open-pv"])
            core_toolboxes.append("remote-eda")

            def _emit_tier_archive(tier_name: str, has_viewers: bool, tbs: List[str]) -> None:
                bundle_meta = {
                    "schema": "plain-analog-bundle/1",
                    "version": ver,
                    "platform": target_platform,
                    "tier": tier_name,
                    "bundled_toolboxes": tbs,
                    "created_at": utc_now_iso(),
                    "include_engines": include_engines,
                    "include_viewers": has_viewers,
                    "include_skills": include_skills,
                    "tools": bundled_tools,
                    "skills": bundled_skills,
                    "pdks": bundled_pdks,
                    "warnings": warnings,
                }
                _write_text(stage / "bundle-meta.json", json.dumps(bundle_meta, indent=2) + "\n", newline="\n")
                write_bundle_internal_sums(stage)

                arc_root = f"plainanalog-tools-{ver}-{target_platform}-{tier_name}"
                if is_windows_platform(target_platform):
                    arc_name = f"{arc_root}.zip"
                    arc_path = out_dir / arc_name
                    write_directory_zip(stage, arc_path, arc_root)
                else:
                    arc_name = f"{arc_root}.tar.gz"
                    arc_path = out_dir / arc_name
                    write_directory_targz(stage, arc_path, arc_root)

                produced.append({
                    "kind": "offline-bundle",
                    "tier": tier_name,
                    "platform": target_platform,
                    "filename": arc_name,
                    "path": str(arc_path),
                    "size": arc_path.stat().st_size,
                    "sha256": sha256_file(arc_path),
                    "bundled_toolboxes": tbs,
                    "warnings": list(warnings),
                })
                log_info(f"[bundle] built {arc_name} ({arc_path.stat().st_size} bytes)", quiet)

            # Emit '-core' tier archive first (never contains desktop viewers)
            if eff_tier in ("core", "both"):
                _emit_tier_archive("core", has_viewers=False, tbs=list(core_toolboxes))

            # Emit '-full' tier archive (appending available desktop viewers onto the shared staging dir)
            if eff_tier in ("full", "both"):
                avail_viewers = _platform_available_viewers(manifest, target_platform, local_bins) if include_viewers else []
                if eff_tier == "both" and not avail_viewers:
                    reason = (
                        f"No desktop viewer artifacts available for {target_platform}; "
                        "skipped duplicate '-full' bundle (use '-core')."
                        if include_viewers
                        else "Viewers disabled via --no-viewers; skipped '-full' bundle."
                    )
                    skipped_tiers.append({"tier": "full", "reason": reason})
                    log_info(f"[bundle] {reason}", quiet)
                else:
                    staged_viewers: List[str] = []
                    for tid in avail_viewers:
                        spec = manifest["tools"][tid]
                        if tid in local_bins:
                            src_v = local_bins[tid]
                            if not src_v.is_file():
                                raise RuntimeError(f"--local-bin {tid}={src_v} must be a file when bundling a viewer")
                            v_out = stage / "engines" / "viewers" / tid
                            v_out.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src_v, v_out / src_v.name)
                            bundled_tools[tid] = {
                                "version": spec["version"],
                                "source": "local-bin",
                                "filename": src_v.name,
                                "archive_type": _viewer_archive_type(src_v.name),
                                "sha256": sha256_file(src_v),
                            }
                            staged_viewers.append(tid)
                            continue
                        art = (spec.get("artifacts") or {}).get(target_platform)
                        if not isinstance(art, dict) or not art.get("url"):
                            continue
                        arc = download_verified(
                            art["url"],
                            art["sha256"],
                            cache_dir,
                            art["filename"],
                            quiet=quiet,
                            expected_size=art.get("size"),
                        )
                        v_out = stage / "engines" / "viewers" / tid
                        v_out.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(arc, v_out / art["filename"])
                        bundled_tools[tid] = {
                            "version": spec["version"],
                            "sha256": art["sha256"],
                            "filename": art["filename"],
                            "archive_type": art.get("archive_type", _viewer_archive_type(art["filename"])),
                        }
                        staged_viewers.append(tid)
                    full_tbs = list(core_toolboxes) + (["viewers"] if staged_viewers else [])
                    _emit_tier_archive("full", has_viewers=bool(staged_viewers), tbs=full_tbs)

    sums_lines = [f"{item['sha256']}  {item['filename']}" for item in produced]
    sums_path = out_dir / "SHA256SUMS"
    _write_text(sums_path, "\n".join(sums_lines) + "\n", newline="\n")

    out_payload: Dict[str, Any] = {
        "schema": "plain-analog-bundle-result/1",
        "ok": True,
        "tier": eff_tier,
        "out_dir": str(out_dir),
        "checksums_file": str(sums_path),
        "artifacts": produced,
    }
    if skipped_tiers:
        out_payload["skipped_tiers"] = skipped_tiers
    return out_payload


def print_doctor_human(report: Dict[str, Any]) -> None:
    status_str = "OK" if report["ok"] else "FAILED"
    print(f"PlainAnalog Doctor [{status_str}]")
    print(f"  Prefix  : {report['prefix']}")
    print(f"  Platform: {report['platform']} (Python {report['python']['version']} / {report['python']['cp_tag']})")
    if report.get("profile") or report.get("toolboxes"):
        tbs = ", ".join(report.get("toolboxes") or []) or "-"
        print(f"  Profile : {report.get('profile') or '-'} (toolboxes: {tbs})")
    print("  Tools:")
    for tid, info in report["tools"].items():
        ver = info.get("version") or "-"
        src = info.get("source") or "none"
        print(f"    - {tid:14s} : {info['status']:17s} version={ver:12s} source={src}")
    print("  Skills:")
    for sid, info in report.get("skills", {}).items():
        ver = info.get("version") or "-"
        dep = len(info.get("deployed_targets") or [])
        print(f"    - {sid:12s} : {info['status']:17s} version={ver:12s} synced={dep}")
    print("  PDKs:")
    for pid, info in report["pdks"].items():
        ver = info.get("version") or "-"
        print(f"    - {pid:12s} : {info['status']:17s} version={ver}")
    if report["warnings"]:
        print("  Warnings:")
        for w in report["warnings"]:
            print(f"    ! {w}")
    if report["errors"]:
        print("  Errors:")
        for e in report["errors"]:
            print(f"    x {e}")


# ---------------------------------------------------------------------------
# Remote manifest fetching, check-updates, and upgrade --latest helpers
# ---------------------------------------------------------------------------

_PV_ENGINE_TAG_RE = re.compile(r"(pv-engine-v\d+\.\d+\.\d+(?:-r[1-9]\d*)?)")
_OSDI_TAG_RE = re.compile(r"(ngspice-osdi-v\d+\.\d+\.\d+(?:-r[1-9]\d*)?)")
_BUNDLE_VER_RE = re.compile(r"plainanalog-tools-(\d+\.\d+\.\d+(?:-\d{8}(?:\.\d+)?)?)")
_KLAYOUT_WHL_VER_RE = re.compile(r"klayout-(\d+\.\d+(?:\.\d+)*)-")


def _is_url(value: str) -> bool:
    low = value.strip().lower()
    return low.startswith("https://") or low.startswith("http://") or low.startswith("file://")


def _fetch_text_from_url(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} fetching {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error fetching {url}: {exc.reason}") from exc


def _extract_engine_tag(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    m = _PV_ENGINE_TAG_RE.search(str(text))
    return m.group(1) if m else None


def _extract_osdi_tag(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    m = _OSDI_TAG_RE.search(str(text))
    return m.group(1) if m else None


def load_remote_manifest_and_skills(
    *,
    repo: str = DEFAULT_UPDATES_REPO,
    ref: str = DEFAULT_UPDATES_REF,
    remote_manifest: Optional[str] = None,
    local_skills_fallback: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """Fetch/load a remote (or local-override) manifest.json and companion skills/index.json.

    Strictly enforces `schema == 'plain-analog-tools/1'` (and `'plain-analog-skills/1'` when
    a companion skills index is loaded) so schema-breaking future releases fail closed with
    an actionable remediation message.
    """
    clean_repo = (repo or DEFAULT_UPDATES_REPO).strip().strip("/")
    clean_ref = (ref or DEFAULT_UPDATES_REF).strip()
    fallback_skills = (
        local_skills_fallback
        if isinstance(local_skills_fallback, dict)
        else {"schema": SKILLS_SCHEMA, "skills": {}}
    )
    remote_bundled_skills: Dict[str, str] = {}
    skills_source_label: Optional[str] = None

    if remote_manifest and remote_manifest.strip():
        raw_target = remote_manifest.strip()
        if _is_url(raw_target):
            manifest_source = raw_target
            raw_text = _fetch_text_from_url(raw_target, timeout=timeout)
            try:
                manifest_data = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Invalid JSON in remote manifest {raw_target}: {exc}") from exc

            skills_data = fallback_skills
            if raw_target.endswith("/manifest.json"):
                base_url = raw_target[: -len("/manifest.json")]
                cand_skills_url = f"{base_url}/skills/index.json"
                try:
                    s_raw = _fetch_text_from_url(cand_skills_url, timeout=timeout)
                    s_parsed = json.loads(s_raw)
                    if not isinstance(s_parsed, dict) or s_parsed.get("schema") != SKILLS_SCHEMA:
                        raise RuntimeError(
                            f"Remote skills index schema {s_parsed.get('schema') if isinstance(s_parsed, dict) else type(s_parsed).__name__!r} "
                            f"is incompatible with this bootstrap.py (supports {SKILLS_SCHEMA!r}). "
                            f"Run 'git pull' or download the latest plainanalog-tools-*-lite.zip from https://github.com/{clean_repo}/releases."
                        )
                    skills_data = s_parsed
                    skills_source_label = cand_skills_url
                    remote_bundled_skills["plain-analog"] = f"{base_url}/skills/plain-analog/SKILL.md"
                except RuntimeError as exc:
                    if "HTTP 404" in str(exc):
                        skills_source_label = None
                    else:
                        raise
        else:
            p = Path(raw_target).expanduser().resolve()
            if p.is_dir():
                p = p / "manifest.json"
            if not p.is_file():
                raise RuntimeError(f"Remote manifest path not found: {p}")
            manifest_source = str(p)
            try:
                manifest_data = json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Invalid JSON in manifest {p}: {exc}") from exc

            sib_skills = p.parent / "skills" / "index.json"
            if sib_skills.is_file():
                try:
                    s_parsed = json.loads(sib_skills.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    raise RuntimeError(f"Invalid JSON in skills index {sib_skills}: {exc}") from exc
                if not isinstance(s_parsed, dict) or s_parsed.get("schema") != SKILLS_SCHEMA:
                    raise RuntimeError(
                        f"Remote skills index schema {s_parsed.get('schema') if isinstance(s_parsed, dict) else type(s_parsed).__name__!r} "
                        f"is incompatible with this bootstrap.py (supports {SKILLS_SCHEMA!r})."
                    )
                skills_data = s_parsed
                skills_source_label = str(sib_skills)
            else:
                skills_data = fallback_skills
            sib_pa_skill = p.parent / "skills" / "plain-analog"
            if (sib_pa_skill / "SKILL.md").is_file():
                remote_bundled_skills["plain-analog"] = str(sib_pa_skill)
    else:
        base_url = f"https://raw.githubusercontent.com/{clean_repo}/{clean_ref}"
        manifest_source = f"{base_url}/manifest.json"
        raw_text = _fetch_text_from_url(manifest_source, timeout=timeout)
        try:
            manifest_data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid JSON in remote manifest {manifest_source}: {exc}") from exc

        cand_skills_url = f"{base_url}/skills/index.json"
        try:
            s_raw = _fetch_text_from_url(cand_skills_url, timeout=timeout)
            s_parsed = json.loads(s_raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid JSON in remote skills index {cand_skills_url}: {exc}") from exc
        if not isinstance(s_parsed, dict) or s_parsed.get("schema") != SKILLS_SCHEMA:
            raise RuntimeError(
                f"Remote skills index schema {s_parsed.get('schema') if isinstance(s_parsed, dict) else type(s_parsed).__name__!r} "
                f"is incompatible with this bootstrap.py (supports {SKILLS_SCHEMA!r}). "
                f"Run 'git pull' or download the latest plainanalog-tools-*-lite.zip from https://github.com/{clean_repo}/releases."
            )
        skills_data = s_parsed
        skills_source_label = cand_skills_url
        remote_bundled_skills["plain-analog"] = f"{base_url}/skills/plain-analog/SKILL.md"

    if not isinstance(manifest_data, dict):
        raise RuntimeError(f"Remote manifest {manifest_source} must be a JSON object")
    got_schema = manifest_data.get("schema")
    if got_schema != MANIFEST_SCHEMA:
        raise RuntimeError(
            f"Remote manifest schema {got_schema!r} is incompatible with this bootstrap.py "
            f"(supports {MANIFEST_SCHEMA!r}). Update your tools checkout with 'git pull' or "
            f"download the latest plainanalog-tools-*-lite.zip from https://github.com/{clean_repo}/releases."
        )
    for req_key in ("distribution", "tools", "pdks"):
        if not isinstance(manifest_data.get(req_key), dict):
            raise RuntimeError(f"Remote manifest {manifest_source} missing required object '{req_key}'")

    source_info: Dict[str, Any] = {
        "repo": clean_repo,
        "ref": clean_ref,
        "manifest": manifest_source,
        "skills_index": skills_source_label,
        "remote_bundled_skills": remote_bundled_skills,
    }
    return manifest_data, skills_data, source_info


def validate_upgrade_latest_safety(
    *,
    mode: str,
    bundle: Optional[Path],
    script_dir: Path = SCRIPT_DIR,
) -> None:
    """Fail-closed guard ensuring `upgrade --latest` never violates offline air-gap guarantees."""
    if mode == "offline" or bundle is not None:
        raise RuntimeError(
            "--latest requires online mode and cannot be combined with --mode offline or --bundle. "
            "For air-gapped offline upgrades, download the latest '-core' or '-full' offline bundle "
            "from https://github.com/plain-analog/tools/releases."
        )
    if mode == "auto" and detect_self_bundle_root(script_dir) is not None:
        raise RuntimeError(
            "--latest cannot run implicitly from inside an extracted offline bundle directory. "
            "Pass '--mode online --latest' to explicitly fetch updates over the network, or "
            "download and run the latest '-core'/'-full' offline bundle."
        )


def _probe_legacy_tool_version(
    tid: str,
    spec: Dict[str, Any],
    prefix: Path,
    plat: str,
) -> Optional[str]:
    """Best-effort version probe for legacy prefixes whose installed.json omitted per-tool versions."""
    vc = spec.get("version_check") or {}
    bin_name = vc.get("binary") or (spec.get("binaries") or [tid])[0]
    cand = prefix / "bin" / exe_name(str(bin_name), plat)
    if not cand.is_file():
        return None
    env = os.environ.copy()
    env["PATH"] = str(prefix / "bin") + os.pathsep + env.get("PATH", "")
    rc, out, err = run_cmd([str(cand), *(vc.get("args") or ["--version"])], timeout=8, env=env)
    if rc != 0:
        return None
    combined = out or err
    parse_mode = vc.get("parse", "stdout")
    if parse_mode == "json":
        for line in out.splitlines():
            st = line.strip()
            if not st.startswith("{"):
                continue
            try:
                obj = json.loads(st)
            except json.JSONDecodeError:
                continue
            field = vc.get("field", "version")
            if field in obj:
                return str(obj[field])
    elif parse_mode == "regex":
        m = re.search(vc.get("pattern", r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)"), combined)
        if m:
            return m.group(1)
    else:
        first = combined.splitlines()[0].strip() if combined.splitlines() else ""
        if first:
            return first
    return None


def _detect_current_release_tag(
    prefix: Path,
    ledger: Dict[str, Any],
) -> Tuple[Optional[str], bool]:
    """Return (current_release_tag, is_explicit_release_tag) from ledger and on-disk metadata."""
    drt = ledger.get("distribution_release_tag")
    if isinstance(drt, str) and drt.strip():
        return drt.strip(), True

    inst_skills = ledger.get("installed_skills")
    if isinstance(inst_skills, dict):
        pa_sk = inst_skills.get("plain-analog")
        if isinstance(pa_sk, dict) and isinstance(pa_sk.get("release_tag"), str) and pa_sk["release_tag"].strip():
            return pa_sk["release_tag"].strip(), True

    pa_marker = prefix / "skills" / "plain-analog" / SKILL_MARKER_NAME
    if pa_marker.is_file():
        try:
            mdata = json.loads(pa_marker.read_text(encoding="utf-8"))
            if isinstance(mdata.get("release_tag"), str) and mdata["release_tag"].strip():
                return mdata["release_tag"].strip(), True
        except Exception:
            pass

    bundle_str = ledger.get("bundle")
    if isinstance(bundle_str, str) and bundle_str.strip():
        m = _BUNDLE_VER_RE.search(bundle_str)
        if m:
            return f"v{m.group(1)}", True

    dver = ledger.get("distribution_version")
    if isinstance(dver, str) and dver.strip():
        return f"v{dver.strip().lstrip('v')}", False

    return None, False


def cmd_check_updates(
    prefix: Path,
    remote_manifest: Dict[str, Any],
    remote_skills_index: Dict[str, Any],
    source_info: Dict[str, Any],
    *,
    include_all: bool = False,
    plat: Optional[str] = None,
) -> Dict[str, Any]:
    """Compare an installed PlainAnalog prefix against a target/remote manifest and skills index."""
    eff_plat = plat or detect_platform()
    ledger = load_installed_ledger(prefix)
    is_installed = bool(ledger) or (prefix / "bin").is_dir() or (prefix / "pdks").is_dir()

    dist = remote_manifest.get("distribution") or {}
    latest_release = str(dist.get("release_tag") or f"v{dist.get('version')}")
    current_release, explicit_release = _detect_current_release_tag(prefix, ledger) if is_installed else (None, False)

    updates: List[Dict[str, Any]] = []
    tools_report: Dict[str, Any] = {}
    pdks_report: Dict[str, Any] = {}
    skills_report: Dict[str, Any] = {}

    if is_installed and explicit_release and current_release and current_release != latest_release:
        updates.append({
            "kind": "distribution",
            "id": "plain-analog-tools",
            "current": current_release,
            "latest": latest_release,
        })

    # --- 1. Tools ---
    remote_tools: Dict[str, Any] = remote_manifest.get("tools") or {}
    ledger_tools = ledger.get("installed_tools") if isinstance(ledger.get("installed_tools"), dict) else {}
    installed_tool_ids: set = {k for k in ledger_tools.keys() if k in remote_tools}

    # Include tools implied by recorded toolboxes or present on disk (legacy offline prefixes)
    if is_installed:
        raw_tbs = ledger.get("toolboxes")
        if isinstance(raw_tbs, list):
            for tb_id in raw_tbs:
                tb_spec = (remote_manifest.get("toolboxes") or {}).get(tb_id)
                if isinstance(tb_spec, dict):
                    for tid in tb_spec.get("tools") or []:
                        if tid not in remote_tools:
                            continue
                        tspec = remote_tools[tid]
                        if tspec.get("category") == "viewer":
                            vdir = prefix / "engines" / tid
                            if vdir.is_dir() and any(vdir.iterdir()):
                                installed_tool_ids.add(tid)
                        else:
                            installed_tool_ids.add(tid)

        bin_dir = prefix / "bin"
        bin_names_lo = {f.name.lower() for f in bin_dir.iterdir() if f.is_file()} if bin_dir.is_dir() else set()
        for tid, tspec in remote_tools.items():
            if tid in installed_tool_ids:
                continue
            if tspec.get("category") == "viewer":
                vdir = prefix / "engines" / tid
                if vdir.is_dir() and any(vdir.iterdir()):
                    installed_tool_ids.add(tid)
            elif tspec.get("packaging") == "python-venv":
                vname = str(tspec.get("venv_name") or tid)
                if venv_python_path(prefix / "engines" / vname / "venv", eff_plat).is_file():
                    installed_tool_ids.add(tid)
            elif tid == "pa-verify":
                if (prefix / "engines" / "pv-runtime" / "site-packages").is_dir() or (
                    bin_names_lo & {"pa-verify", "pa-verify.cmd", "pa-verify.exe"}
                ):
                    installed_tool_ids.add(tid)
            elif tid == "ngspice":
                if bin_names_lo & {"ngspice", "ngspice.exe", "ngspice_con.exe"}:
                    installed_tool_ids.add(tid)
            else:
                exp = {exe_name(str(b), eff_plat).lower() for b in (tspec.get("binaries") or [tid])}
                if bin_names_lo & exp:
                    installed_tool_ids.add(tid)

    for tid, rspec in remote_tools.items():
        rem_ver = str(rspec.get("version") or "")
        rem_tag = rspec.get("release_tag")
        if tid not in installed_tool_ids:
            if include_all:
                tools_report[tid] = {
                    "status": "not_installed",
                    "installed": False,
                    "current_version": None,
                    "latest_version": rem_ver or None,
                    "latest_release_tag": rem_tag,
                }
            continue

        rec = ledger_tools.get(tid) if isinstance(ledger_tools.get(tid), dict) else {}
        src = rec.get("source")
        if src == "local-bin":
            tools_report[tid] = {
                "status": "local_override",
                "installed": True,
                "current_version": rec.get("version"),
                "latest_version": rem_ver or None,
                "latest_release_tag": rem_tag,
                "source": src,
            }
            continue

        cur_ver: Optional[str] = str(rec["version"]) if rec.get("version") is not None else None
        cur_tag: Optional[str] = str(rec["release_tag"]) if rec.get("release_tag") else None
        details: Dict[str, Any] = {}
        needs_update = False
        cur_display = cur_ver
        lat_display = rem_ver

        if tid == "pa-verify":
            # Resolve installed klayout runtime version + pv-engine revision
            eng_meta_path = prefix / "engines" / "pv-runtime" / "engine-meta.json"
            eng_meta: Dict[str, Any] = {}
            if eng_meta_path.is_file():
                try:
                    eng_meta = json.loads(eng_meta_path.read_text(encoding="utf-8"))
                except Exception:
                    eng_meta = {}
            if cur_ver is None:
                whl_name = str(rec.get("wheel") or "")
                m_w = _KLAYOUT_WHL_VER_RE.search(whl_name)
                if m_w:
                    cur_ver = m_w.group(1)
                elif eng_meta.get("klayout_version"):
                    cur_ver = str(eng_meta["klayout_version"])

            pv_eng_rec = rec.get("pv_engine") if isinstance(rec.get("pv_engine"), dict) else {}
            cur_eng_sha = pv_eng_rec.get("sha256")
            cur_eng_tag = _extract_engine_tag(pv_eng_rec.get("engine_archive"))
            rem_eng_art = (rspec.get("engine_artifacts") or {}).get(eff_plat) or {}
            rem_eng_sha = rem_eng_art.get("sha256")
            rem_eng_tag = _extract_engine_tag(rem_eng_art.get("filename") or rem_eng_art.get("url"))

            eng_update = False
            if rem_eng_art:
                if cur_eng_sha and rem_eng_sha and str(cur_eng_sha).lower() != str(rem_eng_sha).lower():
                    eng_update = True
                elif cur_eng_tag and rem_eng_tag and cur_eng_tag != rem_eng_tag:
                    eng_update = True
                elif (
                    not cur_eng_sha
                    and not cur_eng_tag
                    and eng_meta.get("klayout_version")
                    and str(eng_meta["klayout_version"]) != rem_ver
                ):
                    eng_update = True
                if cur_eng_tag or rem_eng_tag:
                    details["pv_engine"] = {
                        "current": cur_eng_tag,
                        "latest": rem_eng_tag,
                        "update_available": eng_update,
                    }

            if cur_ver is not None and rem_ver and cur_ver != rem_ver:
                needs_update = True
            if eng_update:
                needs_update = True
            cur_display = f"{cur_ver} ({cur_eng_tag})" if (eng_update and cur_eng_tag) else cur_ver
            lat_display = f"{rem_ver} ({rem_eng_tag})" if (eng_update and rem_eng_tag) else rem_ver

        elif tid == "ngspice":
            if cur_ver is None:
                cur_ver = _probe_legacy_tool_version("ngspice", rspec, prefix, eff_plat)
            bin_update = bool(cur_ver and cur_ver != "system" and rem_ver and cur_ver != rem_ver)
            rem_osdi = (rspec.get("osdi_artifacts") or {}).get(eff_plat)
            osdi_update = False
            if isinstance(rem_osdi, dict) and rem_osdi.get("url"):
                osdi_rec = rec.get("osdi_plugins") if isinstance(rec.get("osdi_plugins"), dict) else {}
                cur_osdi_sha = osdi_rec.get("sha256")
                cur_osdi_tag = _extract_osdi_tag(osdi_rec.get("filename"))
                rem_osdi_sha = rem_osdi.get("sha256")
                rem_osdi_tag = _extract_osdi_tag(rem_osdi.get("filename") or rem_osdi.get("url"))
                osdi_dir = prefix / "lib" / "ngspice"
                disk_osdi_count = len(list(osdi_dir.glob("*.osdi"))) if osdi_dir.is_dir() else 0
                cur_osdi_count = rec.get("osdi_models") if isinstance(rec.get("osdi_models"), int) else disk_osdi_count

                if cur_osdi_sha and rem_osdi_sha and str(cur_osdi_sha).lower() != str(rem_osdi_sha).lower():
                    osdi_update = True
                elif cur_osdi_tag and rem_osdi_tag and cur_osdi_tag != rem_osdi_tag:
                    osdi_update = True
                elif cur_osdi_count == 0:
                    osdi_update = True
                details["osdi_plugins"] = {
                    "current": cur_osdi_tag or (str(cur_osdi_sha)[:12] if cur_osdi_sha else f"{cur_osdi_count} plugin(s)"),
                    "latest": rem_osdi_tag,
                    "update_available": osdi_update,
                }
            needs_update = bin_update or osdi_update
            cur_display = (
                f"{cur_ver or 'unknown'} (osdi: {details['osdi_plugins']['current']})"
                if (osdi_update and "osdi_plugins" in details)
                else cur_ver
            )
            lat_display = (
                f"{rem_ver} (osdi: {details['osdi_plugins']['latest']})"
                if (osdi_update and "osdi_plugins" in details)
                else rem_ver
            )

        else:
            if cur_ver is None:
                if rspec.get("packaging") == "python-venv":
                    pv_probe = probe_python_venv_tool(tid, rspec, prefix, eff_plat)
                    if pv_probe.get("version"):
                        cur_ver = str(pv_probe["version"])
                elif rspec.get("category") != "viewer":
                    cur_ver = _probe_legacy_tool_version(tid, rspec, prefix, eff_plat)
            cur_display = cur_ver
            if cur_ver is not None and rem_ver and cur_ver != rem_ver:
                needs_update = True
            elif cur_tag and rem_tag and cur_tag != rem_tag:
                needs_update = True
                cur_display = cur_tag
                lat_display = str(rem_tag)

        if cur_ver is None and not needs_update:
            status = "unknown"
        elif needs_update:
            status = "update-available"
            updates.append({
                "kind": "tool",
                "id": tid,
                "current": cur_display or "unknown",
                "latest": lat_display or rem_ver,
            })
        else:
            status = "up-to-date"

        entry_t: Dict[str, Any] = {
            "status": status,
            "installed": True,
            "current_version": cur_ver,
            "current_release_tag": cur_tag,
            "latest_version": rem_ver or None,
            "latest_release_tag": rem_tag,
        }
        if details:
            entry_t["details"] = details
        tools_report[tid] = entry_t

    # --- 2. PDKs ---
    remote_pdks: Dict[str, Any] = remote_manifest.get("pdks") or {}
    ledger_pdks = ledger.get("installed_pdks") if isinstance(ledger.get("installed_pdks"), dict) else {}
    installed_pdk_ids: set = {k for k in ledger_pdks.keys() if k in remote_pdks}
    pdks_root = prefix / "pdks"
    if pdks_root.is_dir():
        for child in sorted(pdks_root.iterdir()):
            if child.is_dir() and (child / "pdk.json").is_file() and child.name in remote_pdks:
                installed_pdk_ids.add(child.name)

    for pid, pspec in remote_pdks.items():
        rem_ver = str(pspec.get("version") or "")
        rem_tag = pspec.get("release_tag")
        if pid not in installed_pdk_ids:
            if include_all:
                pdks_report[pid] = {
                    "status": "not_installed",
                    "installed": False,
                    "current_version": None,
                    "latest_version": rem_ver or None,
                    "latest_release_tag": rem_tag,
                }
            continue

        rec = ledger_pdks.get(pid) if isinstance(ledger_pdks.get(pid), dict) else {}
        if rec.get("source") == "local-pdk":
            pdks_report[pid] = {
                "status": "local_override",
                "installed": True,
                "current_version": rec.get("version"),
                "latest_version": rem_ver or None,
                "latest_release_tag": rem_tag,
                "source": "local-pdk",
            }
            continue

        pmeta = _load_pdk_json_dict(pdks_root / pid)
        cur_ver = (
            str(pmeta["version"])
            if (isinstance(pmeta, dict) and pmeta.get("version") is not None)
            else (str(rec["version"]) if rec.get("version") is not None else None)
        )
        cur_tag = str(rec["release_tag"]) if rec.get("release_tag") else None

        if cur_ver is None:
            status = "unknown"
        elif rem_ver and cur_ver != rem_ver:
            status = "update-available"
            updates.append({
                "kind": "pdk",
                "id": pid,
                "current": cur_ver,
                "latest": rem_ver,
            })
        elif cur_tag and rem_tag and cur_tag != rem_tag:
            status = "update-available"
            updates.append({
                "kind": "pdk",
                "id": pid,
                "current": cur_tag,
                "latest": str(rem_tag),
            })
        else:
            status = "up-to-date"

        pdks_report[pid] = {
            "status": status,
            "installed": True,
            "current_version": cur_ver,
            "current_release_tag": cur_tag,
            "latest_version": rem_ver or None,
            "latest_release_tag": rem_tag,
        }

    # --- 3. Skills ---
    remote_skills: Dict[str, Any] = (remote_skills_index.get("skills") or {}) if isinstance(remote_skills_index, dict) else {}
    ledger_skills = ledger.get("installed_skills") if isinstance(ledger.get("installed_skills"), dict) else {}
    skills_root = prefix / "skills"
    installed_skill_ids: set = set()
    if ledger.get("skills_installed") is not False or (skills_root.is_dir() and any(skills_root.iterdir())):
        for sname, sspec in remote_skills.items():
            dir_name = skill_install_name(sname, sspec)
            if sname in ledger_skills:
                installed_skill_ids.add(sname)
            elif (skills_root / dir_name / "SKILL.md").is_file() or (skills_root / sname / "SKILL.md").is_file():
                installed_skill_ids.add(sname)

    for sname, sspec in remote_skills.items():
        rem_ver = str(sspec.get("tool_version") or "")
        rem_tag = sspec.get("release_tag")
        dir_name = skill_install_name(sname, sspec)
        if sname not in installed_skill_ids:
            if include_all:
                skills_report[sname] = {
                    "status": "not_installed",
                    "installed": False,
                    "install_name": dir_name,
                    "current_version": None,
                    "latest_version": rem_ver or None,
                    "latest_release_tag": rem_tag,
                }
            continue

        rec = ledger_skills.get(sname) if isinstance(ledger_skills.get(sname), dict) else {}
        marker_data: Dict[str, Any] = {}
        for cand_dir in (skills_root / dir_name, skills_root / sname):
            mf = cand_dir / SKILL_MARKER_NAME
            if mf.is_file():
                try:
                    parsed_m = json.loads(mf.read_text(encoding="utf-8"))
                    if isinstance(parsed_m, dict):
                        marker_data = parsed_m
                        break
                except Exception:
                    pass

        src = marker_data.get("source") or rec.get("source")
        if src == "local-skill":
            skills_report[sname] = {
                "status": "local_override",
                "installed": True,
                "install_name": dir_name,
                "current_version": marker_data.get("version") or rec.get("version"),
                "latest_version": rem_ver or None,
                "latest_release_tag": rem_tag,
                "source": "local-skill",
            }
            continue

        cur_ver_raw = marker_data.get("version") or rec.get("version")
        cur_ver = str(cur_ver_raw) if cur_ver_raw is not None else None
        cur_tag_raw = marker_data.get("release_tag") or rec.get("release_tag")
        cur_tag = str(cur_tag_raw) if cur_tag_raw else None

        needs_sk_update = False
        cur_disp = cur_ver
        lat_disp = rem_ver
        if cur_ver is not None and rem_ver and cur_ver != rem_ver:
            needs_sk_update = True
        elif cur_tag and rem_tag and cur_tag != rem_tag:
            needs_sk_update = True
            cur_disp = cur_tag
            lat_disp = str(rem_tag)

        if cur_ver is None and cur_tag is None:
            status = "unknown"
        elif needs_sk_update:
            status = "update-available"
            updates.append({
                "kind": "skill",
                "id": sname,
                "current": cur_disp or "unknown",
                "latest": lat_disp or rem_ver,
            })
        else:
            status = "up-to-date"

        skills_report[sname] = {
            "status": status,
            "installed": True,
            "install_name": dir_name,
            "current_version": cur_ver,
            "current_release_tag": cur_tag,
            "latest_version": rem_ver or None,
            "latest_release_tag": rem_tag,
        }

    public_source = {
        "repo": source_info.get("repo"),
        "ref": source_info.get("ref"),
        "manifest": source_info.get("manifest"),
        "skills_index": source_info.get("skills_index"),
    }
    return {
        "schema": UPDATES_SCHEMA,
        "ok": True,
        "timestamp": utc_now_iso(),
        "platform": eff_plat,
        "prefix": str(prefix),
        "installed": is_installed,
        "source": public_source,
        "current_release": current_release,
        "latest_release": latest_release,
        "has_updates": len(updates) > 0,
        "updates": updates,
        "tools": tools_report,
        "pdks": pdks_report,
        "skills": skills_report,
    }


def print_updates_human(report: Dict[str, Any], *, include_all: bool = False) -> None:
    print(f"PlainAnalog Update Check ({report['platform']})")
    print(f"  Prefix  : {report['prefix']}")
    print(f"  Source  : {report['source']['manifest']}")
    cur_rel = report.get("current_release") or "(unknown)"
    lat_rel = report.get("latest_release") or "(unknown)"
    if not report.get("installed"):
        print(f"  Release : not installed (latest: {lat_rel})")
        print("\nNo PlainAnalog installation found at this prefix.")
        print("  Run: python bootstrap.py install")
    else:
        dist_upd = next((u for u in report.get("updates") or [] if u.get("kind") == "distribution"), None)
        if dist_upd is not None:
            rel_tag_state = f"update-available ({dist_upd['current']} -> {dist_upd['latest']})"
        elif cur_rel == lat_rel:
            rel_tag_state = f"up-to-date ({cur_rel})"
        elif cur_rel == "(unknown)":
            rel_tag_state = f"unknown (latest: {lat_rel})"
        else:
            rel_tag_state = f"{cur_rel} (latest: {lat_rel})"
        print(f"  Release : {rel_tag_state}")

    def _print_section(title: str, items: Dict[str, Any], section_kind: str) -> None:
        if not items:
            return
        print(f"\n  {title}:")
        for key, info in items.items():
            st = info.get("status", "unknown")
            cur_v = info.get("current_version") or info.get("current_release_tag") or "-"
            lat_v = info.get("latest_version") or info.get("latest_release_tag") or "-"
            if st == "update-available":
                matched = next(
                    (
                        u for u in report.get("updates") or []
                        if u.get("kind") == section_kind and u.get("id") == key
                    ),
                    None,
                )
                c_txt = matched["current"] if matched else cur_v
                l_txt = matched["latest"] if matched else lat_v
                print(f"    {key:18s} update-available  {c_txt} -> {l_txt}")
            elif st == "up-to-date":
                print(f"    {key:18s} up-to-date        {cur_v}")
            elif st == "not_installed":
                print(f"    {key:18s} not-installed     (latest: {lat_v})")
            elif st == "local_override":
                print(f"    {key:18s} local-override    {cur_v}")
            else:
                print(f"    {key:18s} {st:16s}  {cur_v} (latest: {lat_v})")

    _print_section("Tools", report.get("tools") or {}, "tool")
    _print_section("PDKs", report.get("pdks") or {}, "pdk")
    _print_section("Skills", report.get("skills") or {}, "skill")

    if report.get("installed"):
        print("")
        if report.get("has_updates"):
            repo_slug = report.get("source", {}).get("repo") or DEFAULT_UPDATES_REPO
            print(f"Updates available ({len(report['updates'])} item(s)):")
            print("  Online  : python bootstrap.py upgrade --latest")
            print(f"  Offline : download the latest '-core' or '-full' offline bundle from https://github.com/{repo_slug}/releases")
        else:
            print("All installed PlainAnalog components are up to date.")


def _add_install_common_args(p_sub: argparse.ArgumentParser, *, is_upgrade: bool) -> None:
    p_sub.add_argument(
        "--mode",
        choices=["auto", "online", "offline"],
        default="auto",
        help="Install mode: auto (default; self-detects extracted offline bundle), online, or offline",
    )
    p_sub.add_argument("--bundle", type=Path, help="Offline bundle archive or directory (implies offline mode)")
    p_sub.add_argument(
        "--profile",
        choices=["core", "full", "minimal"],
        default=None,
        help=(
            "Toolchain profile override (default: preserve prior profile/toolboxes from installed.json, or 'core'; 'minimal' is a compatibility alias of 'core')"
            if is_upgrade
            else "Toolchain profile: core (default when --toolbox is omitted), full, or minimal (alias of core)"
        ),
    )
    p_sub.add_argument(
        "--toolbox",
        action="append",
        default=[],
        help=(
            "Comma-separated or repeated toolbox IDs (plain-core, open-sim, open-pv, remote-eda, viewers, or 'all'). "
            "On install without --profile, installs only selected toolboxes plus required 'plain-core'; with --profile, overlays on that profile. "
            "On upgrade without --profile, incrementally adds to already-installed toolboxes."
        ),
    )
    p_sub.add_argument("--pdk", default="", help="Comma-separated PDK IDs, 'all', or 'none' (overrides profile default PDKs)")
    p_sub.add_argument("--local-bin", action="append", default=[], metavar="NAME=PATH", help="Local binary/dir/archive override")
    p_sub.add_argument("--local-pdk", action="append", default=[], metavar="ID=PATH", help="Local PDK directory override")
    p_sub.add_argument("--local-skill", action="append", default=[], metavar="NAME=PATH", help="Local skill dir/archive override")
    p_sub.add_argument("--prefix", help="Install prefix (default: $PLAIN_ANALOG_HOME or ~/.plain-analog)")
    p_sub.add_argument("--no-skills", "--skip-skills", dest="skip_skills", action="store_true", help="Skip installing skills")
    p_sub.add_argument(
        "--skills-target",
        action="append",
        default=[],
        help="Agent harness target(s) for skill sync: auto (default unless --skills-dir is set), none, codex, claude, agents, project",
    )
    p_sub.add_argument(
        "--skills-dir",
        action="append",
        default=[],
        type=Path,
        help="Custom agent skills directory (repeatable; disables implicit 'auto' sync unless --skills-target is also passed)",
    )
    p_sub.add_argument("--no-path", action="store_true", help="Do not modify user PATH or shell profile")
    p_sub.add_argument("--shell-profile", type=Path, help="Explicit POSIX shell profile file to update (overrides auto-detection)")
    p_sub.add_argument("--build-ngspice", action="store_true", help="On Linux/macOS online mode, compile minimal ngspice from verified source")
    p_sub.add_argument("--dry-run", action="store_true", help="Resolve plan without downloading or writing files")
    p_sub.add_argument("-q", "--quiet", action="store_true", help="Suppress progress logs")
    p_sub.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bootstrap.py",
        description="PlainAnalog open analog toolchain bootstrapper (Python 3.9+ stdlib only).",
    )
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Path to manifest.json")
    sub = p.add_subparsers(dest="command", required=True)

    # install
    p_inst = sub.add_parser("install", help="Install PlainAnalog toolboxes, engines, skills, and PDKs")
    _add_install_common_args(p_inst, is_upgrade=False)

    # upgrade
    p_upg = sub.add_parser(
        "upgrade",
        help="Upgrade an existing PlainAnalog prefix in place (preserves profile/toolboxes and refreshes managed skill targets)",
    )
    _add_install_common_args(p_upg, is_upgrade=True)
    p_upg.add_argument(
        "--latest",
        action="store_true",
        help="Fetch the latest manifest.json and skills/index.json online before upgrading (online mode only)",
    )
    p_upg.add_argument(
        "--repo",
        default=DEFAULT_UPDATES_REPO,
        help=f"GitHub owner/repo for --latest (default: {DEFAULT_UPDATES_REPO})",
    )
    p_upg.add_argument(
        "--ref",
        default=DEFAULT_UPDATES_REF,
        help=f"Git branch or tag for --latest (default: {DEFAULT_UPDATES_REF})",
    )
    p_upg.add_argument(
        "--remote-manifest",
        help="Optional local path or URL overriding remote manifest.json for --latest",
    )

    # check-updates
    p_cu = sub.add_parser(
        "check-updates",
        help="Read-only check comparing installed tools, PDKs, and skills against the latest manifest",
    )
    p_cu.add_argument("--prefix", help="Install prefix (default: $PLAIN_ANALOG_HOME or ~/.plain-analog)")
    p_cu.add_argument(
        "--repo",
        default=DEFAULT_UPDATES_REPO,
        help=f"GitHub owner/repo to check (default: {DEFAULT_UPDATES_REPO})",
    )
    p_cu.add_argument(
        "--ref",
        default=DEFAULT_UPDATES_REF,
        help=f"Git branch or tag to check (default: {DEFAULT_UPDATES_REF})",
    )
    p_cu.add_argument(
        "--remote-manifest",
        help="Optional local manifest.json path, bundle directory, or URL to compare against",
    )
    p_cu.add_argument(
        "--all",
        action="store_true",
        dest="include_all",
        help="Also display uninstalled tools, PDKs, and skills available in the target catalog",
    )
    p_cu.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-updates/1 JSON")

    # list-toolboxes
    p_lt = sub.add_parser("list-toolboxes", help="List available toolboxes, profiles, and open PDK packs")
    p_lt.add_argument("--platform", help="Optional target platform override for download size estimates")
    p_lt.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-toolboxes/1 JSON")

    # list-compatible
    p_lc = sub.add_parser(
        "list-compatible",
        help="List verified external compatible tools (External · Not bundled in core/full)",
    )
    p_lc.add_argument("--compatible", type=Path, help="Optional path to compatible.json")
    p_lc.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-compatible-list/1 JSON")

    # install-skills
    p_sk = sub.add_parser("install-skills", help="Fetch, verify, install, and sync PlainAnalog agent skills")
    p_sk.add_argument("--mode", choices=["auto", "online", "offline"], default="auto")
    p_sk.add_argument("--bundle", type=Path, help="Offline bundle archive or directory")
    p_sk.add_argument("--prefix", help="Install prefix (default: $PLAIN_ANALOG_HOME or ~/.plain-analog)")
    p_sk.add_argument("--local-skill", action="append", default=[], metavar="NAME=PATH", help="Local skill dir/archive override")
    p_sk.add_argument(
        "--skills-target",
        action="append",
        default=[],
        help="Agent harness target(s): auto (default unless --skills-dir is set), none, codex, claude, agents, project",
    )
    p_sk.add_argument(
        "--skills-dir",
        action="append",
        default=[],
        type=Path,
        help="Custom agent skills directory (repeatable; disables implicit 'auto' sync unless --skills-target is also passed)",
    )
    p_sk.add_argument("--dry-run", action="store_true", help="Preview skill plan without modifying disk")
    p_sk.add_argument("-q", "--quiet", action="store_true", help="Suppress progress logs")
    p_sk.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    # doctor
    p_doc = sub.add_parser("doctor", help="Inspect installed tools, engines, skills, and PDKs")
    p_doc.add_argument("--prefix", help="Install prefix (default: $PLAIN_ANALOG_HOME or ~/.plain-analog)")
    p_doc.add_argument("--strict", action="store_true", help="Treat upcoming tools, skills, and default PDKs as required errors")
    p_doc.add_argument(
        "--ignore-skills",
        action="store_true",
        help="Treat missing skills as skipped (non-failing), even under --strict",
    )
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit plain-analog-doctor/1 JSON")

    # uninstall
    p_un = sub.add_parser("uninstall", help="Remove PlainAnalog prefix, managed deployed skills, and PATH edits")
    p_un.add_argument("--prefix", help="Install prefix to remove (default: $PLAIN_ANALOG_HOME or ~/.plain-analog)")
    p_un.add_argument("--keep-path", action="store_true", help="Leave PATH / shell profile entries untouched")
    p_un.add_argument("--shell-profile", type=Path, help="Explicit POSIX shell profile file to clean")
    p_un.add_argument("--force", action="store_true", help="Remove prefix even if installed.json/bin marker is missing")
    p_un.add_argument("--dry-run", action="store_true", help="Preview uninstall actions without deleting anything")
    p_un.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    # env
    p_env = sub.add_parser("env", help="Apply or cleanly remove PlainAnalog PATH / shell profile configuration")
    p_env.add_argument("--prefix", help="Install prefix (default: $PLAIN_ANALOG_HOME or ~/.plain-analog)")
    p_env.add_argument("--remove", action="store_true", help="Remove PlainAnalog PATH / shell profile entries")
    p_env.add_argument("--shell-profile", type=Path, help="Explicit POSIX shell profile file")
    p_env.add_argument("--dry-run", action="store_true", help="Preview without modifying files or registry")
    p_env.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    # verify-manifest
    p_ver = sub.add_parser("verify-manifest", help="Validate manifest.json and skills/index.json integrity")
    p_ver.add_argument("--check-urls", action="store_true", help="Perform live HTTP HEAD check on all artifact URLs")
    p_ver.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    # render-compat
    p_ren = sub.add_parser("render-compat", help="Generate COMPATIBILITY.md from manifest.json")
    p_ren.add_argument("--out", type=Path, default=SCRIPT_DIR / "COMPATIBILITY.md", help="Output Markdown path")
    p_ren.add_argument("--write", action="store_true", help="Write rendered COMPATIBILITY.md (default unless --check is set)")
    p_ren.add_argument("--check", action="store_true", help="Exit non-zero if COMPATIBILITY.md is out of date")

    # bundle
    p_bun = sub.add_parser("bundle", help="Build Lite Edition and Core/Full Offline Bundle archives + SHA256SUMS")
    p_bun.add_argument("--platform", required=True, help="Target platform (e.g. windows-x86_64, linux-x86_64, macos-arm64)")
    p_bun.add_argument("--out", type=Path, required=True, help="Output directory for release archives")
    p_bun.add_argument("--version", dest="bundle_version", help="Override distribution version string")
    p_bun.add_argument(
        "--tier",
        choices=["core", "full", "both"],
        default="both",
        help="Offline bundle tier to build: core (headless, no viewers), full (adds desktop viewers), or both (default: both)",
    )
    p_bun.add_argument("--include-engines", action="store_true", default=True, help="Include minimal ngspice and pa-verify runtime wheels (default: true)")
    p_bun.add_argument("--no-engines", action="store_false", dest="include_engines", help="Exclude ngspice and pa-verify runtime wheels")
    p_bun.add_argument("--include-viewers", action="store_true", default=True, help="Include optional desktop viewers when building 'full'/'both' tier (default: true)")
    p_bun.add_argument("--no-viewers", action="store_false", dest="include_viewers", help="Exclude optional desktop viewers from bundle")
    p_bun.add_argument("--include-skills", action="store_true", default=True, help="Bundle verified upstream skills (default: true)")
    p_bun.add_argument("--no-skills", action="store_false", dest="include_skills", help="Exclude upstream skill downloads from bundle")
    p_bun.add_argument("--include-default-pdks", action="store_true", default=True, help="Bundle all available open PDK packs from manifest.json (default: true)")
    p_bun.add_argument("--no-pdks", action="store_false", dest="include_default_pdks", help="Exclude manifest PDK downloads from bundle")
    p_bun.add_argument("--include-pdk", action="append", default=[], metavar="ID=PATH", help="Bundle a local PDK directory (overrides default manifest PDK if same ID)")
    p_bun.add_argument("--local-bin", action="append", default=[], metavar="NAME=PATH", help="Bundle local binary or staged engine dir")
    p_bun.add_argument("--local-skill", action="append", default=[], metavar="NAME=PATH", help="Bundle a local skill directory/archive")
    p_bun.add_argument("--python-tags", default="", help="Comma-separated Python wheel tags for pa-verify runtime (default: all pinned)")
    p_bun.add_argument("--lite-only", action="store_true", help="Build only the Lite Edition archive")
    p_bun.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "check-updates":
        prefix = resolve_prefix(args.prefix)
        local_sk_fallback = load_skills_index(args.manifest.parent / "skills" / "index.json")
        try:
            rem_manifest, rem_skills, src_info = load_remote_manifest_and_skills(
                repo=args.repo,
                ref=args.ref,
                remote_manifest=args.remote_manifest,
                local_skills_fallback=local_sk_fallback,
            )
            report = cmd_check_updates(
                prefix=prefix,
                remote_manifest=rem_manifest,
                remote_skills_index=rem_skills,
                source_info=src_info,
                include_all=bool(args.include_all),
            )
        except Exception as exc:
            if args.as_json:
                print(json.dumps({"schema": UPDATES_SCHEMA, "ok": False, "prefix": str(prefix), "error": str(exc)}, indent=2))
            else:
                print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.as_json:
            print(json.dumps(report, indent=2))
        else:
            print_updates_human(report, include_all=bool(args.include_all))
        return 0

    manifest = load_manifest(args.manifest)
    skills_index = load_skills_index(args.manifest.parent / "skills" / "index.json")

    if args.command == "list-toolboxes":
        payload = cmd_list_toolboxes(manifest, plat=args.platform)
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            print_toolboxes_human(payload)
        return 0

    if args.command == "list-compatible":
        compat_path = args.compatible or (args.manifest.parent / "compatible.json")
        compat = load_compatible_catalog(compat_path)
        if compat is None:
            print(f"error: compatible catalog not found at {compat_path}", file=sys.stderr)
            return 1
        c_check = verify_compatible_data(compat, repo_root=compat_path.parent)
        if not c_check["ok"]:
            for e in c_check["errors"]:
                print(f"error: {e}", file=sys.stderr)
            return 1
        payload = cmd_list_compatible(compat)
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            print_compatible_human(payload)
        return 0

    if args.command == "verify-manifest":
        compat_path = args.manifest.parent / "compatible.json"
        compat = load_compatible_catalog(compat_path)
        res = verify_manifest_data(
            manifest,
            skills_index=skills_index,
            check_urls=args.check_urls,
            compatible=compat,
            repo_root=args.manifest.parent,
        )
        if args.as_json:
            print(json.dumps(res, indent=2))
        else:
            print(
                f"Manifest verify: {'OK' if res['ok'] else 'FAILED'} "
                f"({res['verified_artifact_entries']} artifacts, {res['skill_count']} skills checked)"
            )
            for w in res["warnings"]:
                print(f"  warn: {w}")
            for e in res["errors"]:
                print(f"  error: {e}")
        return 0 if res["ok"] else 1

    if args.command == "render-compat":
        rendered = render_compatibility_markdown(manifest)
        if args.check:
            if not args.out.is_file():
                print(f"error: {args.out} does not exist", file=sys.stderr)
                return 1
            existing = args.out.read_text(encoding="utf-8").replace("\r\n", "\n")
            if existing != rendered:
                print(
                    f"error: {args.out} is out of sync with {args.manifest}; run `python bootstrap.py render-compat`",
                    file=sys.stderr,
                )
                return 1
            print(f"COMPATIBILITY.md is up to date ({args.out})")
            return 0
        _write_text(args.out, rendered, newline="\n")
        print(f"Rendered {args.out}")
        return 0

    if args.command == "doctor":
        prefix = resolve_prefix(args.prefix)
        report = run_doctor(
            manifest,
            prefix,
            strict=args.strict,
            skills_index=skills_index,
            ignore_skills=args.ignore_skills,
        )
        if args.as_json:
            print(json.dumps(report, indent=2))
        else:
            print_doctor_human(report)
        return 0 if report["ok"] else 1

    if args.command == "env":
        prefix = resolve_prefix(args.prefix)
        if args.remove:
            res = remove_environment_path(prefix, shell_profile=args.shell_profile, dry_run=args.dry_run)
        else:
            env_scripts = {} if args.dry_run else write_env_scripts(prefix)
            res = {
                **configure_environment_path(prefix, shell_profile=args.shell_profile, dry_run=args.dry_run),
                "env_scripts": env_scripts,
            }
        payload = {"schema": "plain-analog-env/1", "ok": True, "prefix": str(prefix), "dry_run": args.dry_run, **res}
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(json.dumps(payload, indent=2))
        return 0

    if args.command == "uninstall":
        prefix = resolve_prefix(args.prefix)
        res = cmd_uninstall(
            prefix=prefix,
            keep_path=args.keep_path,
            shell_profile=args.shell_profile,
            force=args.force,
            dry_run=args.dry_run,
            quiet=bool(args.as_json),
        )
        if args.as_json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Uninstall complete (prefix={res['prefix']}, removed_prefix={res['removed_prefix']}).")
        return 0

    if args.command == "install-skills":
        prefix = resolve_prefix(args.prefix)
        local_skills = parse_kv_overrides(args.local_skill)
        eff_mode, bundle_path, _ = resolve_install_mode(args.mode, args.bundle)
        quiet = bool(args.as_json or args.quiet)
        if eff_mode == "offline" and bundle_path is not None and bundle_path.is_file():
            with tempfile.TemporaryDirectory(prefix="pa-skills-bundle-") as td:
                root = Path(td) / "bundle"
                root.mkdir()
                if bundle_path.name.lower().endswith(".zip"):
                    safe_extract_zip(bundle_path, root)
                else:
                    safe_extract_tar(bundle_path, root)
                entries = list(root.iterdir())
                if len(entries) == 1 and entries[0].is_dir():
                    root = entries[0]
                verify_bundle_checksums(root, quiet)
                b_idx = load_skills_index(root / "skills" / "index.json") if (root / "skills" / "index.json").is_file() else skills_index
                res = install_skills_into_prefix(
                    skills_index=b_idx,
                    prefix=prefix,
                    mode="offline",
                    bundle_root=root,
                    local_skills=local_skills,
                    skills_targets=args.skills_target,
                    skills_dirs=args.skills_dir,
                    cache_dir=prefix / ".cache",
                    dry_run=args.dry_run,
                    quiet=quiet,
                )
        else:
            res = install_skills_into_prefix(
                skills_index=skills_index,
                prefix=prefix,
                mode=eff_mode,
                bundle_root=bundle_path if (eff_mode == "offline" and bundle_path and bundle_path.is_dir()) else None,
                local_skills=local_skills,
                skills_targets=args.skills_target,
                skills_dirs=args.skills_dir,
                cache_dir=prefix / ".cache",
                dry_run=args.dry_run,
                quiet=quiet,
            )
        if not args.dry_run and res.get("ok"):
            ledger = load_installed_ledger(prefix)
            if ledger:
                ledger["skills_installed"] = True
                ledger["installed_skills"] = res.get("installed_skills", {})
                ledger["skills_deployed_targets"] = res.get("deployed_targets", {})
                ledger["skills_updated_at"] = utc_now_iso()
                write_installed_ledger(prefix, ledger)
        if args.as_json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Skills install complete ({len(res['installed_skills'])} installed into {prefix / 'skills'}).")
            if res["target_dirs"]:
                print(f"Synced targets: {', '.join(res['target_dirs'])}")
        return 0 if res.get("ok") else 1

    if args.command in ("install", "upgrade"):
        prefix = resolve_prefix(args.prefix)
        local_bins = parse_kv_overrides(args.local_bin)
        local_pdks = parse_kv_overrides(args.local_pdk)
        local_skills = parse_kv_overrides(args.local_skill)
        quiet = bool(args.as_json or args.quiet)
        is_upgrade = args.command == "upgrade"
        latest_source_info: Optional[Dict[str, Any]] = None
        remote_bundled_skills: Optional[Dict[str, str]] = None
        write_skills_index_payload = False

        if is_upgrade and getattr(args, "remote_manifest", None) and not getattr(args, "latest", False):
            raise RuntimeError("--remote-manifest on 'upgrade' requires --latest")
        if is_upgrade and getattr(args, "latest", False):
            validate_upgrade_latest_safety(mode=args.mode, bundle=args.bundle)
            manifest, skills_index, latest_source_info = load_remote_manifest_and_skills(
                repo=args.repo,
                ref=args.ref,
                remote_manifest=args.remote_manifest,
                local_skills_fallback=skills_index,
            )
            remote_bundled_skills = latest_source_info.get("remote_bundled_skills") or None
            write_skills_index_payload = True
            eff_mode, bundle_path, auto_detected = "online", None, False
        else:
            eff_mode, bundle_path, auto_detected = resolve_install_mode(args.mode, args.bundle)

        if is_upgrade:
            upg = resolve_upgrade_options(
                prefix,
                manifest,
                explicit_profile=args.profile,
                explicit_pdk=args.pdk,
                explicit_skills_targets=args.skills_target,
                explicit_skills_dirs=args.skills_dir,
                explicit_skip_skills=args.skip_skills,
                explicit_no_path=args.no_path,
                explicit_shell_profile=args.shell_profile,
                local_skills=local_skills,
                explicit_toolboxes=args.toolbox,
                quiet=quiet,
            )
            eff_profile = upg["profile"]
            eff_pdk_base_profile = upg["pdk_base_profile"]
            eff_toolboxes = upg["toolboxes"]
            req_pdks = upg["requested_pdks"]
            eff_skip_skills = upg["skip_skills"]
            eff_skills_targets = upg["skills_targets"]
            eff_skills_dirs = upg["skills_dirs"]
            eff_configure_path = upg["configure_path"]
        else:
            upg = None
            tb_plan = resolve_toolbox_and_profile(
                manifest,
                explicit_profile=args.profile,
                explicit_toolboxes=args.toolbox,
                is_upgrade=False,
                quiet=quiet,
            )
            eff_profile = tb_plan["profile"]
            eff_pdk_base_profile = tb_plan["pdk_base_profile"]
            eff_toolboxes = tb_plan["toolboxes"]
            req_pdks = [p.strip() for p in args.pdk.split(",") if p.strip()]
            eff_skip_skills = args.skip_skills
            eff_skills_targets = args.skills_target
            eff_skills_dirs = args.skills_dir
            eff_configure_path = not args.no_path

        if eff_mode == "offline":
            assert bundle_path is not None
            res = cmd_install_offline(
                manifest=manifest,
                skills_index=skills_index,
                bundle_path=bundle_path,
                auto_detected=auto_detected,
                prefix=prefix,
                local_bins=local_bins,
                local_pdks=local_pdks,
                local_skills=local_skills,
                skip_skills=eff_skip_skills,
                skills_targets=eff_skills_targets,
                skills_dirs=eff_skills_dirs,
                configure_path=eff_configure_path,
                shell_profile=args.shell_profile,
                dry_run=args.dry_run,
                quiet=quiet,
                profile_name=eff_profile,
                requested_pdks=req_pdks,
                selected_toolboxes=eff_toolboxes,
                pdk_base_profile=eff_pdk_base_profile,
            )
        else:
            res = cmd_install_online(
                manifest=manifest,
                skills_index=skills_index,
                prefix=prefix,
                profile_name=eff_profile,
                requested_pdks=req_pdks,
                local_bins=local_bins,
                local_pdks=local_pdks,
                local_skills=local_skills,
                skip_skills=eff_skip_skills,
                skills_targets=eff_skills_targets,
                skills_dirs=eff_skills_dirs,
                configure_path=eff_configure_path,
                shell_profile=args.shell_profile,
                build_ngspice=args.build_ngspice,
                dry_run=args.dry_run,
                quiet=quiet,
                selected_toolboxes=eff_toolboxes,
                pdk_base_profile=eff_pdk_base_profile,
                remote_bundled_skills=remote_bundled_skills,
                write_skills_index_payload=write_skills_index_payload,
            )
        if is_upgrade and upg is not None:
            res["upgrade"] = {
                "profile": eff_profile,
                "toolboxes": eff_toolboxes,
                "preserved_from_ledger": upg["preserved_from_ledger"],
                "refreshed_skill_dirs": upg["refreshed_skill_dirs"],
            }
            if latest_source_info is not None:
                res["upgrade"]["latest"] = {
                    "enabled": True,
                    "repo": latest_source_info.get("repo"),
                    "ref": latest_source_info.get("ref"),
                    "manifest": latest_source_info.get("manifest"),
                    "skills_index": latest_source_info.get("skills_index"),
                    "release_tag": manifest["distribution"].get("release_tag"),
                }
            if not args.dry_run:
                write_installed_ledger(prefix, res)
        if args.as_json:
            print(json.dumps(res, indent=2))
        elif not args.quiet:
            verb = "Upgrade" if is_upgrade else "Install"
            print(f"\n{verb} complete ({res['mode']}, prefix={res['prefix']}).")
            if res.get("env_scripts"):
                if os.name == "nt":
                    print(f'Activate in this PowerShell now : . "{res["env_scripts"]["ps1"]}"')
                else:
                    print(f'Activate in this shell now      : . "{res["env_scripts"]["sh"]}"')
            if res.get("path_config", {}).get("action") in ("added", "updated", "unchanged"):
                print(f"Persistent PATH configured via  : {res['path_config']['target']} (new terminals inherit it automatically)")
            print(f'Verify with                     : python bootstrap.py doctor --prefix "{res["prefix"]}" --json')
        return 0 if res.get("ok") else 1

    if args.command == "bundle":
        local_bins = parse_kv_overrides(args.local_bin)
        include_pdks = parse_kv_overrides(args.include_pdk)
        local_skills = parse_kv_overrides(args.local_skill)
        py_tags = [t.strip() for t in args.python_tags.split(",") if t.strip()] or None
        res = cmd_bundle(
            manifest=manifest,
            skills_index=skills_index,
            target_platform=args.platform,
            out_dir=args.out.resolve(),
            version_override=args.bundle_version,
            include_engines=args.include_engines,
            include_viewers=args.include_viewers,
            include_skills=args.include_skills,
            include_default_pdks=args.include_default_pdks,
            include_pdks=include_pdks,
            local_bins=local_bins,
            local_skills=local_skills,
            python_tags=py_tags,
            lite_only=args.lite_only,
            quiet=bool(args.as_json),
            tier=args.tier,
        )
        if args.as_json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Bundle build complete in {res['out_dir']} (SHA256SUMS written).")
        return 0

    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
