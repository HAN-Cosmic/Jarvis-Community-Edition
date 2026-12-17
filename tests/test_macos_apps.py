import sys
import threading
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from action_kernel import ActionKernel, ToolCall  # noqa: E402
from macos_apps import ApplicationLifecycleAdapter, ApplicationPortError  # noqa: E402


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class FakeApplicationPort:
    def __init__(self):
        self.calls = []
        self.pid = 321
        self.launch_time = 1234.5
        self.frontmost = True
        self.running = True
        self.malformed = False

    def _state(self, bundle_id):
        if self.malformed:
            return {"running": True}
        return {
            "bundle_id": bundle_id,
            "running": True,
            "pid": self.pid,
            "launch_time": self.launch_time,
            "app_name": "Test App",
            "frontmost": self.frontmost,
        }

    def state(self, bundle_id):
        self.calls.append(("state", bundle_id))
        return self._state(bundle_id)

    def open(self, bundle_id, path):
        self.calls.append(("open", bundle_id, path))
        return self._state(bundle_id)

    def activate(self, bundle_id, pid, launch_time):
        self.calls.append(("activate", bundle_id, pid, launch_time))
        return self._state(bundle_id)

    def quit(self, bundle_id, pid, launch_time):
        self.calls.append(("quit", bundle_id, pid, launch_time))
        self.running = False
        return {"bundle_id": bundle_id, "running": False}


class ApplicationLifecycleAdapterTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.port = FakeApplicationPort()
        self.kernel = ActionKernel(clock=self.clock)
        tokens = iter(("A" * 32, "B" * 32, "C" * 32))
        self.adapter = ApplicationLifecycleAdapter(
            self.kernel,
            port=self.port,
            clock=self.clock,
            token_factory=lambda: next(tokens),
            capability_ttl=10,
        )

    def auth(self, task="task-a", turn="turn-a", principal="community", ttl=30):
        return self.kernel.issue_action_authorization(
            task_id=task,
            turn_id=turn,
            principal_id=principal,
            ttl_seconds=ttl,
        )

    def open_app(self, authorization=None):
        authorization = authorization or self.auth()
        result = self.kernel.execute(
            ToolCall("macos.app.open", {"app_id": "textedit"}),
            authorization=authorization,
        )
        return authorization, result

    def test_unknown_app_is_denied_before_port_call(self):
        result = self.kernel.execute(
            ToolCall("macos.app.open", {"app_id": "terminal"}),
            authorization=self.auth(),
        )
        self.assertFalse(result.success)
        self.assertEqual(result.error, "app_not_allowed")
        self.assertEqual(self.port.calls, [])

    def test_open_uses_exact_catalog_and_returns_opaque_bound_handle(self):
        _, result = self.open_app()
        self.assertTrue(result.success)
        self.assertTrue(result.verified)
        self.assertEqual(
            self.port.calls[0],
            ("open", "com.apple.TextEdit", "/System/Applications/TextEdit.app"),
        )
        observation = dict(result.observation)
        self.assertEqual(observation["app_handle"], "A" * 32)
        self.assertNotIn("pid", observation)
        self.assertNotIn("path", observation)
        self.assertTrue(tuple(result.evidence))

    def test_open_requires_frontmost_postcondition(self):
        self.port.frontmost = False
        _, result = self.open_app()
        self.assertFalse(result.success)
        self.assertEqual(result.error, "postcondition_failed")

    def test_handle_cannot_cross_task_turn_or_principal(self):
        auth, opened = self.open_app()
        handle = opened.observation["app_handle"]
        for other in (
            self.auth(task="task-b"),
            self.auth(turn="turn-b"),
            self.auth(principal="mallory"),
        ):
            result = self.kernel.execute(
                ToolCall("macos.app.activate", {"app_handle": handle}),
                authorization=other,
            )
            self.assertFalse(result.success)
            self.assertEqual(result.error, "stale_app_handle")
        self.assertEqual([call for call in self.port.calls if call[0] == "activate"], [])

    def test_expired_or_restarted_instance_fails_closed(self):
        auth, opened = self.open_app()
        handle = opened.observation["app_handle"]
        self.clock.now += 11
        expired = self.kernel.execute(
            ToolCall("macos.app.activate", {"app_handle": handle}),
            authorization=auth,
        )
        self.assertFalse(expired.success)
        self.assertEqual(expired.error, "stale_app_handle")

        auth2, opened2 = self.open_app(self.auth(task="task-c"))
        self.port.pid += 1
        restarted = self.kernel.execute(
            ToolCall(
                "macos.app.activate",
                {"app_handle": opened2.observation["app_handle"]},
            ),
            authorization=auth2,
        )
        self.assertFalse(restarted.success)
        self.assertEqual(restarted.error, "stale_app")

    def test_quit_requires_one_shot_physical_confirmation(self):
        auth, opened = self.open_app()
        call = ToolCall(
            "macos.app.quit", {"app_handle": opened.observation["app_handle"]}
        )
        denied = self.kernel.execute(call, authorization=auth)
        self.assertFalse(denied.success)
        self.assertEqual(denied.error, "confirmation_required")
        self.assertEqual([item for item in self.port.calls if item[0] == "quit"], [])

        grant = self.kernel.issue_confirmation_grant(call, authorization=auth)
        result = self.kernel.execute(
            call,
            authorization=auth,
            confirmation=grant,
        )
        self.assertTrue(result.success)
        self.assertTrue(result.verified)
        replay = self.kernel.execute(
            call,
            authorization=auth,
            confirmation=grant,
        )
        self.assertFalse(replay.success)
        self.assertEqual(len([item for item in self.port.calls if item[0] == "quit"]), 1)

    def test_pre_cancel_never_mutates_application(self):
        event = threading.Event()
        event.set()
        result = self.kernel.execute(
            ToolCall("macos.app.open", {"app_id": "textedit"}),
            authorization=self.auth(),
            cancel_event=event,
        )
        self.assertFalse(result.success)
        self.assertEqual(result.error, "cancelled")
        self.assertEqual(self.port.calls, [])

    def test_malformed_native_state_fails_closed(self):
        self.port.malformed = True
        _, result = self.open_app()
        self.assertFalse(result.success)
        self.assertEqual(result.error, "invalid_helper_response")

    def test_invalidation_revokes_bound_handle(self):
        auth, opened = self.open_app()
        self.adapter.invalidate(task_id=auth.task_id)
        result = self.kernel.execute(
            ToolCall(
                "macos.app.activate",
                {"app_handle": opened.observation["app_handle"]},
            ),
            authorization=auth,
        )
        self.assertFalse(result.success)
        self.assertEqual(result.error, "stale_app_handle")


if __name__ == "__main__":
    unittest.main()
