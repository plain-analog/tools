---
name: plain-analog
description: Master workflow skill for PlainAnalog — an open, plain-text, AI-native analog and mixed-signal (AMS) IC design workflow backed by TOA, RNL, Laylark, optional Seancer, minimal ngspice, and headless physical verification (pa-verify DRC/LVS/2.5D PEX). Use when setting up or verifying a PlainAnalog toolchain prefix, routing tasks across sub-skills, running local open SPICE simulation or headless DRC/LVS/PEX, or mounting open/external PDKs and core stdcells safely.
---

# PlainAnalog — Master AMS Workflow Skill

PlainAnalog is a loose, open, plain-text analog & mixed-signal (AMS) IC design workflow built from independent file formats and minimal open execution engines. Adopt one format, swap any simulator or verifier, or run the full closed loop end-to-end.

---

## 1. Environment Health Check (Always First)

Before editing circuits, layouts, or testbenches, verify the active toolchain prefix (`PLAIN_ANALOG_HOME`, default `~/.plain-analog`):

```bash
# Activate PATH for the current shell if needed:
# POSIX:      . "$HOME/.plain-analog/env.sh"
# PowerShell: . "$env:USERPROFILE\.plain-analog\env.ps1"

python3 bootstrap.py doctor --json
```

Interpret `plain-analog-doctor/1`:
- Require `"ok": true`.
- Confirm `tools.toa` (`subtools_found: 9`), `tools.rnl`, `tools.laylark`, `tools.seancer`, `tools.ngspice` (`spinit_present: true`), and `tools["pa-verify"]` (`drc_region_engine: true`, `lvs_layout_to_netlist: true`, `lvs_netlist_comparer: true`, `pex_engine_available: true`, and `strmrun.ok: true`).
- Check `skills` to verify `plain-analog`, `toa`, `rnl`, `laylark`, and `seancer` (installed under directory `seancer-client/` matching its frontmatter `name: seancer-client`) are available.
- Check `pdks` for installed `plain-analog-pdk/1` packs under `<prefix>/pdks/`.

If tools or skills are missing, consult `INSTALL_FOR_AGENTS.md` or run:

```bash
# Headless minimal profile (core CLIs, ngspice, pa-verify, skills, mock180)
python3 bootstrap.py install --profile minimal --skills-target auto --json

# Full profile (adds optional TOA, RNL & Laylark Desktop Viewers plus sky130A & gf180mcuD)
python3 bootstrap.py install --profile full --skills-target auto --json
```

### Upgrading In Place

To refresh an existing prefix to newer rolling releases (reusing `<prefix>/.cache` via SHA-256, preserving your prior profile from `<prefix>/installed.json`, and refreshing existing managed targets in `<prefix>/skills/deployed.json`):

```bash
# Online rolling upgrade
git -C /path/to/plain-analog-tools pull --ff-only && python3 /path/to/plain-analog-tools/bootstrap.py upgrade --json

# Offline bundle upgrade
python3 bootstrap.py upgrade --bundle /path/to/plainanalog-tools-<ver>-<platform>.tar.gz --json
```

---

## 2. Sub-Skill Routing Matrix

Load the focused tool skill whenever performing format-specific authoring or verification:

| Task / Artifact | Sub-Skill | Primary CLI |
|---|---|---|
| Interfaces (`ifc`, including `symbol.rnl`), circuits (`ckt`), testbenches (`tbn`), templates (`tpl`), layouts (`lay`), libraries (`lib`), evidence records (`evd`), hashing/sealing, netlist assembly (`toa-run.json`), RNL library manifest export (`toa export rnl`) | **`toa`** | `toa`, `toa-ifc`, `toa-ckt`, `toa-tbn`, `toa-tpl`, `toa-lay`, `toa-evd`, `toa-lib`, `toa-adp`, `toa-doc` |
| Schematic placement, routing, symbol definitions (`symbol.rnl`), `@RNL` / `@AS` annotations inside SPICE/Spectre netlists, `.rnl` packages, library manifest validation | **`rnl`** | `rnl check`, `rnl fmt`, `rnl render`, `rnl solve` |
| Procedural AMS layout generation (`.lyk`), PCells, connectivity assertions (`--check-level full`), GDSII output, `eval-config.json` | **`laylark`** | `laylark check`, `laylark build`, `laylark assert`, `laylark render` |
| Offloading remote simulation or physical verification jobs to an external compute cluster (optional; not needed for local open flows) | **`seancer-client`** (index key `seancer`) | `seancer run`, `seancer status`, `seancer wait`, `seancer result` |

### RNL Schematic Authoring & Library Completeness Guidance

- **Explicit coordinates first, semantic annotations always**: Do not mechanically default to `rnl solve`. Models with strong spatial reasoning should prefer authoring schematics directly with explicit coordinates (`@PLACE`, `@ORIENT`, `@WIRE`) for crisp, predictable analog topology. In **both** explicit-coordinate mode and optional solver mode (`rnl solve`), always attach `@AS` semantic structure annotations (differential pairs, current mirrors, cascodes, loads, switches, etc.) — including on PDKs whose MOSFETs or passives instantiate `X` subcircuit device models. Keep `rnl solve` as an optional semantic-solver path when you want automated placement/routing assistance.
- **Full-library schematic & hierarchy completeness**:
  - Every block and top-level `ifc` should include a `symbol.rnl` whose ports exactly match `ifc.yaml`, so testbenches and higher-level hierarchical schematics can instantiate the symbol cleanly and support interactive drill-down.
  - Every `tbn` testbench netlist should also carry `@RNL` schematic records (instantiating the DUT symbol alongside stimulus sources, bias sources, and loads).
  - Validate the entire library's schematics and hierarchical drill-down jointly by exporting a Format 3 manifest with `toa export rnl` (producing `library.rnl.json`) and running `rnl check --manifest library.rnl.json --offline`.

### Optional Desktop Viewers (`--profile full`)

Headless flows require zero GUI binaries. When interactive visual inspection or agent-assisted desktop browsing is desired, install `--profile full` (online or offline from a Full Offline Bundle), which stages all three optional desktop viewers under `<prefix>/engines/<viewer>/` (`doctor --json` reports each as `"ok"` or `"optional_missing"`):

| Desktop Viewer | Prefix Directory | Purpose | Sub-Skill |
|---|---|---|---|
| **TOA Viewer** (`toa-viewer`) | `<prefix>/engines/toa-viewer/` | Browse TOA libraries, interfaces, circuits, testbenches, layouts, and evidence records | **`toa`** |
| **RNL Viewer** (`rnl-viewer`) | `<prefix>/engines/rnl-viewer/` | Interactive schematic rendering, `@AS` structure inspection, and hierarchical drill-down (`library.rnl.json`) | **`rnl`** |
| **Laylark Viewer** (`laylark-viewer`) | `<prefix>/engines/laylark-viewer/` | Interactive `.lyk` procedural layout and GDSII inspection | **`laylark`** |

---

## 3. Running Minimal Core Open Execution Engines

### SPICE Simulation (`ngspice`)

Run headless batch SPICE simulations directly via `<prefix>/bin/ngspice`:

```bash
ngspice -b testbench.cir
```

- The bundled minimal runtime includes `spinit`, XSPICE code models (`lib/ngspice/*.cm`), and OSDI compact model plugins (`lib/ngspice/*.osdi`).
- Always verify exit status `0` and scan stdout/stderr for `Error:` or `Fatal:` lines before trusting numeric measurements.
- Record simulation measurements and provenance in TOA evidence records (`evd`) rather than pasting unverified numbers.

### Physical Verification (`pa-verify`)

PlainAnalog provides **`pa-verify`**, a unified cross-platform read-only headless physical verification CLI (`drc`, `lvs`, `pex`, `self-test`, `version`) encapsulating pinned Python `klayout.db`/`klayout.pex` wheels (for Python-deck PDKs `mock180`–`mock28` and declarative 2.5D RC parasitic extraction) plus the self-contained Qt-less headless `pv-engine` (`strmrun` + bundled Ruby) for open foundry Ruby DRC/LVS decks (`sky130A`, `gf180mcuD`). Open foundry DRC, LVS, and 2.5D PEX run natively on Windows, macOS, and Linux with **zero Magic and zero WSL required** (while remaining cleanly swappable with external tools such as Magic/Netgen or commercial verifiers). Procedural layout authoring uses **Laylark 0.2 (`laylark`)**.

```bash
# Check CLI and headless verification runtime versions (Python + pv-engine)
pa-verify version --json

# Run built-in runtime health check or a PDK verification self-test
pa-verify self-test --json
pa-verify self-test --pdk mock180 --json

# Run read-only DRC on a Laylark-generated GDSII layout (auto-dispatches Python or Ruby deck via pdk.json)
pa-verify drc --pdk mock180 --gds layout.gds --top <cell> --json
pa-verify drc --pdk sky130A --gds layout.gds --top <cell> --json

# Run read-only LVS comparing a GDSII layout against a SPICE netlist
pa-verify lvs --pdk mock180 --gds layout.gds --top <cell> --schematic ref.spi --subckt <name> --json
pa-verify lvs --pdk sky130A --gds layout.gds --top <cell> --schematic ref.spi --json

# Run 2.5D RC parasitic extraction using a PDK's verification/pex/stack.json
pa-verify pex --pdk mock180 --gds layout.gds --schematic ref.spi --top <cell> --out pex.sp --mode c --coupling --json
pa-verify pex --pdk mock180 --gds layout.gds --schematic ref.spi --top <cell> --out pex_rc.sp --mode rc --json
```

---

## 4. Mounting Open & External PDKs (Zero-NDA Discipline)

PlainAnalog PDK packs follow the `plain-analog-pdk/1` schema (`<pdk-id>/pdk.json`):
- **8 Open PDKs** (`plain-analog/pdks`) live under `<prefix>/pdks/<pdk-id>/`:
  - **6 Synthetic teaching PDKs (MIT)**: **`mock180`** (1P4M, 1.8 V default reference pack, installed automatically in `minimal`) plus optional siblings `mock130`, `mock90`, `mock65`, `mock40`, `mock28`.
  - **2 Open foundry adapter packs (Apache-2.0)**: **`sky130A`** and **`gf180mcuD`**, both executing DRC, LVS, and 2.5D PEX natively through `pa-verify` across Windows, macOS, and Linux with **zero Magic and zero WSL**. Install via `--pdk mock180,sky130A,gf180mcuD` or override locally via `--local-pdk <id>=<dir>`.
- **Core Mixed-Signal Standard Cells (`stdcells/`)**: Every PDK pack ships a portable 21-cell core mixed-signal standard-cell library under `<pdk-id>/stdcells/` (`catalog.json`, `cells.sp`, `cells.v`, `symbols.rnl`, `cells.lyk`, `eval-config.json`, plus reference GDS/CDL/LVS views) for digital glue logic, buffers, inverters, latches, flip-flops, and mixed-signal top-level assembly.
- **Open PDK TOA Packaging & Workspace Index (Phase 1 `lay`)**:
  - Open PDKs (`mock*`, `sky130A`, `gf180mcuD`) distribute their Laylark technology packages as native TOA `lay_<40-hex>` objects (see `pdk.json` -> `toa.laylark_tech`); design `lay.yaml` files should prefer concrete binding `uses: { pdk: lay_<hash> }`.
  - Keep `frontend/models/`, `verification/`, and `callbacks/` in the `plain-analog-pdk/1` pack and `dependencies.file` rather than wrapping them as `doc` objects; proprietary/NDA PDKs and portable templates stay on Mode B `uses: { pdk: external }` (or private `lay` sanitized with `toa lay sanitize`).
  - **TOA Viewer workspace rule**: Always keep `workspace.source.jsonl` at the **project root** (never inside `toa-lib/`), include `<PLAIN_ANALOG_HOME>/pdks`'s auto-maintained `library.source.jsonl` using standard `source/2` forward-slash `{"include":"library.source.jsonl","sources":[{"local":"<PLAIN_ANALOG_HOME_POSIX>/pdks"}]}`, and open the project root directly in TOA Viewer for prompt-free one-click **Open Laylark**.
- **Private / External PDKs (Cross-Host Root Convention)**:
  - Keep host-specific filesystem paths out of `project.yaml` and Git. Instead, place private/external PDK adapter packs under a standard out-of-tree root discovered via **`$PLAIN_ANALOG_PRIVATE_PDK_HOME/<pdk_id>`** (default fallback **`~/.plain-analog-private/pdks/<pdk_id>`**).
  - Projects then reference only the logical PDK identifier in `project.yaml`, while any machine-local override (`pdk.path` or `eval-config.json`) stays strictly in gitignored local files.
- **Strict Public-Safety / Zero-NDA Rule**:
  - NEVER copy proprietary foundry models, rule decks, PDK names, hostnames, API keys, or confidential metrics into public repositories, open PDK packs, or shared skill files.
  - Keep project secrets, raw waveforms, and local PDK paths in gitignored workspace files (`runs/`, `eval-config.json`, `toa-run.json`, `.env`).

---

## 5. Recommended End-to-End Closed Loop

1. **Freeze Specification & Symbol (`ifc` + `symbol.rnl`)**: Define ports, electrical targets, corners, and testbench contracts in TOA `ifc.yaml`, and author a matching `symbol.rnl` for every block and top-level `ifc` so testbenches and hierarchical schematics can instantiate and drill down into it.
2. **Author Schematic + Netlist (`ckt` + `rnl`)**: Write SPICE/Spectre circuit netlists with `@RNL` schematic records (preferring explicit `@PLACE`/`@ORIENT`/`@WIRE` coordinates for strong spatial-reasoning models, keeping `rnl solve` as an optional solver path) and `@AS` semantic structure annotations even for `X`-subcircuit device PDKs; validate with `rnl check` and `toa check`.
3. **Simulate, Annotate Testbenches & Capture Evidence (`tbn` + `ngspice` + `evd`)**: Author `@RNL` schematic records inside every `tbn` netlist (instantiating the DUT symbol, stimulus sources, and loads), jointly verify the whole library with `toa export rnl` (`library.rnl.json`) + `rnl check --manifest library.rnl.json --offline`, assemble netlists via TOA, run headless `ngspice -b` across target corners, and seal evidence (`evd`).
4. **Generate & Check Layout (`lay` + `laylark`)**: Build layout from `.lyk` with `laylark build --check --check-level full --fail-on violation,unchecked`.
5. **Physical Verification & Post-Layout PEX (`pa-verify`)**: Run `pa-verify drc` (`0` violations), `pa-verify lvs` (exact netlist + parameter match), and optional `pa-verify pex` (2.5D C/RC extraction into `ngspice`-simulatable SPICE), then seal layout evidence in TOA (optionally inspecting library objects, schematics, and layouts in TOA Viewer, RNL Viewer, and Laylark Viewer).
   - **Packaging Extracted Post-Layout `ckt` (`form: extracted`)**: Keep the same `ifc_<40-hex>` as the source pre-layout `ckt`; do **not** copy pre-layout `* @RNL` records into the extracted netlist, and do **not** use `base` (preserves `latest` evolution semantics) or `dependencies.toa` (avoids pulling redundant trees during `toa fetch -r`).
   - Record provenance in `toa.yaml` under **`references.toa`** via `{object, note}` entries for the source pre-layout `ckt_<40-hex>` (`note: source pre-layout schematic circuit`) and source layout `lay_<40-hex>` (`note: source layout for parasitic extraction`).
   - `toa export rnl` remains strictly faithful to the active netlist without silent substitution; viewers such as TOA Viewer use `references.toa` and the shared `ifc` to present a clear link to open the readable pre-layout schematic without drawing parasitic R/C networks.
