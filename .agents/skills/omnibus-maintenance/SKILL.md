---
name: omnibus-maintenance
description: Diagnose, repair, and re-verify `omnibus` when ChatGPT.app (Codex Desktop) or Claude.app (Claude Code / Local Agent Mode / Claude-3p) updates change on-disk layouts, SQLite schemas, bundled CLI flags, or process topology. Use when `omnibus` breaks after an app update, when adding a new desktop harness, or when auditing query plans and safety invariants.
---

# omnibus Maintenance & Update Survival Guide

`omnibus` rides on undocumented desktop-app storage and bundled CLI binaries.
Updates to ChatGPT.app and Claude.app will drift these surfaces in unpredictable
ways. This skill captures the load-bearing invariants, fast diagnostic probes,
and reverse-engineering playbooks so future fixes start from facts instead of
rediscovery.

## Last-Verified Baseline

| Harness | App / CLI Version | Date |
|---|---|---|
| `codex` | ChatGPT.app, bundled `codex` `0.173.0` | 2026-12-04 |
| `claude:code` / `claude:lam` | Claude.app `3.6556.2`, bundled `claude-code` `2.1.308` | 2026-12-04 |

Update this table whenever you re-verify after a desktop app release.

## Six Load-Bearing Invariants

Every harness in `omnibus` depends on six properties. When an update breaks
something, identify which row moved:

1. **Canonical store**: where transcript records live (`~/.codex/*.sqlite`,
   `~/.claude/projects/<slug>/*.jsonl`, or LAM session-root `.claude/projects/` / `audit.jsonl`).
2. **Roster / metadata owner**: where the sidebar list and `cwd` live (`state_*.sqlite`,
   `{Claude,Claude-3p}/{claude-code-sessions,local-agent-mode-sessions}/*/*/local_*.json`).
3. **Cold engine**: bundled CLI binary path, version lock, stdin prompt flag,
   and JSON/last-message output flags.
4. **Live external inbox**: `queue_*.sqlite` + revision trigger (Codex loaded
   threads only; Claude has none).
5. **Active-writer signal**: how `omnibus` tells whether the desktop app holds
   a session (`lsof` rollout FD on ChatGPT.app's app-server; `ps` `--resume` +
   transcript `mtime < 45s` + `flock` for Claude).
6. **UI reconciliation**: how the app reflects external writes (Codex live when
   loaded, on reopen when cold; Claude transcript updates, sidebar JSON stays stale).

## Symptom → First Probe

| Symptom | Most Likely Drift | First Probe |
|---|---|---|
| `codex` commands fail with `no *_*.sqlite` or missing column | DB version suffix bumped or column renamed | `ls -la ~/.codex/*.sqlite` and `sqlite3 ~/.codex/state_*.sqlite '.schema threads'` |
| `codex send` on loaded thread hangs / never drains | Queue payload changed, revision trigger renamed, or app-server binary/ancestry path changed | Run bundled `codex queue --thread <id> --message probe` and inspect `queued_items` + `cx_desktop_app_server_pids()` |
| `codex send` wakes cold thread even while open in UI | `ChatGPT.app` renamed executable/helper or stopped holding rollout FD open | `ps -eo pid,ppid,command \| grep -iE 'chatgpt\|codex'` and `lsof -p <app-server-pid> -Fn \| grep rollout` |
| `codex read` or `watch` gets slow or misses items | Index renamed or `updated_at_ordinal` / `item_type` changed | Run `EXPLAIN QUERY PLAN` check below + `SELECT DISTINCT item_type FROM thread_items` |
| `claude list` misses sessions or shows `✗` | App moved data dir (e.g. new `-3p` variant), changed `local_*.json` schema, or changed LAM dir layout | `ls -d ~/Library/"Application Support"/*Claude*` and inspect one `local_*.json` |
| `claude send` fails with `No conversation found` | Bundled CLI path moved (fell back to older PATH `claude`), cwd slug rule changed, or LAM `CLAUDE_CONFIG_DIR` moved | Compare `omnibus`'s `cl_binary()` output against `find ~/Library/"Application Support"/Claude* -name claude` |
| `claude send` fails on JSON parse or missing `result` | `--output-format json` envelope changed | Run bundled `claude -p --output-format json` on a throwaway dir and inspect stdout |
| `claude watch` misses or misrenders turns | JSONL record `type` or `message.content` block shapes changed | `tail -n 20 <transcript.jsonl>` and check `type` + `message.content` keys |

## Playbook: Re-Deriving Codex / ChatGPT.app Truth

1. **Inspect live process tree & FDs** (confirms whether ChatGPT.app's embedded
   app-server moved, or whether it finally opened a joinable socket):
   ```bash
   ps -eo pid,ppid,command | grep -iE 'ChatGPT|CodexCLI|app-server' | grep -v grep
   lsof -U 2>/dev/null | grep -iE 'codex|ipc\.sock|app-server-control'
   ```
2. **Capture the canonical queue payload from the official CLI** (never guess
   payload JSON after an update):
   ```bash
   CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
   "$CODEX" queue --thread <busy-or-unloaded-id> --message "schema-check"
   sqlite3 ~/.codex/queue_*.sqlite "SELECT id, thread_id, payload_json, queue_order FROM queued_items ORDER BY created_at_ms DESC LIMIT 3"
   sqlite3 ~/.codex/queue_*.sqlite ".schema"
   ```
   Verify `queued_items` columns and the `queued_items_revision_after_insert` trigger.
3. **Check Codex SQLite schemas & indexes** (every query must stay `SEARCH ... USING INDEX`, never `SCAN` except title `LIKE`):
   ```bash
   sqlite3 ~/.codex/state_*.sqlite "EXPLAIN QUERY PLAN SELECT id, title, cwd, recency_at_ms, is_pinned, rollout_path FROM threads WHERE archived = 0 AND preview != '' ORDER BY recency_at_ms DESC LIMIT 20"
   sqlite3 ~/.codex/state_*.sqlite "EXPLAIN QUERY PLAN SELECT id FROM threads WHERE id GLOB '01a1*'"
   sqlite3 ~/.codex/thread_history_*.sqlite "EXPLAIN QUERY PLAN SELECT item_json FROM thread_items WHERE thread_id = 'x' AND item_type != 'reasoning' ORDER BY rollout_ordinal DESC LIMIT 20"
   sqlite3 ~/.codex/thread_history_*.sqlite "EXPLAIN QUERY PLAN SELECT item_id, updated_at_ordinal, item_json FROM thread_items WHERE thread_id = 'x' AND item_type != 'reasoning' AND updated_at_ordinal > 0 ORDER BY rollout_ordinal ASC"
   sqlite3 ~/.codex/thread_history_*.sqlite "EXPLAIN QUERY PLAN SELECT turn_id, item_json FROM thread_items WHERE thread_id = 'x' AND item_type = 'userMessage' AND rollout_ordinal > 0 ORDER BY rollout_ordinal ASC"
   sqlite3 ~/.codex/thread_history_*.sqlite "EXPLAIN QUERY PLAN SELECT status, final_agent_item_id FROM thread_turns WHERE thread_id = 'x' AND turn_id = 'y'"
   ```
4. **Regenerate app-server protocol schemas** (shows all JSON-RPC methods & types):
   ```bash
   "$CODEX" app-server generate-json-schema --out /tmp/codex-schema
   ```
5. **Check app-server & desktop logs**:
   - `~/.codex/logs_*.sqlite` (`logs` table: `ts`, `level`, `target`, `feedback_log_body`; useful targets: `codex_app_server::message_processor`, `codex_app_server::outgoing_message`).
   - `~/Library/Logs/com.openai.codex/YYYY/MM/DD/*.log`.
6. **Inspect Electron main bundle** (only when IPC/launch behavior changes):
   ```bash
   npx --yes asar extract /Applications/ChatGPT.app/Contents/Resources/app.asar /tmp/codex-asar
   ```
   Look in `.vite/build/` for `ipc.sock`, `dynamic-app-tools-native-pipe`, `app-server-control`.

## Playbook: Re-Deriving Claude.app (`Claude` & `Claude-3p`) Truth

1. **Locate all app-support roots & bundled CLIs**:
   ```bash
   ls -ld ~/Library/"Application Support"/*Claude*
   find ~/Library/"Application Support"/*Claude*/claude-code -maxdepth 5 -name claude -type f 2>/dev/null
   ```
   Remember the **version lock**: older PATH `claude` binaries can fail to resume
   transcripts written by a newer desktop-bundled CLI (`2.1.220` failed on `2.1.308`).
   Always prefer the bundled CLI from the session's own app-support root (`1p` vs `3p`).
2. **Verify registry records & transcript geometry**:
   - `claude:code`: `{Claude,Claude-3p}/claude-code-sessions/<org>/<acct>/local_*.json`
     → transcript in `~/.claude/projects/<slug>/<cliSessionId>.jsonl`, where `<slug>`
     replaces every `[^A-Za-z0-9]` in `cwd` with `-`.
   - `claude:lam`: `{Claude,Claude-3p}/local-agent-mode-sessions/<org>/<acct>/local_*.json`
     → `cwd` points at `<root>/outputs` (fallback: `<shortId>` dir beside `local_*.json`);
     transcript at `<root>/.claude/projects/*/<cliSessionId>.jsonl` (read fallback: `<root>/audit.jsonl`);
     host resume requires `CLAUDE_CONFIG_DIR=<root>/.claude` and `cwd=<record cwd>`.
3. **Check live Claude Desktop child processes**:
   ```bash
   ps -eo pid,ppid,command | grep -E 'claude-code/.*/claude' | grep -v grep | cut -c1-140
   ```
   Desktop-spawned Code sessions run under `/Applications/Claude.app/Contents/Helpers/disclaimer`
   with `--input-format stream-json`; their `cwd` (`lsof -a -d cwd -Fn -p <pid>`) maps to `app_loaded`.
4. **Inspect Electron bundle** (when registry layout or URL schemes change):
   ```bash
   npx --yes asar extract /Applications/Claude.app/Contents/Resources/app.asar /tmp/claude-asar
   ```
   Grep `.vite/build/index.chunk-*.js` for `claude-code-sessions`, `local-agent-mode-sessions`,
   `cliSessionId`, `audit.jsonl`, `Claude-3p`.

## Hard Guardrails (Never Violate)

- **Never write to `~/.codex/state_*.sqlite` or `thread_history_*.sqlite`** — those
  are exclusively owned by the app-server (enforced by `.codex/thread-writer-locks/`).
  Always open reads with `file:...?mode=ro` URI mode.
- **Never `CREATE INDEX` on app-owned SQLite DBs** — can break the app's own `sqlx` migrations.
- **Never call `sqlite3.connect(path)` for write without verifying the DB exists** —
  if an update bumps `queue_1.sqlite` → `queue_2.sqlite`, connecting to a hardcoded
  missing path mints a stray 0-byte DB inside `~/.codex`.
- **Keep queue write transactions tiny** (`BEGIN IMMEDIATE` → probe `MAX(queue_order)`
  → `INSERT` → `COMMIT` → close) so WAL checkpoints and the app-server never stall.
- **Keep prompts out of `argv`** (use stdin `-` for both `codex exec resume` and
  `claude -p`) and kill process groups on timeout (`start_new_session=True`, `SIGTERM` then `SIGKILL`).
- **Preserve public-repo hygiene**: never commit personal usernames, emails,
  internal hostnames, or real session titles/UUIDs into code, tests, or docs.

## Known Dead Ends — And What Would Reopen Them

Do not burn time re-testing these unless you see the specific reopening signal:

- **`claude:chat` (claude.ai tab)**: server-side only (`IndexedDB` is ~160 KB auth/UI cache).
  *Reopens only if* Claude.app starts persisting chat transcripts locally or ships a local API.
- **`~/.codex/ipc/ipc.sock`**: 4-byte LE length-prefixed routed pub-sub for registered
  Electron windows; passive clients receive zero frames. *Reopens only if* live token-delta
  streaming is needed and the client-registration handshake is documented or reverse-engineered.
- **`/tmp/codex-app-tools/*.sock`**: gated by `browser-use-peer-authorization.node`
  (`untrusted-process-ancestry`). *Reopens only if* OpenAI removes ancestry gating.
- **Standalone `codex app-server daemon`**: isolated process world unless ChatGPT.app
  actually attaches to `~/.codex/app-server-control/app-server-control.sock`.
  *Reopens if* that socket starts existing while ChatGPT.app is running — if it ever does,
  `codex app-server proxy` could replace both the SQLite queue and `exec resume` paths.
- **`claude://` & `codex://` URL schemes**: UI navigation only; cannot carry messages
  or drain unloaded Codex queues.
- **`claude --brief` / `SendUserMessage`**: agent→user notification, not external input.

## Verification Checklist Before Committing Any Fix

1. Run isolated unit/integration tests: `./test_omnibus.py` (add a regression test for whatever drifted).
2. Run `./omnibus harnesses --json` and `./omnibus list -n 10 --json` — verify valid JSON and expected profiles/loaded states.
3. Re-run the `EXPLAIN QUERY PLAN` checks above if any Codex SQL changed.
4. Live round-trip (on a disposable test thread/session):
   - Loaded `codex`: `printf 'reply ok' | ./omnibus send <id> - --json` (confirm `status=completed`, `engine=desktop_app_server`).
   - Cold `codex`: same on an unloaded thread (confirm `engine=ephemeral_codex_cli`).
   - Idle `claude:code`: same (confirm `engine=bundled_claude_cli`).
5. Update the **Last-Verified Baseline** table at the top of this skill.
