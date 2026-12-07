#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Self-contained tests for omnibus (uses isolated temp dirs; never touches live state)."""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

OMNIBUS_PATH = Path(__file__).resolve().parent / "omnibus"


def load_omnibus():
    loader = importlib.machinery.SourceFileLoader("omnibus_mod", str(OMNIBUS_PATH))
    spec = importlib.util.spec_from_loader("omnibus_mod", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["omnibus_mod"] = mod
    loader.exec_module(mod)
    return mod


omnibus = load_omnibus()


def make_fixture(root: Path) -> dict[str, str]:
    """Create isolated fake Codex SQLite DBs and Claude registries/transcripts."""
    cx = root / "codex_home"
    cl_app = root / "claude_app"
    cl_cfg = root / "claude_cfg"
    work_a = root / "work_a"
    work_b = root / "work_b"
    for d in (cx, cl_app, cl_cfg, work_a, work_b):
        d.mkdir(parents=True, exist_ok=True)

    # Codex DBs (also test version suffix sorting: state_5 + state_12 -> picks 12)
    (cx / "state_5.sqlite").touch()
    state_db = cx / "state_12.sqlite"
    with contextlib.closing(sqlite3.connect(state_db)) as con:
        con.execute(
            "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INT, updated_at INT, "
            "source TEXT, model_provider TEXT, cwd TEXT, title TEXT, sandbox_policy TEXT, approval_mode TEXT, "
            "archived INT DEFAULT 0, first_user_message TEXT DEFAULT '', preview TEXT DEFAULT '', "
            "recency_at_ms INT DEFAULT 0, is_pinned INT DEFAULT 0)"
        )
        con.execute(
            "INSERT INTO threads (id, rollout_path, created_at, updated_at, source, model_provider, cwd, title, "
            "sandbox_policy, approval_mode, archived, first_user_message, preview, recency_at_ms, is_pinned) VALUES "
            "(?, ?, 1, 1, 'vscode', 'oai', ?, 'Alpha shared title', '', '', 0, 'hello', 'hello', 2000000, 1), "
            "(?, ?, 1, 1, 'vscode', 'oai', ?, 'Beta unique codex', '', '', 0, 'world', 'world', 1000000, 0)",
            ("01a1eeee-0001-7000-8000-000000000001", str(cx / "r1.jsonl"), str(work_a),
             "01a1eeee-0002-7000-8000-000000000002", str(cx / "r2.jsonl"), str(work_b)),
        )
        con.commit()

    hist_db = cx / "thread_history_1.sqlite"
    with contextlib.closing(sqlite3.connect(hist_db)) as con:
        con.execute(
            "CREATE TABLE thread_turns (thread_id TEXT, turn_id TEXT, rollout_ordinal INT, status TEXT, "
            "error_json TEXT, started_at INT, completed_at INT, final_agent_item_id TEXT, "
            "PRIMARY KEY (thread_id, turn_id))"
        )
        con.execute(
            "CREATE TABLE thread_items (thread_id TEXT, turn_id TEXT, item_id TEXT, rollout_ordinal INT, "
            "created_at_ms INT, item_json TEXT, item_type TEXT, updated_at_ordinal INT, "
            "PRIMARY KEY (thread_id, turn_id, item_id))"
        )
        con.execute(
            "INSERT INTO thread_turns VALUES (?, 't1', 1, 'completed', NULL, 100, 101, 'a1')",
            ("01a1eeee-0001-7000-8000-000000000001",),
        )
        con.execute(
            "INSERT INTO thread_items VALUES (?, 't1', 'u1', 1, 1000, ?, 'userMessage', 1)",
            ("01a1eeee-0001-7000-8000-000000000001", json.dumps({
                "type": "userMessage",
                "content": [{"type": "localImage", "path": "/tmp/x.png"}],
            })),
        )
        con.execute(
            "INSERT INTO thread_items VALUES (?, 't1', 'r1', 2, 1001, ?, 'reasoning', 2)",
            ("01a1eeee-0001-7000-8000-000000000001", json.dumps({"type": "reasoning", "text": "secret"})),
        )
        con.execute(
            "INSERT INTO thread_items VALUES (?, 't1', 'a1', 3, 1002, ?, 'agentMessage', 3)",
            ("01a1eeee-0001-7000-8000-000000000001", json.dumps({
                "type": "agentMessage", "phase": "final_answer", "text": "done",
            })),
        )
        con.commit()

    # Claude code session (with dot in path to test cl_slug)
    dot_work = root / "user.name" / "repo.git"
    dot_work.mkdir(parents=True, exist_ok=True)
    code_reg = cl_app / "claude-code-sessions" / "org1" / "acct1"
    code_reg.mkdir(parents=True, exist_ok=True)
    code_id = "11111111-2222-4333-8444-555555555555"
    (code_reg / "local_aaaa.json").write_text(json.dumps({
        "sessionId": "local_aaaa",
        "cliSessionId": code_id,
        "title": "Alpha shared title",
        "cwd": str(dot_work),
        "lastActivityAt": 3000000,
    }))
    proj_dir = cl_cfg / "projects" / omnibus.cl_slug(str(dot_work))
    proj_dir.mkdir(parents=True, exist_ok=True)
    code_jsonl = proj_dir / f"{code_id}.jsonl"
    code_jsonl.write_text(
        json.dumps({"type": "user", "uuid": "u1", "message": {"content": "hi claude"}}) + "\n"
        + json.dumps({"type": "assistant", "uuid": "a1", "message": {"content": [{"type": "thinking", "thinking": "..."}]}}) + "\n"
        + json.dumps({"type": "assistant", "uuid": "a2", "message": {"content": [
            {"type": "text", "text": "para 1"}, {"type": "text", "text": "para 2"}
        ]}}) + "\n"
    )
    old_t = time.time() - 300
    os.utime(code_jsonl, (old_t, old_t))

    # Claude LAM session
    lam_reg = cl_app / "local-agent-mode-sessions" / "org1" / "acct1"
    lam_root = lam_reg / "deadbeef"
    lam_out = lam_root / "outputs"
    lam_proj = lam_root / ".claude" / "projects" / "session"
    for d in (lam_out, lam_proj):
        d.mkdir(parents=True, exist_ok=True)
    lam_id = "22222222-3333-4444-8555-666666666666"
    (lam_reg / "local_deadbeef.json").write_text(json.dumps({
        "sessionId": "local_deadbeef",
        "cliSessionId": lam_id,
        "title": "LAM unique task",
        "cwd": str(lam_out),
        "lastActivityAt": 2500000,
    }))
    lam_jsonl = lam_proj / f"{lam_id}.jsonl"
    lam_jsonl.write_text(
        json.dumps({"type": "user", "uuid": "lu1", "message": {"content": "lam hello"}}) + "\n"
    )
    os.utime(lam_jsonl, (old_t, old_t))

    env = dict(os.environ)
    env["CODEX_HOME"] = str(cx)
    env["CLAUDE_APP_SUPPORT"] = str(cl_app)
    env["CLAUDE_USER_CONFIG"] = str(cl_cfg)
    return env


class OmnibusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = make_fixture(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args: str, stdin_data: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(OMNIBUS_PATH), *args],
            env=self.env,
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_agent_mode_and_harnesses(self):
        r = self.run_cli("--agent")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Golden Path for Agents", r.stdout)

        r2 = self.run_cli("harnesses", "--json")
        self.assertEqual(r2.returncode, 0)
        d = json.loads(r2.stdout)
        ids = [h["id"] for h in d["harnesses"]]
        self.assertEqual(ids, ["codex", "claude:code", "claude:lam", "claude:chat"])

    def test_unified_list_and_flag_positions(self):
        r1 = self.run_cli("list", "--json")
        r2 = self.run_cli("--json", "list")
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r2.returncode, 0)
        s1 = json.loads(r1.stdout)["sessions"]
        s2 = json.loads(r2.stdout)["sessions"]
        self.assertEqual([x["id"] for x in s1], [x["id"] for x in s2])
        self.assertEqual(len(s1), 4)
        # Sorted newest first: claude:code (3M), claude:lam (2.5M), codex1 (2M), codex2 (1M)
        self.assertEqual([x["harness"] for x in s1], ["claude:code", "claude:lam", "codex", "codex"])

    def test_ambiguity_refusal_prefix_and_title(self):
        # Prefix matches 2 codex threads -> exit 2 + candidates JSON on stderr
        r = self.run_cli("read", "01a1eeee", "--json")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        err = json.loads(r.stderr)
        self.assertEqual(len(err["candidates"]), 2)

        # Duplicate title across codex + claude:code -> exit 2
        r2 = self.run_cli("read", "Alpha shared title", "--json")
        self.assertEqual(r2.returncode, 2)
        err2 = json.loads(r2.stderr)
        self.assertEqual({c["harness"] for c in err2["candidates"]}, {"codex", "claude:code"})

        # Narrowing with -b resolves uniquely
        r3 = self.run_cli("read", "Alpha shared title", "-b", "claude:code", "--json")
        self.assertEqual(r3.returncode, 0)
        items = json.loads(r3.stdout)["items"]
        self.assertEqual([i["text"] for i in items], ["hi claude", "para 1\n\npara 2"])

    def test_codex_read_excludes_reasoning_and_shows_image(self):
        r = self.run_cli("read", "01a1eeee-0001", "--json")
        self.assertEqual(r.returncode, 0)
        items = json.loads(r.stdout)["items"]
        self.assertEqual([i["type"] for i in items], ["userMessage", "agentMessage"])
        self.assertEqual(items[0]["text"], "[image]")
        self.assertEqual(items[1]["text"], "done")

    def test_missing_queue_db_never_creates_stray_file(self):
        # queue_*.sqlite does not exist in fixture; unloaded codex + --async refuses cleanly
        r = self.run_cli("send", "01a1eeee-0002", "hello", "--async")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(list((self.root / "codex_home").glob("queue_*.sqlite")), [])

    def test_lam_send_refused_without_flag(self):
        r = self.run_cli("send", "22222222-3333", "hello")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--allow-host-resume", r.stderr)

    def test_claude_async_and_busy_refused(self):
        r = self.run_cli("send", "11111111-2222", "hello", "--async")
        self.assertEqual(r.returncode, 2)

        # Touch transcript so mtime < 45s -> busy refusal
        proj = next((self.root / "claude_cfg" / "projects").iterdir())
        tfile = proj / "11111111-2222-4333-8444-555555555555.jsonl"
        os.utime(tfile, None)
        r2 = self.run_cli("send", "11111111-2222", "hello")
        self.assertEqual(r2.returncode, 2)
        self.assertIn("45s", r2.stderr)

    def test_bad_flags_exit_2(self):
        for args in [
            ("list", "-n", "0"),
            ("list", "-n", "999"),
            ("read", "Beta unique codex", "--tail", "0"),
            ("watch", "Beta unique codex", "--poll", "nan"),
            ("send", "Beta unique codex", "   "),
            ("send", "Beta unique codex", "hi", "--stdin"),
        ]:
            r = self.run_cli(*args)
            self.assertEqual(r.returncode, 2, f"expected exit 2 for {args}, got {r.returncode}: {r.stderr}")

    def test_cl_binary_numeric_version_sort(self):
        for ver in ("2.1.9", "2.1.308", "2.10.1"):
            p = self.root / "claude_app" / "claude-code" / ver / "abc" / "claude.app" / "Contents" / "MacOS" / "claude"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        old_env = os.environ.get("CLAUDE_APP_SUPPORT")
        try:
            os.environ["CLAUDE_APP_SUPPORT"] = str(self.root / "claude_app")
            chosen = omnibus.cl_binary()
            self.assertIn("/2.10.1/", chosen)
        finally:
            if old_env is None:
                os.environ.pop("CLAUDE_APP_SUPPORT", None)
            else:
                os.environ["CLAUDE_APP_SUPPORT"] = old_env

    def test_cl_parse_line_variants(self):
        # tool_result only -> skipped
        tr_only = json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}})
        self.assertIsNone(omnibus.cl_parse_line(tr_only))
        # tool_result + text -> text preserved
        tr_text = json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "content": "ok"}, {"type": "text", "text": "follow-up"}
        ]}})
        self.assertEqual(omnibus.cl_parse_line(tr_text)["text"], "follow-up")
        # null message -> safe None
        self.assertIsNone(omnibus.cl_parse_line(json.dumps({"type": "user", "message": None})))
        # sidechain -> skipped
        self.assertIsNone(omnibus.cl_parse_line(json.dumps({"type": "user", "isSidechain": True, "message": {"content": "x"}})))

    def test_session_lock_rejects_concurrent_holder(self):
        with omnibus.session_lock("unit-test-lock"):
            with self.assertRaises(omnibus.OmnibusError) as ctx:
                with omnibus.session_lock("unit-test-lock"):
                    pass
            self.assertEqual(ctx.exception.code, 2)

    def test_ro_closes_fds_and_handles_special_path_chars(self):
        # Bracket + question-mark in CODEX_HOME tests glob.escape + SQLite URI quoting
        weird = self.root / "dir[1]?x"
        weird.mkdir()
        db = weird / "state_1.sqlite"
        with contextlib.closing(sqlite3.connect(db)) as con:
            con.execute("CREATE TABLE t (x INT)")
            con.execute("INSERT INTO t VALUES (42)")
            con.commit()
        old = os.environ.get("CODEX_HOME")
        try:
            os.environ["CODEX_HOME"] = str(weird)
            self.assertEqual(omnibus.cx_db("state"), str(db))
            base_fds = len(os.listdir("/dev/fd"))
            for _ in range(30):
                with omnibus.ro(str(db)) as con:
                    self.assertEqual(con.execute("SELECT x FROM t").fetchone()[0], 42)
            after_fds = len(os.listdir("/dev/fd"))
            self.assertLessEqual(after_fds - base_fds, 2, f"FD leak detected: {base_fds} -> {after_fds}")
        finally:
            if old is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = old

    def test_audit_jsonl_skips_replay_and_synthetic_and_blocks_send(self):
        cl_3p = self.root / "Claude-3p"
        lam_reg = cl_3p / "local-agent-mode-sessions" / "org1" / "acct1"
        lam_root = lam_reg / "12345678"
        (lam_root / "outputs").mkdir(parents=True, exist_ok=True)
        lam_id = "44444444-5555-4666-8777-888888888888"
        (lam_reg / "local_12345678-0000-4000-8000-000000000000.json").write_text(json.dumps({
            "sessionId": "local_12345678-0000-4000-8000-000000000000",
            "cliSessionId": lam_id,
            "title": "Audit only LAM",
            "cwd": str(lam_root / "outputs"),
            "lastActivityAt": 4100000,
        }))
        audit = lam_root / "audit.jsonl"
        audit.write_text(
            json.dumps({"type": "user", "uuid": "u1", "client_platform": "desktop_app", "message": {"content": "real prompt"}}) + "\n"
            + json.dumps({"type": "user", "uuid": "u1", "isReplay": True, "message": {"content": "real prompt"}}) + "\n"
            + json.dumps({"type": "user", "uuid": "u2", "isSynthetic": True, "message": {"content": "internal"}}) + "\n"
            + json.dumps({"type": "assistant", "uuid": "a1", "message": {"content": [{"type": "text", "text": "reply"}]}}) + "\n"
        )
        old_t = time.time() - 300
        os.utime(audit, (old_t, old_t))
        self.env["CLAUDE_APP_SUPPORT"] = os.pathsep.join([str(self.root / "claude_app"), str(cl_3p)])

        # Read deduplicates isReplay and skips isSynthetic
        r = self.run_cli("read", lam_id, "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual([i["text"] for i in json.loads(r.stdout)["items"]], ["real prompt", "reply"])

        # Status reports send_ready=False and send refuses even with --allow-host-resume
        st = json.loads(self.run_cli("status", lam_id, "--json").stdout)
        self.assertFalse(st["send_ready"])
        self.assertIn("audit.jsonl", st["send_blocker"])

        r_send = self.run_cli("send", lam_id, "hi", "--allow-host-resume", "--json")
        self.assertEqual(r_send.returncode, 2)
        self.assertIn("audit.jsonl", json.loads(r_send.stderr)["error"])

    def test_archived_claude_excluded_from_list_and_prefix_but_exact_id_works(self):
        code_reg = self.root / "claude_app" / "claude-code-sessions" / "org1" / "acct1"
        arch_id = "11111111-9999-4333-8444-555555555555"
        (code_reg / "local_arch.json").write_text(json.dumps({
            "sessionId": "local_arch",
            "cliSessionId": arch_id,
            "title": "Alpha shared title",
            "cwd": str(self.root / "work_a"),
            "lastActivityAt": 9000000,
            "isArchived": True,
        }))
        # List excludes archived
        ids = [s["id"] for s in json.loads(self.run_cli("list", "-b", "claude", "--json").stdout)["sessions"]]
        self.assertNotIn(arch_id, ids)
        # Prefix `11111111` still resolves unambiguously to the active session (not blocked by archived)
        st = json.loads(self.run_cli("status", "11111111", "-b", "claude", "--json").stdout)
        self.assertEqual(st["id"], "11111111-2222-4333-8444-555555555555")
        # Exact archived ID still resolves when requested explicitly
        st2 = json.loads(self.run_cli("status", arch_id, "-b", "claude", "--json").stdout)
        self.assertEqual(st2["id"], arch_id)

    def test_json_argparse_error_is_valid_json_on_stderr(self):
        r = self.run_cli("--json", "list", "--bogus-flag")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        err = json.loads(r.stderr)
        self.assertEqual(err["exit_code"], 2)
        self.assertIn("--bogus-flag", err["error"])

    def test_claude_3p_discovery_profile_and_audit_fallback(self):
        # Add a second root named Claude-3p alongside the 1p root via pathsep
        cl_3p = self.root / "Claude-3p"
        lam_reg = cl_3p / "local-agent-mode-sessions" / "org1" / "acct1"
        lam_root = lam_reg / "cafebabe"
        lam_root.mkdir(parents=True, exist_ok=True)
        lam3p_id = "33333333-4444-4555-8666-777777777777"
        (lam_reg / "local_cafebabe-0000-4000-8000-000000000000.json").write_text(json.dumps({
            "sessionId": "local_cafebabe-0000-4000-8000-000000000000",
            "cliSessionId": lam3p_id,
            "title": "Gateway 3P session",
            "cwd": str(lam_root / "outputs"),
            "lastActivityAt": 4000000,
        }))
        # Only audit.jsonl exists (no .claude/projects/) -> read must still succeed
        audit = lam_root / "audit.jsonl"
        audit.write_text(json.dumps({"type": "user", "uuid": "u3p", "message": {"content": "hello from 3p"}}) + "\n")
        self.env["CLAUDE_APP_SUPPORT"] = os.pathsep.join([str(self.root / "claude_app"), str(cl_3p)])

        r = self.run_cli("list", "-b", "claude", "--json")
        self.assertEqual(r.returncode, 0)
        sessions = json.loads(r.stdout)["sessions"]
        by_id = {s["id"]: s for s in sessions}
        self.assertIn(lam3p_id, by_id)
        self.assertEqual(by_id[lam3p_id]["profile"], "3p")
        self.assertTrue(by_id[lam3p_id]["has_transcript"])
        self.assertEqual(by_id["11111111-2222-4333-8444-555555555555"]["profile"], "1p")

        r2 = self.run_cli("read", lam3p_id, "--json")
        self.assertEqual(r2.returncode, 0)
        items = json.loads(r2.stdout)["items"]
        self.assertEqual([i["text"] for i in items], ["hello from 3p"])

        # Preferred bundled CLI under Claude-3p wins for 3p sessions
        cli_3p = cl_3p / "claude-code" / "2.1.300" / "h" / "claude.app" / "Contents" / "MacOS" / "claude"
        cli_1p = self.root / "claude_app" / "claude-code" / "2.1.308" / "h" / "claude.app" / "Contents" / "MacOS" / "claude"
        for p in (cli_3p, cli_1p):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        self.assertEqual(omnibus.cl_binary(preferred_root=str(cl_3p)), str(cli_3p))

    def test_claude_watch_starts_at_eof_and_handles_torn_lines(self):
        proj = next((self.root / "claude_cfg" / "projects").iterdir())
        tfile = proj / "11111111-2222-4333-8444-555555555555.jsonl"
        proc = subprocess.Popen(
            [str(OMNIBUS_PATH), "watch", "11111111-2222", "--poll", "0.2", "--json"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.5)
            # Write a line torn across two flushes (including a 4-byte emoji split mid-codepoint)
            rec = (
                json.dumps({"type": "assistant", "uuid": "a9", "message": {"content": "hello 🚀 world"}}, ensure_ascii=False)
                + "\n"
            ).encode("utf-8")
            emoji_pos = rec.index("🚀".encode("utf-8"))
            with open(tfile, "ab") as f:
                f.write(rec[: emoji_pos + 2])
                f.flush()
            time.sleep(0.4)
            with open(tfile, "ab") as f:
                f.write(rec[emoji_pos + 2 :])
                f.flush()
            line = proc.stdout.readline()
            self.assertTrue(line.strip(), "watch produced no output")
            parsed = json.loads(line)
            self.assertEqual(parsed["text"], "hello 🚀 world")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
