# omnibus

**omni** (all harnesses) + **bus** (messaging) — a single CLI to inspect, read,
watch, and message desktop-hosted coding-agent sessions without macOS window APIs.

Built as a self-contained [uv script](https://docs.astral.sh/uv/) (Python 3.13+,
stdlib only) for both humans and coding agents (`omnibus --agent`).

## Supported Harnesses

| Property | `codex` (ChatGPT.app) | `claude:code` (Claude.app) | `claude:lam` (Claude.app Cowork) | `claude:chat` (claude.ai) |
|---|---|---|---|---|
| **Status** | Supported | Supported | Read/watch; host-resume opt-in | Not supported |
| **Canonical store** | Local SQLite + JSONL (`~/.codex`) | Local JSONL (`~/.claude/projects/<slug>/`) | Host-synced JSONL under session root | Server-only (~160 KB cache) |
| **Roster owner** | Shared SQLite (`state_*.sqlite`) | App JSON (`{Claude,Claude-3p}/claude-code-sessions/`) | App JSON (`{Claude,Claude-3p}/local-agent-mode-sessions/`) | Server |
| **Cold engine** | Bundled `codex exec resume` | Bundled `claude --resume` | Host-side bundled `claude` (app uses Linux VM) | None |
| **Live inbox** | `queue_*.sqlite` (loaded threads only) | None | None | None |
| **Active signal** | Strong (`lsof` rollout FD on desktop app-server) | Process check + transcript `mtime < 45s` + `flock` | Process check + host-sync `mtime < 45s` + `flock` | N/A |
| **UI reconciliation** | Live when loaded; on reopen when cold-woken | Transcript yes; sidebar metadata stays stale | Transcript yes; sidebar metadata stays stale | N/A |

Sessions created only via bare CLIs outside the desktop apps are out of scope.

## Quickstart

No virtualenv or install required — just `uv` on macOS:

```console
$ ./omnibus --agent                           # self-contained instructions for coding agents
$ ./omnibus harnesses                         # capability matrix & detected local installs
$ ./omnibus list                              # recent sessions across all harnesses
$ ./omnibus list -b codex --json              # filter harness + machine-readable JSON
$ ./omnibus search "auth"                     # search titles/previews across harnesses
$ ./omnibus status <id> --json                # inspect loaded/busy state and send mode
$ ./omnibus read <id> --tail 20               # read recent turns (index-backed on codex)
$ printf '%s' "Summarize the latest diff." | ./omnibus send <id> - --json
$ ./omnibus watch <id> --json                 # stream new items as JSONL
```

Optionally symlink onto your `PATH`:

```console
$ ln -s "$(pwd)/omnibus" ~/.local/bin/omnibus
```

## Correct-by-Construction Guarantees

- **Uniform blocking `send` by default.** Across `codex` (both loaded and cold
  threads) and `claude`, `omnibus send` waits for the turn to complete and returns
  the final reply. `--async` is accepted only for loaded `codex` threads (the only
  harness with a live external queue) and exits `2` everywhere else.
- **No silent wrong-target sends.** Exact IDs resolve immediately; any prefix or
  title substring matching more than one session exits `2` and lists candidates
  (as structured JSON on stderr when `--json` is set).
- **Prompts stay out of `ps`.** Both `codex exec resume` and `claude -p` receive
  prompts via stdin, and `omnibus send <id> -` / `--stdin` lets callers pipe
  arbitrary multi-line prompts without shell-escaping.
- **Explicit VM-vs-host boundary.** `claude:lam` sessions normally run inside
  Claude.app's Linux VM. `omnibus send` refuses them by default (exit `2`) unless
  `--allow-host-resume` is explicitly passed.
- **Active-writer protection.** Concurrent `omnibus` sends are serialized via
  per-session `flock`. Claude sends also refuse if another `--resume` process is
  running or the transcript was modified within the last 45s.
- **Predictable exit codes:** `0` = success, `1` = runtime/turn/I/O error,
  `2` = caller/usage/safety refusal.

## Agent Integration

Hand `omnibus` to any coding agent or coordinator and tell it to run
`omnibus --agent` once. It prints a compact, skill-like reference covering the
golden path (`list --json` → `status --json` → `read --tail --json` →
`send <id> - --json`), capability boundaries, and exit-code handling.

## Tests & Maintenance

Run the isolated unit/integration test suite (uses temp directories; never
touches real `~/.codex` or Claude data):

```console
$ ./test_omnibus.py
```

Desktop app updates can shift SQLite version suffixes, CLI flags, or session
layouts. See `.agents/skills/omnibus-maintenance/SKILL.md` for the update
survival guide, diagnostic probes, and reverse-engineering playbooks.
