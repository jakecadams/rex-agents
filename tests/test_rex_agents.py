import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI_PATH = os.path.join(REPO_ROOT, "bin", "rex-agents")


def load_module():
    loader = importlib.machinery.SourceFileLoader("rex_agents_cli", CLI_PATH)
    spec = importlib.util.spec_from_loader("rex_agents_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


mod = load_module()


def _read_json(path):
    with open(path) as f:
        return json.load(f)


def _read_text(path):
    with open(path) as f:
        return f.read()


class IsolatedStateTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.config_dir = os.path.join(self.tmp.name, "config")
        os.makedirs(self.state_dir, exist_ok=True)
        os.makedirs(self.config_dir, exist_ok=True)
        self.patches = [
            mock.patch.object(mod, "STATE_DIR", self.state_dir),
            mock.patch.object(mod, "DB_PATH", os.path.join(self.state_dir, "agents.db")),
            mock.patch.object(mod, "REX_CONFIG_DIR", self.config_dir),
            mock.patch.object(mod, "REX_INIT_LUA", os.path.join(self.config_dir, "init.lua")),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class LabelTests(unittest.TestCase):
    def test_tab_and_distinct_block_show_both(self):
        r = {"window_label": "WAS-1180", "block_label": "WAS-1180-reviewer"}
        self.assertEqual(mod.display_label(r), "WAS-1180 / WAS-1180-reviewer")
        self.assertEqual(mod.reopen_tab_label(r), "WAS-1180-reviewer")

    def test_identical_tab_and_block_not_duplicated(self):
        r = {"window_label": "agy-arch", "block_label": "agy-arch"}
        self.assertEqual(mod.display_label(r), "agy-arch")
        self.assertEqual(mod.reopen_tab_label(r), "agy-arch")

    def test_default_shell_block_uses_tab(self):
        r = {"window_label": "rex-restart", "block_label": "shell"}
        self.assertEqual(mod.display_label(r), "rex-restart")
        self.assertEqual(mod.reopen_tab_label(r), "rex-restart")

    def test_default_window_uses_custom_block(self):
        r = {"window_label": "Window 0b92cc1e", "block_label": "worker-1"}
        self.assertEqual(mod.display_label(r), "worker-1")
        self.assertEqual(mod.reopen_tab_label(r), "worker-1")

    def test_both_defaults_return_none(self):
        r = {"window_label": "Window 0b92cc1e", "block_label": "shell"}
        self.assertIsNone(mod.display_label(r))
        self.assertIsNone(mod.reopen_tab_label(r))


class TranscriptAndPreviewTests(IsolatedStateTestCase):
    def test_claude_skips_compaction_meta_and_extracts_ai_title_and_first_prompt(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            lines = [
                {"type": "user", "message": {"content": "Refactor billing webhooks for idempotency"}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Starting refactor."}]}},
                {"type": "ai-title", "aiTitle": "Billing webhook idempotency"},
                {
                    "type": "user",
                    "isCompactSummary": True,
                    "isVisibleInTranscriptOnly": True,
                    "message": {"content": "This session is being continued from a previous conversation that ran out of context."},
                },
                {"type": "user", "isMeta": True, "message": {"content": "meta message"}},
                {"type": "user", "message": {"content": "<system-reminder>internal</system-reminder>"}},
                {"type": "user", "message": {"content": "yes"}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done!"}]}},
            ]
            for entry in lines:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            first, last, asst, title = mod.transcript_summary(mod.ClaudeHarness, path)
            self.assertEqual(first, "Refactor billing webhooks for idempotency")
            self.assertEqual(last, "yes")
            self.assertEqual(asst, "Done!")
            self.assertEqual(title, "Billing webhook idempotency")

            # Preview prefers ai-title over trivial "yes"
            row = {
                "last_user_message": last,
                "first_user_message": first,
                "session_title": title,
                "cwd": "/tmp/app",
                "agent_session_id": "abcd1234",
            }
            self.assertEqual(mod.preview_prompt(row), "Billing webhook idempotency")
            self.assertEqual(mod.unnamed_title(row), "Billing webhook idempotency")

            # Without ai-title, falls back to first_user_message over trivial "yes"
            row["session_title"] = None
            self.assertEqual(mod.preview_prompt(row), "Refactor billing webhooks for idempotency")
        finally:
            os.unlink(path)

    def test_preview_skips_legacy_compaction_text_in_db(self):
        row = {
            "last_user_message": "This session is being continued from a previous conversation that ran out of context.",
            "first_user_message": "Build the new campaign dashboard",
            "session_title": None,
            "cwd": "/tmp/app",
            "agent_session_id": "abcd1234",
        }
        self.assertEqual(mod.preview_prompt(row), "Build the new campaign dashboard")

    def test_antigravity_extracts_user_request_and_ignores_subagents(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            lines = [
                {"type": "USER_INPUT", "content": "plain subagent prompt without tags"},
                {
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>\nAdd batched lsof\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>",
                },
                {"type": "PLANNER_RESPONSE", "content": "Batched lsof is done."},
            ]
            for entry in lines:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            first, last, assistant, title = mod.transcript_summary(mod.AntigravityHarness, path)
            self.assertEqual(first, "Add batched lsof")
            self.assertEqual(last, "Add batched lsof")
            self.assertEqual(assistant, "Batched lsof is done.")
            self.assertIsNone(title)
        finally:
            os.unlink(path)

    def test_pre_turn_prompt_hooks_capture_first_and_last_prompt(self):
        now = time.time()
        with mod.connect() as db:
            db.execute(
                """INSERT INTO agents (agent_session_id, harness, rex_session_id, rex_session_label,
                   window_id, window_label, block_id, block_label, cwd, started_at, updated_at)
                   VALUES ('c-1', 'claude', 's:1', 'work', 'w:1', 'tab', 'b:1', 'shell', '/tmp', ?, ?),
                          ('a-1', 'antigravity', 's:1', 'work', 'w:2', 'tab2', 'b:2', 'shell', '/tmp', ?, ?)""",
                (now, now, now, now),
            )

        with mock.patch.object(mod.sys, "stdin", io.StringIO(json.dumps({"session_id": "c-1", "prompt": "Initial task"}))):
            mod.cmd_prompt("claude")
        with mock.patch.object(mod.sys, "stdin", io.StringIO(json.dumps({"session_id": "c-1", "prompt": "yes"}))):
            mod.cmd_prompt("claude")

        with mock.patch.object(
            mod.sys, "stdin", io.StringIO(json.dumps({"conversationId": "a-1", "lastUserInput": "Investigate slow query"}))
        ), mock.patch.object(mod.sys, "stdout", new_callable=io.StringIO) as agy_out:
            mod.cmd_prompt("antigravity")
        self.assertEqual(agy_out.getvalue().strip(), "{}")

        with mod.connect() as db:
            c_row = db.execute("SELECT first_user_message, last_user_message FROM agents WHERE agent_session_id='c-1'").fetchone()
            a_row = db.execute("SELECT first_user_message, last_user_message FROM agents WHERE agent_session_id='a-1'").fetchone()
        self.assertEqual(c_row, ("Initial task", "yes"))
        self.assertEqual(a_row, ("Investigate slow query", "Investigate slow query"))


class BatchLsofAndInspectTests(unittest.TestCase):
    def test_parse_lsof_presence(self):
        sample = "\n".join(
            [
                "p101",
                "n/Users/me/Library/Application Support/foo.log",
                "n/Users/me/.gemini/antigravity-cli/presence/aaaa-1111.lock",
                "p202",
                "n/Users/me/.gemini/antigravity-cli/presence/bbbb-2222.lock",
                "p303",
                "n/dev/null",
            ]
        )
        parsed = mod.AntigravityHarness._parse_lsof_presence(sample)
        self.assertEqual(parsed, {101: "aaaa-1111", 202: "bbbb-2222"})

    def test_inspect_live_blocks_batches_lsof_into_single_call(self):
        procs = {
            "b1": {"foreground": {"pid": 101, "name": "antigravity", "argv0": "/opt/antigravity", "cwd": "/repo1"}},
            "b2": {"foreground": {"pid": 202, "name": "antigravity", "argv0": "/opt/antigravity", "cwd": "/repo2"}},
            "b3": {"foreground": {"pid": 303, "name": "zsh", "argv0": "-zsh", "cwd": "/repo3"}},
            "b4": {"foreground": {"pid": 404, "name": "vim", "argv0": "vim", "cwd": "/repo4"}},
        }

        def fake_rex_json(*args, **kwargs):
            block_id = args[args.index("-b") + 1]
            return procs[block_id]

        lsof_out = "p101\nn/tmp/presence/conv-1.lock\np202\nn/tmp/presence/conv-2.lock\n"
        fake_sub = mock.Mock(stdout=lsof_out)

        with mock.patch.object(mod, "rex_json", side_effect=fake_rex_json), mock.patch.object(
            mod.subprocess, "run", return_value=fake_sub
        ) as mock_run:
            res = mod.inspect_live_blocks({"b1": "s1", "b2": "s1", "b3": "s1", "b4": "s1"})

        self.assertEqual(mock_run.call_count, 1)
        cmd = mock_run.call_args[0][0]
        self.assertIn("-Fn", cmd)
        self.assertIn("101,202", cmd)

        self.assertEqual(res["b1"][:3], ("agent", mod.AntigravityHarness, "conv-1"))
        self.assertEqual(res["b2"][:3], ("agent", mod.AntigravityHarness, "conv-2"))
        self.assertEqual(res["b3"][:3], ("shell", None, None))
        self.assertEqual(res["b4"][:3], ("other", None, None))


class HookAndInitLuaTests(IsolatedStateTestCase):
    def test_claude_hooks_idempotent_install_and_clean_uninstall(self):
        settings = os.path.join(self.tmp.name, "claude_settings.json")
        with open(settings, "w") as f:
            json.dump({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo other"}]}]}}, f)

        with mock.patch.object(mod.ClaudeHarness, "settings_path", settings):
            self.assertFalse(mod.ClaudeHarness.hooks_installed())
            mod.ClaudeHarness.install_hooks("/usr/local/bin/rex-agents")
            mod.ClaudeHarness.install_hooks("/usr/local/bin/rex-agents")
            self.assertTrue(mod.ClaudeHarness.hooks_installed())

            data = _read_json(settings)
            self.assertEqual(len(data["hooks"]["SessionStart"]), 2)
            self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 1)
            self.assertEqual(len(data["hooks"]["Stop"]), 1)

            self.assertTrue(mod.ClaudeHarness.uninstall_hooks())
            self.assertFalse(mod.ClaudeHarness.hooks_installed())
            after = _read_json(settings)
            self.assertEqual(len(after["hooks"]["SessionStart"]), 1)
            self.assertEqual(after["hooks"]["SessionStart"][0]["hooks"][0]["command"], "echo other")
            self.assertEqual(after["hooks"]["UserPromptSubmit"], [])

    def test_antigravity_hooks_idempotent_install_and_clean_uninstall(self):
        hooks_path = os.path.join(self.tmp.name, "agy_hooks.json")
        with open(hooks_path, "w") as f:
            json.dump({"other-plugin": {"SessionStart": []}}, f)

        with mock.patch.object(mod.AntigravityHarness, "hooks_path", hooks_path):
            self.assertFalse(mod.AntigravityHarness.hooks_installed())
            mod.AntigravityHarness.install_hooks("/usr/local/bin/rex-agents")
            mod.AntigravityHarness.install_hooks("/usr/local/bin/rex-agents")
            self.assertTrue(mod.AntigravityHarness.hooks_installed())
            self.assertIn("PreInvocation", _read_json(hooks_path)["rex-agents"])

            self.assertTrue(mod.AntigravityHarness.uninstall_hooks())
            self.assertFalse(mod.AntigravityHarness.hooks_installed())
            after = _read_json(hooks_path)
            self.assertIn("other-plugin", after)
            self.assertNotIn("rex-agents", after)

    def test_init_lua_marker_append_update_remove_and_custom_skip(self):
        with open(mod.REX_INIT_LUA, "w") as f:
            f.write('rex.bind("f1", "session.switch")\n')

        block1 = mod._render_init_block({"claude": ["--dangerously-skip-permissions"]})
        self.assertTrue(mod._update_init_lua(block1, auto_yes=True))
        text = _read_text(mod.REX_INIT_LUA)
        self.assertIn('rex.bind("f1", "session.switch")', text)
        self.assertIn("--dangerously-skip-permissions", text)

        block2 = mod._render_init_block({"claude": []})
        self.assertTrue(mod._update_init_lua(block2, auto_yes=True))
        text2 = _read_text(mod.REX_INIT_LUA)
        self.assertNotIn("--dangerously-skip-permissions", text2)
        self.assertEqual(text2.count(mod.INIT_START_MARKER), 1)

        self.assertTrue(mod._remove_init_block())
        self.assertEqual(_read_text(mod.REX_INIT_LUA), 'rex.bind("f1", "session.switch")\n')

        with open(mod.REX_INIT_LUA, "w") as f:
            f.write('require("rex_agents").setup({ keys = { resume = "cmd+r" } })\n')
        self.assertFalse(mod._update_init_lua(block1, auto_yes=True))
        self.assertNotIn(mod.INIT_START_MARKER, _read_text(mod.REX_INIT_LUA))


class LifecycleAndRetentionTests(IsolatedStateTestCase):
    def _insert(self, sid, closed_at=None, archived_at=None, user_msg="hello"):
        now = time.time()
        with mod.connect() as db:
            db.execute(
                """INSERT INTO agents (agent_session_id, harness, rex_session_id, rex_session_label,
                   window_id, window_label, block_id, block_label, cwd, started_at, updated_at,
                   closed_at, archived_at, last_user_message)
                   VALUES (?, 'claude', 's:1', 'work', 'w:1', 'tab', 'b:1', 'shell', '/tmp', ?, ?, ?, ?, ?)""",
                (sid, now, now, closed_at, archived_at, user_msg),
            )

    def test_archive_retention_only_deletes_expired_archived_and_old_empty(self):
        now = time.time()
        self._insert("closed-45d", closed_at=now - 45 * 86400, archived_at=None, user_msg="keep me")
        self._insert("archived-45d", closed_at=now - 50 * 86400, archived_at=now - 45 * 86400, user_msg="expire me")
        self._insert("archived-5d", closed_at=now - 10 * 86400, archived_at=now - 5 * 86400, user_msg="recent archive")
        self._insert("empty-2d", closed_at=now - 2 * 86400, archived_at=None, user_msg=None)

        removed = mod.prune_archived(30)
        self.assertEqual(removed, 2)

        with mod.connect() as db:
            remaining = {r[0] for r in db.execute("SELECT agent_session_id FROM agents").fetchall()}
        self.assertEqual(remaining, {"closed-45d", "archived-5d"})

        with mock.patch.object(mod, "detached_picker_items", return_value=[]):
            resume_ids = [i["id"] for i in mod.picker_items(mode="resume")]
            archived_ids = [i["id"] for i in mod.picker_items(mode="archived")]
        self.assertEqual(resume_ids, ["closed-45d"])
        self.assertEqual(archived_ids, ["archived-5d"])


class AutoUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")
        self.orig = (mod.STATE_DIR, mod.AUTO_UPDATE_CONFIG_PATH, mod.AUTO_UPDATE_STATE_PATH)
        mod.STATE_DIR = self.state_dir
        mod.AUTO_UPDATE_CONFIG_PATH = os.path.join(self.state_dir, "auto-update.json")
        mod.AUTO_UPDATE_STATE_PATH = os.path.join(self.state_dir, "auto-update-state.json")

    def tearDown(self):
        mod.STATE_DIR, mod.AUTO_UPDATE_CONFIG_PATH, mod.AUTO_UPDATE_STATE_PATH = self.orig
        self.tmp.cleanup()

    def _git(self, cwd, *args):
        env = os.environ.copy()
        env.update({
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        })
        res = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, msg=f"git {args} failed: {res.stderr}")
        return res.stdout.strip()

    def _make_remote_and_clone(self):
        remote = os.path.join(self.tmp.name, "remote.git")
        seed = os.path.join(self.tmp.name, "seed")
        clone = os.path.join(self.tmp.name, "clone")
        os.makedirs(remote)
        os.makedirs(seed)
        self._git(remote, "init", "--bare", "-b", "main")
        self._git(seed, "init", "-b", "main")
        os.makedirs(os.path.join(seed, "bin"))
        with open(os.path.join(seed, "bin", "rex-agents"), "w") as f:
            f.write("#!/usr/bin/env python3\nX = 1\n")
        self._git(seed, "add", ".")
        self._git(seed, "commit", "-m", "init")
        self._git(seed, "remote", "add", "origin", remote)
        self._git(seed, "push", "-u", "origin", "main")
        subprocess.run(["git", "clone", "-b", "main", remote, clone], check=True, capture_output=True)
        return seed, clone

    def test_is_update_due_respects_enabled_and_interval(self):
        now = 10_000.0
        self.assertTrue(mod.load_auto_update_config()["enabled"])
        self.assertFalse(mod.is_update_due({"enabled": False, "interval_hours": 1}, {}, now=now))
        self.assertTrue(mod.is_update_due({"enabled": True, "interval_hours": 1}, {}, now=now))
        self.assertFalse(mod.is_update_due({"enabled": True, "interval_hours": 1}, {"last_check_at": now - 1800}, now=now))
        self.assertTrue(mod.is_update_due({"enabled": True, "interval_hours": 1}, {"last_check_at": now - 3601}, now=now))

    def test_render_init_block_with_auto_update(self):
        default_block = mod._render_init_block({"claude": ["--flag"]}, auto_update=True)
        self.assertNotIn("auto_update", default_block)
        self.assertIn('claude = { flags = { "--flag" } },', default_block)

        opt_out_block = mod._render_init_block({"claude": ["--flag"]}, auto_update=False)
        self.assertIn("auto_update = false,", opt_out_block)
        self.assertIn('claude = { flags = { "--flag" } },', opt_out_block)

        only_opt_out = mod._render_init_block({}, auto_update=False)
        self.assertIn("auto_update = false,", only_opt_out)
        self.assertNotIn("agents =", only_opt_out)

    def test_run_update_lifecycle_and_safety_guards(self):
        seed, clone = self._make_remote_and_clone()

        # 1. Already up to date
        res = mod.run_update(repo=clone, from_watcher=True, run_apply=False)
        self.assertEqual(res["status"], "up_to_date")
        self.assertEqual(mod.load_auto_update_state()["status"], "up_to_date")

        # Push an upstream change to bin/rex-agents
        with open(os.path.join(seed, "bin", "rex-agents"), "w") as f:
            f.write("#!/usr/bin/env python3\nX = 2\n")
        self._git(seed, "commit", "-am", "bump X")
        self._git(seed, "push", "origin", "main")

        # 2. Dirty working tree is skipped without clobbering edits
        clone_bin = os.path.join(clone, "bin", "rex-agents")
        with open(clone_bin, "w") as f:
            f.write("#!/usr/bin/env python3\nX = 999\n")
        res = mod.run_update(repo=clone, from_watcher=True, run_apply=False)
        self.assertEqual(res["status"], "skipped")
        self.assertIn("uncommitted", res["message"])
        self._git(clone, "checkout", "--", "bin/rex-agents")

        # 3. Non-main branch is skipped
        self._git(clone, "checkout", "-b", "feature-test")
        res = mod.run_update(repo=clone, from_watcher=True, run_apply=False)
        self.assertEqual(res["status"], "skipped")
        self.assertIn("feature-test", res["message"])
        self._git(clone, "checkout", "main")

        # 4. Clean main fast-forwards and flags watcher restart
        res = mod.run_update(repo=clone, from_watcher=True, run_apply=False)
        self.assertEqual(res["status"], "updated")
        self.assertTrue(res["needs_restart"])
        self.assertIn("bin/rex-agents", res["changed"])
        self.assertIn("X = 2", _read_text(clone_bin))

        # 5. Local unpushed commit is skipped safely
        with open(clone_bin, "w") as f:
            f.write("#!/usr/bin/env python3\nX = 3\n")
        self._git(clone, "commit", "-am", "local commit")
        with open(os.path.join(seed, "bin", "rex-agents"), "w") as f:
            f.write("#!/usr/bin/env python3\nX = 4\n")
        self._git(seed, "commit", "-am", "remote commit")
        self._git(seed, "push", "origin", "main")
        res = mod.run_update(repo=clone, from_watcher=True, run_apply=False)
        self.assertEqual(res["status"], "skipped")
        self.assertIn("diverged", res["message"])


if __name__ == "__main__":
    unittest.main()
