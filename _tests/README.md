# PlainAnalog Tools Smoke Test Suite

This directory contains the self-contained verification harness (`smoke_test.py`) used locally and in 3-OS GitHub Actions CI to verify every installed tool and minimal execution engine.

## What `smoke_test.py` Verifies

1. **Manifest Integrity** — executes `bootstrap.py verify-manifest --json` and validates `manifest.json` against `schemas/manifest-v1.schema.json` (when `jsonschema` is available).
2. **Compatibility Matrix Sync** — executes `bootstrap.py render-compat --check` to ensure `COMPATIBILITY.md` matches `manifest.json`.
3. **Doctor Contract (`plain-analog-doctor/1`)** — executes `bootstrap.py doctor --prefix <dir> --json` and validates output against `schemas/doctor-v1.schema.json`.
4. **TOA (`toa --version --json`)** — verifies `toa` and all 9 `toa-*` sub-tools resolve cleanly.
5. **RNL (`rnl --version`)** — verifies the `rnl` CLI responds with the pinned version.
6. **Laylark (`laylark --version`)** — verifies Laylark `0.2.0` (language `0.2`).
7. **Seancer (`seancer --version`)** — verifies JSON version output (`0.3.1`).
8. **ngspice Minimal Core** — runs `ngspice --version` plus a live headless batch simulation testing DC operating point and XSPICE `analog.cm` codemodel loading (`v(out) == 2.0 V`).
9. **Headless Physical Verification (`pa-verify`)** — runs `pa-verify --version`, `pa-verify version --json`, and `pa-verify self-test --json` (verifying read-only DRC width/space + LVS extraction/comparison runtime health and confirming no legacy `klayout-py` shim is installed).
10. **Skills & Environment Activation Scripts** — verifies `<prefix>/env.sh`, `<prefix>/env.ps1`, and verified installed skill directories (`plain-analog`, `toa`, `rnl`, `laylark`, `seancer-client`) with valid `.plain-analog-skill.json` provenance markers (or skips skill checks cleanly when `installed.json` records `skills_installed: false`).
11. **Live `mock180` PDK End-to-End Integration** — verifies installed `<prefix>/pdks/mock180` (or `--pdk-dir`):
    - `pdk.json` (`plain-analog-pdk/1`) and `SHA256SUMS`;
    - Installed `ngspice` across `tt`, `ss`, and `ff` corners on `frontend/models/smoke.cir` (OTA DC/AC/transient smoke);
    - Installed `pa-verify self-test --pdk <pdk> --json`;
    - Installed `pa-verify drc --pdk <pdk> --gds backend/samples/ota.gds --top ota --json` (`0` violations);
    - Installed `pa-verify lvs --pdk <pdk> --gds backend/samples/ota.gds --top ota --schematic backend/laylark/app/ota.spi --subckt ota --json` (LVS match);
    - Installed `rnl check frontend/symbols/symbols.rnl`;
    - Installed `laylark check --deep --config backend/laylark/ota.json`.

## Usage

```bash
# Test an installed prefix (human-readable output)
python _tests/smoke_test.py --prefix /path/to/test-prefix

# Machine-readable JSON output
python _tests/smoke_test.py --prefix /path/to/test-prefix --json

# Include isolated --no-skills / --ignore-skills doctor regression check
python _tests/smoke_test.py --prefix /path/to/test-prefix --check-no-skills-doctor

# Run fast offline unit regression tests (zero network, temp dirs only)
python -m unittest discover -s _tests -p "test_*.py" -v
```
