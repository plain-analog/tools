# PlainAnalog Version-Locked Agent Skills

PlainAnalog provides a deterministic, SHA-256-verified skill suite aligned to the exact tool versions pinned in `manifest.json`:

- The master **`plain-analog`** workflow skill is shipped directly in [skills/plain-analog/SKILL.md](plain-analog/SKILL.md).
- All four upstream tool skills (**`toa`**, **`rnl`**, **`laylark`**, **`seancer`**) are indexed in [skills/index.json](index.json) (`plain-analog-skills/1`) with pinned upstream release/tag archives and SHA-256 checksums, fetched and verified automatically by `bootstrap.py install` and `bootstrap.py install-skills`, and pre-staged inside every Full Offline Bundle.

## Indexed Skills

| Skill | Pinned Version | Status | Source |
|---|---|---|---|
| `plain-analog` | `0.1.0` (`v0.1.0`) | **available** | Bundled locally (`skills/plain-analog/SKILL.md`) |
| `toa` | `0.3.1` (`v0.3.1`) | **available** | Verified upstream archive (`true-openaccess/toa` `v0.3.1`, `skills/toa/`) |
| `rnl` | `0.7.0` (`core-v0.7.0`) | **available** | Verified upstream archive (`rich-netlist/rnl` `core-v0.7.0`, `skills/rnl/`) |
| `laylark` | `0.2.0` (`core-v0.2.0`) | **available** | Verified upstream archive (`layout-lark/laylark` `core-v0.2.0`, `skills/laylark/`) |
| `seancer` | `0.2.0` (`client/v0.2.0`) | **available** | Official release asset (`seancer-client-skill-v0.2.0.tar.gz`) |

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
- Every managed skill directory carries a `.plain-analog-skill.json` provenance marker (`"managed_by": "plain-analog-tools"`). Re-runs upgrade managed skills cleanly via standard directory copy (Windows-safe, zero admin symlink privileges required) and **refuse to overwrite** any pre-existing user skill directory lacking that marker.
