# PlainAnalog Version-Locked Agent Skills

PlainAnalog provides a deterministic, SHA-256-verified skill suite aligned to the exact tool versions pinned in `manifest.json`:

- The master **`plain-analog`** workflow skill is shipped directly in [skills/plain-analog/SKILL.md](plain-analog/SKILL.md) and always installs (unless `--no-skills`).
- All four upstream tool skills (**`toa`**, **`rnl`**, **`laylark`**, **`seancer`** -> installed directory **`seancer-client`**) are indexed in [skills/index.json](index.json) (`plain-analog-skills/1`) with pinned upstream release/tag archives and SHA-256 checksums, fetched and verified automatically by `bootstrap.py install` (filtered to match your selected toolboxes) and `bootstrap.py install-skills`, and pre-staged inside every Core and Full Offline Bundle.

## Indexed Skills

| Skill Key | Installed Dir (`SKILL.md` `name`) | Pinned Version | Status | Source |
|---|---|---|---|---|
| `plain-analog` | `plain-analog` | `0.1.0` (`v0.1.0-20270102.3`) | **available** | Bundled locally (`skills/plain-analog/SKILL.md`) |
| `toa` | `toa` | `0.3.4` (`v0.3.4`) | **available** | Verified upstream archive (`true-openaccess/toa` `v0.3.4`, `skills/toa/`) |
| `rnl` | `rnl` | `0.7.2` (`core-v0.7.2`) | **available** | Verified upstream archive (`rich-netlist/rnl` `core-v0.7.2`, `skills/rnl/`) |
| `laylark` | `laylark` | `0.2.4` (`core-v0.2.4`) | **available** | Verified upstream archive (`layout-lark/laylark` `core-v0.2.4`, `skills/laylark/`) |
| `seancer` | `seancer-client` | `0.4.4` (`client/v0.4.4`) | **available** | Official release asset (`seancer-client-skill-v0.4.4.tar.gz`) |

## Installing & Syncing Skills to Coding Agents

All 5 skills are installed into `<prefix>/skills/<name>/` automatically during `bootstrap.py install` (disable with `--no-skills`), or standalone via `bootstrap.py install-skills`:

```bash
# Install all 5 verified skills into ~/.plain-analog/skills/ and auto-sync into existing agent dirs
python3 bootstrap.py install-skills --skills-target auto --json

# Install only into the prefix without touching agent harness directories
python3 bootstrap.py install-skills --skills-target none --json

# Sync into explicit coding-agent directories (codex, claude, agents, project, or custom --skills-dir)
python3 bootstrap.py install-skills --skills-target codex --skills-target claude --json
python3 bootstrap.py install-skills --skills-dir /path/to/custom/skills --json

# Override any skill with a custom local checkout when developing
python3 bootstrap.py install-skills --local-skill laylark=/path/to/skills/laylark --skills-target auto
```

### Safe Idempotent Sync Guarantee

- `--skills-target auto` only deploys into **already-existing** agent harness directories (`~/.codex/skills`, `~/.claude/skills`, `~/.agents/skills`, or `./.agents/skills` when `./.agents` already exists) — it never creates empty harness folders for tools you do not use.
- Passing `--skills-dir <dir>` without `--skills-target` disables implicit `auto` sync so skills deploy only to `<dir>` (pass both `--skills-dir <dir>` and `--skills-target auto` to deploy to both).
- Every managed skill directory carries a `.plain-analog-skill.json` provenance marker (`"managed_by": "plain-analog-tools"`). Re-runs upgrade managed skills cleanly via standard directory copy (Windows-safe, zero admin symlink privileges required), automatically retire any stale PlainAnalog-managed legacy directory when `install_name` differs from the index key (such as migrating managed `seancer/` -> `seancer-client/`), and **refuse to overwrite or delete** any pre-existing user skill directory lacking that marker.
