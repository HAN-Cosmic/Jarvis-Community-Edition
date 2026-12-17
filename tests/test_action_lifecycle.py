import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402


class ActionLifecycleTests(unittest.TestCase):
    def assistant(self):
        return SimpleNamespace(
            _action_lock=threading.RLock(),
            _active_action_task_id=None,
            _active_action_cancel=None,
            _action_epoch=0,
            _action_admission_open=True,
            _turn_id="turn-1",
            is_awake=True,
            stop_event=threading.Event(),
            computer_actions=mock.Mock(),
            visual=mock.Mock(),
            events=mock.Mock(),
        )

    def test_new_task_cancels_and_invalidates_previous_task(self):
        assistant = self.assistant()
        first = main.CommandAuthorizationContext("task-a", "turn-1", "community")
        second = main.CommandAuthorizationContext("task-b", "turn-1", "community")
        first_cancel = main.VoiceAssistant._activate_action_context(
            assistant, first
        )
        second_cancel = main.VoiceAssistant._activate_action_context(
            assistant, second
        )
        self.assertTrue(first_cancel.is_set())
        self.assertFalse(second_cancel.is_set())
        self.assertEqual(assistant._active_action_task_id, "task-b")
        assistant.computer_actions.invalidate_authorizations.assert_called_once_with(
            task_id="task-a"
        )

    @mock.patch.object(main, "_dnd_mode", False)
    def test_context_requires_same_live_task_turn_and_deadline(self):
        assistant = self.assistant()
        context = main.CommandAuthorizationContext("task-a", "turn-1", "community")
        main.VoiceAssistant._activate_action_context(assistant, context)
        self.assertTrue(
            main.VoiceAssistant._action_context_is_current(
                assistant, context, deadline=time.monotonic() + 1
            )
        )
        self.assertFalse(
            main.VoiceAssistant._action_context_is_current(
                assistant, context, deadline=time.monotonic() - 1
            )
        )
        assistant._turn_id = "turn-2"
        self.assertFalse(
            main.VoiceAssistant._action_context_is_current(assistant, context)
        )

    def test_lifecycle_invalidation_cancels_waiter_and_hud(self):
        assistant = self.assistant()
        context = main.CommandAuthorizationContext("task-a", "turn-1", "community")
        cancel = main.VoiceAssistant._activate_action_context(assistant, context)
        main.VoiceAssistant._invalidate_action_authorization(
            assistant, "dnd_entered", turn_id="turn-1"
        )
        self.assertTrue(cancel.is_set())
        self.assertIsNone(assistant._active_action_task_id)
        assistant.computer_actions.invalidate_authorizations.assert_called_with(
            task_id=None, turn_id="turn-1"
        )
        assistant.visual.cancel_pending_confirmations.assert_called_once_with()

    def test_lifecycle_revocation_cannot_be_reopened_by_queued_old_context(self):
        assistant = self.assistant()
        old_context = main.CommandAuthorizationContext(
            "old-task", "turn-1", "community", action_epoch=0
        )

        main.VoiceAssistant._invalidate_action_authorization(
            assistant, "api_exit"
        )
        late_cancel = main.VoiceAssistant._activate_action_context(
            assistant, old_context
        )

        self.assertTrue(late_cancel.is_set())
        self.assertIsNone(assistant._active_action_task_id)
        self.assertFalse(
            main.VoiceAssistant._action_context_is_current(
                assistant, old_context
            )
        )


if __name__ == "__main__":
    unittest.main()
