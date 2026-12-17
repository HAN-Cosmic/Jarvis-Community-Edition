import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from codex_bridge import (  # noqa: E402
    CodexAppServerBridge,
    CodexBridgeError,
    get_bridge,
)


FAKE_CODEX = r'''#!/usr/bin/env python3
import json
import os
import sys

if sys.argv[-3:] == ["mcp", "list", "--json"]:
    override = next((a for a in sys.argv if a.startswith("mcp_servers={")), "")
    print(json.dumps([{"name": "test-mcp", "enabled": "enabled=false" not in override}]))
    raise SystemExit(0)

if "app-server" not in sys.argv:
    raise SystemExit(3)

with open(os.environ["FAKE_SERVER_STARTS"], "a", encoding="utf-8") as f:
    f.write(str(os.getpid()) + "\n")

thread_id = "22222222-2222-4222-8222-222222222222"
turn_number = 0
mode = os.environ.get("FAKE_APP_MODE", "success")

def send(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    rpc_id = message.get("id")
    if method == "initialized":
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rpc_id, "result": {"userAgent": "fake"}})
    elif method in {"thread/start", "thread/resume"}:
        if method == "thread/resume":
            thread_id = message["params"]["threadId"]
        with open(os.environ["FAKE_PROTOCOL_LOG"], "a", encoding="utf-8") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")
        send({"jsonrpc": "2.0", "id": rpc_id, "result": {"thread": {"id": thread_id}}})
    elif method == "turn/start":
        turn_number += 1
        turn_id = f"turn-{turn_number}"
        with open(os.environ["FAKE_PROTOCOL_LOG"], "a", encoding="utf-8") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")
        if mode == "malformed":
            print("not-json", flush=True)
            continue
        send({"jsonrpc": "2.0", "id": rpc_id, "result": {"turn": {"id": turn_id}}})
        if mode == "approval":
            send({"jsonrpc": "2.0", "id": 900, "method": "item/commandExecution/requestApproval", "params": {}})
            continue
        send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {
            "threadId": thread_id, "turnId": turn_id, "itemId": "item-1", "delta": "流式"
        }})
        send({"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {
            "threadId": thread_id, "turnId": turn_id, "itemId": "item-1", "delta": "正常。"
        }})
        send({"jsonrpc": "2.0", "method": "item/completed", "params": {
            "threadId": thread_id, "turnId": turn_id,
            "item": {"type": "agentMessage", "id": "item-1", "text": "流式正常。"}
        }})
        send({"jsonrpc": "2.0", "method": "turn/completed", "params": {
            "threadId": thread_id, "turn": {"id": turn_id, "status": "completed", "error": None}
        }})
'''


class CodexAppServerBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fake = self.root / "fake-codex"
        self.fake.write_text(FAKE_CODEX, encoding="utf-8")
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IXUSR)
        self.sessions = self.root / "sessions.json"
        self.starts = self.root / "starts.txt"
        self.protocol = self.root / "protocol.jsonl"
        self.old_env = os.environ.copy()
        os.environ["FAKE_SERVER_STARTS"] = str(self.starts)
        os.environ["FAKE_PROTOCOL_LOG"] = str(self.protocol)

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
            "transport": "app-server",
            "environment_allowlist": [
                "FAKE_APP_MODE",
                "FAKE_PROTOCOL_LOG",
                "FAKE_SERVER_STARTS",
            ],
        }
        config.update(overrides)
        return CodexAppServerBridge(
            agent_id="jarvis",
            namespace="jarvis",
            config=config,
            session_path=self.sessions,
        )

    def test_streams_deltas_and_reuses_one_server(self):
        bridge = self.bridge()
        events = []
        try:
            reply = bridge.send_and_wait_stream(
                "回答测试",
                on_start=lambda: events.append("start"),
                on_chunk=lambda value: events.append(value),
                on_end=lambda: events.append("end"),
            )
            self.assertEqual(reply, "流式正常。")
            self.assertEqual(events, ["start", "流式", "正常。", "end"])
            self.assertEqual(bridge.send_and_wait("第二轮"), "流式正常。")
            self.assertEqual(len(self.starts.read_text().splitlines()), 1)
        finally:
            bridge.close()

    def test_safety_and_persona_are_sent_on_protocol_boundaries(self):
        bridge = self.bridge()
        try:
            bridge.send_and_wait("介绍你自己")
        finally:
            bridge.close()
        messages = [json.loads(line) for line in self.protocol.read_text().splitlines()]
        thread_start, turn_start = messages
        self.assertEqual(thread_start["method"], "thread/start")
        params = thread_start["params"]
        self.assertEqual(params["sandbox"], "read-only")
        self.assertEqual(params["approvalPolicy"], "never")
        self.assertIn("You are Jarvis", params["developerInstructions"])
        turn_params = turn_start["params"]
        self.assertEqual(
            turn_params["sandboxPolicy"], {"type": "readOnly", "networkAccess": False}
        )
        prompt = turn_params["input"][0]["text"]
        self.assertIn("Never introduce yourself as Codex", prompt)

    def test_saved_thread_is_resumed_by_a_new_server(self):
        first = self.bridge()
        first.send_and_wait("第一轮")
        first.close()
        second = self.bridge()
        try:
            second.send_and_wait("第二轮")
        finally:
            second.close()
        messages = [json.loads(line) for line in self.protocol.read_text().splitlines()]
        self.assertEqual(messages[2]["method"], "thread/resume")
        self.assertEqual(
            messages[2]["params"]["threadId"],
            "22222222-2222-4222-8222-222222222222",
        )

    def test_malformed_protocol_and_approval_request_fail_closed(self):
        for mode, expected in (("malformed", "无效 JSON"), ("approval", "未授权交互")):
            with self.subTest(mode=mode):
                os.environ["FAKE_APP_MODE"] = mode
                bridge = self.bridge()
                ended = []
                with self.assertRaisesRegex(CodexBridgeError, expected):
                    bridge.send_and_wait_stream("测试", on_end=lambda: ended.append(True))
                self.assertEqual(ended, [True])
                self.assertIsNone(bridge._server_process)

    def test_factory_selects_app_server_transport(self):
        bridge = get_bridge(
            agent_id="jarvis",
            namespace="jarvis",
            config=self.bridge().config,
            session_path=self.sessions,
        )
        self.assertIsInstance(bridge, CodexAppServerBridge)

    def test_per_client_reasoning_effort_is_sent_without_changing_default(self):
        bridge = self.bridge(reasoning_effort="low")
        try:
            bridge.send_and_wait("今天的天气如何？")
        finally:
            bridge.close()
        messages = [json.loads(line) for line in self.protocol.read_text().splitlines()]
        self.assertEqual(messages[-1]["params"]["effort"], "low")

    def test_cancel_during_initialization_rejects_even_pending_events(self):
        bridge = self.bridge()
        bridge._pending_events.append({"method": "stale"})
        bridge._cancel_event.set()
        with self.assertRaisesRegex(CodexBridgeError, "取消"):
            bridge._next_server_event(time.monotonic() + 0.1)

    def test_canceled_request_does_not_spawn_a_new_server(self):
        bridge = self.bridge()
        bridge._cancel_event.set()
        with mock.patch("codex_bridge.subprocess.Popen") as spawn:
            with self.assertRaisesRegex(CodexBridgeError, "取消"):
                bridge._ensure_server(str(self.fake), time.monotonic() + 1)
        spawn.assert_not_called()

    def test_invalid_reasoning_effort_fails_at_config_boundary(self):
        for value in ([], {}, 1, "unsupported"):
            with self.subTest(value=value), self.assertRaisesRegex(CodexBridgeError, "reasoning_effort"):
                self.bridge(reasoning_effort=value)

    def test_default_client_does_not_force_dialogue_effort_on_actions(self):
        bridge = self.bridge()
        try:
            bridge.send_and_wait("回答测试")
        finally:
            bridge.close()
        messages = [json.loads(line) for line in self.protocol.read_text().splitlines()]
        self.assertNotIn("effort", messages[-1]["params"])
        self.assertIsNone(bridge._current_process)


if __name__ == "__main__":
    unittest.main()
