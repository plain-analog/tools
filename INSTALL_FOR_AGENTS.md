# Install Guide for AI Agents (`plain-analog/tools`)

Zero-human-touch, deterministic bootstrap playbook for AI coding agents setting up the PlainAnalog open analog toolchain.

## Hard Guarantees

- **Zero pip dependencies**: `bootstrap.py` uses Python 3.9+ standard library only.
- **Mandatory SHA-256 verification**: Every downloaded upstream tool archive, engine wheel, and skill archive (as well as every file in an offline bundle via `BUNDLE-SHA256SUMS`) is SHA-256 verified before extraction.
- **Machine-readable output**: Pass `--json` to `verify-manifest`, `install`, `install-skills`, `doctor`, `env`, and `uninstall` to receive clean JSON on `stdout`.
- **Self-detecting offline bundles**: Default `--mode auto` automatically installs offline when invoked inside an extracted Full Offline Bundle directory, or online when invoked from a Lite/Git checkout.
- **Zero GUI required**: All minimal-profile tools, engines, and skills run 100% headlessly. Passing `--profile full` optionally adds TOA Viewer, RNL Viewer, and Laylark Viewer under `<prefix>/engines/<viewer>/` alongside `sky130A` and `gf180mcuD`.

---

## Step 1: Verify Manifest & Skills Index

```bash
python3 bootstrap.py verify-manifest --json
```

Require `"ok": true` before continuing.

---

## Step 2: Install Tools, Engines, PDKs & Verified Skills

Choose a target prefix outside any Git working tree (default `~/.plain-analog`, or set `PLAIN_ANALOG_HOME` / pass `--prefix DIR`).

### Option A — Standard One-Command Auto Install (Online Lite or Extracted Offline Bundle)

```bash
python3 bootstrap.py install \
  --profile minimal \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json
```

If running in a sandboxed/ephemeral CI container where you should not modify user shell profiles or Windows Registry `Path`, append `--no-path`.

### Option B — Selecting Extra Open PDKs or Custom Local Overrides

All 4 core point tools (`toa`, `rnl`, `laylark`, `seancer`), both minimal engines (`ngspice`, `pa-verify`), all 5 skills, and the default `mock180` PDK install online with zero overrides. To add extra open PDK packs or test custom local checkouts (`--local-pdk`, `--local-bin`, `--local-skill`):

```bash
python3 bootstrap.py install \
  --profile minimal \
  --pdk mock180,sky130A,gf180mcuD \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json
```

### Option C — Explicit Offline Bundle Archive

Download a platform bundle from [GitHub Releases](https://github.com/plain-analog/tools/releases) (milestone `vX.Y.Z` or latest dated rolling build `vX.Y.Z-YYYYMMDD`) and verify its digest (`sha256sum -c --ignore-missing SHA256SUMS`), optional Sigstore Cosign bundle (`cosign verify-blob --bundle SHA256SUMS.sigstore.json ...`), or GitHub SLSA provenance (`gh attestation verify <archive> --repo plain-analog/tools`) before installing:

```bash
python3 bootstrap.py install \
  --mode offline \
  --bundle /path/to/plainanalog-tools-<ver>-<platform>.tar.gz \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --skills-target auto \
  --json
```

### Dry Run (Zero Writes / Zero Downloads)

```bash
python3 bootstrap.py install --profile minimal --dry-run --json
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
1. `"ok": true`.
2. `tools.toa.status == "ok"` (`details.subtools_found == 9`), `tools.rnl.status == "ok"`, `tools.laylark.status == "ok"`, `tools.seancer.status == "ok"`.
3. `tools.ngspice.status == "ok"` (`details.spinit_present == true`, `codemodels_count >= 7`).
4. `tools["pa-verify"].status == "ok"` (`drc_region_engine`, `lvs_layout_to_netlist`, `lvs_netlist_comparer`, `pex_engine_available` all `true`, plus `strmrun.ok == true` when `pv-engine` is installed).
5. `skills["plain-analog"].status == "ok"`, `skills.toa.status == "ok"`, `skills.rnl.status == "ok"`, `skills.laylark.status == "ok"`, `skills.seancer.status == "ok"` (`details.install_name == "seancer-client"`), plus expected `deployed_targets` (if the prefix was installed with `--no-skills`, `doctor` automatically marks uninstalled skills `"skipped"` and returns `"ok": true`; pass `--ignore-skills` to force skipping under `--strict`, or run `bootstrap.py install-skills` later to enable skills).
6. `pdks.mock180.status == "ok"` (`schema == "plain-analog-pdk/1"`).

---

## Step 6: Run the Live Smoke Test Suite

```bash
python3 _tests/smoke_test.py --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" --json
```

Verifies manifest integrity, `COMPATIBILITY.md` sync, `doctor --json` schema, all CLIs, live headless `ngspice` XSPICE simulation, live `pa-verify` DRC/LVS self-test, verified skills + `env.sh`/`env.ps1` activation scripts, and end-to-end `mock180` PDK verification (`ngspice` 3-corner + `pa-verify drc`/`lvs`/`self-test` + `rnl check` + `laylark check --deep`).

---

## Step 7: Upgrading In Place

When newer pinned tools, engines, PDKs, or skills are published, upgrade an existing prefix in place without losing your chosen profile or creating unexpected skill targets:

```bash
# Online rolling upgrade (from a cloned plain-analog/tools checkout)
git -C /path/to/plain-analog-tools pull --ff-only
python3 /path/to/plain-analog-tools/bootstrap.py upgrade \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --json

# Offline bundle upgrade
python3 bootstrap.py upgrade \
  --bundle /path/to/plainanalog-tools-<ver>-<platform>.tar.gz \
  --prefix "${PLAIN_ANALOG_HOME:-$HOME/.plain-analog}" \
  --json
```

- Reuses verified downloads in `<prefix>/.cache` (matched by filename and SHA-256).
- Preserves your prior `--profile` (`minimal` or `full`) from `<prefix>/installed.json` and prior `--no-path` choice.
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
