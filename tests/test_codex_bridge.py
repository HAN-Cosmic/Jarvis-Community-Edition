import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from codex_bridge import CodexBridge, CodexBridgeError  # noqa: E402


FAKE_CODEX = r'''#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import time

if sys.argv[1:3] == ["login", "status"]:
    raise SystemExit(0)

if sys.argv[-3:] == ["mcp", "list", "--json"]:
    names = json.loads(os.environ.get(
        "FAKE_CODEX_MCP_NAMES", '["node_repl", "pencil", "odd-name"]'
    ))
    if os.environ.get("FAKE_CODEX_DYNAMIC_PLUGIN") == "1":
        plugins_disabled = any(
            sys.argv[index:index + 2] == ["--disable", "plugins"]
            for index in range(len(sys.argv) - 1)
        )
        if not plugins_disabled:
            names.append("event-stream")
    override = next(
        (arg for arg in sys.argv if arg.startswith("mcp_servers={")), ""
    )
    if "event-stream" in override:
        print("invalid transport in event-stream", file=sys.stderr)
        raise SystemExit(1)
    def enabled_for(name):
        if not override:
            return True
        if override.count("enabled=false") == len(names):
            return False
        marker = json.dumps(name) + "={"
        start = override.find(marker)
        if start < 0:
            return True
        end = override.find("}", start)
        return "enabled=true" in override[start:end]
    print(json.dumps([{"name": name, "enabled": enabled_for(name)} for name in names]))
    raise SystemExit(0)

mode = os.environ.get("FAKE_CODEX_MODE", "success")
log_path = os.environ.get("FAKE_CODEX_ARGV_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:]) + "\n")

prompt = sys.stdin.read()
if not prompt:
    print(json.dumps({"type": "error", "message": "missing stdin prompt"}), flush=True)
    raise SystemExit(2)

if mode == "sleep":
    time.sleep(5)
elif mode == "child":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(os.environ["FAKE_CODEX_CHILD_PID"], "w", encoding="utf-8") as f:
        f.write(str(child.pid))
    time.sleep(60)
elif mode == "fail":
    print("authentication failed", file=sys.stderr, flush=True)
    raise SystemExit(7)
else:
    if mode == "stderr_flood":
        for _ in range(4000):
            print("diagnostic line", file=sys.stderr)
        sys.stderr.flush()
    if mode == "malformed":
        print("not-json", flush=True)
        print(json.dumps({"type": "unknown.event", "secret": "do not speak"}), flush=True)
    print(json.dumps({
        "type": "thread.started",
        "thread_id": "11111111-1111-4111-8111-111111111111"
    }), flush=True)
    print(json.dumps({"type": "turn.started"}), flush=True)
    if mode != "no_message":
        print(json.dumps({
            "type": "item.completed",
            "item": {"type": "reasoning", "text": "private reasoning"}
        }), flush=True)
        print(json.dumps({
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "测试完成。"}
        }), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10}}), flush=True)
'''


class CodexBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fake = self.root / "fake-codex"
        self.fake.write_text(FAKE_CODEX, encoding="utf-8")
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IXUSR)
        self.session_path = self.root / "sessions.json"
        self.argv_log = self.root / "argv.jsonl"
        self.old_env = os.environ.copy()
        os.environ["FAKE_CODEX_ARGV_LOG"] = str(self.argv_log)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.temp.cleanup()

    def bridge(self, **overrides):
        config = {
            "command": str(self.fake),
            "working_directory": str(self.root),
            "allowed_directories": [str(self.root)],
            "sandbox": "read-only",
            "approval_policy": "never",
            "timeout": 2,
            "resume": True,
            "proxy": "",
            "environment_allowlist": [
                "FAKE_CODEX_ARGV_LOG",
                "FAKE_CODEX_CHILD_PID",
                "FAKE_CODEX_MCP_NAMES",
                "FAKE_CODEX_MODE",
                "FAKE_CODEX_DYNAMIC_PLUGIN",
            ],
        }
        config.update(overrides)
        return CodexBridge(
            agent_id="jarvis",
            namespace="jarvis",
            config=config,
            session_path=self.session_path,
        )

    def test_resolve_executable_canonicalizes_symlink_for_bundled_sidecars(self):
        link = self.root / "codex-link"
        link.symlink_to(self.fake)

        resolved = self.bridge(command=str(link))._resolve_executable()

        self.assertEqual(resolved, str(self.fake.resolve()))

    def test_gui_fallback_finds_new_chatgpt_bundle_without_shell_path(self):
        bundle = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        with (
            mock.patch("codex_bridge.shutil.which", return_value=None),
            mock.patch("codex_bridge.os.path.isfile", side_effect=lambda path: path == bundle),
            mock.patch("codex_bridge.os.access", side_effect=lambda path, mode: path == bundle),
        ):
            self.assertEqual(self.bridge(command="codex")._resolve_executable(), bundle)

    def test_explicit_missing_cli_never_substitutes_another_installation(self):
        self.assertIsNone(self.bridge(command=str(self.root / "missing"))._resolve_executable())

    def test_precheck_exposes_readiness_without_authentication_output(self):
        bridge = self.bridge()
        bridge._run_precheck()
        self.assertEqual(bridge.readiness_snapshot(), {"state": "ready", "reason": None})
        missing = self.bridge(command=str(self.root / "missing"))
        missing._run_precheck()
        self.assertEqual(missing.readiness_snapshot(),
                         {"state": "unavailable", "reason": "cli_missing"})

    def test_precheck_reports_safe_failure_codes_and_returns_snapshot_copy(self):
        bridge = self.bridge()
        self.assertEqual(bridge.readiness_snapshot(), {"state": "checking", "reason": None})
        cases = [
            (subprocess.CompletedProcess([], 1, stdout="private account detail", stderr="private authentication detail"), "login_unavailable"),
            (subprocess.TimeoutExpired("codex", 10), "precheck_timeout"),
            (OSError("private detail"), "precheck_failed"),
        ]
        for result, reason in cases:
            with self.subTest(reason=reason), mock.patch("codex_bridge.subprocess.run") as run, mock.patch("codex_bridge.logger") as logger:
                if isinstance(result, Exception):
                    run.side_effect = result
                else:
                    run.return_value = result
                bridge._run_precheck()
                snapshot = bridge.readiness_snapshot()
                self.assertEqual(snapshot, {"state": "unavailable", "reason": reason})
                self.assertNotIn("private", str(logger.mock_calls))
                snapshot["state"] = "modified"
                self.assertEqual(bridge.readiness_snapshot()["state"], "unavailable")

    def test_computer_use_elicitation_accepts_only_bound_app_and_utterance(self):
        bridge = self.bridge(
            mcp_allowlist=["computer-use"],
            computer_use_app_allowlist=["com.netease.163music"],
        )
        responses = []
        bridge._write_rpc = responses.append
        event = {
            "method": "mcpServer/elicitation/request",
            "id": 7,
            "params": {
                "serverName": "computer-use",
                "mode": "form",
                "message": "Allow ChatGPT to use NetEaseMusic?",
                "requestedSchema": {"type": "object", "properties": {}},
            },
        }

        handled = bridge._resolve_mcp_elicitation(
            event, "网易云音乐搜索王力宏的爱错，然后播放。"
        )

        self.assertTrue(handled)
        self.assertEqual(
            responses[-1]["result"], {"action": "accept", "content": {}}
        )

    def test_computer_use_elicitation_declines_unbound_utterance(self):
        bridge = self.bridge(
            mcp_allowlist=["computer-use"],
            computer_use_app_allowlist=["com.netease.163music"],
        )
        responses = []
        bridge._write_rpc = responses.append
        event = {
            "method": "mcpServer/elicitation/request",
            "id": 8,
            "params": {
                "serverName": "computer-use",
                "mode": "form",
                "message": "Allow ChatGPT to use NetEaseMusic?",
                "requestedSchema": {"type": "object", "properties": {}},
            },
        }

        bridge._resolve_mcp_elicitation(event, "打开谷歌浏览器")

        self.assertEqual(
            responses[-1]["result"], {"action": "decline", "content": None}
        )

    def test_success_only_speaks_final_agent_message(self):
        events = []
        reply = self.bridge().send_and_wait_stream(
            "检查项目",
            on_start=lambda: events.append("start"),
            on_chunk=lambda text: events.append(("chunk", text)),
            on_end=lambda: events.append("end"),
        )
        self.assertEqual(reply, "测试完成。")
        self.assertEqual(events, ["start", ("chunk", "测试完成。"), "end"])
        sessions = json.loads(self.session_path.read_text(encoding="utf-8"))
        self.assertEqual(
            next(iter(sessions.values())),
            "11111111-1111-4111-8111-111111111111",
        )

    def test_voice_prompt_defaults_to_two_short_sentences(self):
        prompt = self.bridge()._voice_prompt("介绍你自己")
        self.assertIn("no more than two short sentences", prompt)
        self.assertIn("Do not use Chinese in this turn", prompt)

    def test_voice_prompt_allows_chinese_only_when_explicitly_requested(self):
        prompt = self.bridge()._voice_prompt("请用中文回答，介绍你自己")
        self.assertIn("Simplified Chinese for this turn only", prompt)
        self.assertNotIn("Do not use Chinese in this turn", prompt)

    def test_voice_prompt_enforces_jarvis_identity_and_truthful_actions(self):
        prompt = self.bridge()._voice_prompt("你是谁")
        normalized_prompt = " ".join(prompt.split())
        self.assertIn("You are Jarvis", normalized_prompt)
        self.assertIn("Never introduce yourself as Codex", normalized_prompt)
        self.assertIn(
            "Never claim that an action succeeded unless it was verified",
            normalized_prompt,
        )

    def test_second_turn_resumes_exact_saved_session(self):
        bridge = self.bridge()
        bridge.send_and_wait("第一轮")
        bridge.send_and_wait("第二轮")
        calls = [json.loads(line) for line in self.argv_log.read_text().splitlines()]
        self.assertNotIn("resume", calls[0])
        self.assertIn("resume", calls[1])
        self.assertIn("11111111-1111-4111-8111-111111111111", calls[1])
        for call in calls:
            override = next(arg for arg in call if arg.startswith("mcp_servers={"))
            self.assertEqual(override.count("enabled=false"), 3)
            self.assertIn('shell_environment_policy.inherit="none"', call)
            self.assertIn("--disable", call)
            for feature in ("apps", "plugins", "hooks", "browser_use", "computer_use"):
                self.assertIn(feature, call)
            self.assertNotIn("--ignore-user-config", call)
        self.assertEqual(calls[1][-1], "-")

    def test_option_like_session_id_is_rejected_instead_of_resuming_last(self):
        bridge = self.bridge()
        self.session_path.write_text(
            json.dumps({bridge._session_key(): "--last"}), encoding="utf-8"
        )
        bridge.send_and_wait("测试")
        call = json.loads(self.argv_log.read_text().splitlines()[-1])
        self.assertNotIn("resume", call)
        self.assertNotIn("--last", call)

    def test_mcp_names_are_toml_escaped_and_effectively_disabled(self):
        os.environ["FAKE_CODEX_MCP_NAMES"] = json.dumps(
            ["normal", "hyphen-name", 'quote"name']
        )
        bridge = self.bridge()
        bridge.send_and_wait("测试")
        call = json.loads(self.argv_log.read_text().splitlines()[-1])
        override = next(arg for arg in call if arg.startswith("mcp_servers={"))
        self.assertIn('"hyphen-name"={enabled=false}', override)
        self.assertIn('"quote\\\"name"={enabled=false}', override)

    def test_dynamic_plugin_mcp_is_removed_before_concrete_servers_are_disabled(self):
        os.environ["FAKE_CODEX_DYNAMIC_PLUGIN"] = "1"
        bridge = self.bridge()
        self.assertEqual(bridge.send_and_wait("测试"), "测试完成。")
        call = json.loads(self.argv_log.read_text().splitlines()[-1])
        override = next(arg for arg in call if arg.startswith("mcp_servers={"))
        self.assertNotIn("event-stream", override)
        self.assertEqual(override.count("enabled=false"), 3)

    def test_only_explicit_computer_use_mcp_is_enabled(self):
        os.environ["FAKE_CODEX_MCP_NAMES"] = json.dumps(
            ["computer-use", "node_repl", "pencil"]
        )
        bridge = self.bridge(mcp_allowlist=["computer-use"])
        self.assertEqual(bridge.send_and_wait("测试"), "测试完成。")
        call = json.loads(self.argv_log.read_text().splitlines()[-1])
        override = next(arg for arg in call if arg.startswith("mcp_servers={"))
        self.assertIn('"computer-use"={enabled=true', override)
        self.assertIn('"node_repl"={enabled=false}', override)
        self.assertIn('"pencil"={enabled=false}', override)
        self.assertIn("--enable", call)
        self.assertIn("computer_use", call)
        self.assertIn("code_mode_host", call)
        self.assertIn("code_mode", call)
        self.assertIn("explicitly asks you to operate", bridge._developer_instructions())

    def test_unknown_mcp_allowlist_entry_is_rejected(self):
        with self.assertRaisesRegex(CodexBridgeError, "不支持"):
            self.bridge(mcp_allowlist=["arbitrary-shell"])

    def test_session_key_changes_when_mcp_authority_changes(self):
        restricted = self.bridge()
        computer_use = self.bridge(mcp_allowlist=["computer-use"])
        self.assertNotEqual(restricted._session_key(), computer_use._session_key())
        self.assertIn("policy-", restricted._session_key())

    def test_mcp_enumeration_failure_is_fail_closed(self):
        os.environ["FAKE_CODEX_MCP_NAMES"] = "not-json"
        bridge = self.bridge()
        with self.assertRaisesRegex(CodexBridgeError, "枚举 Codex MCP"):
            bridge.send_and_wait("测试")
        os.environ["FAKE_CODEX_MCP_NAMES"] = '["node_repl"]'
        self.assertEqual(bridge.send_and_wait("恢复测试"), "测试完成。")

    def test_malformed_json_and_stderr_flood_do_not_reach_tts(self):
        for mode in ("malformed", "stderr_flood"):
            os.environ["FAKE_CODEX_MODE"] = mode
            chunks = []
            reply = self.bridge().send_and_wait_stream("测试", on_chunk=chunks.append)
            self.assertEqual(reply, "测试完成。")
            self.assertEqual(chunks, ["测试完成。"])

    def test_nonzero_and_no_message_are_actionable_errors(self):
        for mode, expected in (("fail", "authentication failed"), ("no_message", "未返回")):
            os.environ["FAKE_CODEX_MODE"] = mode
            ended = []
            with self.assertRaisesRegex(CodexBridgeError, expected):
                self.bridge().send_and_wait_stream("测试", on_end=lambda: ended.append(True))
            self.assertEqual(ended, [True])

    def test_timeout_terminates_request(self):
        os.environ["FAKE_CODEX_MODE"] = "sleep"
        with self.assertRaisesRegex(CodexBridgeError, "超过"):
            self.bridge(timeout=0.2).send_and_wait("测试")

    @unittest.skipIf(os.name == "nt", "POSIX process-group assertion")
    def test_cancel_is_idempotent_and_kills_child_process_group(self):
        os.environ["FAKE_CODEX_MODE"] = "child"
        child_pid_path = self.root / "child.pid"
        os.environ["FAKE_CODEX_CHILD_PID"] = str(child_pid_path)
        bridge = self.bridge(timeout=10)
        result = []
        worker = threading.Thread(target=lambda: result.append(bridge.send_and_wait("测试")))
        worker.start()
        deadline = time.monotonic() + 3
        while not child_pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(child_pid_path.exists())
        child_pid = int(child_pid_path.read_text())
        self.assertTrue(bridge.cancel_current_request())
        bridge.cancel_current_request()
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [None])
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail("Codex child process survived cancellation")

    def test_clear_forgets_session_without_deleting_history(self):
        bridge = self.bridge()
        bridge.send_and_wait("测试")
        self.assertTrue(self.session_path.exists())
        bridge.send_clear_command()
        self.assertEqual(json.loads(self.session_path.read_text()), {})

    def test_sessions_are_isolated_by_role_and_working_directory(self):
        first = self.bridge()
        first.send_and_wait("测试")
        other = CodexBridge(
            agent_id="secondary_agent",
            namespace="secondary_agent",
            config=first.config,
            session_path=self.session_path,
        )
        other.send_and_wait("测试")
        other_directory = self.root / "other-project"
        other_directory.mkdir()
        directory_config = dict(first.config)
        directory_config["working_directory"] = str(other_directory)
        directory_bridge = CodexBridge(
            agent_id="jarvis",
            namespace="jarvis",
            config=directory_config,
            session_path=self.session_path,
        )
        directory_bridge.send_and_wait("测试")
        sessions = json.loads(self.session_path.read_text())
        self.assertEqual(len(sessions), 3)

    def test_invalid_timeout_fails_closed(self):
        for value in (0, -1, float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(CodexBridgeError, "timeout"):
                    self.bridge(timeout=value)

    def test_macos_system_proxy_is_parsed_for_codex_process(self):
        output = """
        HTTPEnable : 1
        HTTPPort : 7897
        HTTPProxy : 127.0.0.1
        HTTPSEnable : 1
        HTTPSPort : 7897
        HTTPSProxy : 127.0.0.1
        SOCKSEnable : 1
        SOCKSPort : 7897
        SOCKSProxy : 127.0.0.1
        """
        self.assertEqual(
            CodexBridge._parse_macos_proxy(output),
            {
                "HTTP_PROXY": "http://127.0.0.1:7897",
                "HTTPS_PROXY": "http://127.0.0.1:7897",
            },
        )

    def test_explicit_proxy_is_added_without_overwriting_environment(self):
        bridge = self.bridge(proxy="http://127.0.0.1:7897")
        os.environ.pop("HTTP_PROXY", None)
        os.environ.pop("http_proxy", None)
        os.environ["HTTPS_PROXY"] = "http://existing-proxy:8080"
        environment = bridge._process_environment()
        self.assertEqual(environment["HTTP_PROXY"], "http://127.0.0.1:7897")
        self.assertEqual(environment["http_proxy"], "http://127.0.0.1:7897")
        self.assertEqual(environment["HTTPS_PROXY"], "http://existing-proxy:8080")

    def test_unrelated_and_secret_environment_is_not_inherited(self):
        os.environ["UNRELATED_SECRET"] = "must-not-leak"
        environment = self.bridge()._process_environment()
        self.assertNotIn("UNRELATED_SECRET", environment)
        self.assertIn("FAKE_CODEX_ARGV_LOG", environment)

    def test_proxy_rejects_credentials_and_unsupported_schemes(self):
        for proxy in (
            "socks5://127.0.0.1:7897",
            "http://user:password@127.0.0.1:7897",
            "not-a-url",
        ):
            with self.subTest(proxy=proxy):
                with self.assertRaisesRegex(CodexBridgeError, "proxy"):
                    self.bridge(proxy=proxy)

    def test_rejects_unsafe_sandbox_and_outside_directory(self):
        for sandbox in ("workspace-write", "danger-full-access"):
            with self.subTest(sandbox=sandbox):
                with self.assertRaisesRegex(CodexBridgeError, "仅允许 read-only"):
                    self.bridge(sandbox=sandbox)
        for policy in ("untrusted", "on-request"):
            with self.subTest(policy=policy):
                with self.assertRaisesRegex(CodexBridgeError, "仅允许 never"):
                    self.bridge(approval_policy=policy)
        with self.assertRaisesRegex(CodexBridgeError, "不允许 profile"):
            self.bridge(profile="unsafe-profile")
        outside = self.root.parent
        with self.assertRaisesRegex(CodexBridgeError, "白名单"):
            self.bridge(working_directory=str(outside))


if __name__ == "__main__":
    unittest.main()
