"""Every way out of an authorized command revokes the same state.

AGENTS.md requires standby, DND, audio recovery, timeout and exit to clear
authorization, audio buffers, HUD state and ``turn_id``. These tests drive the
real methods and also pin the structure so a future reset path cannot clear
fields by hand and forget one.
"""

import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402
from utterance_capture import SpeechGatedAudioBuffer  # noqa: E402

SOURCE = (ROOT / "src" / "main.py").read_text(encoding="utf-8")


def authorized_assistant(**overrides):
    """A fake mid-command assistant holding every kind of revocable state."""
    utterance = SpeechGatedAudioBuffer(16000)
    utterance.append(np.ones(1600, np.float32))
    target = SimpleNamespace(
        is_awake=True,
        continuous_mode=True,
        _speaker_verified=True,
        _wake_speaker_verified=True,
        _verified_speaker_name="community",
        _wake_audio_buffer=[[0.1] * 100],
        _utterance_audio_buffer=utterance,
        _turn_id="turn-1",
        _turn_started_at=None,
        visual=mock.Mock(),
        events=mock.Mock(),
        jarvis=mock.Mock(),
        stop_event=threading.Event(),
        _keyword_stream_reset_event=threading.Event(),
        _stop_openclaw_request=threading.Event(),
        _interrupt_openclaw_silent=mock.Mock(),
        _invalidate_action_authorization=mock.Mock(),
        _clear_queue=mock.Mock(),
        _continuous_follow_up_enabled=lambda: False,
    )
    for name in ("_clear_voice_authorization", "_reset_to_standby", "_complete_turn"):
        setattr(target, name, getattr(main.VoiceAssistant, name).__get__(target))
    for key, value in overrides.items():
        setattr(target, key, value)
    return target


def assert_fully_revoked(target):
    assert target.is_awake is False
    assert target.continuous_mode is False
    assert target._speaker_verified is False
    assert target._wake_speaker_verified is False
    assert target._verified_speaker_name is None
    assert target._wake_audio_buffer == []
    assert target._utterance_audio_buffer.sample_count == 0
    assert target._turn_id is None
    target.visual.clear_texts.assert_called()
    target.visual.hide_effects.assert_called()


def test_clearing_authorization_keeps_the_session_but_drops_authority_and_audio():
    target = authorized_assistant()
    capture_id = target._utterance_audio_buffer.capture_id
    target._clear_voice_authorization()
    assert target._speaker_verified is False
    assert target._wake_speaker_verified is False
    assert target._verified_speaker_name is None
    assert target._wake_audio_buffer == []
    assert target._utterance_audio_buffer.sample_count == 0
    # Audio captured before the reset can never be correlated with later audio.
    assert target._utterance_audio_buffer.capture_id != capture_id
    # Retry paths stay in the conversation; only standby paths leave it.
    assert target.is_awake is True and target._turn_id == "turn-1"


def test_reset_to_standby_revokes_everything_and_records_the_outcome():
    target = authorized_assistant()
    target._reset_to_standby("audio_recovery")
    assert_fully_revoked(target)
    target._invalidate_action_authorization.assert_called_once_with(
        "audio_recovery", turn_id="turn-1"
    )
    event = [call for call in target.events.log.call_args_list if call.args[0] == "turn.completed"]
    assert event and event[0].kwargs["outcome"] == "audio_recovery"


def _dnd(target):
    main.VoiceAssistant.enter_dnd_mode(target)


def _shutdown(target):
    with mock.patch.object(main, "stop_tts"):
        main.VoiceAssistant.shutdown_runtime(target)


def _finish_turn(target):
    main.VoiceAssistant._finish_voice_turn(target)


def _exit(target):
    with mock.patch.object(main, "play_prebuilt_voice"), \
            mock.patch.object(main, "is_tts_playing", return_value=False):
        main.VoiceAssistant.exit_standby(target)


@pytest.mark.parametrize("leave", [_dnd, _shutdown, _finish_turn, _exit],
                         ids=["dnd", "shutdown", "single_turn_done", "stand_down"])
def test_every_public_exit_path_fully_revokes(leave):
    target = authorized_assistant()
    leave(target)
    assert_fully_revoked(target)


def test_standby_reset_is_idempotent():
    target = authorized_assistant()
    target._reset_to_standby("standby")
    target._reset_to_standby("standby")
    assert_fully_revoked(target)
    assert target._invalidate_action_authorization.call_count == 1


def test_exit_while_already_in_standby_does_nothing():
    target = authorized_assistant(is_awake=False, continuous_mode=False)
    _exit(target)
    target._interrupt_openclaw_silent.assert_not_called()


# ── structure: resets go through the helper ──────────────────────────────


def _body(name):
    assistant_source = SOURCE.split("class VoiceAssistant:", 1)[1]
    match = re.search(rf"\n    def {name}\(.*?(?=\n    def |\nclass |\Z)", assistant_source, re.S)
    assert match, name
    return match.group(0)


def test_authorization_fields_are_only_revoked_in_one_place():
    outside = SOURCE.replace(_body("_clear_voice_authorization"), "").replace(
        _body("__init__"), ""
    )
    assert "self._wake_speaker_verified = False" not in outside
    # _init_speaker_verification legitimately initialises the name; nothing
    # else may clear it by hand.
    outside = outside.replace(_body("_init_speaker_verification"), "")
    assert "self._verified_speaker_name = None" not in outside


@pytest.mark.parametrize(
    "name",
    ["enter_dnd_mode", "shutdown_runtime", "exit_standby", "_finish_voice_turn",
     "_restart_assistant", "_process_recognition_result", "_reset_to_standby"],
)
def test_each_exit_method_uses_the_single_revocation_point(name):
    body = _body(name)
    assert "self._clear_voice_authorization()" in body or "self._reset_to_standby(" in body


def test_audio_loop_recovery_paths_use_the_standby_reset():
    loop = _body("_process_audio")
    for outcome in ("audio_stall_recovery", "audio_recovery", "speech_stopped"):
        assert f'self._reset_to_standby("{outcome}")' in loop
    assert loop.count('self._reset_to_standby("audio_stall_recovery")') == 2


def test_removed_write_only_state_does_not_come_back():
    for name in ("_pending_wake_audio", "_conv_audio_buffer", "_vad_buffer",
                 "_verify_current_speaker"):
        assert name not in SOURCE
