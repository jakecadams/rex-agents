import importlib.machinery
import importlib.util
import json
import os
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


class TranscriptTests(unittest.TestCase):
    def test_claude_skips_meta_and_injected_xml(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            lines = [
                {"type": "user", "message": {"content": "Fix the login redirect bug"}},
                {"type": "user", "isMeta": True, "message": {"content": "meta message"}},
                {"type": "user", "message": {"content": "<system-reminder>internal</system-reminder>"}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Fixed the redirect."}]}},
            ]
            for entry in lines:
                f.write(json.dumps(entry) + "\n")
            path = f.name

        try:
            user, assistant = mod.last_messages(mod.ClaudeHarness, path)
            self.assertEqual(user, "Fix the login redirect bug")
            self.assertEqual(assistant, "Fixed the redirect.")
        finally:
            os.unlink(path)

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
            user, assistant = mod.last_messages(mod.AntigravityHarness, path)
            self.assertEqual(user, "Add batched lsof")
            self.assertEqual(assistant, "Batched lsof is done.")
        finally:
            os.unlink(path)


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

        # Only ONE batched lsof call for both Antigravity PIDs.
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
            mod.ClaudeHarness.install_hooks("/usr/local/bin/rex-agents")  # Idempotent
            self.assertTrue(mod.ClaudeHarness.hooks_installed())

            data = json.load(open(settings))
            self.assertEqual(len(data["hooks"]["SessionStart"]), 2)  # other + ours
            self.assertEqual(len(data["hooks"]["Stop"]), 1)

            self.assertTrue(mod.ClaudeHarness.uninstall_hooks())
            self.assertFalse(mod.ClaudeHarness.hooks_installed())
            after = json.load(open(settings))
            self.assertEqual(len(after["hooks"]["SessionStart"]), 1)
            self.assertEqual(after["hooks"]["SessionStart"][0]["hooks"][0]["command"], "echo other")

    def test_antigravity_hooks_idempotent_install_and_clean_uninstall(self):
        hooks_path = os.path.join(self.tmp.name, "agy_hooks.json")
        with open(hooks_path, "w") as f:
            json.dump({"other-plugin": {"SessionStart": []}}, f)

        with mock.patch.object(mod.AntigravityHarness, "hooks_path", hooks_path):
            self.assertFalse(mod.AntigravityHarness.hooks_installed())
            mod.AntigravityHarness.install_hooks("/usr/local/bin/rex-agents")
            mod.AntigravityHarness.install_hooks("/usr/local/bin/rex-agents")
            self.assertTrue(mod.AntigravityHarness.hooks_installed())

            self.assertTrue(mod.AntigravityHarness.uninstall_hooks())
            self.assertFalse(mod.AntigravityHarness.hooks_installed())
            after = json.load(open(hooks_path))
            self.assertIn("other-plugin", after)
            self.assertNotIn("rex-agents", after)

    def test_init_lua_marker_append_update_remove_and_custom_skip(self):
        with open(mod.REX_INIT_LUA, "w") as f:
            f.write('rex.bind("f1", "session.switch")\n')

        block1 = mod._render_init_block({"claude": ["--dangerously-skip-permissions"]})
        self.assertTrue(mod._update_init_lua(block1, auto_yes=True))
        text = open(mod.REX_INIT_LUA).read()
        self.assertIn('rex.bind("f1", "session.switch")', text)
        self.assertIn("--dangerously-skip-permissions", text)

        block2 = mod._render_init_block({"claude": []})
        self.assertTrue(mod._update_init_lua(block2, auto_yes=True))
        text2 = open(mod.REX_INIT_LUA).read()
        self.assertNotIn("--dangerously-skip-permissions", text2)
        self.assertEqual(text2.count(mod.INIT_START_MARKER), 1)

        self.assertTrue(mod._remove_init_block())
        self.assertEqual(open(mod.REX_INIT_LUA).read(), 'rex.bind("f1", "session.switch")\n')

        # Custom require outside markers is never modified.
        with open(mod.REX_INIT_LUA, "w") as f:
            f.write('require("rex_agents").setup({ keys = { resume = "cmd+r" } })\n')
        self.assertFalse(mod._update_init_lua(block1, auto_yes=True))
        self.assertNotIn(mod.INIT_START_MARKER, open(mod.REX_INIT_LUA).read())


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
        self.assertEqual(removed, 2)  # archived-45d + empty-2d

        with mod.connect() as db:
            remaining = {r[0] for r in db.execute("SELECT agent_session_id FROM agents").fetchall()}
        self.assertEqual(remaining, {"closed-45d", "archived-5d"})

        # Default picker shows closed-45d only; --archived shows archived-5d only.
        with mock.patch.object(mod, "detached_picker_items", return_value=[]):
            resume_ids = [i["id"] for i in mod.picker_items(mode="resume")]
            archived_ids = [i["id"] for i in mod.picker_items(mode="archived")]
        self.assertEqual(resume_ids, ["closed-45d"])
        self.assertEqual(archived_ids, ["archived-5d"])


if __name__ == "__main__":
    unittest.main()
