import sys
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import main
from computer_actions import ComputerActionService


def assistant():
    a = main.VoiceAssistant.__new__(main.VoiceAssistant)
    a.events = Mock()
    a.computer_actions = ComputerActionService(system="Darwin")
    a._asr_rate = 16000
    a._final_asr_provider = "sensevoice"
    a._verify_speaker_on_wake = Mock(return_value=False)
    a._utterance_audio_buffer = []
    a._refine_final_recognition = Mock(side_effect=lambda text, chunks: text)
    a.keyword_mapping = {"Hey Jarvis": "jarvis"}
    return a


def test_rejected_command_then_chat_then_short_command():
    a = assistant()
    for text, accepted in [("返回", False), ("讲一个笑话", True), ("暂停播放", False)]:
        result, admitted = a._route_capture(text, [0.1]*5000, "capture")
        assert result == text and admitted == accepted
        assert not a._speaker_verified
    assert a._verify_speaker_on_wake.call_count == 2


def test_short_and_remote_fail_before_transcription():
    a = assistant()
    assert not a._route_capture("你好", [0.1]*1599, "capture")[1]
    a._final_asr_provider = "doubao"
    assert not a._route_capture("你好", [0.1]*5000, "capture")[1]
    a._refine_final_recognition.assert_not_called()


def test_refined_command_cannot_inherit_chat_authority():
    a = assistant()
    a._refine_final_recognition.side_effect = None
    a._refine_final_recognition.return_value = "输入一段话"
    assert not a._route_capture("你好", [0.1]*5000, "capture")[1]
    assert a.computer_actions._pending_text is None


def test_wake_greeting_flushes_after_playback():
    a = assistant()
    a.visual = Mock()
    a._clear_queue = Mock()
    with patch.object(main, "text_to_speech_play") as play:
        play.side_effect = lambda text: a._clear_queue.assert_not_called()
        a._speak_before_listening("Yes, sir?")
        play.assert_called_once_with("Yes, sir?")
    a._clear_queue.assert_called_once()
    assert a._command_capture_after > main.time.monotonic()


def test_only_fixed_phrase():
    lines = (ROOT / "keywords/jarvis.txt").read_text().strip().splitlines()
    prefixes = {"Hey_Jarvis": ("HH EY1 ", "h ēi j iǎ w éi s ī "),
                "Hi_Jarvis": ("HH AY1 ", "h āi j iǎ w éi s ī ", "h ǎi j iǎ w éi s ī ")}
    assert {line.split("@")[-1] for line in lines} == set(prefixes)
    for line in lines:
        assert line.startswith(prefixes[line.split("@")[-1]])


def test_media_requires_bound_action_and_verified_state():
    from dataclasses import replace
    from subprocess import CompletedProcess
    service = ComputerActionService(system="Darwin")
    for text, state, ok in [("暂停播放", "paused", True), ("播放", "playing", True),
                            ("播放", "unavailable", False), ("暂停", "playing", False)]:
        proposal = service.propose(text)
        canonical = service._canonical_legacy_proposal(replace(proposal, command=("invalid",)))
        assert canonical == proposal and not canonical.requires_confirmation
        result = CompletedProcess([], 0, stdout=state)
        assert service._verify_legacy_postcondition(canonical, {}, result, None)[0] == ok


def test_standby_match_is_local_exact_and_dnd_safe():
    a = assistant()
    a._wake_audio_buffer = [[0.1]*32000]
    a.final_asr_recognizer = Mock()
    for text, dnd, hit in [("Hi Jarvis!", False, True), ("嗨，贾维斯", False, True),
                           ("嘿 Jarvis", False, True), ("Hey, Javis.", False, True),
                           ("Hi Jarvis", True, False), ("贾维斯", False, False),
                           ("Hi", False, False), ("I said Hi Jarvis", False, False), ("Hey Jarvis!", False, True),
                           ("Jarvis.", False, False), ("Yes, sir?", False, False),
                           ("Hey Jarvis and hello", False, False), ("Hey Jarvis", True, False)]:
        vad = Mock()
        vad.empty.side_effect = [False, True]
        vad.front.samples = [0.1]*13000
        stream = a.final_asr_recognizer.create_stream.return_value
        stream.result.text = text
        a.final_asr_recognizer.reset_mock()
        with patch.object(main, "_dnd_mode", dnd):
            assert bool(a._standby_phrase(vad)) == hit
        if dnd:
            a.final_asr_recognizer.decode_stream.assert_not_called()
        else:
            sizes = [len(call.args[1]) for call in stream.accept_waveform.call_args_list]
            assert sizes == ([25800, 28200] if text in {"贾维斯", "Jarvis."} else [25800])


def test_orphaned_release_closes_capture():
    import threading
    a = Mock()
    a.stop_event = threading.Event()
    with patch.object(main.os, "getppid", return_value=1):
        main._watch_host(a, 2438)
    assert a.stop_event.is_set()
    a.shutdown_runtime.assert_called_once()


def test_late_chat_worker_cannot_start_after_standby():
    import threading
    a = assistant()
    a._reply_lock = threading.RLock()
    a._turn_id = None
    a._on_recognized_impl = Mock()
    a._on_recognized("Hello", None, "expired")
    a._on_recognized_impl.assert_not_called()


def test_cached_cue_never_plays_during_warmup():
    import tts
    voice = Mock()
    voice.synthesize_to_array.return_value = ([0.1], 16000)
    with patch.object(tts, "_assistant_tts", voice), patch.object(tts, "_cue_cache", {}), \
            patch.object(tts, "play_session_array") as play:
        tts.warm_wake_cue()
        tts.warm_wake_cue()
        voice.synthesize_to_array.assert_called_once_with("Yes, sir?")
        play.assert_not_called()


def test_reconnect_uses_private_pipe_and_retires_child():
    import io
    from macos_voice_input import FreshInputStream
    callback = Mock()
    child = Mock()
    child.stdout = io.BytesIO(bytes(480 * 4))
    child.poll.return_value = None
    with patch("macos_voice_input.subprocess.Popen", return_value=child) as spawn:
        recovery = FreshInputStream(callback=callback)
        recovery.start()
        recovery._reader.join(1)
        recovery.close()
        callback.assert_called_once()
        assert callback.call_args.args[0].shape == (480, 1)
        assert spawn.call_args.args[0][1] == "-I"
        child.terminate.assert_called_once()


def test_stalled_device_reopens_and_revokes_without_restarting():
    import queue
    import threading
    import numpy as np
    from utterance_capture import SpeechGatedAudioBuffer
    a = assistant()
    a._is_awake = True
    a._lifecycle = Mock()
    a._speaker_verified = True
    a._wake_speaker_verified = True
    a._verified_speaker_name = "owner"
    a._turn_id = "old"
    a._turn_started_at = None
    a._invalidate_action_authorization = Mock()
    a._utterance_audio_buffer = SpeechGatedAudioBuffer(16000)
    a._utterance_audio_buffer.append(np.ones(1800))
    a._wake_audio_buffer = [[1.0]]
    a.visual = Mock()
    a.events = Mock()
    a.jarvis = Mock()
    a._command_capture_after = 0
    a._is_processing = False
    a._capture_lock = threading.RLock()
    a._capture_epoch = 0
    a._keyword_stream_reset_event = threading.Event()
    a.keyword_spotter = Mock()
    a.current_cfg = {}
    a.stop_event = threading.Event()
    a.sample_rate = 48000
    a._audio_frames_received = 0
    a.vad_config = None
    a.audio_queue = queue.Queue()

    class Recovery:
        def __init__(self, callback, **kwargs):
            self.callback = callback

        def start(self):
            self.callback(np.zeros((480, 1)), 480, None, None)
            a.stop_event.set()

        def close(self):
            pass

    with patch.object(main.sd, "InputStream"), patch.object(main, "FreshInputStream", Recovery), \
            patch.object(main.platform, "system", return_value="Darwin"), \
            patch.object(main, "_AUDIO_STALL_TIMEOUT", 0):
        worker = threading.Thread(target=a._process_audio, daemon=True)
        worker.start()
        worker.join(3)
        assert not worker.is_alive()
    assert a._audio_frames_received == 480
    assert a._turn_id is None and not a._speaker_verified and not a.is_awake
    assert not a._utterance_audio_buffer and not a._wake_audio_buffer

def test_wake_variants_are_complete_and_do_not_route_as_chat():
    from wake_phrase import match_personal_wake
    a = assistant()
    for text, label in (("Hi, Jarvis!", "Hi_Jarvis"), ("海贾维斯。", "Hi_Jarvis"),
                        ("Hey Jarvis", "Hey_Jarvis"), ("黑贾维斯。", "Hey_Jarvis")):
        assert match_personal_wake(text) == label
        assert a._route_capture(text, [0.1] * 5000, "repeat") == (text, False)
    for text in ("海", "黑", "贾维斯", "Hi John", "电影中他叫嗨贾维斯"):
        assert not match_personal_wake(text)


def test_standby_diagnostics_do_not_store_transcripts():
    a = assistant()
    a.events = Mock()
    a._wake_audio_buffer = [[0.1] * 32000]
    a.final_asr_recognizer = Mock()
    stream = a.final_asr_recognizer.create_stream.return_value
    for phrase, expected in [("黑甲维斯。", "Hey_Jarvis"), ("海甲维斯", "Hi_Jarvis"),
                             ("私密内容海甲维斯", ""), ("甲维斯", "")]:
        stream.result.text = phrase
        vad = Mock()
        vad.empty.side_effect = [False, True]
        vad.front.samples = [0.1] * 13000
        assert a._standby_phrase(vad) == expected
        assert phrase not in str(a.events.log.call_args_list)
    assert a.events.log.call_args.kwargs["outcome"] == "no_match"


def test_live_keyword_needs_current_short_speech():
    a = assistant()
    assert a._allow_live_keyword(16000)
    assert not a._allow_live_keyword(0)
    assert not a._allow_live_keyword(38400)
    with patch.object(main, "_dnd_mode", True):
        assert not a._allow_live_keyword(16000)


def test_stalled_capture_backs_off_only_until_new_frames():
    retry = main.CaptureRetry()
    assert retry.delay == 2
    for expected in (4, 8, 16, 16):
        retry.reopening()
        assert retry.delay == expected
    retry.received()
    assert retry.delay == 2


def test_standby_skips_silence_and_replays_only_recent_onset_once():
    import numpy as np

    a = assistant()
    a.keyword_spotter = Mock()
    stream = Mock()
    history = [np.full(1600, i) for i in range(11)]
    gate = main.StandbyKeywordGate(a._asr_rate, history)
    for i in range(10):
        gate.feed(a.keyword_spotter, stream, np.full(1600, i), False)
    stream.accept_waveform.assert_not_called()
    assert gate.feed(a.keyword_spotter, stream, np.full(1600, 10), True) == 1600
    audio = stream.accept_waveform.call_args.args[1]
    assert list(audio[::1600]) == [5, 6, 7, 8, 9, 10]
    assert gate.feed(a.keyword_spotter, stream, np.ones(800), True) == 2400
    assert len(stream.accept_waveform.call_args.args[1]) == 800
    assert gate.feed(a.keyword_spotter, stream, np.zeros(800), False) == 0
    a.keyword_spotter.reset_stream.assert_called_once_with(stream)
    with patch.object(main, "_dnd_mode", True):
        assert gate.feed(a.keyword_spotter, stream, np.ones(800), True) == 0
    assert stream.accept_waveform.call_count == 2
    gate.feed(a.keyword_spotter, stream, np.ones(800), True)
    assert len(stream.accept_waveform.call_args.args[1]) == 800


def test_non_rhotic_wake_variants_keep_both_words():
    lines = (ROOT / "keywords/jarvis.txt").read_text().splitlines()
    for prefix, key in [("HH AY1", "Hi_Jarvis"), ("HH EY1", "Hey_Jarvis")]:
        assert any(line.startswith(prefix + " JH AA1 V AH0 S ") and line.endswith("@" + key)
                   for line in lines)


def test_live_keyword_checks_short_conflicting_speech_without_retaining_text():
    a = assistant()
    a._wake_audio_buffer = [[0.1] * 48000]
    a.final_asr_recognizer = Mock()
    stream = a.final_asr_recognizer.create_stream.return_value
    for text, allowed in [
        ("Hi Travis.", False), ("Hey, Travis!", False),
        ("I said high job the CS.", False), ("I said hi Javis yesterday.", False), ("I saidH Javis yesterday.", False),
        ("视频里说嗨贾维斯", False), ("Jarvis.", False),
        ("Ky, Jarvis.", True), ("Hey, Javis!", True), ("Hi Jarvis.", True), ("嗨贾维斯", True),
    ]:
        stream.result.text = text
        assert a._allow_live_keyword(16000) is allowed
        assert text not in str(a.events.log.call_args)
        assert len(stream.accept_waveform.call_args.args[1]) == 28800
    assert not main.match_personal_wake("Ky, Jarvis.")
    a.final_asr_recognizer.reset_mock()
    with patch.object(main, "_dnd_mode", True):
        assert not a._allow_live_keyword(16000)
    a.final_asr_recognizer.decode_stream.assert_not_called()


def test_long_standby_audio_defers_to_exact_segment_without_redecoding():
    import numpy as np

    spotter, stream = Mock(), Mock()
    gate = main.StandbyKeywordGate(16000, [])
    chunk = np.zeros(1600, dtype=np.float32)
    for _ in range(21):
        assert gate.feed(spotter, stream, chunk, True)
    for _ in range(100):
        assert not gate.feed(spotter, stream, chunk, True)
    assert stream.accept_waveform.call_count == 21
    gate.feed(spotter, stream, chunk, False)
    spotter.reset_stream.assert_called_once_with(stream)
    assert gate.feed(spotter, stream, chunk, True) == len(chunk)


def test_startup_feedback_does_not_delay_input_with_animation_or_wait_for_notifications():
    from assistants.jarvis.feedback import JarvisFeedback

    feedback = JarvisFeedback()
    with patch("assistants.jarvis.feedback.time.sleep") as sleep, \
            patch.object(feedback, "play_sound") as play, \
            patch.object(feedback, "_send_notification") as notify, \
            patch("assistants.jarvis.feedback.threading.Thread") as worker:
        feedback.system_ready()
    sleep.assert_not_called()
    notify.assert_not_called()
    worker.return_value.start.assert_called_once()
    play.assert_called_once_with("init")


def test_pending_keyword_needs_short_completed_speech_without_conflict():
    import numpy as np

    a = assistant()
    a._wake_audio_buffer = [np.ones(32000, dtype="float32")]
    a.final_asr_recognizer = Mock()
    a.keyword_spotter = Mock()
    a.keyword_spotter.get_result.return_value = "Hi_Jarvis"
    for text, duration, expected in [
        ("Hi Charles.", 16000, ""), ("Hey Travis.", 16000, ""),
        ("Jarvis.", 16000, ""), ("Jrvis.", 16000, ""), ("I said Hi Jarvis yesterday.", 16000, ""),
        ("Hi", 35000, ""), ("Hi", 16000, "Hi_Jarvis"),
    ]:
        a.final_asr_recognizer.create_stream.return_value.result.text = text
        vad = Mock()
        vad.empty.side_effect = [False, True]
        vad.front.samples = [0.1] * 16000
        stream = Mock()
        a.keyword_spotter.is_ready.side_effect = [True, False]
        assert a._standby_phrase(vad, stream, duration) == expected
        assert stream.accept_waveform.called == bool(expected)
        if expected:
            assert not np.any(stream.accept_waveform.call_args.args[1])
    with patch.object(main, "_dnd_mode", True):
        stream = Mock()
        assert not a._standby_phrase(Mock(), stream, 16000)
        stream.accept_waveform.assert_not_called()


def test_only_fixed_local_replies_are_reused():
    import tts
    from local_responses import local_identity_reply, local_weather_clarification

    voice = Mock()
    voice.synthesize_to_array.return_value = ([0.1], 16000)
    replies = [local_identity_reply("Who are you?"), local_weather_clarification("今天天气怎么样", chinese=True)]
    with patch.object(tts, "_assistant_tts", voice), patch.object(tts, "_cue_cache", {}):
        for _ in range(2):
            for text in replies + ["An arbitrary answer."]:
                tts.synthesize_for_session(text, tts.SpeechSession())
        assert set(tts._cue_cache) == set(replies)
        assert voice.synthesize_to_array.call_count == 4


def test_cached_wake_never_waits_for_background_voice_or_ignores_cancel():
    import threading
    import tts

    cue = ([0.1], 16000)
    session = tts.SpeechSession()
    with patch.object(tts, "_cue_cache", {"Yes, sir?": cue}):
        response = []
        with tts._synthesis_lock:
            worker = threading.Thread(target=lambda: response.append(
                tts.synthesize_for_session("Yes, sir?", session)))
            worker.start()
            worker.join(0.3)
            ready = not worker.is_alive()
        worker.join(1)
        assert ready and response == [cue]
        session.canceled.set()
        assert tts.synthesize_for_session("Yes, sir?", session) is None


def test_default_preheat_has_no_playback_or_chinese_synthesis():
    import tts
    from local_responses import DEFAULT_LOCAL_REPLIES
    voice = Mock()
    voice.synthesize_to_array.return_value = ([0.1], 16000)
    with patch.object(tts, "_assistant_tts", voice), patch.object(tts, "_cue_cache", {}), \
            patch.object(tts, "play_session_array") as play:
        tts.warm_default_voice()
        tts.warm_default_voice()
        assert list(tts._cue_cache) == ["Yes, sir?", *DEFAULT_LOCAL_REPLIES]
        assert voice.synthesize_to_array.call_count == 1 + len(DEFAULT_LOCAL_REPLIES)
        play.assert_not_called()


def test_chinese_voice_loads_only_once_when_requested():
    a = assistant()
    a.tts = Mock()
    a._prepare_reply_voice("明天会下雨吗")
    a.tts.warmup_async.assert_not_called()
    a._prepare_reply_voice("请用中文回答")
    a._prepare_reply_voice("请用中文回答我的问题")
    a.tts.warmup_async.assert_called_once()


def test_voice_switch_cannot_restore_outdated_cue():
    import tts
    old, new = Mock(), Mock()
    def switch(text):
        tts.set_tts(new)
        return ([0.1], 16000)

    old.synthesize_to_array.side_effect = switch
    with patch.object(tts, "_assistant_tts", old), patch.object(tts, "_cue_cache", {}):
        assert tts.synthesize_for_session("Yes, sir?", tts.SpeechSession()) is None
        assert not tts._cue_cache


def test_clipped_greeting_requires_a_second_full_phrase_not_just_a_name():
    import numpy as np

    for recovered, expected in [("嘿贾维斯。", "Hey_Jarvis"), ("贾维斯。", ""),
                                ("你看贾维斯", ""), ("Hi Travis", "")]:
        a = assistant()
        a._wake_audio_buffer = [np.zeros(32000, dtype=np.float32)]
        a.final_asr_recognizer = Mock()
        first, second = Mock(), Mock()
        first.result.text, second.result.text = "贾维斯。", recovered
        a.final_asr_recognizer.create_stream.side_effect = [first, second]
        vad = Mock()
        vad.empty.side_effect = [False, True]
        vad.front.samples = [0.1] * 13000
        assert a._standby_phrase(vad) == expected
        assert len(second.accept_waveform.call_args.args[1]) == 28200
        assert recovered not in str(a.events.log.call_args_list)
