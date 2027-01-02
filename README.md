# PlainAnalog Tools

Turnkey, version-locked distribution and one-click bootstrapper for the **PlainAnalog** open, plain-text, AI-native analog & mixed-signal (AMS) IC design workflow.

This repository contains **zero tool source code and zero checked-in binaries**. Git tracks only `manifest.json` (`plain-analog-tools/1`), `compatible.json` (`plain-analog-compatible/1`), JSON schemas, the Python 3.9+ stdlib-only `bootstrap.py` engine, one-click shell wrappers, version-locked agent skills (`skills/plain-analog/SKILL.md` + `skills/index.json`), smoke tests, external interoperability checks (`interop/`), and multi-OS release workflows.

---

## Quick Start (One Command)

Run the installer from either a cloned Lite repo (online SHA-256 download) **or** an extracted Core/Full Offline Bundle (automatically detected — zero extra flags needed):

```bash
# Linux / macOS (auto-detects offline bundle vs. online; defaults to --profile core)
./install.sh
. "$HOME/.plain-analog/env.sh"     # activate immediately in current shell (new shells inherit PATH)
```

```powershell
# Windows PowerShell 5.1+ (auto-detects offline bundle vs. online; defaults to -Profile core)
.\install.ps1
. "$env:USERPROFILE\.plain-analog\env.ps1"   # activate immediately in current PowerShell window
```

Need only a lightweight subset (for example plain-text core + remote EDA scheduler without local engines or open PDKs), or want desktop viewers too?

```bash
# Inspect all toolboxes, profiles, and open PDK packs
python3 bootstrap.py list-toolboxes

# Lightweight remote-only install (plain-core + seancer, zero open PDKs)
./install.sh --toolbox plain-core,remote-eda --pdk none

# Full distribution (adds TOA, RNL & Laylark Desktop Viewers + sky130A, gf180mcuD & ihp_sg13g2)
./install.sh --profile full
```

```powershell
# PowerShell equivalents
.\install.ps1 -Toolbox plain-core,remote-eda -Pdk none
.\install.ps1 -Profile full
```

Verify your installation:

```bash
python3 bootstrap.py doctor --json   # Windows: python bootstrap.py doctor --json
```

> **Opting out of PATH edits or reversing them**: Pass `--no-path` (`-NoPath` on PowerShell) to leave your shell profile / User `Path` untouched. To cleanly revert PATH edits or remove the entire prefix later, run `python3 bootstrap.py env --remove` or `python3 bootstrap.py uninstall`.

Under the hood, both `install.sh` and `install.ps1` delegate directly to [`bootstrap.py`](bootstrap.py) (Python 3.9+ standard library only, zero `pip` dependencies), which AI agents and CI pipelines can invoke directly with `--json`.

---

## Modular Toolboxes & Profiles

`manifest.json` organizes the distribution into **6 atomic toolboxes** (5 standard offline-capable toolboxes + 1 optional online-only Python scientific toolbox) and **2 preset profiles** (plus `minimal` as a compatibility alias for `core`):

| Toolbox | Required | Included Tools | Role |
|---|---|---|---|
| **`plain-core`** | **Yes** (always auto-included) | `toa`, `rnl`, `laylark` | Plain-text circuit object model, schematics, and procedural layouts |
| **`open-sim`** | Optional | `ngspice` | Minimal headless SPICE simulator (XSPICE + OSDI) |
| **`open-pv`** | Optional | `pa-verify` | Local read-only headless DRC, LVS, and 2.5D RC PEX |
| **`remote-eda`** | Optional | `seancer` | Lightweight remote EDA job scheduler CLI |
| **`viewers`** | Optional | `toa-viewer`, `rnl-viewer`, `laylark-viewer` | Optional portable desktop viewers |
| **`toolbox-adc`** | Optional *(online-only, Python >= 3.10)* | `adctoolbox` (`pa-adc-python`) | ADC spectral analysis (ENOB/SNDR/SFDR/THD), INL/DNL, and calibration in `<prefix>/engines/toolbox-adc/venv/` (never bundled in `-core`/`-full`) |

- **`--profile core`** *(default; `--profile minimal` is a compatibility alias)*: installs `plain-core`, `open-sim`, `open-pv`, `remote-eda`, and default `mock180` PDK — 100% headless, zero GUI binaries.
- **`--profile full`**: adds `viewers` plus `sky130A`, `gf180mcuD`, and `ihp_sg13g2` complete open foundry packs (`mock180`, `sky130A`, `gf180mcuD`, `ihp_sg13g2`).
- **`--toolbox <ids>`**: installs only the selected toolboxes (auto-enforcing required `plain-core`). Combine with `--profile <p>` to overlay extra toolboxes (e.g. `--profile core --toolbox viewers` or `--profile core --toolbox toolbox-adc`), or pass `upgrade --toolbox <id>` later to incrementally expand an existing prefix. Tool-bound skills follow your selected tools (`plain-analog` always installs unless `--no-skills`).
- **External `Compatible` Tools (`compatible.json`)**: Verified external ecosystem tools (such as `Analog Canvas` for manual GUI RNL 0.4 schematic editing) are listed separately in [`compatible.json`](compatible.json) and are **never bundled in `-core` or `-full` offline bundles**. Inspect them with `python3 bootstrap.py list-compatible`.

---

## What Is Included

1. **Plain-Text Core Point Tools (All Public MIT Releases Live)**
   - **`toa`** ([`true-openaccess/toa`](https://github.com/true-openaccess/toa) `v0.3.4`, optional `viewer-v0.1.4`) — circuit object model (`ifc`, `ckt`, `tbn`, `tpl`, `lay`, `evd`, `adp`, `lib`, `doc`), sealing, netlist assembly, and evidence ledger.
   - **`rnl`** ([`rich-netlist/rnl`](https://github.com/rich-netlist/rnl) `core-v0.7.2`, optional `viewer-v0.7.3`) — plain-text schematic records embedded inside SPICE/Spectre netlists, including all RNL 0.4 standard symbols out of the box with `plain-analog/pdks v0.6.2`.
   - **`laylark`** ([`layout-lark/laylark`](https://layout-lark.github.io/laylark) `core-v0.2.4`, optional `viewer-v0.2.4`) — plain-text procedural AMS layout generator (`.lyk` -> GDSII) with design-intent assertions.
   - **`seancer`** ([`many-question/seancer`](https://many-question.github.io/seancer/) `client/v0.4.4`) — lightweight (~5.7 MB) remote EDA job scheduler CLI installed across all 5 platforms; remote server use remains optional for local open-only flows.
2. **Minimal Core Open Execution Engines** (stripped of GUI/manual/example bloat; see `THIRD-PARTY-LICENSES.txt`)
   - **`ngspice` (`47`)** — minimal headless SPICE simulator (`ngspice` + `spinit` + XSPICE `*.cm` code models + OSDI `*.osdi` compact models across all 5 OSes, including `psp103`, `psp103_nqs`, `r3_cmc`, and `mosvar` under `<prefix>/lib/ngspice/` with `NGSPICE_OSDI_DIR` auto-exported).
   - **`pa-verify` (Headless Physical Verification CLI, runtime `0.30.14`)** — unified cross-platform read-only physical verification CLI (`pa-verify drc|lvs|pex|self-test|version`) encapsulating pinned PyPI `klayout.db`/`klayout.pex` wheels (for Python-deck PDKs `mock180`–`mock28` and declarative 2.5D RC parasitic extraction) plus an auto-tracked Qt-less headless `pv-engine` (`strmrun` + bundled Ruby, `GPL-3.0-or-later`) for open foundry Ruby DRC/LVS decks (`sky130A`, `gf180mcuD`, `ihp_sg13g2`, etc.), while remaining cleanly swappable with external verifiers.
3. **Version-Locked AI Agent Skills** (`skills/`)
   - Ships the master [`plain-analog`](skills/plain-analog/SKILL.md) workflow skill plus verified upstream **`toa`** (`v0.3.4`), **`rnl`** (`core-v0.7.2`), **`laylark`** (`core-v0.2.4`), and **`seancer-client`** (`client/v0.4.4`, indexed as `seancer`) skills — installed automatically alongside their matching toolboxes with zero overrides.
   - Automatically installs skills into `<prefix>/skills/<name>/` and safely syncs into already-existing coding agent harnesses (`~/.codex/skills`, `~/.claude/skills`, `~/.agents/skills`) by default without overwriting unrelated user skills. Passing `--skills-dir <dir>` without `--skills-target` syncs only to `<dir>` (pass `--skills-target auto` as well to sync both).
4. **Open PDK Packs ([`plain-analog/pdks`](https://github.com/plain-analog/pdks) `v0.6.2`)**
   - Default synthetic reference PDK: **`mock180`** (1P4M, 180 nm, 1.8 V, MIT via `ted-team/openpdk` BSIM4.8.1 5-corner + Spectre MC and `ted-team/openstd` 82 native BWP12T standard cells with 3-corner Liberty & 21 portable aliases), installed automatically in `core`.
   - All **9 complete open PDKs** (`mock180`, `mock130`, `mock90`, `mock65`, `mock40`, `mock28`, MIT with BSIM4.8.1 5-corner + Spectre MC, 82 native BWP12T cells, and shared-diffusion multi-finger `mf` MOSFET support; plus 3 open foundry complete packs **`sky130A`**, **`gf180mcuD`**, and **`ihp_sg13g2`**, Apache-2.0 with pre-bundled verified SPICE models) ship standard RNL 0.4 device and powered-logic symbols with automatic 3-terminal MOS symbol selection when bulk ties to supply/ground (working out of the box with `rnl 0.7.2` / `rnl-viewer 0.7.3`) and are pre-bundled inside every Core and Full Offline Bundle for 100% air-gapped offline installation via `--profile core`, `--profile full`, `--pdk <ids>`, `--pdk all`, or `--pdk none`.

---

## Release Bundle Tiers

| Edition / Tier | Artifact | How to Install |
|---|---|---|
| **Lite Edition** | This Git repo or `plainanalog-tools-<ver>-lite.zip` | Run `./install.sh` or `.\install.ps1` — downloads only your selected toolboxes online and verifies SHA-256 digests. |
| **Core Offline Bundle** | `plainanalog-tools-<ver>-<platform>-core.{zip,tar.gz}` (GitHub Releases) | Headless air-gapped bundle containing `plain-core`, `open-sim` (+ 4 OSDI compact model plugins), `open-pv`, `remote-eda`, all 5 skills, and all 9 complete open PDKs (`mock180`–`mock28`, `sky130A`, `gf180mcuD`, `ihp_sg13g2`) with **zero desktop viewers** (dramatically smaller than `-full`). Extract and run `./install.sh` or `.\install.ps1`. |
| **Full Offline Bundle** | `plainanalog-tools-<ver>-<platform>-full.{zip,tar.gz}` (GitHub Releases) | Everything in Core Offline **plus** platform desktop viewers (`toa-viewer`, `rnl-viewer`, `laylark-viewer`, installed when `--profile full` or `--toolbox viewers` is requested). Omitted on `linux-aarch64` while upstream desktop viewers are unavailable. |

### Selecting Toolboxes, Extra Open PDKs, or Custom Local Overrides

All 4 core tools (`toa`, `rnl`, `laylark`, `seancer`), both minimal engines (`ngspice` + OSDI plugins, `pa-verify`), all 5 skills, and the default `mock180` PDK install out of the box with zero overrides. You can pick exact toolboxes or open PDKs (online or 100% offline from a Core/Full Offline Bundle) or mount a local checkout:

```bash
# Lightweight remote-server-only setup (plain-core + seancer, zero open PDKs)
python3 bootstrap.py install --toolbox plain-core,remote-eda --pdk none

# Headless core + desktop viewers while keeping mock180 only
python3 bootstrap.py install --profile core --toolbox viewers

# Install mock180 + sky130A + gf180mcuD + ihp_sg13g2 complete packs (or use --profile full)
python3 bootstrap.py install --pdk mock180,sky130A,gf180mcuD,ihp_sg13g2

# Install all 9 complete open PDKs (online or offline from a Core/Full Offline Bundle)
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

- `python3 bootstrap.py list-toolboxes [--platform TARGET] [--json]` — inspect all atomic toolboxes, preset profiles (`core`, `full`, `minimal` alias), platform download estimates, and open PDK packs.
- `python3 bootstrap.py list-compatible [--json]` — inspect verified external compatible tools (`compatible.json`, External · Not bundled in core/full).
- `python3 bootstrap.py verify-manifest [--check-urls] [--json]` — validate `manifest.json` (`toolboxes`, `profiles`, artifacts), `compatible.json`, and `skills/index.json` SHA-256 digests.
- `python3 bootstrap.py install [--mode auto|online|offline] [--bundle PATH] [--profile core|full|minimal] [--toolbox IDS|all] [--pdk IDS|all|none] [--no-path] [--no-skills] [--skills-target auto|none|codex|claude|agents|project] [--skills-dir DIR] [--dry-run] [--quiet] [--json]` — full or modular turnkey install (`--profile core` by default when `--toolbox` is omitted; `--profile minimal` is a compatibility alias).
- `python3 bootstrap.py check-updates [--prefix DIR] [--repo OWNER/REPO] [--ref REF] [--remote-manifest PATH_OR_URL] [--all] [--json]` — read-only update check comparing installed tools, `pa-verify` `pv-engine`, `ngspice` OSDI plugins, PDKs, and skills against the latest manifest (`plain-analog-updates/1`).
- `python3 bootstrap.py upgrade [--prefix DIR] [--latest] [--repo OWNER/REPO] [--ref REF] [--profile core|full|minimal] [--toolbox IDS|all] [--pdk IDS|all|none] [--bundle PATH] [--no-path] [--skills-target ...] [--skills-dir DIR] [--dry-run] [--quiet] [--json]` — in-place upgrade reusing `<prefix>/.cache` (SHA-256 verified), preserving the prior profile/toolboxes from `<prefix>/installed.json` (or incrementally adding `--toolbox`), cleanly replacing upgraded viewers and PDKs, and refreshing previously recorded managed targets in `<prefix>/skills/deployed.json`. Pass `--latest` (online mode only) to fetch the newest `manifest.json` and `skills/index.json` directly without running `git pull` first.
- `python3 bootstrap.py install-skills [--skills-target ...] [--skills-dir DIR] [--local-skill NAME=PATH] [--json]` — install/verify skills and sync to coding-agent harnesses.
- `python3 bootstrap.py doctor [--prefix DIR] [--strict] [--ignore-skills] [--json]` — verify tools, engines, skills, and PDKs (`plain-analog-doctor/1`; marks unselected optional toolboxes, their tool-bound skills, and unselected PDKs as `"skipped"` cleanly even under `--strict`).
- `python3 bootstrap.py env [--prefix DIR] [--remove] [--shell-profile PATH] [--json]` — apply or cleanly revert PATH / shell profile configuration.
- `python3 bootstrap.py uninstall [--prefix DIR] [--keep-path] [--dry-run] [--json]` — cleanly remove prefix, managed deployed skills, and PATH entries.
- `python3 bootstrap.py render-compat [--check]` — regenerate (or verify) `COMPATIBILITY.md` from `manifest.json`.
- `python3 bootstrap.py bundle --platform <target> [--tier core|full|both] --out <dir>` — build Lite Edition and self-installing Core (`-core`) and/or Full (`-full`) Offline Bundles + `SHA256SUMS`.
- `python3 scripts/sync_upstream.py [--check | --apply | --prune-rolling] [--json]` — audit/sync pinned upstream releases into `manifest.json`, `skills/index.json`, and `COMPATIBILITY.md`, or prune old dated rolling releases.

## Upgrading In Place

Check whether newer pinned tools, engines, skills, or open PDKs are available without modifying disk, then upgrade in place (or incrementally add another toolbox such as `viewers` or `open-sim` + `open-pv`):

```bash
# Read-only update check against the latest manifest on plain-analog/tools (use --all to also see uninstalled entries)
python3 bootstrap.py check-updates
python3 bootstrap.py check-updates --json

# One-command online rolling upgrade (fetches the latest manifest.json + skills/index.json directly; online mode only)
python3 bootstrap.py upgrade --latest --json

# Or pull a local tools checkout and upgrade against its local manifest
git -C /path/to/plain-analog-tools pull --ff-only
python3 /path/to/plain-analog-tools/bootstrap.py upgrade --json

# Incrementally add desktop viewers to an existing prefix
python3 /path/to/plain-analog-tools/bootstrap.py upgrade --toolbox viewers --json

# Offline / air-gapped upgrade: download the latest Core (-core) or Full (-full) Offline Bundle from GitHub Releases
python3 bootstrap.py upgrade --bundle /path/to/plainanalog-tools-<ver>-<platform>-core.tar.gz --json
```

- **Fail-Closed Offline Safety**: `upgrade --latest` is strictly online-only and refuses `--mode offline`, `--bundle`, or implicit execution inside an extracted offline bundle directory. Air-gapped users should continue upgrading from a newer `-core` or `-full` offline bundle archive.

- **SHA-256 Cache Reuse**: Unchanged archives already present in `<prefix>/.cache` are verified by filename + SHA-256 and reused without re-downloading.
- **Profile, Toolbox & Skill Target Preservation**: Reads `<prefix>/installed.json` to preserve your prior `profile`, `toolboxes`, and `--pdk none` choice (mapping legacy `minimal` seamlessly to `core`), incrementally appends `--toolbox` when passed without `--profile`, and reads `<prefix>/skills/deployed.json` to refresh only previously recorded managed skill target directories (skipping deleted or unmanaged directories without creating new targets).
- **Clean In-Place Replacement**: Upgraded viewers (`engines/<viewer>/`) and PDKs (`pdks/<id>/`) are staged and swapped cleanly so stale versioned executables or deleted files from older releases never linger, while failed downloads/extractions leave the prior installation intact.

## Rolling Auto-Releases & Cryptographic Verification

`.github/workflows/build-pv-engine.yml` tracks upstream `KLayout/klayout` stable releases daily (`01:00 UTC`), building, smoke-testing, signing, and publishing `pv-engine-vX.Y.Z` across all 5 OS platforms only when a new upstream KLayout version appears. `.github/workflows/rolling-release.yml` audits all tracked upstream releases daily (`03:00 UTC`) and only promotes `pa-verify` once both PyPI `klayout==X.Y.Z` wheels and all 5 OS `pv-engine-vX.Y.Z` assets are verified. When no upstream version has changed, all build and release jobs are skipped. When a new stable upstream release is detected and passes completeness and checksum checks, CI stages updated manifests while keeping the base SemVer unchanged (e.g., `0.1.0`), builds and smoke-tests all 5 OS Core (`-core`) and Full (`-full`) Offline Bundles **before** committing to `main`, then atomically commits, publishes a dated rolling release (`v<base>-YYYYMMDD`, or `v<base>-YYYYMMDD.2` for same-day rebuilds) marked as `--latest`, signs it, and prunes older dated rolling releases to keep only the **latest 3 rolling releases** (milestone releases such as `v0.1.0` and `v0.2.0` and `pv-engine-v*` engine releases are kept permanently).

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
gh attestation verify plainanalog-tools-<ver>-<platform>-core.tar.gz --repo plain-analog/tools
```

## Documentation

- [INSTALL_FOR_AGENTS.md](INSTALL_FOR_AGENTS.md) — zero-human-touch bootstrap playbook for AI coding agents.
- [COMPATIBILITY.md](COMPATIBILITY.md) — auto-generated version, license, and platform compatibility matrix.
- [skills/README.md](skills/README.md) & [skills/plain-analog/SKILL.md](skills/plain-analog/SKILL.md) — master workflow skill and version-locked skill index.
- [_tests/README.md](_tests/README.md) — smoke test suite and verification guide.
- [THIRD-PARTY-LICENSES.txt](THIRD-PARTY-LICENSES.txt) — upstream licenses and minimal-engine bundling notices.

## License

`plain-analog/tools` is MIT-licensed ([LICENSE](LICENSE)). Aggregated upstream tools and execution engines remain under their own licenses (see [THIRD-PARTY-LICENSES.txt](THIRD-PARTY-LICENSES.txt)).
