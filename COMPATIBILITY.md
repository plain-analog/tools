# PlainAnalog Toolchain Compatibility Matrix

<!-- Auto-generated from manifest.json via `python bootstrap.py render-compat`. Do not hand-edit. -->

- **Manifest Schema**: `plain-analog-tools/1`
- **Distribution**: `plain-analog-tools` `0.1.0` (`stable`)
- **Release Tag**: `v0.1.0-20270101.4`
- **Build Date**: `2027-01-01`
- **Updated**: `2027-01-01`
- **Default Prefix**: `~/.plain-analog`

## Core Tools & Minimal Execution Engines

| Tool | Category | Version | Format | Status | License | Upstream |
|---|---|---|---|---|---|---|
| `toa` | plain-text-core | `0.3.4` | `0.3` | **available** | `MIT` | [`true-openaccess/toa`](https://github.com/true-openaccess/toa) |
| `toa-viewer` | viewer | `0.1.4` | `—` | **available** | `MIT` | [`true-openaccess/toa`](https://github.com/true-openaccess/toa) |
| `rnl` | plain-text-core | `0.7.1` | `0.4` | **available** | `MIT` | [`rich-netlist/rnl`](https://github.com/rich-netlist/rnl) |
| `rnl-viewer` | viewer | `0.7.2` | `—` | **available** | `MIT` | [`rich-netlist/rnl`](https://github.com/rich-netlist/rnl) |
| `laylark` | plain-text-core | `0.2.4` | `0.2` | **available** | `MIT` | [`layout-lark/laylark`](https://github.com/layout-lark/laylark) |
| `laylark-viewer` | viewer | `0.2.4` | `—` | **available** | `MIT` | [`layout-lark/laylark`](https://github.com/layout-lark/laylark) |
| `seancer` | remote-scheduler | `0.4.2` | `—` | **available** | `MIT` | [`many-question/seancer`](https://github.com/many-question/seancer) |
| `ngspice` | open-engine | `47` | `—` | **available** | `BSD-3-Clause` | [`ngspice/ngspice`](https://github.com/ngspice/ngspice) |
| `pa-verify` | open-engine | `0.30.14` | `—` | **available** | `GPL-3.0-or-later` | [`KLayout/klayout`](https://github.com/KLayout/klayout) |
| `adctoolbox` | python-toolbox | `0.9.4` | `—` | **available** | `MIT` | [`Arcadia-1/ADCToolbox`](https://github.com/Arcadia-1/ADCToolbox) |

## Platform Support Matrix

| Tool | `windows-x86_64` | `linux-x86_64` | `linux-aarch64` | `macos-arm64` | `macos-x86_64` |
|---|---|---|---|---|---|
| `toa` | Prebuilt (`zip`) | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) |
| `toa-viewer` | Prebuilt (`raw`) | Prebuilt (`raw`) | `--local-bin` | Prebuilt (`raw`) | Prebuilt (`raw`) |
| `rnl` | Prebuilt (`zip`) | Prebuilt (`tar.gz`) | `--local-bin` | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) |
| `rnl-viewer` | Prebuilt (`zip`) | Prebuilt (`raw`) | `--local-bin` | Prebuilt (`raw`) | Prebuilt (`raw`) |
| `laylark` | Prebuilt (`zip`) | Prebuilt (`tar.gz`) | `--local-bin` | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) |
| `laylark-viewer` | Prebuilt (`raw`) | Prebuilt (`raw`) | `--local-bin` | Prebuilt (`raw`) | Prebuilt (`raw`) |
| `seancer` | Prebuilt (`zip`) | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) | Prebuilt (`tar.gz`) |
| `ngspice` | Stripped minimal `.7z` / bundle | Offline bundle / source / system | Offline bundle / source / system | Offline bundle / source / system | Offline bundle / source / system |
| `pa-verify` | PyPI (cp310–cp314) + `pv-engine` | PyPI (cp310–cp314) + `pv-engine` | PyPI (cp310–cp314) + `pv-engine` | PyPI (cp310–cp314) + `pv-engine` | PyPI (cp310–cp314) + `pv-engine` |
| `adctoolbox` | Online venv (PyPI, Python >=3.10) | Online venv (PyPI, Python >=3.10) | Online venv (PyPI, Python >=3.10) | Online venv (PyPI, Python >=3.10) | Online venv (PyPI, Python >=3.10) |

## Open PDK Packs (`plain-analog-pdk/1`)

| PDK ID | Default Profile | Version | Status | License | Upstream |
|---|---|---|---|---|---|
| `mock180` | Yes (`core`) | `0.4.0` | **available** | `MIT` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `mock130` | Optional (`--pdk`) | `0.4.0` | **available** | `MIT` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `mock90` | Optional (`--pdk`) | `0.4.0` | **available** | `MIT` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `mock65` | Optional (`--pdk`) | `0.4.0` | **available** | `MIT` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `mock40` | Optional (`--pdk`) | `0.4.0` | **available** | `MIT` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `mock28` | Optional (`--pdk`) | `0.4.0` | **available** | `MIT` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `sky130A` | Optional (`full`) | `0.4.0` | **available** | `Apache-2.0` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `gf180mcuD` | Optional (`full`) | `0.4.0` | **available** | `Apache-2.0` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |
| `ihp_sg13g2` | Optional (`full`) | `0.4.0` | **available** | `Apache-2.0` | [`plain-analog/pdks`](https://github.com/plain-analog/pdks) |

## Toolboxes

| Toolbox | Required | Tools | Description |
|---|---|---|---|
| `plain-core` | Yes | `toa`, `rnl`, `laylark` | Mandatory plain-text foundation: TOA circuit object model, RNL schematic language, and Laylark procedural layout CLI. |
| `open-sim` | Optional | `ngspice` | Minimal headless ngspice simulator with XSPICE code models and OSDI compact model plugins. |
| `open-pv` | Optional | `pa-verify` | Local read-only headless physical verification CLI (pa-verify DRC, LVS, and 2.5D RC PEX). |
| `remote-eda` | Optional | `seancer` | Lightweight Seancer client CLI for offloading simulation and physical verification runs to remote compute servers. |
| `viewers` | Optional | `toa-viewer`, `rnl-viewer`, `laylark-viewer` | Optional portable desktop viewers for TOA libraries, RNL schematics, and Laylark/GDSII layouts. |
| `toolbox-adc` | Optional (online-only) | `adctoolbox` | Optional online-only Python scientific stack (ADCToolbox) for ADC spectral metrics (ENOB, SNDR, SFDR, THD), sine fitting, INL/DNL, and bit-weight calibration (requires Python >= 3.10). |

## Profiles

| Profile | Toolboxes | Tools | PDKs | Notes |
|---|---|---|---|---|
| `core` | `plain-core`, `open-sim`, `open-pv`, `remote-eda` | `toa`, `rnl`, `laylark`, `seancer`, `ngspice`, `pa-verify` | `mock180` | Default profile |
| `full` | `plain-core`, `open-sim`, `open-pv`, `remote-eda`, `viewers` | `toa`, `toa-viewer`, `rnl`, `rnl-viewer`, `laylark`, `laylark-viewer`, `seancer`, `ngspice`, `pa-verify` | `mock180`, `sky130A`, `gf180mcuD`, `ihp_sg13g2` | Includes desktop viewers & open foundry PDKs |
| `minimal` | `plain-core`, `open-sim`, `open-pv`, `remote-eda` | `toa`, `rnl`, `laylark`, `seancer`, `ngspice`, `pa-verify` | `mock180` | Alias of `core` |

## Offline Bundle Tiers

- **Lite (`plainanalog-tools-<ver>-lite.zip`)**: Manifest, `bootstrap.py`, installers, and schemas only; downloads verified upstream binaries on demand.
- **Core Offline Bundle (`plainanalog-tools-<ver>-<platform>-core.{zip,tar.gz}`)**: Self-contained headless offline bundle (`plain-core`, `open-sim`, `open-pv`, `remote-eda`, all 5 skills, and all 9 complete open PDKs; excludes desktop GUI viewers).
- **Full Offline Bundle (`plainanalog-tools-<ver>-<platform>-full.{zip,tar.gz}`)**: Everything in `core` plus all platform-available desktop viewers (`toa-viewer`, `rnl-viewer`, `laylark-viewer`) for air-gapped `--profile full` installation (omitted on platforms without upstream desktop viewer builds such as `linux-aarch64`).

## Minimal Engine Packaging Notes

- **ngspice (`47`)**: Strips GUI executables, PDF manuals, and example trees. Keeps only the headless simulator binary (`ngspice`), `spinit` scripts, XSPICE code models (`*.cm`), and OSDI compact model plugins (`*.osdi`: 19 bundled on Windows; portable `--target_cpu generic` OSDI 0.4 `psp103`, `psp103_nqs`, `r3_cmc`, `mosvar` plugins installed to `<prefix>/lib/ngspice/` on Linux and macOS with `NGSPICE_OSDI_DIR` exported by the wrapper and `env.*`). Linux and macOS Offline Bundles compile relocatable minimal headless `ngspice-47` from verified `ngspice-47.tar.gz`.
- **`pa-verify` (Headless Physical Verification CLI, runtime `0.30.14`)**: Read-only DRC/LVS/2.5D-PEX CLI (`pa-verify drc|lvs|pex|self-test|version`) powered by unmodified official zero-dependency PyPI `klayout` wheels (`GPL-3.0-or-later`, 13–28 MiB) plus the auto-tracked Qt-less headless `pv-engine` (`strmrun` + bundled Ruby) encapsulated under `<prefix>/engines/pv-runtime/`. Layout authoring uses Laylark 0.2 (`laylark`); verification engines remain swappable with external tools such as Magic/Netgen or commercial verifiers.
- **`toolbox-adc` (`adctoolbox` `0.9.4`, optional online-only)**: Installed on demand into an isolated managed Python `venv` under `<prefix>/engines/toolbox-adc/venv/` via `pip --only-binary=:all:` (requires `Python >= 3.10`; exposed via `<prefix>/bin/pa-adc-python` and paired with the upstream `adctoolbox-user-guide` skill). Never bundled in `-core` or `-full` offline archives.
