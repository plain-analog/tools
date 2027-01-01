# Analog Canvas External Interoperability Check

This directory contains the isolated, zero-NDA external interoperability harness
for verifying [`cascode-ai/analog-canvas`](https://github.com/cascode-ai/analog-canvas)
against PlainAnalog's `rnl` CLI (RNL 0.4 round-trip).

- Kept strictly under `interop/` (never `_tests/`) so main release builds are
  never coupled to external upstream repositories or npm registries.
- Invoked asynchronously by `.github/workflows/compat-check.yml` using the
  upstream headless conformance driver
  `apps/editor/src/features/netlist-export/rnl-conformance.test.ts` (zero
  Playwright).
- Enforces anti-false-green checks on every fixture:
  1. Parses each `<entry>.driver.json` and requires `import == "ready"`,
     `export == "ready"`, zero `error`, and preserved `@RNL` drawing records.
  2. Runs the release's PlainAnalog `rnl check --offline` (pre-seeded with
     Analog Canvas's locked `analog-canvas-extensions-0.7.rnl` package) and
     requires `0` errors.
  3. Compares input vs. exported `rnl snapshot --parts host,model --offline`
     topology (ports, devices, types/models, isomorphic net connectivity) and
     normalized SPICE numeric parameters.
