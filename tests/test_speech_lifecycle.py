"""Model-free adversarial tests for canceled and stalled speech workers."""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import main
import tts
from speech_output import SpeechOutput
from speech_reply import ReplyPipeline
from voice_stop import authorized_speech_stop, is_speech_stop


def test_old_generation_cannot_reenter_or_clear_new_generation():
    output = SpeechOutput(mock.Mock())
    old = output.begin()
    new = output.begin()
    assert old.canceled.is_set()
    output.finish(old)
    assert output.current(new)
    output.cancel(old)
    assert output.current(new)
    with output.start_guard(old) as admitted:
        assert not admitted
    output.stop()
    assert new.canceled.is_set()
    assert not output.active


def test_cancel_during_synthesis_never_plays_the_late_result():
    entered, release, exited = (threading.Event() for _ in range(3))
    play = mock.Mock(return_value=True)

    def synthesize(text):
        entered.set()
        assert release.wait(1)
        exited.set()
        return np.zeros(100), 16000

    canceled = threading.Event()
    pipeline = ReplyPipeline(synthesize=synthesize, play=play, canceled=canceled)
    pipeline.feed("First sentence.")
    assert entered.wait(1)
    canceled.set()
    assert not pipeline.wait()
    release.set()
    assert exited.wait(1)
    assert pipeline.done.wait(1)
    play.assert_not_called()


def test_synthesis_exception_completes_instead_of_waiting_for_missing_sequence():
    pipeline = ReplyPipeline(
        synthesize=mock.Mock(side_effect=ValueError("failed model")),
        play=mock.Mock(), canceled=threading.Event(), timeout=0.5,
    )
    pipeline.feed("Reply.")
    pipeline.finish_input()
    assert not pipeline.wait()
    assert isinstance(pipeline.error, ValueError)


def test_empty_synthesis_reports_failure_not_successful_silence():
    play = mock.Mock()
    pipeline = ReplyPipeline(synthesize=lambda text: None, play=play,
                             canceled=threading.Event(), timeout=0.5)
    pipeline.feed("Reply.")
    pipeline.finish_input()
    assert not pipeline.wait()
    assert isinstance(pipeline.error, RuntimeError)
    play.assert_not_called()


def test_hung_synthesis_has_a_bounded_wait_and_late_audio_is_discarded():
    release = threading.Event()
    play = mock.Mock(return_value=True)

    def synthesize(text):
        release.wait(1)
        return np.zeros(100), 16000

    pipeline = ReplyPipeline(synthesize=synthesize, play=play,
                             canceled=threading.Event(), timeout=0.05)
    pipeline.feed("Reply.")
    pipeline.finish_input()
    try:
        assert not pipeline.wait()
        assert isinstance(pipeline.error, TimeoutError)
    finally:
        release.set()
    play.assert_not_called()


def test_serial_synthesis_overlaps_ordered_playback_and_flushes_english_period():
    spoken = []
    pipeline = ReplyPipeline(
        synthesize=lambda text: (text, 16000),
        play=lambda text, sr: spoken.append(text) is None,
        canceled=threading.Event(), timeout=1,
    )
    pipeline.feed("First.")
    pipeline.feed(" Second.")
    pipeline.feed(" Tail without punctuation")
    pipeline.finish_input()
    assert pipeline.wait()
    assert spoken == ["First.", "Second.", "Tail without punctuation"]
    assert pipeline._segments.maxsize == 8
    assert pipeline._audio.maxsize == 2


def test_playback_exception_or_incomplete_stream_fails_closed():
    for play in (mock.Mock(side_effect=RuntimeError("output error")),
                 mock.Mock(return_value=False)):
        pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                                 play=play, canceled=threading.Event(), timeout=1)
        pipeline.feed("Reply.")
        pipeline.finish_input()
        assert not pipeline.wait()
        assert isinstance(pipeline.error, RuntimeError)


def test_scoped_local_feedback_cannot_restart_after_cancel():
    output = SpeechOutput(mock.Mock())
    backend = mock.Mock()
    backend.is_available.return_value = True
    backend.synthesize_to_array.return_value = (np.zeros(100), 16000)
    session = output.begin()
    output.stop()
    with mock.patch.object(tts, "_output", output), mock.patch.object(tts, "_assistant_tts", backend):
        with tts.speech_scope(session):
            tts.text_to_speech_play("Canceled action result.")
    backend.synthesize_to_array.assert_not_called()
    assert not output.active


def test_stop_phrases_are_exact_not_search_or_dictation_substrings():
    for phrase in ("停止说话。", "停 下", "Stop speaking!", "退下", "别说了"):
        assert is_speech_stop(phrase)
    for phrase in ("请搜索停止说话", "不要停止说话", "stop playing music",
                   "输入停止说话", "打开音乐", None):
        assert not is_speech_stop(phrase)


def test_local_stop_requires_nonempty_complete_speaker_authorized_audio():
    recognize = mock.Mock(return_value="停止说话")
    verify = mock.Mock(return_value=True)
    for audio in (None, [], np.zeros(1599)):
        assert not authorized_speech_stop(audio, 16000, recognize, verify)
    recognize.assert_not_called()
    assert authorized_speech_stop(np.zeros(1600), 16000, recognize, verify)
    verify.return_value = False
    assert not authorized_speech_stop(np.zeros(1600), 16000, recognize, verify)
    recognize.return_value = "打开浏览器"
    verify.reset_mock()
    assert not authorized_speech_stop(np.zeros(1600), 16000, recognize, verify)
    verify.assert_not_called()


def test_dnd_never_enqueues_microphone_samples_even_during_reply():
    assistant = SimpleNamespace(audio_queue=mock.Mock(), _capture_lock=threading.RLock())
    with mock.patch.object(main, "_dnd_mode", True):
        main.VoiceAssistant._audio_callback(assistant, np.zeros(100), 100, None, None)
    assistant.audio_queue.put.assert_not_called()


def test_obsolete_capture_stream_cannot_feed_after_recovery():
    assistant = SimpleNamespace(
        audio_queue=mock.Mock(), _capture_lock=threading.RLock(), _capture_epoch=2,
        _last_audio_frame_at=None, _audio_frames_received=0,
    )
    assistant.audio_queue.qsize.return_value = 0
    with mock.patch.object(main, "_dnd_mode", False):
        main.VoiceAssistant._audio_callback(
            assistant, np.zeros(100), 100, None, None, capture_epoch=1)
        assistant.audio_queue.put.assert_not_called()
        main.VoiceAssistant._audio_callback(
            assistant, np.zeros(100), 100, None, None, capture_epoch=2)
    assistant.audio_queue.put.assert_called_once()
    assert assistant._audio_frames_received == 100


def test_superseded_cloud_request_cannot_update_hud_or_finish_new_turn():
    assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
    assistant._reply_lock = threading.RLock()
    assistant._turn_id = "old-turn"
    assistant._action_epoch = 1
    assistant._reply_session = None
    assistant.events = mock.Mock()
    assistant.visual = mock.Mock()
    assistant._openclaw_request_active = threading.Event()
    assistant._handle_local_computer_action = mock.Mock(return_value=False)
    assistant._finish_voice_turn = mock.Mock()
    assistant.openclaw = mock.Mock()
    started, release = threading.Event(), threading.Event()

    def request(text, **callbacks):
        started.set()
        assert release.wait(1)
        callbacks["on_chunk"]("Stale reply.")
        return "Stale reply."

    assistant.openclaw.send_and_wait_stream.side_effect = request
    output = SpeechOutput(mock.Mock())
    with mock.patch.object(tts, "_output", output):
        worker = threading.Thread(target=assistant._on_recognized,
                                  args=("Tell me a story", main.CommandAuthorizationContext(
                                      "task", "old-turn", "community", action_epoch=1)))
        worker.start()
        assert started.wait(1)
        with assistant._reply_lock:
            output.stop()
            assistant._reply_session = output.begin()
            assistant._turn_id = "new-turn"
            assistant._is_processing = True
            assistant._is_openclaw_busy = True
        release.set()
        worker.join(1)
        assert not worker.is_alive()
        assert assistant._is_processing
        assert assistant._is_openclaw_busy
        assistant.visual.show_ai_text.assert_called_once_with("Thinking…")
        assistant._finish_voice_turn.assert_not_called()
        output.stop()


def reply_assistant():
    assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
    assistant._reply_lock = threading.RLock()
    assistant._turn_id = "turn"
    assistant._action_epoch = 1
    assistant._reply_session = None
    assistant.events = mock.Mock()
    assistant.visual = mock.Mock()
    assistant._openclaw_request_active = threading.Event()
    assistant._handle_local_computer_action = mock.Mock(return_value=False)
    assistant._finish_voice_turn = mock.Mock()
    assistant.openclaw = mock.Mock()
    return assistant


def test_self_introduction_never_requires_cloud():
    assistant = reply_assistant()
    output = SpeechOutput(mock.Mock())
    with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play") as speak:
        assistant._on_recognized("介绍一下你自己。")
    speak.assert_called_once_with("I'm Jarvis, your private voice assistant.")
    assistant.openclaw.send_and_wait_stream.assert_not_called()
    assert not assistant._is_processing
    assert not output.active


@pytest.mark.parametrize("failure", ["cli", "synthesis"])
def test_reply_failure_speaks_once_with_fresh_cancel_token(failure):
    assistant = reply_assistant()
    if failure == "cli":
        assistant.openclaw.send_and_wait_stream.side_effect = RuntimeError("missing CLI")
    else:
        assistant.openclaw.send_and_wait_stream.return_value = "A reply."
    output = SpeechOutput(mock.Mock())
    spoken = []

    def speak(text):
        session = tts._scope.session
        assert output.current(session)
        spoken.append((text, session))

    with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play", side_effect=speak), mock.patch.object(tts, "synthesize_for_session", side_effect=ValueError("failed model")):
        assistant._on_recognized("Tell me a story")
    assert len(spoken) == 1
    assert spoken[0][0] == "My reply failed. Please try again."
    assert spoken[0][1].canceled.is_set()
    assert not assistant._is_processing
    assert not assistant._is_openclaw_busy
    assert not assistant._openclaw_request_active.is_set()
    assert not output.active
    assistant._finish_voice_turn.assert_called_once()


@pytest.mark.parametrize("replace", [False, True])
def test_stopped_or_superseded_failure_does_not_resurrect_speech(replace):
    assistant = reply_assistant()
    output = SpeechOutput(mock.Mock())
    session = output.begin()
    assistant._reply_session = session
    output.stop()
    if replace:
        assistant._reply_session = output.begin()
    with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play") as speak:
        assert assistant._report_reply_failure(session, chinese=False) is None
    speak.assert_not_called()
    assistant.openclaw.cancel_current_request.assert_not_called()
    assistant.visual.show_ai_text.assert_not_called()
    assert output.active == replace


def test_failure_feedback_can_be_interrupted_without_clearing_next_reply():
    assistant = reply_assistant()
    assistant.openclaw.send_and_wait_stream.side_effect = RuntimeError("missing CLI")
    output = SpeechOutput(mock.Mock())
    replacement = []

    def interrupt(text):
        assert text == "暂时无法回答，请稍后重试。"
        with assistant._reply_lock:
            output.stop()
            new = output.begin()
            replacement.append(new)
            assistant._reply_session = new
            assistant._is_processing = True
            assistant._is_openclaw_busy = True

    with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play", side_effect=interrupt):
        assistant._on_recognized("Tell me a story，请用中文回答")
    assert output.current(replacement[0])
    assert assistant._is_processing
    assert assistant._is_openclaw_busy
    assistant._finish_voice_turn.assert_not_called()
    output.stop()


def test_broken_feedback_backend_still_cleans_up_without_retry_loop():
    assistant = reply_assistant()
    assistant.openclaw.send_and_wait_stream.side_effect = RuntimeError("missing CLI")
    output = SpeechOutput(mock.Mock())
    with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play", side_effect=ValueError("output failed")) as speak:
        assistant._on_recognized("Tell me a story")
    speak.assert_called_once()
    assert not output.active
    assert assistant._reply_session is None
    assert not assistant._is_processing
    assistant._finish_voice_turn.assert_called_once()


def test_status_distinguishes_brain_readiness_from_capture_health():
    assistant = reply_assistant()
    assistant.current_cfg = {"id": "jarvis"}
    assistant._last_audio_frame_at = main.time.monotonic()
    assistant._final_asr_provider = "doubao"
    assistant._doubao_asr_client = object()
    assistant._is_awake = False
    assistant._is_processing = False
    assistant._is_openclaw_busy = False
    assistant._audio_frames_received = 100
    assistant.audio_queue = mock.Mock()
    assistant.audio_queue.qsize.return_value = 0
    assistant.openclaw.readiness_snapshot.return_value = {"state": "unavailable", "reason": "cli_missing"}
    with mock.patch.object(main, "_load_codex_mcp_allowlist", return_value=[]), mock.patch.object(main, "_dnd_mode", False):
        status = assistant.status_snapshot()
    assert status["audio_capture_healthy"]
    assert status["brain_readiness"] == {"state": "unavailable", "reason": "cli_missing"}


def test_hung_failure_feedback_is_bounded_and_cannot_play_after_new_turn():
    assistant = reply_assistant()
    output = SpeechOutput(mock.Mock())
    original = output.begin()
    assistant._reply_session = original
    entered, release, completed = (threading.Event() for _ in range(3))
    admitted = []

    def delayed_speech(text):
        session = tts._scope.session
        entered.set()
        release.wait(1)
        with output.start_guard(session) as allowed:
            admitted.append(allowed)
        completed.set()

    with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play", side_effect=delayed_speech):
        feedback = assistant._report_reply_failure(original, chinese=False, timeout=0.05)
        assert entered.is_set()
        assert feedback.canceled.is_set()
        new = output.begin()
        release.set()
        assert completed.wait(1)
    assert admitted == [False]
    assert output.current(new)
    output.stop()


def test_reply_capture_boundary_includes_echo_tail_only_after_playback():
    assistant = SimpleNamespace(_is_processing=True)
    output = SpeechOutput(mock.Mock())
    silent = output.begin()
    spoken = output.begin()

    def play(*args, start_guard, **kwargs):
        with start_guard() as admitted:
            return admitted

    with mock.patch.object(tts, "_output", output), mock.patch.object(tts.audio, "play_array", side_effect=play):
        assert not tts.play_session_array(np.ones(4), 16000, silent)
        assert tts.play_session_array(np.ones(4), 16000, spoken)
        first = spoken.first_playback_at
        assert first is not None and silent.first_playback_at is None
        assert tts.play_session_array(np.ones(4), 16000, spoken)
        assert spoken.first_playback_at == first
    with mock.patch.object(main.time, "monotonic", return_value=12.0):
        main.VoiceAssistant._resume_command_capture(assistant, silent)
        assert assistant._command_capture_after == 12.0
        main.VoiceAssistant._resume_command_capture(assistant, spoken)
        assert assistant._command_capture_after == 12.25
    assert not assistant._is_processing


def test_waiting_reply_has_a_short_first_text_deadline_and_speaks_failure():
    assistant = reply_assistant()
    assistant.openclaw.send_and_wait_stream.side_effect = lambda *args, **kwargs: release.wait(1)
    release = threading.Event()
    output = SpeechOutput(mock.Mock())
    now = [0.0]
    def advance():
        now[0] += 21
        return now[0]
    try:
        with mock.patch.object(tts, "_output", output), mock.patch.object(main, "text_to_speech_play") as speak, mock.patch.object(main.time, "monotonic", side_effect=advance):
            assistant._on_recognized("Tell me about today's news")
        speak.assert_called_once_with("My reply failed. Please try again.")
        assistant.openclaw.cancel_current_request.assert_called_once()
        assert not assistant._is_processing
    finally:
        release.set()


def test_late_punctuation_does_not_cancel_a_spoken_reply():
    play = mock.Mock(return_value=True)
    synth = mock.Mock(side_effect=lambda s: (s, 16000) if s[0].isalnum() else None)
    pipeline = ReplyPipeline(synthesize=synth, play=play, canceled=threading.Event(),
                             clean=main._clean_for_tts, timeout=1)
    for part in ("Ready.", "!", "。", "好"):
        pipeline.feed(part)
    pipeline.finish_input()
    assert pipeline.wait()
    assert play.call_args_list == [mock.call("Ready.", 16000), mock.call("好", 16000)]


def test_long_first_clause_starts_before_the_remaining_tokens():
    played = []
    started = threading.Event()
    def play(text, rate):
        played.append(text)
        started.set()
        return True
    pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                             play=play, canceled=threading.Event())
    pipeline.feed("If you want to save time,")
    pipeline.feed(" start")
    first = started.wait(.35)
    pipeline.feed(" with the simplest step.")
    pipeline.finish_input()
    assert pipeline.wait()
    assert first and played == ["If you want to save time,", "start with the simplest step."]


@pytest.mark.parametrize("prefix", ["Yes, sir", "The entire project costs 120,000 dollars",
                                    "If you want to save time, start here. Then stop.",
                                    "如果你今天想早点出发，建议先整理好行李"])
def test_keeps_unsuitable_clause_boundaries_intact(prefix):
    played = []
    pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                             play=lambda text, rate: played.append(text) is None,
                             canceled=threading.Event())
    pipeline.feed(prefix)
    pipeline.finish_input()
    assert pipeline.wait()
    assert played == [prefix]


@pytest.mark.parametrize("first, rest", [
    ("You can start with the browser.", "Open the settings and choose the profile you want to use today."),
    ("先把浏览器打开。", "接下来打开设置页面，选择你平时使用的个人资料，然后查看里面的选项。"),
])
def test_long_batched_reply_queues_the_first_sentence_separately(first, rest):
    play = mock.Mock(return_value=True)
    pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                             play=play, canceled=threading.Event())
    pipeline.feed(first + " " + rest)
    pipeline.finish_input()
    assert pipeline.wait()
    assert play.call_args_list == [mock.call(first, 16000), mock.call(rest, 16000)]


def test_finish_cannot_overtake_the_last_unpunctuated_segment():
    import queue
    import speech_reply

    empty = threading.Event()
    release = threading.Event()

    class SlowTimeout(queue.Queue):
        def get(self, *args, **kwargs):
            if self.maxsize == 8 and not empty.is_set():
                empty.set()
                release.wait(2)
                raise queue.Empty
            return super().get(*args, **kwargs)

    play = mock.Mock(return_value=True)
    with mock.patch.object(speech_reply.queue, "Queue", SlowTimeout):
        pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                                 play=play, canceled=threading.Event(), timeout=1)
        try:
            assert empty.wait(1)
            pipeline.feed("Last words")
            pipeline.finish_input()
        finally:
            release.set()
        assert pipeline.wait()
        play.assert_called_once_with("Last words", 16000)


def test_first_playback_timestamp_requires_successful_device_start():
    output = SpeechOutput(mock.Mock())
    session = output.begin()

    def play(*args, start_guard, **kwargs):
        with start_guard() as allowed:
            assert allowed
            raise OSError("unavailable")

    with mock.patch.object(tts, "_output", output), mock.patch.object(tts.audio, "play_array", side_effect=play):
        with pytest.raises(OSError):
            tts.play_session_array(np.ones(4), 16000, session)
    assert session.first_playback_at is None


@pytest.mark.parametrize("first, tail", [
    ("The quickest way to get started,", " open the settings and choose your preferred language."),
    ("如果你想让电脑在夜里自动进入休眠，", "可以先打开系统设置调整时间。"),
])
def test_batched_long_sentence_starts_at_a_natural_pause(first, tail):
    play = mock.Mock(return_value=True)
    pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                             play=play, canceled=threading.Event())
    pipeline.feed(first + tail)
    pipeline.finish_input()
    assert pipeline.wait()
    assert play.call_args_list == [mock.call(first, 16000), mock.call(tail.strip(), 16000)]


def test_streamed_decimal_keeps_its_fraction():
    play = mock.Mock(return_value=True)
    pipeline = ReplyPipeline(synthesize=lambda text: (text, 16000),
                             play=play, canceled=threading.Event())
    pipeline.feed("The reading is 3.")
    pipeline.feed("14 degrees.")
    pipeline.finish_input()
    assert pipeline.wait()
    play.assert_called_once_with("The reading is 3.14 degrees.", 16000)


def test_local_check_in_bypasses_cloud_and_retains_turn_cleanup():
    assistant = reply_assistant()
    with mock.patch.object(tts, "_output", SpeechOutput(mock.Mock())), \
            mock.patch.object(main, "text_to_speech_play") as speak:
        assistant._on_recognized("能听见我吗？")
    speak.assert_called_once_with("Loud and clear, sir.")
    assistant.openclaw.send_and_wait_stream.assert_not_called()
    assistant._finish_voice_turn.assert_called_once()
    assert not assistant._is_processing
