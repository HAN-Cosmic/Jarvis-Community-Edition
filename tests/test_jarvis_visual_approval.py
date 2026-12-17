import base64
import json
import socket
import sys
import threading
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from assistants.jarvis.visual import JarvisVisual  # noqa: E402


class JarvisVisualApprovalTests(unittest.TestCase):
    def test_physical_approval_response_is_correlated_by_random_id(self):
        visual = JarvisVisual()
        client, server = socket.socketpair()
        visual.socket = client
        visual.connected = True
        result = []
        worker = threading.Thread(
            target=lambda: result.append(
                visual.request_confirmation("打开应用", "打开 Finder", timeout=1)
            )
        )
        worker.start()
        line = server.recv(4096).decode().strip()
        encoded = line.split(":", 1)[1]
        padded = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        visual._handle_response(f"approval_response:{payload['id']}:approve")
        worker.join(timeout=2)
        self.assertEqual(result, [True])
        client.close()
        server.close()

    def test_unknown_or_spoofed_id_cannot_approve(self):
        visual = JarvisVisual()
        visual._handle_response("approval_response:unknown:approve")
        self.assertEqual(visual._approvals, {})

    def test_first_response_atomically_wins_and_replay_is_ignored(self):
        visual = JarvisVisual()
        pending = {"event": threading.Event(), "result": None}
        visual._approvals["one-shot"] = pending
        visual._handle_response("approval_response:one-shot:approve")
        visual._handle_response("approval_response:one-shot:reject")
        self.assertTrue(pending["event"].is_set())
        self.assertIs(pending["result"], True)
        self.assertNotIn("one-shot", visual._approvals)

    def test_lifecycle_cancel_wakes_waiter_without_approval(self):
        visual = JarvisVisual()
        pending = {"event": threading.Event(), "result": None}
        visual._approvals["cancelled"] = pending
        visual.cancel_pending_confirmations()
        self.assertTrue(pending["event"].is_set())
        self.assertIsNone(pending["result"])
        self.assertEqual(visual._approvals, {})


if __name__ == "__main__":
    unittest.main()
