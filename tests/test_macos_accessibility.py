"""Adversarial tests for the capability-gated macOS Accessibility layer."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from action_kernel import ActionKernel, ToolCall  # noqa: E402
from macos_accessibility import (  # noqa: E402
    AccessibilityAdapter,
    AccessibilityPortError,
    NativeAccessibilityPort,
)


BUNDLE_ID = "com.example.SafeApp"


def element(
    *,
    path=(0, 0),
    role="AXButton",
    title="Continue",
    description="",
    identifier="continue-button",
    value="",
    actions=("AXPress",),
):
    signature = {
        "role": role,
        "subrole": "",
        "title": title,
        "description": description,
        "identifier": identifier,
    }
    return {
        "path": list(path),
        **signature,
        "value": value,
        "enabled": True,
        "focused": False,
        "actions": list(actions),
        "signature": dict(signature),
    }


class FakePort:
    def __init__(self):
        self.pid = 101
        self.launch_time = 1_700_000_000.0
        self.elements = [element()]
        self.perform_calls = []
        self.add_after_press = None
        self.snapshot_override = None

    def snapshot_application(self, bundle_id):
        if self.snapshot_override is not None:
            return self.snapshot_override
        return {
            "trusted": True,
            "bundle_id": bundle_id,
            "pid": self.pid,
            "launch_time": self.launch_time,
            "app_name": "Safe App",
            "frontmost": True,
            "window_count": 1,
            "truncated": False,
            "elements": [dict(item) for item in self.elements],
        }

    def perform(self, **kwargs):
        self.perform_calls.append(kwargs)
        if kwargs["action"] == "press":
            if self.add_after_press is not None:
                self.elements.append(self.add_after_press)
            return {"performed": True}
        if kwargs["action"] == "set_value":
            for item in self.elements:
                if tuple(item["path"]) == tuple(kwargs["path"]):
                    item["value"] = kwargs["value"]
            return {"performed": True, "value": kwargs["value"]}
        if kwargs["action"] == "insert_text":
            return {
                "performed": True,
                "verified": True,
                "document_length": len(kwargs["value"]) + 10,
            }
        raise AccessibilityPortError("unsupported_action")


class TokenFactory:
    def __init__(self):
        self.value = 0

    def __call__(self):
        self.value += 1
        return f"capability_{self.value:032d}"


class AccessibilityAdapterTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.clock = lambda: self.now
        self.kernel = ActionKernel(clock=self.clock)
        self.port = FakePort()
        self.adapter = AccessibilityAdapter(
            self.kernel,
            port=self.port,
            allowed_bundle_ids=frozenset({BUNDLE_ID}),
            clock=self.clock,
            token_factory=TokenFactory(),
            capability_ttl=10.0,
        )
        self.authorization = self.kernel.issue_action_authorization(
            task_id="task-a",
            turn_id="turn-a",
            principal_id="community",
        )

    def execute(self, call, *, authorization=None, confirmation=False, cancel=None):
        authorization = authorization or self.authorization
        grant = None
        if confirmation:
            grant = self.kernel.issue_confirmation_grant(
                call,
                authorization=authorization,
            )
        return self.kernel.execute(
            call,
            authorization=authorization,
            confirmation=grant,
            cancel_event=cancel,
        )

    def observe(self):
        result = self.execute(
            ToolCall("macos.accessibility.observe_app", {"bundle_id": BUNDLE_ID})
        )
        self.assertTrue(result.success)
        return result.observation["app_handle"]

    def find(self, app_handle, *, name="Continue", role="AXButton"):
        result = self.execute(
            ToolCall(
                "macos.accessibility.find_elements",
                {"app_handle": app_handle, "name": name, "role": role},
            )
        )
        self.assertTrue(result.success)
        self.assertEqual(result.observation["match_count"], 1)
        return result.observation["matches"][0]["element_handle"]

    def test_observe_is_allowlisted_and_exposes_only_opaque_app_handle(self):
        denied = self.kernel.preview(
            ToolCall(
                "macos.accessibility.observe_app",
                {"bundle_id": "com.apple.systempreferences"},
            )
        )
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, "bundle_not_allowed")
        self.assertEqual(self.port.perform_calls, [])

        handle = self.observe()
        self.assertNotEqual(handle, str(self.port.pid))
        trace_result = self.kernel.trace()[-1].result
        serialized = json.dumps(
            {
                "observation": dict(trace_result.observation),
                "evidence": [dict(item) for item in trace_result.evidence],
            }
        )
        self.assertNotIn('"pid"', serialized)
        self.assertNotIn('"path"', serialized)

    def test_element_results_hide_ax_path_and_raw_value(self):
        self.port.elements = [
            element(
                role="AXTextField",
                title="Search",
                value="private existing text",
                actions=("AXSetValue",),
            )
        ]
        result = self.execute(
            ToolCall(
                "macos.accessibility.find_elements",
                {"app_handle": self.observe(), "name": "Search"},
            )
        )
        payload = repr(result.observation)
        self.assertNotIn("private existing text", payload)
        self.assertNotIn('"path"', payload)

    def test_handles_are_bound_to_authorization_identity_and_expiry(self):
        handle = self.observe()
        other = self.kernel.issue_action_authorization(
            task_id="task-b", turn_id="turn-a", principal_id="community"
        )
        cross_task = self.execute(
            ToolCall(
                "macos.accessibility.find_elements",
                {"app_handle": handle, "name": "Continue"},
            ),
            authorization=other,
        )
        self.assertEqual(cross_task.error, "stale_app_handle")

        self.now = 111.0
        expired = self.execute(
            ToolCall(
                "macos.accessibility.find_elements",
                {"app_handle": handle, "name": "Continue"},
            )
        )
        self.assertEqual(expired.error, "stale_app_handle")

    def test_invalidation_removes_all_task_capabilities(self):
        app_handle = self.observe()
        element_handle = self.find(app_handle)
        self.adapter.invalidate(task_id="task-a")
        find_result = self.execute(
            ToolCall(
                "macos.accessibility.find_elements",
                {"app_handle": app_handle, "name": "Continue"},
            )
        )
        self.assertEqual(find_result.error, "stale_app_handle")
        press = ToolCall(
            "macos.accessibility.press",
            {
                "element_handle": element_handle,
                "postcondition": {
                    "kind": "element_present",
                    "role": "AXStaticText",
                    "name": "Ready",
                },
            },
        )
        self.assertEqual(self.execute(press, confirmation=True).error, "stale_element_handle")
        self.assertEqual(self.port.perform_calls, [])

    def test_press_requires_one_exact_confirmation_and_verifies_transition(self):
        self.port.add_after_press = element(
            path=(0, 2),
            role="AXStaticText",
            title="Ready",
            identifier="ready-label",
            actions=(),
        )
        handle = self.find(self.observe())
        call = ToolCall(
            "macos.accessibility.press",
            {
                "element_handle": handle,
                "postcondition": {
                    "kind": "element_present",
                    "role": "AXStaticText",
                    "name": "Ready",
                },
            },
        )
        without_confirmation = self.execute(call)
        self.assertEqual(without_confirmation.error, "confirmation_required")
        self.assertEqual(self.port.perform_calls, [])

        completed = self.execute(call, confirmation=True)
        self.assertTrue(completed.success)
        self.assertTrue(completed.verified)
        self.assertEqual(len(self.port.perform_calls), 1)

        replay = self.execute(call, confirmation=True)
        self.assertEqual(replay.error, "stale_element_handle")
        self.assertEqual(len(self.port.perform_calls), 1)

    def test_target_drift_or_app_restart_never_falls_back(self):
        handle = self.find(self.observe())
        self.port.elements[0]["title"] = "Different control"
        self.port.elements[0]["signature"]["title"] = "Different control"
        call = ToolCall(
            "macos.accessibility.press",
            {
                "element_handle": handle,
                "postcondition": {
                    "kind": "element_present",
                    "role": "AXStaticText",
                    "name": "Ready",
                },
            },
        )
        self.assertEqual(self.execute(call, confirmation=True).error, "stale_element")
        self.assertEqual(self.port.perform_calls, [])

        app_handle = self.observe()
        self.port.pid = 202
        restarted = self.execute(
            ToolCall(
                "macos.accessibility.find_elements",
                {"app_handle": app_handle, "name": "Different"},
            )
        )
        self.assertEqual(restarted.error, "stale_app")

    def test_dangerous_labels_are_blocked_even_after_confirmation(self):
        self.port.elements = [element(title="Delete account")]
        handle = self.find(self.observe(), name="Delete account")
        call = ToolCall(
            "macos.accessibility.press",
            {
                "element_handle": handle,
                "postcondition": {
                    "kind": "element_present",
                    "role": "AXStaticText",
                    "name": "Deleted",
                },
            },
        )
        result = self.execute(call, confirmation=True)
        self.assertEqual(result.error, "blocked_sensitive_control")
        self.assertEqual(self.port.perform_calls, [])

    def test_postcondition_must_be_false_before_press(self):
        self.port.elements.append(
            element(
                path=(0, 2),
                role="AXStaticText",
                title="Ready",
                identifier="ready-label",
                actions=(),
            )
        )
        handle = self.find(self.observe())
        call = ToolCall(
            "macos.accessibility.press",
            {
                "element_handle": handle,
                "postcondition": {
                    "kind": "element_present",
                    "role": "AXStaticText",
                    "name": "Ready",
                },
            },
        )
        result = self.execute(call, confirmation=True)
        self.assertEqual(result.error, "postcondition_already_true")
        self.assertEqual(self.port.perform_calls, [])

    def test_set_value_requires_confirmation_and_returns_only_digest(self):
        self.port.elements = [
            element(
                role="AXTextField",
                title="Search",
                value="old",
                actions=("AXSetValue",),
            )
        ]
        handle = self.find(self.observe(), name="Search", role="AXTextField")
        call = ToolCall(
            "macos.accessibility.set_value",
            {"element_handle": handle, "value": "new private query"},
        )
        self.assertEqual(self.execute(call).error, "confirmation_required")
        result = self.execute(call, confirmation=True)
        self.assertTrue(result.success)
        encoded = json.dumps(
            {
                "observation": dict(result.observation),
                "evidence": [dict(item) for item in result.evidence],
            }
        )
        self.assertNotIn("new private query", encoded)
        self.assertEqual(result.observation["value_length"], 17)

    def test_prepared_text_insert_binds_unique_focused_editor_before_confirmation(self):
        self.port.elements = [
            element(
                role="AXTextArea",
                title="Document",
                value="existing",
                actions=("AXInsertText", "AXSetValue"),
            )
        ]
        self.port.elements[0]["focused"] = True
        call = self.adapter.prepare_focused_text_insert(
            bundle_id=BUNDLE_ID,
            value="private insertion",
            authorization=self.authorization,
        )
        self.assertEqual(call.name, "macos.accessibility.insert_text")
        self.assertTrue(self.kernel.preview(call).requires_confirmation)
        self.assertEqual(self.execute(call).error, "confirmation_required")
        result = self.execute(call, confirmation=True)
        self.assertTrue(result.success)
        self.assertEqual(self.port.perform_calls[0]["action"], "insert_text")
        encoded = repr((result.observation, result.evidence))
        self.assertNotIn("private insertion", encoded)

    def test_prepared_text_insert_rejects_missing_or_ambiguous_focus(self):
        self.port.elements = [
            element(
                role="AXTextArea",
                title="Document",
                actions=("AXInsertText",),
            )
        ]
        with self.assertRaisesRegex(AccessibilityPortError, "focused_editor_not_unique"):
            self.adapter.prepare_focused_text_insert(
                bundle_id=BUNDLE_ID,
                value="hello",
                authorization=self.authorization,
            )
        second = dict(self.port.elements[0])
        second["path"] = [0, 2]
        second["focused"] = True
        self.port.elements[0]["focused"] = True
        self.port.elements.append(second)
        with self.assertRaisesRegex(AccessibilityPortError, "focused_editor_not_unique"):
            self.adapter.prepare_focused_text_insert(
                bundle_id=BUNDLE_ID,
                value="hello",
                authorization=self.authorization,
            )

    def test_pre_cancel_never_reaches_port(self):
        cancel = threading.Event()
        cancel.set()
        result = self.execute(
            ToolCall("macos.accessibility.observe_app", {"bundle_id": BUNDLE_ID}),
            cancel=cancel,
        )
        self.assertEqual(result.error, "cancelled")
        self.assertEqual(self.port.perform_calls, [])

    def test_malformed_native_snapshot_fails_closed(self):
        self.port.snapshot_override = {"trusted": True}
        result = self.execute(
            ToolCall("macos.accessibility.observe_app", {"bundle_id": BUNDLE_ID})
        )
        self.assertEqual(result.error, "invalid_helper_response")


class NativeAccessibilityPortTests(unittest.TestCase):
    @mock.patch("macos_accessibility.subprocess.run")
    def test_native_port_uses_fixed_binary_and_json_stdin_without_shell(self, run):
        run.return_value = mock.Mock(
            returncode=0,
            stdout=json.dumps({"ok": True, "data": {"trusted": True}}),
            stderr="",
        )
        helper = Path("/tmp/fixed-accessibility-helper")
        with mock.patch.object(Path, "is_file", return_value=True):
            result = NativeAccessibilityPort(helper, system="Darwin").snapshot_application(
                BUNDLE_ID
            )
        self.assertEqual(result, {"trusted": True})
        args, kwargs = run.call_args
        self.assertEqual(args[0], [str(helper)])
        self.assertNotIn("shell", kwargs)
        payload = json.loads(kwargs["input"])
        self.assertEqual(payload, {"operation": "snapshot", "bundle_id": BUNDLE_ID})


if __name__ == "__main__":
    unittest.main()
