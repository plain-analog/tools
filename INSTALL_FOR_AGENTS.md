# Install Guide for AI Agents (`plain-analog/tools`)

Zero-human-touch, deterministic bootstrap playbook for AI coding agents setting up the PlainAnalog open analog toolchain.

## Hard Guarantees

- **Zero pip dependencies**: `bootstrap.py` uses Python 3.9+ standard library only.
- **Mandatory SHA-256 verification**: Every downloaded upstream tool archive, engine wheel, and skill archive (as well as every file in an offline bundle via `BUNDLE-SHA256SUMS`) is SHA-256 verified before extraction.
- **Machine-readable output**: Pass `--json` to `list-toolboxes`, `verify-manifest`, `install`, `upgrade`, `install-skills`, `doctor`, `env`, and `uninstall` to receive clean JSON on `stdout`.
- **Self-detecting offline bundles**: Default `--mode auto` automatically installs offline when invoked inside an extracted Core (`-core`) or Full (`-full`) Offline Bundle directory, or online when invoked from a Lite/Git checkout. Requesting `--profile full` or `--toolbox viewers` against a viewer-less `-core` offline bundle fails loudly with a non-zero exit code instead of half-installing.
- **Modular toolboxes & zero GUI required by default**: Default `--profile core` (`--profile minimal` is a compatibility alias) runs 100% headlessly (`plain-core`, `open-sim` + 4 OSDI compact model plugins, `open-pv`, `remote-eda`, `mock180`). Select custom atomic toolboxes with `--toolbox` (always auto-enforcing required `plain-core`) or pass `--profile full` to add TOA Viewer, RNL Viewer, and Laylark Viewer under `<prefix>/engines/<viewer>/` alongside `sky130A`, `gf180mcuD`, and `ihp_sg13g2`.

---

## Step 1: Verify Manifest & Inspect Toolboxes

```bash
python3 bootstrap.py verify-manifest --json
python3 bootstrap.py list-toolboxes --json
```

Require `"ok": true` from `verify-manifest` before continuing. `list-toolboxes --json` emits `plain-analog-toolboxes/1` listing all 5 toolboxes (`plain-core`, `open-sim`, `open-pv`, `remote-eda`, `viewers`), profiles (`core`, `full`, `minimal`), download estimates, and all 9 open PDKs.

---

## Step 2: Install Tools, Engines, PDKs & Verified Skills

Choose a target prefix outside any Git working tree (default `~/.plain-analog`, or set `PLAIN_ANALOG_HOME` / pass `--prefix DIR`).

### Option A — Standard One-Command Auto Install (Online Lite or Extracted Offline Bundle)

```bash
python3 bootstrap.py install \
  --profile core \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json
```

If running in a sandboxed/ephemeral CI container where you should not modify user shell profiles or Windows Registry `Path`, append `--no-path`.

### Option B — Modular Toolboxes, Extra Open PDKs, or Custom Local Overrides

Install only the toolboxes you need (required `plain-core` is automatically included; `--pdk none` skips open PDKs), overlay viewers onto `core`, or select extra open PDKs / local overrides (`--local-pdk`, `--local-bin`, `--local-skill`):

```bash
# Minimal remote-EDA setup (plain-core + seancer, zero local engines, zero open PDKs)
python3 bootstrap.py install \
  --toolbox plain-core,remote-eda \
  --pdk none \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json

# Core headless flow + desktop viewers (keeps mock180 only)
python3 bootstrap.py install \
  --profile core \
  --toolbox viewers \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json

# Core profile + extra open foundry PDKs
python3 bootstrap.py install \
  --profile core \
  --pdk mock180,sky130A,gf180mcuD,ihp_sg13g2 \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json
```

### Option C — Explicit Offline Bundle Archive (`-core` or `-full`)

Download a platform bundle from [GitHub Releases](https://github.com/plain-analog/tools/releases) (`-core` for headless installs, or `-full` when desktop viewers are required; milestone `vX.Y.Z` or latest dated rolling build `vX.Y.Z-YYYYMMDD`) and verify its digest (`sha256sum -c --ignore-missing SHA256SUMS`), optional Sigstore Cosign bundle (`cosign verify-blob --bundle SHA256SUMS.sigstore.json ...`), or GitHub SLSA provenance (`gh attestation verify <archive> --repo plain-analog/tools`) before installing:

```bash
python3 bootstrap.py install \
  --mode offline \
  --bundle /path/to/plainanalog-tools-<ver>-<platform>-core.tar.gz \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json
```

### Dry Run (Zero Writes / Zero Downloads)

```bash
python3 bootstrap.py install --profile core --dry-run --json
```

---

## Step 3: Sync Skills to Your Agent Harness (Optional Standalone Step)

`install` already installs all 5 verified skills into `<prefix>/skills/<install_name>/` (`plain-analog`, `toa`, `rnl`, `laylark`, `seancer-client` — where `skills.seancer` deploys as `seancer-client` to match its `SKILL.md` frontmatter `name:`) and syncs according to `--skills-target`. To deploy or refresh skills into specific agent directories later:

```bash
# Auto-sync ONLY into existing agent harness folders (~/.codex, ~/.claude, ~/.agents, ./.agents)
python3 bootstrap.py install-skills --skills-target auto --json

# Explicit targets (codex, claude, agents, project) or custom directory
python3 bootstrap.py install-skills --skills-target codex --skills-target claude --json
# Passing --skills-dir alone writes ONLY to that custom directory (no implicit 'auto' sync);
# combine with --skills-target auto to sync both.
python3 bootstrap.py install-skills --skills-dir /path/to/agent/skills --json
```

Managed skill copies carry `.plain-analog-skill.json` (`"managed_by": "plain-analog-tools"`). `bootstrap.py` upgrades managed skills idempotently, automatically migrates any stale managed legacy `seancer/` directory to `seancer-client/`, and refuses to overwrite any unrelated pre-existing user skill directory.

### Cross-Host Private PDK Root Convention

When working with private or external PDK packs across multiple hosts, never hardcode machine-specific filesystem paths into `project.yaml` or Git. Store external read-only PDK packs under the conventional out-of-tree root:

- Primary environment variable: **`PLAIN_ANALOG_PRIVATE_PDK_HOME/<pdk_id>`**
- Default fallback when unset: **`~/.plain-analog-private/pdks/<pdk_id>`**

Projects can then keep `project.yaml` portable across laptops, workstations, and remote servers while resolving `<pdk_id>` locally (or mounting it explicitly with `--local-pdk <pdk_id>=<path>`).

---

## Step 4: Activate `PATH` in the Current Shell

`install` configures persistent `PATH` + `PLAIN_ANALOG_HOME` by default (unless `--no-path` was passed) AND writes immediate activation scripts inside `<prefix>/`:

- **POSIX shell**:
  ```bash
  . "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}/env.sh"
  ```
- **Windows PowerShell**:
  ```powershell
  . "$env:USERPROFILE\.plain-analog\env.ps1"
  ```

---

## Step 5: Verify Environment Health (`doctor --json`)

```bash
python3 bootstrap.py doctor --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" --json
```

Response conforms to `schemas/doctor-v1.schema.json` (`"schema": "plain-analog-doctor/1"`). Confirm:
1. `"ok": true` (top-level `profile` and `toolboxes` report the installed modular configuration; unselected optional toolboxes, their tool-bound skills, and unselected PDKs report `"status": "skipped"` cleanly even under `--strict`).
2. `tools.toa.status == "ok"` (`details.subtools_found == 9`), `tools.rnl.status == "ok"`, `tools.laylark.status == "ok"`, and (when `remote-eda` is installed) `tools.seancer.status == "ok"`.
3. When `open-sim` is installed: `tools.ngspice.status == "ok"` (`details.spinit_present == true`, `codemodels_count >= 7`, `osdi_models` includes `psp103.osdi`, `psp103_nqs.osdi`, `r3_cmc.osdi`, `mosvar.osdi`).
4. When `open-pv` is installed: `tools["pa-verify"].status == "ok"` (`drc_region_engine`, `lvs_layout_to_netlist`, `lvs_netlist_comparer`, `pex_engine_available` all `true`, plus `strmrun.ok == true` when `pv-engine` is installed).
5. `skills["plain-analog"].status == "ok"` plus `"ok"` for each skill whose tool is in the installed toolboxes (`toa`, `rnl`, `laylark`, and `seancer` with `details.install_name == "seancer-client"` when `remote-eda` is selected), plus expected `deployed_targets` (if installed with `--no-skills`, `doctor` marks skills `"skipped"` and returns `"ok": true`; pass `--ignore-skills` under `--strict`, or run `bootstrap.py install-skills` later).
6. Installed PDKs report `"status": "ok"` (`schema == "plain-analog-pdk/1"`), while `mock180` reports `"skipped"` if installed with `--pdk none`.

---

## Step 6: Run the Live Smoke Test Suite

```bash
python3 _tests/smoke_test.py --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" --json
```

Verifies manifest integrity, `COMPATIBILITY.md` sync, `doctor --json` schema, all CLIs, live headless `ngspice` XSPICE simulation, live `pa-verify` DRC/LVS self-test, verified skills + `env.sh`/`env.ps1` activation scripts, and end-to-end `mock180` PDK verification (`ngspice` 3-corner + `pa-verify drc`/`lvs`/`self-test` + `rnl check` + `laylark check --deep`).

---

## Step 7: Upgrading In Place or Adding Toolboxes

When newer pinned tools, engines, PDKs, or skills are published — or when expanding a minimal prefix with additional toolboxes — upgrade in place without losing your chosen profile/toolboxes or creating unexpected skill targets:

```bash
# Online rolling upgrade (from a cloned plain-analog/tools checkout)
git -C /path/to/plain-analog-tools pull --ff-only
python3 /path/to/plain-analog-tools/bootstrap.py upgrade \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --json

# Incrementally add extra toolboxes (e.g. open-sim,open-pv or viewers) to an existing prefix
python3 /path/to/plain-analog-tools/bootstrap.py upgrade \
  --toolbox viewers \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --json

# Offline bundle upgrade (-core for headless, or -full when viewers are needed)
python3 bootstrap.py upgrade \
  --bundle /path/to/plainanalog-tools-<ver>-<platform>-core.tar.gz \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --json
```

- Reuses verified downloads in `<prefix>/.cache` (matched by filename and SHA-256).
- Preserves your prior `profile` (`core`, `full`, or `custom`; legacy `minimal` maps cleanly to `core`), `toolboxes`, `--pdk none` choice, and `--no-path` setting from `<prefix>/installed.json`.
- Passing `--toolbox <ids>` without `--profile` during `upgrade` incrementally appends those toolboxes to your existing set.
- Refreshes only existing managed skill target directories recorded in `<prefix>/skills/deployed.json` (skipping deleted or unmanaged directories).
- Stages and swaps upgraded viewers (`engines/<viewer>/`) and PDKs (`pdks/<id>/`) cleanly so stale files from previous versions never linger.

---

## Step 8: Reversible Cleanup (If Needed)

```bash
# Revert only PATH / shell profile entries without deleting the prefix
python3 bootstrap.py env --remove --json

# Remove prefix, managed deployed skills, and PATH entries
python3 bootstrap.py uninstall --prefix /path/to/prefix --json
```
