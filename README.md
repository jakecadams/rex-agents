# rex-agents

Native session registry, quick-resume picker, and background pane manager for AI coding agents running in [Rex](https://www.superlogical.com/rex).

- **Resume closed agent sessions** (`Claude Code` and `Antigravity / agy`) via Rex's native `rex.ui.pick` palette — always reopening in the session's original Rex session (recreating it if deleted) and jumping straight there without Remote Control.
- **Send any pane to the background** (`session.detach_block`) so it disappears from your sidebar while its process keeps running untouched, then **reattach live** into its own tab with zero restart and full scrollback intact.
- **Clean lifecycle (`open → closed → archive → delete`):** Archive old closed sessions with `⇧⌥⌘R` (multi-select); archived rows stay recoverable via `Unarchive Sessions…` until `archive_retention_days` (default 30 days) auto-deletes them from SQLite, without touching Claude or Antigravity transcripts on disk.
- **Zero dependencies:** pure Python 3 standard library + Rex Lua + SQLite.

## Requirements

- **macOS** (`launchd` background watcher)
- **Rex for Mac** with **Rex Server 1.0+ (control API revision 17+)** — required for `rex.ui.pick` and `session.detach_block`.
  *(If you see an older API revision in `rex whoami --json`, update Rex Server under **Rex > Settings > Server > Rex Server**.)*
- Python 3 (built into macOS)

## Install

```sh
git clone https://github.com/jakecadams/rex-agents.git
cd rex-agents
./install.sh
```

`install.sh`:
1. Symlinks `bin/rex-agents` → `~/.local/bin/rex-agents` and `lua/rex_agents.lua` → `~/.config/rex/rex_agents.lua`.
2. Runs interactive `rex-agents setup`:
   - Checks your Rex Server API revision.
   - Detects installed harnesses (`Claude Code`, `Antigravity`).
   - Prompts you for any default resume flags per agent (press Enter for none) and whether to keep automatic background updates enabled (defaults to yes; pass `--no-auto-update` to opt out).
   - Idempotently registers `SessionStart` / `UserPromptSubmit` / `Stop` (Claude Code) and `SessionStart` / `PreInvocation` / `Stop` (Antigravity) hooks so prompts are captured before a turn even finishes.
   - Asks before appending a marked `require("rex_agents").setup(…)` block to `~/.config/rex/init.lua` and reloads Rex config.
   - Backfills any currently open Claude Code / Antigravity panes so they're tracked immediately.
   - Installs and starts the `local.rex-agents` LaunchAgent watcher.

Auto-updates are **enabled by default** (checked hourly in the background watcher; opt out during `setup` or via `auto_update = false` in `~/.config/rex/init.lua`). To update on demand:

```sh
rex-agents update
```

## Shortcuts & Actions

| Shortcut | Action | What it does |
| --- | --- | --- |
| `⌥⌘R` | `Agents: Resume or Reattach…` | Unified native picker: live background panes at top (`bg` / `bg · working` / `bg · done`), closed agent sessions below. Reattaches live blocks or resumes closed sessions in their original Rex session. |
| `⌥⌘B` | `Pane: Send to Background (Keep Running)` | Detaches the focused pane (and hides its tab if it was the only pane) while keeping its process running. |
| `⇧⌥⌘R` | `Agents: Archive Closed Sessions…` | Multi-select picker (`⌘Return`) to archive old closed sessions. |
| `⇧⌘P` | `Agents: Unarchive Sessions…` | Multi-select picker to restore archived sessions before they expire. |
| `⇧⌘P` | `Pane: Kill Background Panes…` | Multi-select picker to terminate detached background panes without reattaching them. |

## Configuration (`~/.config/rex/init.lua`)

Everything lives in one place inside `~/.config/rex/init.lua`:

```lua
require("rex_agents").setup({
  -- Remap any shortcut, or set to false to disable its binding:
  keys = {
    resume          = "alt+cmd+r",
    archive         = "shift+alt+cmd+r",
    background      = "alt+cmd+b",
    unarchive       = false,
    kill_background = false,
  },

  -- Recreate the original Rex session if it was destroyed (default: true)
  recreate_session = true,

  -- Auto-delete archived rows from the registry after N days (default: 30; false or 0 keeps forever).
  -- Only removes rows from rex-agents' SQLite index; Claude/Antigravity transcripts on disk are untouched.
  archive_retention_days = 30,

  -- Automatically fast-forward git updates in the background watcher (default: true; set false to opt out).
  -- Skips safely if you have uncommitted edits, local unpushed commits, or are on another branch.
  -- When new commits land, refreshes hooks/DB, reloads Rex config (if Lua changed), and restarts the watcher.
  auto_update = true,
  -- Or customize interval / remote / branch:
  -- auto_update = { enabled = true, interval_hours = 1, remote = "origin", branch = "main" },

  -- Per-agent resume defaults (default flags are empty `{}`):
  agents = {
    claude = {
      flags = { "--dangerously-skip-permissions", "--remote-control" },
    },
    antigravity = {
      bin   = "agy",
      flags = { "--dangerously-skip-permissions" },
    },

    -- Full custom command escape hatch (wrappers, sandboxes, mise, env vars):
    -- claude = {
    --   command = function(row)
    --     return { "claude", "--resume", row.id, "--model", "opus" }
    --   end,
    --   -- Set shell = false to execute directly instead of via `$SHELL -ilc "exec ..."`
    --   shell = true,
    -- },
  },
})
```

After editing `init.lua`, run:

```sh
rex config check && rex config reload
```

## CLI Commands

```sh
rex-agents doctor              # Verify Rex Server API, config, hooks, watcher, auto-update, and DB
rex-agents update              # Fast-forward git checkout, refresh hooks/config, restart watcher
rex-agents list [query]        # List tracked sessions (--all includes archived & empty)
rex-agents resume [query]      # Resume/reattach best match (delegates to init.lua config)
rex-agents archive <id...>     # Archive sessions (hidden from ⌥⌘R)
rex-agents unarchive <id...>   # Restore archived sessions
rex-agents delete <id...>      # Permanently remove rows from SQLite (prefix match supported)
rex-agents prune --days 30     # Delete archived rows older than N days
rex-agents backfill            # Scan currently live Rex panes and record running agents
rex-agents reconcile           # Force a live sync with Rex right now
```

State is stored under `$XDG_STATE_HOME/rex-agents/` (default `~/.local/state/rex-agents/agents.db` and `watch.log`).

## Uninstall

```sh
./uninstall.sh            # Stops watcher, removes hooks, symlinks, and marked init.lua block (keeps DB)
./uninstall.sh --purge    # Also deletes ~/.local/state/rex-agents/
```

## Adding Another Harness

Harness support in `bin/rex-agents` is structured around a `HARNESSES` registry (`ClaudeHarness`, `AntigravityHarness`). Implementing a new adapter (`detect`, `parse_record`, `parse_turn`, `parse_transcript_entry`, `detect_live_session`, `install_hooks`, `uninstall_hooks`) automatically integrates it with `setup`, `doctor`, `watch`, `reconcile`, and `picker`.
