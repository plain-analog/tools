# PlainAnalog Tools

Turnkey, version-locked distribution and one-click bootstrapper for the **PlainAnalog** open, plain-text, AI-native analog & mixed-signal (AMS) IC design workflow.

This repository contains **zero tool source code and zero checked-in binaries**. Git tracks only `manifest.json` (`plain-analog-tools/1`), JSON schemas, the Python 3.9+ stdlib-only `bootstrap.py` engine, one-click shell wrappers, version-locked agent skills (`skills/plain-analog/SKILL.md` + `skills/index.json`), smoke tests, and multi-OS release workflows.

---

## Quick Start (One Command)

Run the installer from either a cloned Lite repo (online SHA-256 download) **or** an extracted Full Offline Bundle (automatically detected — zero extra flags needed):

```bash
# Linux / macOS (auto-detects offline bundle vs. online; installs tools + engines + skills + PATH)
./install.sh
. "$HOME/.plain-analog/env.sh"     # activate immediately in current shell (new shells inherit PATH)
```

```powershell
# Windows PowerShell 5.1+ (auto-detects offline bundle vs. online; configures User PATH by default)
.\install.ps1
. "$env:USERPROFILE\.plain-analog\env.ps1"   # activate immediately in current PowerShell window
```

Verify your installation:

```bash
python3 bootstrap.py doctor --json   # Windows: python bootstrap.py doctor --json
```

> **Opting out of PATH edits or reversing them**: Pass `--no-path` (`-NoPath` on PowerShell) to leave your shell profile / User `Path` untouched. To cleanly revert PATH edits or remove the entire prefix later, run `python3 bootstrap.py env --remove` or `python3 bootstrap.py uninstall`.

Under the hood, both `install.sh` and `install.ps1` delegate directly to [`bootstrap.py`](bootstrap.py) (Python 3.9+ standard library only, zero `pip` dependencies), which AI agents and CI pipelines can invoke directly with `--json`.

---

## What Is Included

1. **Plain-Text Core Point Tools (All Public MIT Releases Live)**
   - **`toa`** ([`true-openaccess/toa`](https://github.com/true-openaccess/toa) `v0.3.3`, optional `viewer-v0.1.2`) — circuit object model (`ifc`, `ckt`, `tbn`, `tpl`, `lay`, `evd`, `adp`, `lib`, `doc`), sealing, netlist assembly, and evidence ledger.
   - **`rnl`** ([`rich-netlist/rnl`](https://github.com/rich-netlist/rnl) `core-v0.7.0`, optional `viewer-v0.7.1`) — plain-text schematic records embedded inside SPICE/Spectre netlists.
   - **`laylark`** ([`layout-lark/laylark`](https://layout-lark.github.io/laylark) `core-v0.2.2`, optional `viewer-v0.2.2`) — plain-text procedural AMS layout generator (`.lyk` -> GDSII) with design-intent assertions.
   - **`seancer`** ([`many-question/seancer`](https://many-question.github.io/seancer/) `client/v0.4.1`) — lightweight (~5.7 MB) remote EDA job scheduler CLI installed across all 5 platforms; remote server use remains optional for local open-only flows.
2. **Minimal Core Open Execution Engines** (stripped of GUI/manual/example bloat; see `THIRD-PARTY-LICENSES.txt`)
   - **`ngspice` (`47`)** — minimal headless SPICE simulator (`ngspice` + `spinit` + XSPICE `*.cm` code models + OSDI `*.osdi` compact models, ~19 MiB uncompressed on Windows).
   - **`pa-verify` (Headless Physical Verification CLI, runtime `0.30.14`)** — unified cross-platform read-only physical verification CLI (`pa-verify drc|lvs|pex|self-test|version`) encapsulating pinned PyPI `klayout.db`/`klayout.pex` wheels (for Python-deck PDKs `mock180`–`mock28` and declarative 2.5D RC parasitic extraction) plus an auto-tracked Qt-less headless `pv-engine` (`strmrun` + bundled Ruby, `GPL-3.0-or-later`) for open foundry Ruby DRC/LVS decks (`sky130A`, `gf180mcuD`, etc.), while remaining cleanly swappable with external verifiers.
3. **Version-Locked AI Agent Skills** (`skills/`)
   - Ships the master [`plain-analog`](skills/plain-analog/SKILL.md) workflow skill plus verified upstream **`toa`** (`v0.3.3`), **`rnl`** (`core-v0.7.0`), **`laylark`** (`core-v0.2.2`), and **`seancer-client`** (`client/v0.4.1`, indexed as `seancer`) skills — all 5 install online automatically with zero overrides.
   - Automatically installs skills into `<prefix>/skills/<name>/` and safely syncs into already-existing coding agent harnesses (`~/.codex/skills`, `~/.claude/skills`, `~/.agents/skills`) by default without overwriting unrelated user skills. Passing `--skills-dir <dir>` without `--skills-target` syncs only to `<dir>` (pass `--skills-target auto` as well to sync both).
4. **Open PDK Packs ([`plain-analog/pdks`](https://github.com/plain-analog/pdks) `v0.2.2`)**
   - Default synthetic reference PDK: **`mock180`** (1P4M, 180 nm, 1.8 V, MIT via `ted-team/openpdk`), installed automatically in `minimal`.
   - All **8 complete open PDKs** (`mock180`, `mock130`, `mock90`, `mock65`, `mock40`, `mock28`, MIT; plus `sky130A` and `gf180mcuD`, Apache-2.0 with pre-bundled verified SPICE models) are pre-bundled inside every Full Offline Bundle for 100% air-gapped offline installation via `--profile minimal`, `--profile full`, `--pdk <ids>`, or `--pdk all`.

---

## Dual Editions

| Edition | Artifact | How to Install |
|---|---|---|
| **Lite Edition** | This Git repo or `plainanalog-tools-<ver>-lite.zip` | Run `./install.sh` or `.\install.ps1` — downloads pinned upstream archives and verifies SHA-256 digests. |
| **Full Offline Bundles** | `plainanalog-tools-<ver>-<platform>.{zip,tar.gz}` (GitHub Releases) | Extract archive and run `./install.sh` or `.\install.ps1` directly inside the extracted folder — auto-detects the local bundle, verifies `BUNDLE-SHA256SUMS`, and ships all 8 complete open PDKs (`mock180`–`mock28`, `sky130A`, `gf180mcuD` with verified SPICE models) plus optional TOA, RNL & Laylark Desktop Viewers (installed when `--profile full` is selected) for 100% air-gapped offline installation. |

### Selecting Extra Open PDKs or Custom Local Overrides

All 4 core tools (`toa`, `rnl`, `laylark`, `seancer`), both minimal engines (`ngspice`, `pa-verify`), all 5 skills, and the default `mock180` PDK install out of the box with zero overrides. You can select extra open PDKs (online or 100% offline from a Full Offline Bundle) or mount a local checkout:

```bash
# Install mock180 + sky130A + gf180mcuD complete packs (or use --profile full)
python3 bootstrap.py install --pdk mock180,sky130A,gf180mcuD

# Install all 8 complete open PDKs (online or offline from a Full Offline Bundle)
python3 bootstrap.py install --pdk all

# Mount a custom local PDK directory during development
python3 bootstrap.py install --local-pdk custom=/path/to/local/pdk
```

---

## Unified Prefix Layout

Default prefix is `~/.plain-analog` (override via `PLAIN_ANALOG_HOME` or `--prefix DIR`):

```text
<prefix>/
  env.sh / env.ps1       # Immediate current-shell activation scripts
  bin/                   # toa, toa-*, rnl, laylark, seancer, ngspice, pa-verify
  lib/ngspice/           # XSPICE *.cm code models & OSDI *.osdi compact models
  share/ngspice/scripts/ # spinit, ciderinit, devload, setplot, spectrum
  engines/pv-runtime/    # Encapsulated read-only pa-verify CLI, Python site-packages/, and headless pv-engine (strmrun + Ruby)
  engines/<viewer>/      # Optional desktop viewers (toa-viewer, rnl-viewer, laylark-viewer; installed only with --profile full)
  pdks/                  # Installed plain-analog-pdk/1 packs (mock180 by default)
  skills/                # Installed SKILL.md dirs (plain-analog, toa, rnl, laylark, seancer-client) + index.json
  installed.json         # Provenance ledger (versions, sources, SHA-256 digests, PATH status)
```

## CLI Reference (`bootstrap.py`)

- `python3 bootstrap.py verify-manifest [--check-urls] [--json]` — validate `manifest.json` and `skills/index.json` SHA-256 digests.
- `python3 bootstrap.py install [--mode auto|online|offline] [--bundle PATH] [--profile minimal|full] [--no-path] [--no-skills] [--skills-target auto|none|codex|claude|agents|project] [--skills-dir DIR] [--dry-run] [--quiet] [--json]` — full turnkey install.
- `python3 bootstrap.py upgrade [--prefix DIR] [--profile minimal|full] [--bundle PATH] [--no-path] [--skills-target ...] [--skills-dir DIR] [--dry-run] [--quiet] [--json]` — in-place upgrade reusing `<prefix>/.cache` (SHA-256 verified), preserving the prior profile from `<prefix>/installed.json`, cleanly replacing upgraded viewers and PDKs, and refreshing previously recorded managed targets in `<prefix>/skills/deployed.json`.
- `python3 bootstrap.py install-skills [--skills-target ...] [--skills-dir DIR] [--local-skill NAME=PATH] [--json]` — install/verify skills and sync to coding-agent harnesses.
- `python3 bootstrap.py doctor [--prefix DIR] [--strict] [--ignore-skills] [--json]` — verify tools, engines, skills, and PDKs (`plain-analog-doctor/1`; automatically marks skills `"skipped"` when the prefix was installed with `--no-skills`, unless `--strict` is set without `--ignore-skills`).
- `python3 bootstrap.py env [--prefix DIR] [--remove] [--shell-profile PATH] [--json]` — apply or cleanly revert PATH / shell profile configuration.
- `python3 bootstrap.py uninstall [--prefix DIR] [--keep-path] [--dry-run] [--json]` — cleanly remove prefix, managed deployed skills, and PATH entries.
- `python3 bootstrap.py render-compat [--check]` — regenerate (or verify) `COMPATIBILITY.md` from `manifest.json`.
- `python3 bootstrap.py bundle --platform <target> --out <dir>` — build Lite Edition and self-installing Full Offline Bundle + `SHA256SUMS`.
- `python3 scripts/sync_upstream.py [--check | --apply | --prune-rolling] [--json]` — audit/sync pinned upstream releases into `manifest.json`, `skills/index.json`, and `COMPATIBILITY.md`, or prune old dated rolling releases.

## Upgrading In Place

To pick up newer pinned tool, engine, skill, or PDK releases without reinstalling from scratch, use `bootstrap.py upgrade`:

```bash
# Online rolling upgrade from a cloned tools repo
git -C /path/to/plain-analog-tools pull --ff-only
python3 /path/to/plain-analog-tools/bootstrap.py upgrade --json

# Offline upgrade from a newer Full Offline Bundle archive or extracted folder
python3 bootstrap.py upgrade --bundle /path/to/plainanalog-tools-<ver>-<platform>.tar.gz --json
```

- **SHA-256 Cache Reuse**: Unchanged archives already present in `<prefix>/.cache` are verified by filename + SHA-256 and reused without re-downloading.
- **Profile & Skill Target Preservation**: Reads `<prefix>/installed.json` to preserve your prior `--profile` (`minimal` or `full`, defaulting to `minimal`) and reads `<prefix>/skills/deployed.json` to refresh only previously recorded managed skill target directories (skipping deleted or unmanaged directories without creating new targets).
- **Clean In-Place Replacement**: Upgraded viewers (`engines/<viewer>/`) and PDKs (`pdks/<id>/`) are staged and swapped cleanly so stale versioned executables or deleted files from older releases never linger, while failed downloads/extractions leave the prior installation intact.

## Rolling Auto-Releases & Cryptographic Verification

`.github/workflows/build-pv-engine.yml` tracks upstream `KLayout/klayout` stable releases daily (`01:00 UTC`), building, smoke-testing, signing, and publishing `pv-engine-vX.Y.Z` across all 5 OS platforms only when a new upstream KLayout version appears. `.github/workflows/rolling-release.yml` audits all tracked upstream releases daily (`03:00 UTC`) and only promotes `pa-verify` once both PyPI `klayout==X.Y.Z` wheels and all 5 OS `pv-engine-vX.Y.Z` assets are verified. When no upstream version has changed, all build and release jobs are skipped. When a new stable upstream release is detected and passes completeness and checksum checks, CI stages updated manifests while keeping the base SemVer unchanged (e.g., `0.1.0`), builds and smoke-tests all 5 OS Full Offline Bundles **before** committing to `main`, then atomically commits, publishes a dated rolling release (`v<base>-YYYYMMDD`, or `v<base>-YYYYMMDD.2` for same-day rebuilds) marked as `--latest`, signs it, and prunes older dated rolling releases to keep only the **latest 3 rolling releases** (milestone releases such as `v0.1.0` and `v0.2.0` and `pv-engine-v*` engine releases are kept permanently).

Every release (`v0.1.0-YYYYMMDD` rolling builds and manual `vX.Y.Z` milestone releases) publishes `SHA256SUMS`, a keyless Sigstore Cosign bundle (`SHA256SUMS.sigstore.json`), and GitHub SLSA Build Provenance Attestations:

```bash
# 1. Verify archive SHA-256 checksum
sha256sum -c --ignore-missing SHA256SUMS

# 2. Verify keyless Sigstore Cosign signature on SHA256SUMS
cosign verify-blob \
  --bundle SHA256SUMS.sigstore.json \
  --certificate-identity-regexp '^https://github\.com/plain-analog/tools/\.github/workflows/(release-bundle|rolling-release)\.yml@' \
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' \
  SHA256SUMS

# 3. Verify GitHub SLSA Build Provenance Attestation
gh attestation verify plainanalog-tools-<ver>-<platform>.tar.gz --repo plain-analog/tools
```

## Documentation

- [INSTALL_FOR_AGENTS.md](INSTALL_FOR_AGENTS.md) — zero-human-touch bootstrap playbook for AI coding agents.
- [COMPATIBILITY.md](COMPATIBILITY.md) — auto-generated version, license, and platform compatibility matrix.
- [skills/README.md](skills/README.md) & [skills/plain-analog/SKILL.md](skills/plain-analog/SKILL.md) — master workflow skill and version-locked skill index.
- [_tests/README.md](_tests/README.md) — smoke test suite and verification guide.
- [THIRD-PARTY-LICENSES.txt](THIRD-PARTY-LICENSES.txt) — upstream licenses and minimal-engine bundling notices.

## License

`plain-analog/tools` is MIT-licensed ([LICENSE](LICENSE)). Aggregated upstream tools and execution engines remain under their own licenses (see [THIRD-PARTY-LICENSES.txt](THIRD-PARTY-LICENSES.txt)).
