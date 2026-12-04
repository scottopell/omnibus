---
name: desktop-chat
description: Read, inspect, watch, and send messages in desktop-app agent chats (Codex Desktop/ChatGPT.app threads + Claude Desktop code & Local Agent Mode sessions) programmatically via `omnibus`, without macOS window APIs. Use when interacting with desktop coding-agent chats, debugging local stores, or re-verifying behavior after ChatGPT.app / Claude.app updates.
---

# omnibus — Desktop Chat Skill & Maintenance Notes

Tool: `./omnibus` (extensionless PEP 723 uv script, Python 3.13+, stdlib only).
Run `./omnibus --agent` for the agent usage guide and `./omnibus harnesses --json` for the live capability matrix.

Verified against ChatGPT.app (`codex` 0.173.0) and Claude.app (3.6556.2, bundled `claude-code` 2.1.308) on 2026-12-04.

## CLI Surface

```
omnibus --agent
omnibus harnesses [--json]
omnibus list [-b all|codex|claude|claude:code|claude:lam] [-n 1..200] [--json]
omnibus search <term> [-b ...] [--json]
omnibus status <ref> [-b ...] [--json]
omnibus read <ref> [-b ...] [--tail N] [--json]
omnibus send <ref> [MESSAGE | -] [--stdin] [-b ...] [--async] [--timeout S] [--allow-host-resume] [--json]
omnibus watch <ref> [-b ...] [--poll S] [--json]
```

Exit codes: `0` success, `1` runtime/turn error, `2` usage/ambiguity/safety refusal.

## Six-Property Harness Model

| Property | `codex` | `claude:code` | `claude:lam` | `claude:chat` |
|---|---|---|---|---|
| Canonical store | `~/.codex` SQLite + JSONL | `~/.claude/projects/<slug>/*.jsonl` | Host-synced JSONL under `<root>/.claude/projects/` | Server-only (~160 KB cache) |
| Roster owner | `state_*.sqlite` | `claude-code-sessions/*/*/local_*.json` | `local-agent-mode-sessions/*/*/local_*.json` | Server |
| Cold engine | Bundled `codex exec resume` | Bundled `claude --resume` (version-matched) | Host-side bundled `claude` (app uses Linux VM) | None |
| Live inbox | `queue_*.sqlite` (loaded threads only) | None | None | None |
| Active signal | `lsof` rollout FD on ChatGPT.app app-server | Active `--resume` in `ps` + `mtime < 45s` + `flock` | Same (host-sync `mtime`) + `flock` | N/A |
| UI reconciles | Live when loaded; on reopen when cold-woken | Transcript yes; sidebar metadata stays stale | Transcript yes; sidebar metadata stays stale | N/A |

NOT supported: `claude:chat` (claude.ai chat mode), legacy pre-VM cowork layouts, bare-CLI sessions not in desktop registries, mid-turn injection for Claude.

## Codex Backend Internals

- **Embedded app-server**: ChatGPT.app spawns `CodexCLI.app/Contents/MacOS/codex ... app-server` as a descendant of `/Applications/ChatGPT.app/Contents/MacOS/ChatGPT` over stdio. Standalone `codex app-server daemon` is an isolated process; do not expect desktop threads there.
- **Data stores** (`$CODEX_HOME`, default `~/.codex`, WAL mode, dynamically resolved to highest numeric suffix):
  - `state_*.sqlite` (`threads` table — sidebar metadata, `rollout_path`) — read-only.
  - `thread_history_*.sqlite` (`thread_items`, `thread_turns`) — read-only.
  - `queue_*.sqlite` (`queued_items` + trigger `queued_items_revision_after_insert`) — READ + WRITE.
- **Rules**: NEVER write to `state_*` or `thread_history_*` and NEVER `CREATE INDEX` on app-owned DBs.
- **Send paths** (both block and return the reply by default):
  1. **Loaded thread** (rollout FD held by ChatGPT.app's app-server): atomic `BEGIN IMMEDIATE` insert into `queued_items` with `{"UserInput": {"content": [{"type": "text", "text": ..., "text_elements": []}], "client_id": "<uuid>"}}`. Wait loop polls `idx_thread_items_user_messages` (`rollout_ordinal > pre_ordinal`) for `clientId`, then `thread_turns` PK until terminal status, then reads `final_agent_item_id`. `--async` returns immediately after enqueue.
  2. **Cold thread**: acquires per-session `flock`, re-checks loaded state, then runs bundled `codex exec resume <id> --skip-git-repo-check -o <tmpfile> -` with prompt on stdin. `--async` is refused (exit 2).

## Claude Backend Internals

- **Registries** under `~/Library/Application Support/{Claude,Claude-3p}/` (both first-party `1p` and gateway third-party `3p` roots scanned automatically; `CLAUDE_APP_SUPPORT` accepts a pathsep-separated override):
  - `claude-code-sessions/<org>/<acct>/local_*.json` (`claude:code`)
  - `local-agent-mode-sessions/<org>/<acct>/local_*.json` (`claude:lam`)
- **Transcript lookup**:
  - `claude:code`: `~/.claude/projects/<slug>/<cliSessionId>.jsonl` where `<slug>` replaces every non-alphanumeric char in `cwd` with `-` (`re.sub(r"[^A-Za-z0-9]", "-", cwd)`).
  - `claude:lam`: record `cwd` points at `<root>/outputs` (fallback: `<shortId>` dir beside `local_<uuid>.json`); transcript lives under `<root>/.claude/projects/*/<cliSessionId>.jsonl` (read/watch fallback: `<root>/audit.jsonl`); resume sets `CLAUDE_CONFIG_DIR=<root>/.claude`.
- **CLI version lock**: prefers the bundled CLI from the session's own app-support root (`Claude` vs `Claude-3p`), selecting the highest numeric version under `claude-code/<ver>/<hash>/claude.app/Contents/MacOS/claude` (older PATH `claude` binaries fail to resume newer app sessions).
- **Send safety**: refuses `--async` (exit 2), refuses `claude:lam` without `--allow-host-resume` (exit 2), acquires per-session `flock`, refuses if another `--resume <id>` process is running or transcript `mtime < 45s` (exit 2). Prompt always passed on stdin (`claude --resume <id> -p --output-format json`).

## Post-Update Verification Checklist

Run after ChatGPT.app or Claude.app updates:

1. **Automated unit suite**: `./test_omnibus.py` (must be 100% green).
2. **Discovery & status**: `./omnibus harnesses --json`, `./omnibus list --json` (confirm `✓` disk markers and expected `loaded`/`cold` states).
3. **Codex schema & query plans**:
   - `sqlite3 ~/.codex/queue_*.sqlite '.schema queued_items'` — verify columns + `queued_items_revision_after_insert` trigger.
   - `EXPLAIN QUERY PLAN` on `list` (`idx_threads_visible_recency_at_ms`), `read` (`idx_thread_items_page`), `watch` (`idx_thread_items_updated_page`), and `send` wait (`idx_thread_items_user_messages`, `sqlite_autoindex_thread_turns_1`). No `SCAN`.
   - Reference payload diff: run bundled `codex queue --thread <busy-id> --message verify` and compare `payload_json` against `_cx_enqueue`.
4. **Live round-trip**: send to a loaded codex thread (`omnibus send <id> "reply ok" --json`) and an idle `claude:code` session; confirm replies and `rc=0`.

## Verified Dead Ends (Do Not Retry)

- `claude.ai` chat-mode: server-side only; no local transcripts or IPC.
- `SendUserMessage` / `--brief`: agent→user only, not external injection.
- `claude://` and `codex://` URL schemes: open UI views only; do not carry messages or wake unloaded Codex queues.
- `~/.codex/ipc/ipc.sock`: 4-byte-LE framed routed pub-sub between registered Electron windows; passive listeners receive zero frames.
- `/tmp/codex-app-tools/*.sock`: rejected at connect with `untrusted-process-ancestry` by native peer-authorizer addon.

## Reverse-Engineering Pointers

- ChatGPT.app asar: `npx asar extract /Applications/ChatGPT.app/Contents/Resources/app.asar /tmp/codex-asar`
- Claude.app asar: `npx asar extract /Applications/Claude.app/Contents/Resources/app.asar /tmp/claude-asar`
- Codex app-server schemas: `<bundled-codex> app-server generate-json-schema --out /tmp/codex-schema`
- ChatGPT.app logs: `~/Library/Logs/com.openai.codex/` and `~/.codex/logs_*.sqlite`
