#!/usr/bin/env sh
# One-click PlainAnalog Tools installer for Linux and macOS (POSIX sh).
# Auto-detects extracted Core/Full Offline Bundles vs. Lite/Git checkouts,
# installs selected toolboxes + engines + skills + PDKs (defaults to --profile core),
# writes <prefix>/env.sh, and idempotently configures your shell profile
# (~/.zshrc, ~/.bashrc, or ~/.profile) by default.
#
# Common flags passed straight through to bootstrap.py install:
#   --profile core|full|minimal   Select preset tier (default: core; minimal aliases core)
#   --toolbox <ids|all>           Select atomic toolboxes (plain-core,open-sim,open-pv,remote-eda,viewers)
#   --pdk <ids|all|none>          Select open PDK packs or 'none'
#   --no-path                     Opt out of shell profile modification
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
BOOTSTRAP="${SCRIPT_DIR}/bootstrap.py"

if [ ! -f "${BOOTSTRAP}" ]; then
  echo "error: bootstrap.py not found next to install.sh (${BOOTSTRAP})" >&2
  exit 1
fi

PYTHON_BIN=""
for cand in python3 python; do
  if command -v "${cand}" >/dev/null 2>&1; then
    if "${cand}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 2>/dev/null; then
      PYTHON_BIN="${cand}"
      break
    fi
  fi
done

if [ -z "${PYTHON_BIN}" ]; then
  echo "error: Python 3.9 or newer was not found on PATH." >&2
  exit 1
fi

exec "${PYTHON_BIN}" "${BOOTSTRAP}" install "$@"
