---
name: desktop-chat
description: Read, inspect, watch, and send messages in desktop-app agent chats (ChatGPT.app Codex threads + Claude.app Claude Code & Local Agent Mode sessions) via `omnibus`, without macOS window APIs. Use when interacting with desktop coding-agent chats. For debugging breakage after app updates, use `omnibus-maintenance`.
---

# desktop-chat (using `omnibus`)

Run `./omnibus --agent` for the canonical agent usage guide and
`./omnibus harnesses --json` for the live capability matrix.

## Golden Path

```bash
./omnibus list --json
./omnibus status <id> --json
./omnibus read <id> --tail 20 --json
printf '%s' "$MSG" | ./omnibus send <id> - --json
./omnibus watch <id> --json
```

## Key Contracts

- Target sessions by **full ID** from `list` / `search` (ambiguous prefixes or
  duplicate titles fail with exit code `2` and return structured candidates).
- `send` blocks and returns `{status, engine, session_id, reply, duration_s}` by
  default across all supported harnesses (`codex`, `claude:code`, `claude:lam`).
- `--async` is supported only on loaded `codex` threads; exits `2` everywhere else.
- `claude:lam` (Cowork) runs inside a Linux VM in Claude.app; `send` refuses it
  by default (exit `2`) unless `--allow-host-resume` is explicitly passed.
- `claude:chat` (claude.ai tab) is unsupported (server-side only).
- Exit codes: `0` success, `1` runtime/turn error, `2` usage/ambiguity/safety refusal.

For app-update drift, SQLite schema checks, and reverse-engineering playbooks,
see `.agents/skills/omnibus-maintenance/SKILL.md`.
