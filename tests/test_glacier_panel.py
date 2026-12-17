import http.client
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import main
import audio


def test_meter_only_for_awake_fresh_speech(monkeypatch):
    a = main.VoiceAssistant.__new__(main.VoiceAssistant)
    a._last_audio_frame_at = main.time.monotonic()
    a._is_processing = a._is_awake = False
    a.idle_timeout = 30
    a.stop_event = threading.Event()
    a._panel_level = .7
    assert a.panel_snapshot()["level"] == 0
    a._is_awake = True
    assert a.panel_snapshot()["level"] == .7
    a._last_audio_frame_at -= 3
    assert a.panel_snapshot()["phase"] == "preparing"
    assert a.panel_snapshot()["level"] == 0


def test_panel_cannot_release_enrollment(monkeypatch):
    a = Mock()
    a.panel_snapshot.return_value = {"service": "jarvis-community-voice"}
    a._refresh_speaker_verification.return_value = "ready"
    monkeypatch.setattr(main, "_assistant_instance", a)
    for key in ("_user_dnd", "_registration_dnd", "_dnd_mode"):
        monkeypatch.setattr(main, key, False)
    with main.HTTPServer(("127.0.0.1", 0), main._ExitAPIHandler) as server:
        def post(path, code=200, headers=None):
            client = http.client.HTTPConnection(*server.server_address, timeout=2)
            client.request("POST", path, headers=headers if headers is not None else {"X-Jarvis-Panel":"1"})
            server.handle_request()
            response = client.getresponse()
            assert response.status == code
            response.read()
            client.close()
        post("/panel/dnd", 403, {})
        post("/panel/idle/0", 404)
        assert not main._dnd_mode
        post("/panel/dnd")
        post("/dnd")
        post("/panel/resume")
        assert main._dnd_mode
        post("/panel/dnd")
        post("/dnd/disable")
        assert main._dnd_mode
        post("/panel/resume")
        assert not main._dnd_mode


def test_muting_does_not_modify_cached_samples(monkeypatch):
    device = Mock()
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    monkeypatch.setattr(audio, "_output_sr", 16000)
    monkeypatch.setattr(audio, "muted", True)
    samples = np.ones(1600, dtype=np.float32)
    assert audio.play_array(samples, 16000)
    assert not device.play.call_args.args[0].any()
    assert samples.all()
    device.wait.assert_called_once()


def test_playback_meter_follows_output_and_resets_after_drain(monkeypatch):
    assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
    assistant._last_audio_frame_at = main.time.monotonic()
    assistant._is_processing = assistant._is_awake = True
    assistant.stop_event = threading.Event()
    assistant.idle_timeout = 30
    device = Mock()
    active = iter([True, True, False])

    class Stream:
        @property
        def active(self):
            return next(active)

    device.get_stream.return_value = Stream()
    monkeypatch.setitem(sys.modules, "sounddevice", device)
    monkeypatch.setattr(audio, "_output_sr", 16000)
    snapshots = []
    monkeypatch.setattr(audio.time, "sleep", lambda _: snapshots.append(assistant.panel_snapshot()))
    samples = np.full(16000, .25, dtype=np.float32)
    assert audio.play_array(samples, 16000, stop_check=lambda: False)
    assert len(snapshots) == 2
    assert all(s["phase"] == "speaking" and s["level"] == .375 for s in snapshots)
    device.wait.assert_called_once()
    assert assistant.panel_snapshot()["phase"] == "thinking"
    assert assistant.panel_snapshot()["level"] == 0
