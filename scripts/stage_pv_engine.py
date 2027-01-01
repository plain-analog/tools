#!/usr/bin/env python3
"""Stage, bundle, verify, and smoke-test headless Qt-less KLayout pv-engine.

Builds a minimal, relocatable, self-contained `strmrun` + Ruby DRC/LVS runtime
archive (`pv-engine-v<ver>-<platform>.{tar.gz,zip}`) with zero Qt GUI libraries,
zero Python linkage, and bundled Ruby stdlib/extensions.

Uses Python 3.9+ standard library ONLY.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

ENGINE_META_SCHEMA = "plain-analog-pv-engine/1"

# Exact KLayout shared libraries required by headless `strmrun` (zero GUI/Qt/Python).
REQUIRED_KLAYOUT_LIBS = (
    "klayout_tl",
    "klayout_gsi",
    "klayout_db",
    "klayout_pex",
    "klayout_rdb",
    "klayout_lib",
    "klayout_rba",
    "klayout_pyastub",
    "klayout_lym",
    "klayout_drc",
    "klayout_lvs",
    "klayout_bd",
)

# Forbidden library name fragments (ensures zero Qt GUI and zero libpython linkage).
FORBIDDEN_LIB_FRAGMENTS = (
    "libqt5",
    "libqt6",
    "qt5core",
    "qt6core",
    "qt5gui",
    "qt6gui",
    "qt5widgets",
    "qt6widgets",
    "libpython",
    "python3",
)

# Linux core system libraries that must remain dynamically linked to the host OS.
LINUX_SYSTEM_LIB_PREFIXES = (
    "linux-vdso",
    "linux-gate",
    "ld-linux",
    "libc.so",
    "libm.so",
    "libdl.so",
    "libpthread.so",
    "librt.so",
    "libutil.so",
    "libresolv.so",
    "libnsl.so",
    "libgcc_s.so",
    "libstdc++.so",
    "libanl.so",
)

# Ruby stdlib directories / gems to prune to keep pv-engine lean without breaking DRC/LVS decks.
# Allowlist of Ruby stdlib / default / bundled gems needed by KLayout DRC/LVS decks.
# Using an allowlist prevents sweeping unrelated host runner gems (e.g. xcodeproj/xcpretty)
# or DWARF debug dirs into the self-contained pv-engine archive.
RUBY_ALLOWED_GEMS = {
    "abbrev",
    "base64",
    "benchmark",
    "bigdecimal",
    "cgi",
    "csv",
    "date",
    "delegate",
    "digest",
    "english",
    "erb",
    "etc",
    "fiddle",
    "fileutils",
    "find",
    "forwardable",
    "getoptlong",
    "io-console",
    "io-nonblock",
    "io-wait",
    "ipaddr",
    "json",
    "logger",
    "monitor",
    "mutex_m",
    "observer",
    "open3",
    "optparse",
    "ostruct",
    "pathname",
    "pp",
    "prettyprint",
    "pstore",
    "psych",
    "resolv",
    "resolv-replace",
    "rexml",
    "securerandom",
    "set",
    "shellwords",
    "singleton",
    "stringio",
    "strscan",
    "tempfile",
    "time",
    "timeout",
    "tmpdir",
    "tsort",
    "uri",
    "weakref",
    "yaml",
    "zlib",
}

RUBY_PRUNE_TOP_NAMES = {
    "rdoc",
    "irb",
    "rbs",
    "typeprof",
    "debug",
    "bundler",
    "rake",
    "minitest",
    "test-unit",
    "power_assert",
    "reline",
    "repl_type_completor",
    "rss",
    "rexml-doc",
    "ri",
    "prism",
    "syntax_suggest",
    "webrick",
    "net-imap",
    "net-pop",
    "net-smtp",
    "net-ftp",
    "prime",
    "matrix",
    "nkf",
    "racc",
    "rinda",
    "drb",
    "rss",
    "xmlrpc",
    "tk",
    "win32ole",
}

RUBY_PRUNE_EXT_STEMS = {
    "readline",
    "gdbm",
    "dbm",
    "nkf",
    "ripper",
    "objspace",
    "coverage",
    "pty",
    "syslog",
    "racc",
    "win32ole",
    "openssl",
    "socket",
}

PA_STRMRUN_COMPAT_RB = """# PlainAnalog headless strmrun compatibility shim.
# Loaded via RUBYOPT="--disable-gems -rpa_strmrun_compat" with runtime dir on RUBYLIB.
# Defines minimal RBA::Application metadata & headless no-op hooks absent in Qt-less
# (-without-qt) builds so KLayout's built-in DRC/LVS interpreters and unmodified open
# PDK decks querying RBA::Application.instance.version work cleanly without Qt.
module RBA
  unless const_defined?(:Application)
    class Application
      def self.instance
        @instance ||= new
      end

      def version
        ENV["PA_VERIFY_KLAYOUT_VERSION"] || "__KLAYOUT_VERSION__"
      end

      def main_window
        nil
      end

      def is_editable?
        false
      end

      def add_macro_category(*_args)
        nil
      end

      def process_events(*_args)
        nil
      end

      def get_config(_name)
        ""
      end

      def set_config(_name, _value)
        nil
      end

      def application_data_path
        ""
      end

      def inst_path
        ""
      end
    end
  end
end
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(262144), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_text(path: Path, text: str, newline: str = "\n") -> None:
    """Python 3.9-compatible UTF-8 text writer with explicit newline control."""
    with path.open("w", encoding="utf-8", newline=newline) as fh:
        fh.write(text)


def run_checked(cmd: Sequence[str], cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None) -> str:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(str(c) for c in cmd)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc.stdout


def query_ruby_info(ruby_exe: str) -> Dict[str, object]:
    script = r"""
require 'rbconfig'
require 'json'
begin
  require 'rubygems'
  gem_dir = Gem.default_dir
  default_specs = Gem::Specification.map do |s|
    {
      name: s.name,
      full_name: s.full_name,
      full_require_paths: (s.respond_to?(:full_require_paths) ? s.full_require_paths : []),
      extension_dir: (s.respond_to?(:extension_dir) ? s.extension_dir : nil),
    }
  end
rescue LoadError
  gem_dir = nil
  default_specs = []
end
info = {
  version: RUBY_VERSION,
  platform: RUBY_PLATFORM,
  rubylibdir: RbConfig::CONFIG['rubylibdir'],
  rubyarchdir: RbConfig::CONFIG['rubyarchdir'],
  libdir: RbConfig::CONFIG['libdir'],
  archlibdir: RbConfig::CONFIG['archlibdir'],
  libruby_so: RbConfig::CONFIG['LIBRUBY_SO'],
  libruby: RbConfig::CONFIG['LIBRUBY'],
  bindir: RbConfig::CONFIG['bindir'],
  prefix: RbConfig::CONFIG['prefix'],
  gem_dir: gem_dir,
  default_specs: default_specs,
  load_path: $LOAD_PATH.dup,
}
puts JSON.generate(info)
"""
    out = run_checked([ruby_exe, "-e", script])
    return json.loads(out.strip())


def is_forbidden_lib(name: str) -> bool:
    low = name.lower()
    return any(frag in low for frag in FORBIDDEN_LIB_FRAGMENTS)


def _should_prune_ruby_item(rel_parts: Tuple[str, ...]) -> bool:
    if not rel_parts:
        return True
    first = rel_parts[0].lower()
    if first in RUBY_PRUNE_TOP_NAMES:
        return True
    for part in rel_parts:
        low = part.lower()
        if low in ("test", "tests", "spec", "doc", "docs", "examples", "sample", "man"):
            return True
    fname = rel_parts[-1]
    low_name = fname.lower()
    if low_name.endswith((".a", ".h", ".hpp", ".c", ".cc", ".o", ".pdb", ".md", ".rdoc", ".ri")):
        return True
    stem = Path(fname).stem.lower()
    if low_name.endswith((".so", ".bundle", ".dll")) and stem in RUBY_PRUNE_EXT_STEMS:
        return True
    if low_name.endswith(".rb") and stem in RUBY_PRUNE_TOP_NAMES:
        return True
    return False


def _copy_writable(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        try:
            os.chmod(dst, dst.stat().st_mode | stat.S_IWUSR)
        except OSError:
            pass
    shutil.copy2(src, dst)
    try:
        os.chmod(dst, dst.stat().st_mode | stat.S_IWUSR)
    except OSError:
        pass


def _copy_pruned_ruby_tree(src_dir: Path, dst_dir: Path) -> int:
    if not src_dir.is_dir():
        return 0
    copied = 0
    for f in sorted(src_dir.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(src_dir)
        if _should_prune_ruby_item(rel.parts):
            continue
        target = dst_dir / rel
        _copy_writable(f, target)
        copied += 1
    return copied


def stage_ruby_stdlib(ruby_info: Dict[str, object], stage_root: Path) -> List[str]:
    """Copy pruned Ruby stdlib, arch extensions, and essential default gems into lib/ruby/."""
    ruby_root = stage_root / "lib" / "ruby"
    stdlib_dst = ruby_root / "stdlib"
    arch_dst = ruby_root / "arch"
    gems_dst = ruby_root / "gems"

    stdlib_src = Path(str(ruby_info["rubylibdir"]))
    arch_src = Path(str(ruby_info["rubyarchdir"]))
    rel_paths: List[str] = []

    if stdlib_src.is_dir():
        count = _copy_pruned_ruby_tree(stdlib_src, stdlib_dst)
        if count > 0:
            rel_paths.append("lib/ruby/stdlib")

    if arch_src.is_dir() and arch_src.resolve() != stdlib_src.resolve():
        count = _copy_pruned_ruby_tree(arch_src, arch_dst)
        if count > 0:
            rel_paths.append("lib/ruby/arch")

    # Ruby 3.3+ moves some stdlib libraries (e.g. logger, ostruct, csv, etc.) into default/bundled gems.
    gem_dir_val = ruby_info.get("gem_dir")
    gem_candidates: List[Path] = []
    if gem_dir_val:
        gem_root = Path(str(gem_dir_val)) / "gems"
        if gem_root.is_dir():
            gem_candidates.append(gem_root)
    for lp in ruby_info.get("load_path") or []:
        p = Path(str(lp))
        if p.is_dir():
            rp = p.resolve()
            if rp == stdlib_src.resolve() or rp == arch_src.resolve():
                continue
            if "gems" in rp.parts and rp.name == "lib":
                gem_name = rp.parent.name
                base_gem = re.sub(r"-[0-9].*$", "", gem_name).lower()
                if base_gem in RUBY_ALLOWED_GEMS:
                    dst_g = gems_dst / gem_name
                    if _copy_pruned_ruby_tree(rp, dst_g) > 0:
                        rel_str = f"lib/ruby/gems/{gem_name}"
                        if rel_str not in rel_paths:
                            rel_paths.append(rel_str)

    for gem_root in gem_candidates:
        for child in sorted(gem_root.iterdir()):
            if not child.is_dir():
                continue
            base_gem = re.sub(r"-[0-9].*$", "", child.name).lower()
            if base_gem not in RUBY_ALLOWED_GEMS:
                continue
            lib_sub = child / "lib"
            if lib_sub.is_dir():
                dst_g = gems_dst / child.name
                rel_str = f"lib/ruby/gems/{child.name}"
                if rel_str not in rel_paths and _copy_pruned_ruby_tree(lib_sub, dst_g) > 0:
                    rel_paths.append(rel_str)

    # Copy allowed default/bundled gems using Gem::Specification (handles split Fedora/RHEL
    # layouts such as /usr/share/gems + /usr/lib64/gems/ruby as well as Debian/Homebrew/MSYS2).
    for gspec in ruby_info.get("default_specs") or []:
        if not isinstance(gspec, dict):
            continue
        gname = str(gspec.get("name") or "").lower()
        full_name = str(gspec.get("full_name") or gname)
        if gname not in RUBY_ALLOWED_GEMS:
            continue
        dst_g = gems_dst / full_name
        rel_str = f"lib/ruby/gems/{full_name}"
        candidate_dirs: List[Path] = []
        for req_p in gspec.get("full_require_paths") or []:
            if req_p:
                candidate_dirs.append(Path(str(req_p)))
        ext_d = gspec.get("extension_dir")
        if ext_d:
            candidate_dirs.append(Path(str(ext_d)))
        copied_any = False
        seen_spec_dirs: Set[Path] = set()
        for cdir in candidate_dirs:
            if not cdir.is_dir():
                continue
            rc = cdir.resolve()
            if rc in seen_spec_dirs or rc == stdlib_src.resolve() or rc == arch_src.resolve():
                continue
            seen_spec_dirs.add(rc)
            if _copy_pruned_ruby_tree(cdir, dst_g) > 0:
                copied_any = True
        if copied_any and rel_str not in rel_paths:
            rel_paths.append(rel_str)

    # Also copy any arch-specific gem extension directories (e.g. gems/extensions/<arch>/<abi>/<gem>/)
    if gem_dir_val:
        ext_root = Path(str(gem_dir_val)) / "extensions"
        if ext_root.is_dir():
            for ext_file in sorted(ext_root.rglob("*")):
                if not ext_file.is_file():
                    continue
                if any(part.endswith(".dSYM") or part == "DWARF" for part in ext_file.parts):
                    continue
                if ext_file.suffix.lower() not in (".so", ".bundle", ".dll"):
                    continue
                if ext_file.stem.lower() in RUBY_PRUNE_EXT_STEMS:
                    continue
                # Find the gem-version folder containing this extension
                gem_dir_name = ext_file.parent.name
                base_gem = re.sub(r"-[0-9].*$", "", gem_dir_name).lower()
                if base_gem not in RUBY_ALLOWED_GEMS:
                    continue
                dst_ext_dir = gems_dst / gem_dir_name
                _copy_writable(ext_file, dst_ext_dir / ext_file.name)
                rel_str = f"lib/ruby/gems/{gem_dir_name}"
                if rel_str not in rel_paths:
                    rel_paths.append(rel_str)

    return rel_paths


def _find_installed_strmrun(search_dirs: Sequence[Path], is_win: bool) -> Path:
    name = "strmrun.exe" if is_win else "strmrun"
    for d in search_dirs:
        if not d.is_dir():
            continue
        for cand in (d / name, d / "bin" / name, d / "buddies" / "src" / "strmrun" / name):
            if cand.is_file():
                return cand
        for hit in d.rglob(name):
            if hit.is_file():
                return hit
    raise RuntimeError(f"Could not find built {name} in {[str(d) for d in search_dirs]}")


def _copy_symlink_or_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    if src.is_symlink():
        target = os.readlink(src)
        os.symlink(target, dst)
    else:
        shutil.copy2(src, dst)


def _match_required_klayout_lib(fname: str) -> bool:
    low = fname.lower()
    for base in REQUIRED_KLAYOUT_LIBS:
        if low.startswith(f"lib{base}.") or low.startswith(f"{base}."):
            return True
    return False


def _stage_linux(
    stage_root: Path,
    search_dirs: Sequence[Path],
    ruby_info: Dict[str, object],
) -> None:
    bin_dir = stage_root / "bin"
    lib_dir = stage_root / "lib"
    db_plugins_dir = lib_dir / "db_plugins"
    bin_dir.mkdir(parents=True, exist_ok=True)
    db_plugins_dir.mkdir(parents=True, exist_ok=True)

    strmrun_src = _find_installed_strmrun(search_dirs, is_win=False)
    shutil.copy2(strmrun_src, bin_dir / "strmrun")
    os.chmod(bin_dir / "strmrun", 0o755)

    # Copy required libklayout_*.so* (preserving real files & symlinks)
    found_bases: Set[str] = set()
    for d in search_dirs:
        if not d.is_dir():
            continue
        for item in sorted(d.iterdir()):
            if not _match_required_klayout_lib(item.name):
                continue
            if ".so" not in item.name:
                continue
            if item.is_symlink():
                real = item.resolve()
                if real.is_file():
                    if not (lib_dir / real.name).exists():
                        shutil.copy2(real, lib_dir / real.name)
                    if item.name != real.name:
                        dst_link = lib_dir / item.name
                        if dst_link.exists() or dst_link.is_symlink():
                            dst_link.unlink()
                        os.symlink(real.name, dst_link)
            elif item.is_file():
                if not (lib_dir / item.name).exists():
                    shutil.copy2(item, lib_dir / item.name)
            for base in REQUIRED_KLAYOUT_LIBS:
                if item.name.startswith(f"lib{base}."):
                    found_bases.add(base)

    missing_bases = [b for b in REQUIRED_KLAYOUT_LIBS if b not in found_bases]
    if missing_bases:
        raise RuntimeError(f"Missing required KLayout libraries on Linux: {', '.join(missing_bases)}")

    # Copy db_plugins/*.so*
    plugin_count = 0
    for d in search_dirs:
        pdir = d / "db_plugins"
        if not pdir.is_dir():
            continue
        for item in sorted(pdir.iterdir()):
            if ".so" not in item.name:
                continue
            if item.is_symlink():
                real = item.resolve()
                if real.is_file():
                    if not (db_plugins_dir / real.name).exists():
                        shutil.copy2(real, db_plugins_dir / real.name)
                    if item.name != real.name:
                        dst_link = db_plugins_dir / item.name
                        if dst_link.exists() or dst_link.is_symlink():
                            dst_link.unlink()
                        os.symlink(real.name, dst_link)
                    plugin_count += 1
            elif item.is_file():
                if not (db_plugins_dir / item.name).exists():
                    shutil.copy2(item, db_plugins_dir / item.name)
                    plugin_count += 1
    if plugin_count == 0:
        raise RuntimeError("No db_plugins/*.so found during Linux staging")

    # Stage Ruby stdlib before transitive ldd resolution so Ruby extension .so deps are bundled too
    stage_ruby_stdlib(ruby_info, stage_root)

    # Collect transitive non-system shared library dependencies via ldd
    def _parse_ldd(elf_path: Path) -> List[Tuple[str, Optional[Path]]]:
        env = os.environ.copy()
        extra_ld = str(lib_dir)
        env["LD_LIBRARY_PATH"] = extra_ld + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        out = run_checked(["ldd", str(elf_path)], env=env)
        deps: List[Tuple[str, Optional[Path]]] = []
        for line in out.splitlines():
            line = line.strip()
            if "=>" in line:
                left, right = line.split("=>", 1)
                soname = left.strip()
                right = right.strip()
                if right.startswith("not found"):
                    deps.append((soname, None))
                else:
                    path_str = right.split()[0]
                    p = Path(path_str)
                    deps.append((soname, p if p.is_file() else None))
        return deps

    scanned: Set[Path] = set()
    queue: List[Path] = [bin_dir / "strmrun"]
    queue.extend(p for p in lib_dir.iterdir() if p.is_file() and not p.is_symlink() and ".so" in p.name)
    queue.extend(p for p in db_plugins_dir.iterdir() if p.is_file() and not p.is_symlink() and ".so" in p.name)
    for ext_so in sorted((stage_root / "lib" / "ruby").rglob("*.so")):
        if ext_so.is_file() and not ext_so.is_symlink():
            queue.append(ext_so)

    while queue:
        cur = queue.pop(0)
        rcur = cur.resolve()
        if rcur in scanned:
            continue
        scanned.add(rcur)
        for soname, resolved in _parse_ldd(cur):
            if is_forbidden_lib(soname):
                raise RuntimeError(f"Forbidden library dependency detected in {cur}: {soname}")
            if any(soname.startswith(pref) for pref in LINUX_SYSTEM_LIB_PREFIXES):
                continue
            if resolved is None:
                continue
            if resolved.parent.resolve() == lib_dir.resolve():
                continue
            dst_soname = lib_dir / soname
            if not dst_soname.exists() and not dst_soname.is_symlink():
                real_src = resolved.resolve()
                dst_real = lib_dir / real_src.name
                if not dst_real.exists():
                    shutil.copy2(real_src, dst_real)
                    queue.append(dst_real)
                if dst_soname.name != dst_real.name:
                    os.symlink(dst_real.name, dst_soname)

    # Optional strip BEFORE patchelf so patchelf RPATH resizing runs on final ELF segments
    strip_bin = shutil.which("strip")
    if strip_bin:
        for target in [bin_dir / "strmrun", *lib_dir.iterdir(), *db_plugins_dir.iterdir()]:
            if target.is_file() and not target.is_symlink():
                subprocess.run([strip_bin, "--strip-unneeded", str(target)], capture_output=True)

    # Set relocatable RPATH/RUNPATH everywhere using patchelf
    patchelf = shutil.which("patchelf")
    if not patchelf:
        raise RuntimeError("patchelf is required on Linux to set relocatable $ORIGIN RPATHs")

    run_checked([patchelf, "--force-rpath", "--set-rpath", "$ORIGIN/../lib", str(bin_dir / "strmrun")])
    for so in sorted(lib_dir.iterdir()):
        if so.is_file() and not so.is_symlink() and ".so" in so.name:
            run_checked([patchelf, "--force-rpath", "--set-rpath", "$ORIGIN", str(so)])
    for so in sorted(db_plugins_dir.iterdir()):
        if so.is_file() and not so.is_symlink() and ".so" in so.name:
            run_checked([patchelf, "--force-rpath", "--set-rpath", "$ORIGIN/..", str(so)])
    for so in sorted((stage_root / "lib" / "ruby").rglob("*.so")):
        if so.is_file() and not so.is_symlink():
            rel_to_lib = os.path.relpath(lib_dir, so.parent).replace("\\", "/")
            run_checked([patchelf, "--force-rpath", "--set-rpath", f"$ORIGIN/{rel_to_lib}", str(so)])


def _stage_macos(
    stage_root: Path,
    search_dirs: Sequence[Path],
    ruby_info: Dict[str, object],
) -> None:
    bin_dir = stage_root / "bin"
    lib_dir = stage_root / "lib"
    db_plugins_dir = lib_dir / "db_plugins"
    bin_dir.mkdir(parents=True, exist_ok=True)
    db_plugins_dir.mkdir(parents=True, exist_ok=True)

    strmrun_src = _find_installed_strmrun(search_dirs, is_win=False)
    shutil.copy2(strmrun_src, bin_dir / "strmrun")
    os.chmod(bin_dir / "strmrun", 0o755)

    # Copy required libklayout_*.dylib (resolving symlinks to canonical files + preserving link aliases)
    found_bases: Set[str] = set()
    for d in search_dirs:
        if not d.is_dir():
            continue
        for item in sorted(d.iterdir()):
            if not _match_required_klayout_lib(item.name) or not item.name.endswith(".dylib"):
                continue
            if item.is_symlink():
                real = item.resolve()
                if real.is_file():
                    if not (lib_dir / real.name).exists():
                        shutil.copy2(real, lib_dir / real.name)
                    if item.name != real.name:
                        dst_link = lib_dir / item.name
                        if dst_link.exists() or dst_link.is_symlink():
                            dst_link.unlink()
                        os.symlink(real.name, dst_link)
            elif item.is_file():
                if not (lib_dir / item.name).exists():
                    shutil.copy2(item, lib_dir / item.name)
            for base in REQUIRED_KLAYOUT_LIBS:
                if item.name.startswith(f"lib{base}."):
                    found_bases.add(base)

    missing_bases = [b for b in REQUIRED_KLAYOUT_LIBS if b not in found_bases]
    if missing_bases:
        raise RuntimeError(f"Missing required KLayout libraries on macOS: {', '.join(missing_bases)}")

    # Copy db_plugins/*.dylib
    plugin_count = 0
    for d in search_dirs:
        pdir = d / "db_plugins"
        if not pdir.is_dir():
            continue
        for item in sorted(pdir.iterdir()):
            if not item.name.endswith(".dylib"):
                continue
            if item.is_symlink():
                real = item.resolve()
                if real.is_file():
                    if not (db_plugins_dir / real.name).exists():
                        shutil.copy2(real, db_plugins_dir / real.name)
                    if item.name != real.name:
                        dst_link = db_plugins_dir / item.name
                        if dst_link.exists() or dst_link.is_symlink():
                            dst_link.unlink()
                        os.symlink(real.name, dst_link)
                    plugin_count += 1
            elif item.is_file():
                if not (db_plugins_dir / item.name).exists():
                    shutil.copy2(item, db_plugins_dir / item.name)
                    plugin_count += 1
    if plugin_count == 0:
        raise RuntimeError("No db_plugins/*.dylib found during macOS staging")

    stage_ruby_stdlib(ruby_info, stage_root)

    def _otool_deps(macho: Path) -> List[str]:
        out = run_checked(["otool", "-L", str(macho)])
        deps: List[str] = []
        for line in out.splitlines()[1:]:
            line = line.strip()
            if not line:
                continue
            dep = line.split(" (", 1)[0].strip()
            deps.append(dep)
        return deps

    def _is_macos_system_dep(dep: str) -> bool:
        return dep.startswith("/usr/lib/") or dep.startswith("/System/Library/")

    # Resolve transitive non-system dylibs (Homebrew ruby, gmp, yaml, expat, etc.) into lib/
    ruby_libdirs = [
        Path(str(ruby_info[k]))
        for k in ("libdir", "archlibdir")
        if ruby_info.get(k) and Path(str(ruby_info[k])).is_dir()
    ]

    def _locate_dep_file(dep: str, referrer: Path) -> Optional[Path]:
        if dep.startswith("/"):
            p = Path(dep)
            return p if p.exists() else None
        base = Path(dep).name
        if (lib_dir / base).exists():
            return lib_dir / base
        for sd in [*search_dirs, *ruby_libdirs, referrer.parent]:
            cand = sd / base
            if cand.exists():
                return cand
        return None

    scanned: Set[Path] = set()
    queue: List[Path] = [bin_dir / "strmrun"]
    queue.extend(p for p in lib_dir.iterdir() if p.is_file() and not p.is_symlink() and p.name.endswith(".dylib"))
    queue.extend(p for p in db_plugins_dir.iterdir() if p.is_file() and not p.is_symlink() and p.name.endswith(".dylib"))
    for ext in sorted((stage_root / "lib" / "ruby").rglob("*.bundle")):
        if ext.is_file() and not ext.is_symlink():
            queue.append(ext)

    while queue:
        cur = queue.pop(0)
        rcur = cur.resolve()
        if rcur in scanned:
            continue
        scanned.add(rcur)
        os.chmod(cur, cur.stat().st_mode | stat.S_IWUSR)
        for dep in _otool_deps(cur):
            base = Path(dep).name
            if base == cur.name:
                continue
            if is_forbidden_lib(base):
                raise RuntimeError(f"Forbidden library dependency detected in {cur}: {dep}")
            if _is_macos_system_dep(dep):
                continue
            if (lib_dir / base).exists() or (lib_dir / base).is_symlink():
                continue
            src = _locate_dep_file(dep, cur)
            if src is None:
                continue
            real_src = src.resolve()
            dst_real = lib_dir / real_src.name
            if not dst_real.exists():
                shutil.copy2(real_src, dst_real)
                os.chmod(dst_real, dst_real.stat().st_mode | stat.S_IWUSR)
                queue.append(dst_real)
            dst_alias = lib_dir / base
            if base != real_src.name and not (dst_alias.exists() or dst_alias.is_symlink()):
                os.symlink(real_src.name, dst_alias)

    # Rewrite install names, RPATHs, and ad-hoc codesign every Mach-O binary/dylib/bundle
    all_machos: List[Tuple[Path, str, bool]] = [(bin_dir / "strmrun", "@executable_path/../lib", False)]
    for dylib in sorted(lib_dir.iterdir()):
        if dylib.is_file() and not dylib.is_symlink() and dylib.name.endswith(".dylib"):
            all_machos.append((dylib, "@loader_path", True))
    for dylib in sorted(db_plugins_dir.iterdir()):
        if dylib.is_file() and not dylib.is_symlink() and dylib.name.endswith(".dylib"):
            all_machos.append((dylib, "@loader_path/..", True))
    for ext in sorted((stage_root / "lib" / "ruby").rglob("*.bundle")):
        if ext.is_file() and not ext.is_symlink():
            rel_to_lib = os.path.relpath(lib_dir, ext.parent).replace("\\", "/")
            all_machos.append((ext, f"@loader_path/{rel_to_lib}", False))

    for macho, rpath_val, is_dylib in all_machos:
        os.chmod(macho, macho.stat().st_mode | stat.S_IWUSR)
        if is_dylib:
            run_checked(["install_name_tool", "-id", f"@rpath/{macho.name}", str(macho)])
        for dep in _otool_deps(macho):
            if _is_macos_system_dep(dep):
                continue
            base = Path(dep).name
            if base == macho.name and dep.startswith("@rpath/"):
                continue
            if (lib_dir / base).exists() or (lib_dir / base).is_symlink():
                new_dep = f"@rpath/{base}"
                if dep != new_dep:
                    run_checked(["install_name_tool", "-change", dep, new_dep, str(macho)])
        # Add clean rpath (ignore error if rpath already exists)
        subprocess.run(["install_name_tool", "-add_rpath", rpath_val, str(macho)], capture_output=True)

        # Verify zero leftover Homebrew / hostedtoolcache / build-dir references
        for post_dep in _otool_deps(macho):
            if post_dep.startswith(("/Users/runner", "/opt/homebrew", "/usr/local/Cellar", "/usr/local/opt")):
                raise RuntimeError(f"Unrelocated external reference in {macho}: {post_dep}")

        run_checked(["codesign", "--force", "--sign", "-", str(macho)])


def _stage_windows(
    stage_root: Path,
    search_dirs: Sequence[Path],
    ruby_info: Dict[str, object],
    msys_prefix: Optional[Path],
) -> List[str]:
    bin_dir = stage_root / "bin"
    db_plugins_dir = bin_dir / "db_plugins"
    bin_dir.mkdir(parents=True, exist_ok=True)
    db_plugins_dir.mkdir(parents=True, exist_ok=True)

    strmrun_src = _find_installed_strmrun(search_dirs, is_win=True)
    shutil.copy2(strmrun_src, bin_dir / "strmrun.exe")

    found_bases: Set[str] = set()
    for d in search_dirs:
        if not d.is_dir():
            continue
        for item in sorted(d.iterdir()):
            if not item.is_file() or not item.name.lower().endswith(".dll"):
                continue
            if not _match_required_klayout_lib(item.name):
                continue
            shutil.copy2(item, bin_dir / item.name)
            low = item.name.lower()
            for base in REQUIRED_KLAYOUT_LIBS:
                if low.startswith(f"{base}.") or low.startswith(f"lib{base}."):
                    found_bases.add(base)

    missing_bases = [b for b in REQUIRED_KLAYOUT_LIBS if b not in found_bases]
    if missing_bases:
        raise RuntimeError(f"Missing required KLayout DLLs on Windows: {', '.join(missing_bases)}")

    plugin_count = 0
    for d in search_dirs:
        pdir = d / "db_plugins"
        if not pdir.is_dir():
            continue
        for item in sorted(pdir.iterdir()):
            if item.is_file() and item.name.lower().endswith(".dll"):
                shutil.copy2(item, db_plugins_dir / item.name)
                plugin_count += 1
    if plugin_count == 0:
        raise RuntimeError("No db_plugins/*.dll found during Windows staging")

    ruby_rel_paths = stage_ruby_stdlib(ruby_info, stage_root)

    # Write KLayout's Windows .ruby-paths.txt alongside strmrun.exe
    ruby_path_exprs = ",\n".join(f"  combine(inst_path, '../{rel}')" for rel in ruby_rel_paths)
    _write_text(
        bin_dir / ".ruby-paths.txt",
        "# PlainAnalog bundled Ruby stdlib paths for headless strmrun\n"
        "[\n"
        f"{ruby_path_exprs}\n"
        "]\n",
    )

    # Locate MSYS2 runtime bin dir (e.g. /ucrt64/bin or C:\msys64\ucrt64\bin)
    dll_search_dirs: List[Path] = []
    if msys_prefix and (msys_prefix / "bin").is_dir():
        dll_search_dirs.append(msys_prefix / "bin")
    ruby_bindir = ruby_info.get("bindir")
    if ruby_bindir and Path(str(ruby_bindir)).is_dir():
        p = Path(str(ruby_bindir))
        if p not in dll_search_dirs:
            dll_search_dirs.append(p)
    objdump = shutil.which("objdump")
    if not objdump:
        for d in dll_search_dirs:
            cand = d / "objdump.exe"
            if cand.is_file():
                objdump = str(cand)
                break
    if not objdump:
        raise RuntimeError("objdump is required on Windows MSYS2 to collect runtime DLL dependencies")

    dll_re = re.compile(r"DLL Name:\s*(\S+)", re.IGNORECASE)
    scanned: Set[Path] = set()
    queue: List[Path] = [bin_dir / "strmrun.exe"]
    queue.extend(p for p in bin_dir.iterdir() if p.is_file() and p.suffix.lower() == ".dll")
    queue.extend(p for p in db_plugins_dir.iterdir() if p.is_file() and p.suffix.lower() == ".dll")
    for ext in sorted((stage_root / "lib" / "ruby").rglob("*.so")):
        if ext.is_file():
            queue.append(ext)

    while queue:
        cur = queue.pop(0)
        rcur = cur.resolve()
        if rcur in scanned:
            continue
        scanned.add(rcur)
        out = run_checked([objdump, "-p", str(cur)])
        for dll_name in dll_re.findall(out):
            if is_forbidden_lib(dll_name):
                raise RuntimeError(f"Forbidden DLL dependency detected in {cur}: {dll_name}")
            if (bin_dir / dll_name).is_file():
                continue
            for sdir in dll_search_dirs:
                cand = sdir / dll_name
                if cand.is_file():
                    dst = bin_dir / dll_name
                    shutil.copy2(cand, dst)
                    queue.append(dst)
                    break

    return ruby_rel_paths


def write_targz_preserving_links(src_dir: Path, out_tgz: Path, arc_root: str) -> None:
    out_tgz.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_tgz, "w:gz") as tf:
        for item in sorted(src_dir.rglob("*")):
            if item.is_dir() and not item.is_symlink():
                continue
            rel = item.relative_to(src_dir).as_posix()
            tf.add(item, arcname=f"{arc_root}/{rel}", recursive=False)


def write_zip_dir(src_dir: Path, out_zip: Path, arc_root: str) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in sorted(src_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(src_dir).as_posix()
            zf.write(item, f"{arc_root}/{rel}")


def cmd_stage(args: argparse.Namespace) -> int:
    plat = args.platform
    klayout_ver = args.klayout_version
    engine_tag = (args.engine_tag or f"pv-engine-v{klayout_ver}").strip()
    is_win = plat.startswith("windows-")
    is_mac = plat.startswith("macos-")
    is_linux = plat.startswith("linux-")
    if not (is_win or is_mac or is_linux):
        raise RuntimeError(f"Unsupported platform: {plat}")

    ruby_info = query_ruby_info(args.ruby)
    search_dirs = [p.resolve() for p in [args.install_dir, args.build_dir] if p and p.is_dir()]
    if not search_dirs:
        raise RuntimeError("At least one valid --install-dir or --build-dir must be provided")

    with tempfile.TemporaryDirectory(prefix="pa-pv-engine-stage-") as td:
        stage_root = Path(td) / "stage"
        stage_root.mkdir()

        if is_linux:
            _stage_linux(stage_root, search_dirs, ruby_info)
            ruby_rel_paths = _collect_staged_ruby_rel_paths(stage_root)
        elif is_mac:
            _stage_macos(stage_root, search_dirs, ruby_info)
            ruby_rel_paths = _collect_staged_ruby_rel_paths(stage_root)
        else:
            ruby_rel_paths = _stage_windows(
                stage_root,
                search_dirs,
                ruby_info,
                args.msys_prefix.resolve() if args.msys_prefix else None,
            )

        compat_text = PA_STRMRUN_COMPAT_RB.replace("__KLAYOUT_VERSION__", klayout_ver)
        _write_text(stage_root / "pa_strmrun_compat.rb", compat_text)

        if args.klayout_license and args.klayout_license.is_file():
            shutil.copy2(args.klayout_license, stage_root / "LICENSE.klayout-gpl3.txt")

        source_url = args.source_url or f"https://github.com/KLayout/klayout/archive/refs/tags/v{klayout_ver}.tar.gz"
        notices = (
            f"PlainAnalog Headless Physical Verification Engine ({engine_tag})\n"
            "=========================================================================\n\n"
            f"1. KLayout {klayout_ver} headless runtime (strmrun, core libraries, db_plugins)\n"
            "   - License: GNU General Public License v3.0 or later (GPL-3.0-or-later)\n"
            "   - Upstream: https://github.com/KLayout/klayout\n"
            f"   - Unmodified Source: {source_url}\n\n"
            f"2. Ruby {ruby_info['version']} embedded runtime & standard library\n"
            "   - License: 2-clause BSD License / Ruby License\n"
            "   - Upstream: https://www.ruby-lang.org/\n\n"
            "3. Expat XML Parser (libexpat) & zlib\n"
            "   - License: MIT (Expat) / zlib License\n"
        )
        _write_text(stage_root / "THIRD-PARTY-LICENSES.txt", notices)

        meta = {
            "schema": ENGINE_META_SCHEMA,
            "engine_tag": engine_tag,
            "klayout_version": klayout_ver,
            "platform": plat,
            "ruby_version": str(ruby_info["version"]),
            "ruby_platform": str(ruby_info["platform"]),
            "strmrun_rel": "bin/strmrun.exe" if is_win else "bin/strmrun",
            "compat_preload": "pa_strmrun_compat",
            "ruby_lib_paths": ruby_rel_paths,
            "source_url": source_url,
            "source_sha256": args.source_sha256 or "",
            "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _write_text(stage_root / "engine-meta.json", json.dumps(meta, indent=2) + "\n")

        arc_root = f"{engine_tag}-{plat}"
        out_dir = args.out.resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        if is_win:
            out_archive = out_dir / f"{arc_root}.zip"
            write_zip_dir(stage_root, out_archive, arc_root)
        else:
            out_archive = out_dir / f"{arc_root}.tar.gz"
            write_targz_preserving_links(stage_root, out_archive, arc_root)

        result = {
            "ok": True,
            "platform": plat,
            "engine_tag": engine_tag,
            "klayout_version": klayout_ver,
            "ruby_version": str(ruby_info["version"]),
            "archive": str(out_archive),
            "filename": out_archive.name,
            "size": out_archive.stat().st_size,
            "sha256": sha256_file(out_archive),
            "ruby_lib_paths": ruby_rel_paths,
        }
        print(json.dumps(result, indent=2))
    return 0


def _collect_staged_ruby_rel_paths(stage_root: Path) -> List[str]:
    rel_paths: List[str] = []
    for sub in ("lib/ruby/stdlib", "lib/ruby/arch"):
        if (stage_root / sub).is_dir():
            rel_paths.append(sub)
    gems_dir = stage_root / "lib" / "ruby" / "gems"
    if gems_dir.is_dir():
        for child in sorted(gems_dir.iterdir()):
            if child.is_dir():
                rel_paths.append(f"lib/ruby/gems/{child.name}")
    return rel_paths


def _extract_archive_preserving_links(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    lower = archive.name.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(archive, "r") as zf:
            zf.extractall(dest)
    elif lower.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive, "r:*") as tf:
            try:
                tf.extractall(dest, filter="tar")
            except TypeError:
                tf.extractall(dest)
    else:
        raise RuntimeError(f"Unsupported archive format: {archive}")
    children = [p for p in dest.iterdir() if p.is_dir()]
    if len(children) == 1 and (children[0] / "engine-meta.json").is_file():
        return children[0]
    if (dest / "engine-meta.json").is_file():
        return dest
    raise RuntimeError(f"Archive {archive} missing engine-meta.json")


def _build_isolated_strmrun_env(engine_root: Path, meta: Dict[str, object]) -> Dict[str, str]:
    env: Dict[str, str] = {}
    # Keep minimal OS env vars only, deliberately stripping system Ruby & Homebrew from PATH
    for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL"):
        if k in os.environ:
            env[k] = os.environ[k]
    if os.name == "nt":
        env["PATH"] = str(engine_root / "bin") + os.pathsep + r"C:\Windows\System32"
    else:
        env["PATH"] = "/usr/bin:/bin"

    ruby_paths = [str(engine_root)]
    for rel in meta.get("ruby_lib_paths") or []:
        p = engine_root / str(rel)
        if p.is_dir():
            ruby_paths.append(str(p))
    env["RUBYLIB"] = os.pathsep.join(ruby_paths)
    env["RUBYOPT"] = f"--disable-gems -r{meta.get('compat_preload', 'pa_strmrun_compat')}"
    env["PA_VERIFY_KLAYOUT_VERSION"] = str(meta["klayout_version"])
    return env


def cmd_smoke_test(args: argparse.Namespace) -> int:
    archive = args.archive.resolve()
    with tempfile.TemporaryDirectory(prefix="pa-pv-engine-smoke-") as td:
        tmp = Path(td)
        engine_root = _extract_archive_preserving_links(archive, tmp / "unpacked")
        meta = json.loads((engine_root / "engine-meta.json").read_text(encoding="utf-8"))
        strmrun = engine_root / str(meta["strmrun_rel"])
        if not strmrun.is_file():
            raise RuntimeError(f"strmrun binary missing at {strmrun}")
        env = _build_isolated_strmrun_env(engine_root, meta)

        work = tmp / "work"
        work.mkdir()

        # Test 1: Self-contained Ruby stdlib + RBA::Application + GDS generation
        gen_rb = work / "test_stdlib_and_gen.rb"
        gds_path = work / "smoke.gds"
        _write_text(
            gen_rb,
            """
require 'English'
require 'etc'
require 'fileutils'
require 'json'
require 'logger'
require 'pathname'
require 'set'
require 'time'
require 'tmpdir'

app_ver = RBA::Application.instance.version
raise "Missing RBA::Application version" unless app_ver && !app_ver.empty?

# Verify every loaded Ruby stdlib file came from inside the unpacked pv-engine tree
# (Use File.realpath so macOS /var -> /private/var symlinks match cleanly)
engine_root = File.realpath($engine_root).downcase.tr('\\\\', '/')
leaks = $LOADED_FEATURES.select do |f|
  next false unless File.exist?(f)
  nf = File.realpath(f).downcase.tr('\\\\', '/')
  !nf.start_with?(engine_root)
end
unless leaks.empty?
  raise "System Ruby leak detected: #{leaks.inspect}"
end

# Write a minimal GDSII layout with:
# - Layer 1/0 (OD): 1.0um x 2.0um active region (NMOS channel + S/D)
# - Layer 2/0 (PO): 0.2um x 2.6um gate crossing OD
# - Layer 3/0 (CT): contacts on S/D + gate
# - Layer 10/0 (M1): routing + 1 narrow 0.08um bar (intentional DRC width violation)
ly = RBA::Layout.new
ly.dbu = 0.001
top = ly.create_cell("SMOKE_TOP")
od = ly.layer(1, 0)
po = ly.layer(2, 0)
ct = ly.layer(3, 0)
m1 = ly.layer(10, 0)
m1_lbl = ly.layer(10, 5)

# NMOS active + poly gate
top.shapes(od).insert(RBA::Box.new(0, 0, 1200, 1000))
top.shapes(po).insert(RBA::Box.new(500, -300, 700, 1300))
# Contacts & M1 terminals for S, G, D
top.shapes(ct).insert(RBA::Box.new(100, 400, 300, 600))
top.shapes(ct).insert(RBA::Box.new(900, 400, 1100, 600))
top.shapes(ct).insert(RBA::Box.new(520, 1100, 680, 1260))
top.shapes(m1).insert(RBA::Box.new(50, 350, 350, 650))
top.shapes(m1).insert(RBA::Box.new(850, 350, 1150, 650))
top.shapes(m1).insert(RBA::Box.new(470, 1050, 730, 1310))
top.shapes(m1_lbl).insert(RBA::Text.new("S", RBA::Trans.new(200, 500)))
top.shapes(m1_lbl).insert(RBA::Text.new("D", RBA::Trans.new(1000, 500)))
top.shapes(m1_lbl).insert(RBA::Text.new("G", RBA::Trans.new(600, 1180)))
# Intentional M1 narrow bar (80nm < 200nm DRC limit)
top.shapes(m1).insert(RBA::Box.new(3000, 0, 3080, 1000))

ly.write($out_gds)
puts JSON.generate({
  stdlib_ok: true,
  ruby_version: RUBY_VERSION,
  app_version: app_ver,
  loaded_features_count: $LOADED_FEATURES.length,
  gds_written: File.exist?($out_gds)
})
""",
        )
        out1 = run_checked(
            [
                str(strmrun),
                "-v",
                f"engine_root={engine_root}",
                "-v",
                f"out_gds={gds_path}",
                str(gen_rb),
            ],
            env=env,
        )
        info1 = json.loads(out1.strip().splitlines()[-1])
        if not (info1.get("stdlib_ok") and info1.get("gds_written") and gds_path.is_file()):
            raise RuntimeError(f"Smoke test 1 failed: {out1}")

        # Test 2: Real KLayout Ruby DRC (.drc -> XML .lyrdb)
        drc_script = work / "smoke.drc"
        drc_report = work / "smoke.lyrdb"
        _write_text(
            drc_script,
            """
require 'logger'
source($input, $top_cell)
report("PlainAnalog pv-engine DRC smoke", $report)
m1 = input(10, 0)
m1.width(0.2.um).output("M1.W.1", "M1 minimum width 0.2 um")
m1.space(0.2.um).output("M1.S.1", "M1 minimum space 0.2 um")
""",
        )
        run_checked(
            [
                str(strmrun),
                "-v",
                f"input={gds_path}",
                "-v",
                "top_cell=SMOKE_TOP",
                "-v",
                f"report={drc_report}",
                str(drc_script),
            ],
            env=env,
        )
        if not drc_report.is_file():
            raise RuntimeError("DRC smoke test did not produce .lyrdb report")
        root = ET.parse(drc_report).getroot()
        if root.tag != "report-database":
            raise RuntimeError(f"Unexpected .lyrdb root tag: {root.tag}")
        items = root.findall(".//items/item")
        cats = [el.text for el in root.findall(".//items/item/category")]
        if len(items) != 1 or cats != ["'M1.W.1'"] and cats != ["M1.W.1"]:
            raise RuntimeError(f"Unexpected DRC items: count={len(items)}, categories={cats}")

        # Test 3: Real KLayout Ruby LVS (.lvs -> .lvsdb + extracted .cir)
        sch_path = work / "smoke.sp"
        _write_text(
            sch_path,
            ".subckt SMOKE_TOP D G S VSS\n"
            "M1 D G S VSS NMOS W=1u L=0.2u\n"
            ".ends SMOKE_TOP\n",
        )
        lvs_script = work / "smoke.lvs"
        lvs_report = work / "smoke.lvsdb"
        lvs_extracted = work / "smoke_extracted.cir"
        _write_text(
            lvs_script,
            """
source($input, $top_cell)
schematic($schematic)
report_lvs($report)
target_netlist($extracted, write_spice, "Extracted by pv-engine smoke")

od = input(1, 0)
po = input(2, 0)
ct = input(3, 0)
m1 = input(10, 0)
m1_lbl = labels(10, 5)
bulk = extent.sized(1.um)

sd = od - po
gate = od & po

extract_devices(mos4("NMOS"), { "SD" => sd, "G" => gate, "W" => bulk, "tS" => sd, "tD" => sd, "tG" => po, "tW" => bulk })
connect(sd, ct)
connect(po, ct)
connect(ct, m1)
connect(m1, m1_lbl)
connect_global(bulk, "VSS")

netlist
align
ok = compare
raise "LVS smoke compare returned false" unless ok
""",
        )
        run_checked(
            [
                str(strmrun),
                "-v",
                f"input={gds_path}",
                "-v",
                "top_cell=SMOKE_TOP",
                "-v",
                f"schematic={sch_path}",
                "-v",
                f"report={lvs_report}",
                "-v",
                f"extracted={lvs_extracted}",
                str(lvs_script),
            ],
            env=env,
        )
        if not lvs_report.is_file() or not lvs_extracted.is_file():
            raise RuntimeError("LVS smoke test did not produce .lvsdb and extracted .cir")
        lvs_text = lvs_report.read_text(encoding="utf-8", errors="replace")
        if "SMOKE_TOP" not in lvs_text:
            raise RuntimeError("LVS report missing SMOKE_TOP circuit")

        summary = {
            "ok": True,
            "archive": archive.name,
            "platform": meta["platform"],
            "klayout_version": meta["klayout_version"],
            "ruby_version": info1["ruby_version"],
            "stdlib_isolated": True,
            "drc_xml_items": len(items),
            "drc_categories": cats,
            "lvs_matched": True,
            "lvs_extracted_bytes": lvs_extracted.stat().st_size,
        }
        print(json.dumps(summary, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Stage and smoke-test headless KLayout pv-engine archives.")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("stage", help="Stage relocatable pv-engine archive from build/install output")
    ps.add_argument("--platform", required=True, help="Target platform (e.g. linux-x86_64)")
    ps.add_argument("--klayout-version", required=True, help="KLayout version (e.g. 0.30.14)")
    ps.add_argument("--engine-tag", help="Engine release tag override (e.g. pv-engine-v0.30.14-r2; defaults to pv-engine-v<ver>)")
    ps.add_argument("--build-dir", type=Path, help="KLayout qmake build output directory")
    ps.add_argument("--install-dir", type=Path, help="KLayout make install prefix directory")
    ps.add_argument("--ruby", default="ruby", help="Ruby interpreter binary used during build")
    ps.add_argument("--msys-prefix", type=Path, help="MSYS2 prefix on Windows (e.g. C:/msys64/ucrt64)")
    ps.add_argument("--klayout-license", type=Path, help="Path to KLayout LICENSE file")
    ps.add_argument("--source-url", help="Unmodified upstream KLayout source tarball URL")
    ps.add_argument("--source-sha256", help="Unmodified upstream KLayout source tarball SHA-256")
    ps.add_argument("--out", type=Path, required=True, help="Output directory for pv-engine archive")

    pt = sub.add_parser("smoke-test", help="Run isolated stdlib + DRC + LVS smoke test on pv-engine archive")
    pt.add_argument("--archive", type=Path, required=True, help="Path to pv-engine archive (.tar.gz or .zip)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "stage":
        return cmd_stage(args)
    if args.cmd == "smoke-test":
        return cmd_smoke_test(args)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
