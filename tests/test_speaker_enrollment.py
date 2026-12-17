"""Enrollment must share the runtime audio chain and refuse doubtful input."""

import importlib.util
import json
import os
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
import speaker_enrollment as se  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "enroll_speaker", ROOT / "scripts" / "enroll_speaker.py"
)
enroll = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(enroll)

SR = se.SPEAKER_SAMPLE_RATE


def speech(seconds=2.0, amplitude=0.3, lead=0.0, tail=0.0):
    t = np.arange(int(SR * seconds)) / SR
    tone = (amplitude * np.sin(2 * np.pi * 180 * t)).astype(np.float32)
    return np.concatenate(
        [np.zeros(int(SR * lead), np.float32), tone, np.zeros(int(SR * tail), np.float32)]
    )


def voice(seed, dim=16, noise=0.15):
    """Embeddings clustered around one direction, like one talker."""
    rng = np.random.default_rng(seed)
    base = np.zeros(dim)
    base[0] = 1.0
    return base + noise * rng.standard_normal(dim)


def other_voice(seed, dim=16):
    rng = np.random.default_rng(1000 + seed)
    base = np.zeros(dim)
    base[1] = 1.0
    return base + 0.1 * rng.standard_normal(dim)


# ── shared audio chain ───────────────────────────────────────────────────


def test_runtime_and_enrollment_use_one_threshold_and_one_trim():
    assert main._SPEAKER_THRESHOLD is se.SPEAKER_THRESHOLD
    assert main.prepare_speaker_audio is se.prepare_speaker_audio
    assert enroll.prepare_speaker_audio is se.prepare_speaker_audio
    assert se.SPEAKER_THRESHOLD == 0.55


def test_runtime_verification_embeds_exactly_the_shared_preparation():
    audio = speech(2.0, lead=1.5, tail=2.0)
    seen = {}

    def fake_extract(_extractor, samples, _rate):
        seen["samples"] = np.asarray(samples, dtype=np.float32)
        return None

    with mock.patch.object(main, "_extract_embedding", side_effect=fake_extract):
        main._verify_speaker(object(), object(), audio.tolist(), SR)
    np.testing.assert_array_equal(seen["samples"], se.prepare_speaker_audio(audio, SR))


def test_preparation_trims_silence_but_keeps_context():
    prepared = se.prepare_speaker_audio(speech(2.0, lead=3.0, tail=3.0), SR)
    assert 2.0 <= len(prepared) / SR <= 2.7


@pytest.mark.parametrize("samples", [[], np.zeros(SR, np.float32)])
def test_preparation_passes_through_audio_without_speech(samples):
    assert len(se.prepare_speaker_audio(samples, SR)) == len(samples)


# ── per-sample quality gate ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "audio, reason",
    [
        (np.zeros(0, np.float32), "invalid_audio"),
        (np.full(SR * 2, np.nan, np.float32), "invalid_audio"),
        (speech(0.8), "too_short"),
        (speech(21.0), "too_long"),
        (speech(2.0, amplitude=0.005), "too_quiet"),
        (np.clip(speech(2.0, amplitude=3.0), -1, 1), "clipped"),
        (speech(2.0), None),
    ],
)
def test_sample_quality_gate(audio, reason):
    assert se.sample_rejection_reason(audio, SR) == reason


# ── prompt capture ───────────────────────────────────────────────────────


def feed(capture, seconds, speech_detected, chunk=1600):
    for _ in range(int(SR * seconds / chunk)):
        if capture.feed(np.ones(chunk, np.float32), speech_detected=speech_detected):
            return True
    return False


def test_capture_keeps_preroll_and_stops_after_trailing_silence():
    capture = se.PromptCapture(SR)
    assert not feed(capture, 3.0, False)
    assert not feed(capture, 2.0, True)
    assert not feed(capture, 0.9, False)
    assert feed(capture, 0.2, False)
    assert not capture.timed_out
    # 0.5 s preroll + 2.0 s speech + 1.0 s trailing silence.
    assert 3.4 <= len(capture.audio()) / SR <= 3.7


def test_capture_pause_shorter_than_limit_does_not_split_the_sentence():
    capture = se.PromptCapture(SR)
    feed(capture, 1.0, True)
    assert not feed(capture, 0.8, False)
    assert not feed(capture, 1.0, True)
    assert feed(capture, 1.1, False)


def test_capture_without_speech_times_out_empty():
    capture = se.PromptCapture(SR, timeout_seconds=2.0)
    assert feed(capture, 3.0, False)
    assert capture.timed_out
    assert len(capture.audio()) == 0


def test_capture_ignores_input_after_completion():
    capture = se.PromptCapture(SR)
    feed(capture, 1.0, True)
    feed(capture, 1.5, False)
    size = len(capture.audio())
    assert capture.feed(np.ones(1600, np.float32), speech_detected=True)
    assert len(capture.audio()) == size


# ── consistency and centroid ─────────────────────────────────────────────


def test_consistent_samples_enroll_a_unit_centroid():
    result = se.build_enrollment([voice(i) for i in range(10)])
    assert len(result.sample_embeddings) == 10
    assert result.rejected_indexes == ()
    assert np.linalg.norm(result.centroid) == pytest.approx(1.0)
    assert min(result.leave_one_out_scores) >= se.OUTLIER_SCORE_FLOOR


def test_a_different_voice_among_the_samples_is_dropped():
    samples = [voice(i) for i in range(9)]
    samples.insert(4, other_voice(0))
    result = se.build_enrollment(samples)
    assert result.rejected_indexes == (4,)
    assert len(result.sample_embeddings) == 9
    assert float(np.dot(result.centroid, other_voice(0) / np.linalg.norm(other_voice(0)))) < 0.4


def test_mixed_voices_are_refused_instead_of_averaged():
    samples = [voice(i) for i in range(5)] + [other_voice(i) for i in range(5)]
    with pytest.raises(se.EnrollmentError):
        se.build_enrollment(samples)


def test_too_few_samples_are_refused():
    with pytest.raises(se.EnrollmentError):
        se.build_enrollment([voice(i) for i in range(se.MIN_ACCEPTED_SAMPLES - 1)])


@pytest.mark.parametrize(
    "bad",
    [np.zeros(16), np.full(16, np.nan), np.full(16, np.inf), np.ones(8), np.zeros(0)],
)
def test_malformed_embedding_refuses_the_whole_enrollment(bad):
    with pytest.raises(se.EnrollmentError):
        se.build_enrollment([voice(i) for i in range(7)] + [bad])


def test_enrollment_does_not_report_scores_against_itself():
    # A sample compared with a centroid that contains it would look inflated.
    samples = [voice(i, noise=0.4) for i in range(8)]
    result = se.build_enrollment(samples)
    centroid = np.asarray(result.centroid)
    inclusive = [float(np.dot(centroid, item)) for item in result.sample_embeddings]
    assert max(result.leave_one_out_scores) < max(inclusive)


# ── registry ─────────────────────────────────────────────────────────────


def test_registry_entry_contains_embeddings_only():
    result = se.build_enrollment([voice(i) for i in range(8)])
    entry = se.registry_entry(result, name="user_1", timestamp_ms=1)
    assert "wav_file" not in entry
    assert entry["enrollment"]["version"] == se.REGISTRY_VERSION
    assert entry["enrollment"]["samples"] == 8
    assert entry["enrollment"]["capture"] == "48000->16000 soxr HQ"
    assert se.valid_registry_embedding(entry, 16) == entry["embedding"]
    json.dumps(entry)


@pytest.mark.parametrize(
    "entry",
    [
        None,
        "community",
        {},
        {"embedding": None},
        {"embedding": [0.0] * 16},
        {"embedding": [1.0] * 15},
        {"embedding": [1.0] * 15 + [float("nan")]},
        {"embedding": [1.0] * 15 + [float("inf")]},
        {"embedding": [1.0] * 15 + ["1"]},
        {"embedding": [1.0] * 15 + [True]},
    ],
)
def test_malformed_registry_records_are_not_voiceprints(entry):
    assert se.valid_registry_embedding(entry, 16) is None


def test_registry_write_is_atomic_and_private(tmp_path):
    path = tmp_path / "enrollment" / "speakers.json"
    se.write_registry(str(path), [{"name": "a"}])
    assert json.loads(path.read_text()) == [{"name": "a"}]
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    with mock.patch.object(se.json, "dump", side_effect=RuntimeError("disk")):
        with pytest.raises(RuntimeError):
            se.write_registry(str(path), [{"name": "b"}])
    assert json.loads(path.read_text()) == [{"name": "a"}]
    assert [item.name for item in path.parent.iterdir()] == ["speakers.json"]


# ── runtime loading ──────────────────────────────────────────────────────


def load_runtime(speakers, dim=16):
    manager = mock.Mock()
    manager.add.return_value = True
    assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
    assistant._speaker_extractor = None
    assistant._speaker_manager = None
    with (
        mock.patch.object(main, "_load_speakers", return_value=speakers),
        mock.patch.object(main, "_create_speaker_extractor", return_value=SimpleNamespace(dim=dim)),
        mock.patch.object(main, "_create_speaker_manager", return_value=manager),
        mock.patch.object(main, "_extract_embedding") as extract,
    ):
        state = assistant._init_speaker_verification()
    return state, assistant, manager, extract


def test_runtime_loads_a_new_format_voiceprint_without_any_recording():
    result = se.build_enrollment([voice(i) for i in range(8)])
    entry = se.registry_entry(result, name="user_1", timestamp_ms=1)
    state, assistant, manager, extract = load_runtime([entry])
    manager.add.assert_called_once_with("user_1", entry["embedding"])
    extract.assert_not_called()
    assert state == "ready"
    assert assistant._speaker_manager is manager


@pytest.mark.parametrize(
    "entry",
    [
        "not-a-record",
        {"name": "x", "embedding": [1.0] * 8},
        {"name": "x", "embedding": [float("nan")] * 16},
        {"name": "x"},
        {"name": "x", "wav_file": "../../etc/missing.wav"},
    ],
)
def test_runtime_ignores_unusable_records_and_authorizes_nobody(entry):
    state, assistant, manager, extract = load_runtime([entry])
    manager.add.assert_not_called()
    extract.assert_not_called()
    assert state == "invalid_registry"
    assert assistant._speaker_manager is None


def test_runtime_reloads_registry_on_dnd_release_and_rejects_deleted_or_corrupt_profiles(
    tmp_path, monkeypatch
):
    from http.client import HTTPConnection

    registry = tmp_path / "speakers.json"
    monkeypatch.setattr(main, "_SPEAKER_FILE", str(registry))
    monkeypatch.setattr(main, "_dnd_mode", True)
    extractor = SimpleNamespace(dim=16)
    make_extractor = mock.Mock(return_value=extractor)
    monkeypatch.setattr(main, "_create_speaker_extractor", make_extractor)
    monkeypatch.setattr(main, "_create_speaker_manager", main.sherpa_onnx.SpeakerEmbeddingManager)
    verify = mock.Mock(side_effect=lambda _, manager, *_args: (
        "original" in manager.all_speakers, "original", 0.9
    ))
    monkeypatch.setattr(main, "_verify_speaker", verify)
    assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
    assistant._speaker_lock = threading.Lock()
    assistant._speaker_registry_version = None
    assistant._speaker_state = "starting"
    assistant._speaker_extractor = None
    assistant._speaker_manager = None
    assistant._speaker_enabled = True
    assistant.events = mock.Mock()
    monkeypatch.setattr(main, "_assistant_instance", assistant)

    assert assistant._refresh_speaker_verification() == "enrollment_required"
    assert not assistant._verify_speaker_on_wake([0.1] * 3200, stage="command")
    se.write_registry(str(registry), [{"name": "original", "embedding": [0.1] * 16}])

    with main.HTTPServer(("127.0.0.1", 0), main._ExitAPIHandler) as server:
        worker = threading.Thread(target=server.handle_request)
        worker.start()
        client = HTTPConnection(*server.server_address, timeout=3)
        try:
            client.request("POST", "/dnd/disable")
            response = client.getresponse()
            assert json.loads(response.read())["speaker_verification"] == "ready"
        finally:
            client.close()
            worker.join(timeout=3)
    assert assistant._verify_speaker_on_wake([0.1] * 3200, stage="command")
    assert make_extractor.call_count == 1
    se.write_registry(str(registry), [{"name": "replacement", "embedding": [0.1] * 16}])
    assert not assistant._verify_speaker_on_wake([0.1] * 3200, stage="command")
    assert assistant._speaker_manager.all_speakers == ["replacement"]
    assert make_extractor.call_count == 1
    registry.write_text("{")
    assert not assistant._verify_speaker_on_wake([0.1] * 3200, stage="command")
    assert assistant._speaker_state == "invalid_registry"
    assert assistant._speaker_manager is None
    registry.unlink()
    assert not assistant._verify_speaker_on_wake([0.1] * 3200, stage="command")
    assert assistant._speaker_state == "enrollment_required"
    assert verify.call_count == 2


def test_legacy_wav_is_read_without_rewriting_registry(tmp_path, monkeypatch):
    import soundfile

    soundfile.write(tmp_path / "legacy.wav", speech(), SR)
    monkeypatch.setattr(main, "_SPEAKER_DIR", str(tmp_path))
    entry = {"name": "legacy", "wav_file": "legacy.wav"}
    with mock.patch.object(main, "_extract_embedding", return_value=np.ones(16)) as extract:
        embedding = main.VoiceAssistant._read_legacy_voiceprint(
            entry, SimpleNamespace(dim=16)
        )
    assert embedding == [1.0] * 16
    assert extract.call_count == 1
    assert "embedding" not in entry
    assert sorted(path.name for path in tmp_path.iterdir()) == ["legacy.wav"]


def test_registry_delete_is_atomic_and_preserves_other_profiles(tmp_path, monkeypatch):
    registry = tmp_path / "speakers.json"
    removed = {"name": "old", "wav_file": "../outside.wav"}
    kept = {"name": "current", "embedding": [0.1, 0.2]}
    se.write_registry(str(registry), [removed, kept])
    monkeypatch.setattr(enroll, "SAMPLE_DIR", str(tmp_path))
    monkeypatch.setattr(enroll, "SPEAKERS_FILE", str(registry))
    monkeypatch.setattr(sys, "argv", ["enroll_speaker.py", "--delete=old"])
    before = registry.stat()
    assert enroll.main() == 0
    assert json.loads(registry.read_text()) == [kept]
    assert registry.stat().st_ino != before.st_ino
    assert registry.stat().st_mode & 0o777 == 0o600


# ── enrollment session ───────────────────────────────────────────────────


def run(tmp_path, captures, embeddings, existing=None):
    path = tmp_path / "speakers.json"
    if existing is not None:
        path.write_text(json.dumps(existing))
    capture_iter, embedding_iter = iter(captures), iter(embeddings)
    lines = []
    result = enroll.run_enrollment(
        lambda _prompt: next(capture_iter),
        lambda _audio: next(embedding_iter),
        registry_path=str(path),
        now_ms=lambda: 42,
        emit=lines.append,
    )
    return result, path, lines


def test_session_replaces_the_previous_voiceprint(tmp_path):
    old = [{"name": "user_old", "embedding": [1.0] * 16}, {"name": "guest", "embedding": [1.0] * 16}]
    _result, path, lines = run(
        tmp_path, [speech(2.0)] * 10, [voice(i) for i in range(10)], existing=old
    )
    stored = json.loads(path.read_text())
    assert [item["name"] for item in stored] == ["user_42"]
    assert stored[0]["enrollment"]["samples"] == 10
    assert any("声纹注册成功" in line for line in lines)
    assert any("0.55" in line for line in lines)


def test_session_retries_a_bad_reading_then_accepts(tmp_path):
    captures = [np.zeros(0, np.float32), speech(0.5), speech(2.0)] + [speech(2.0)] * 9
    _result, path, lines = run(tmp_path, captures, [voice(i) for i in range(10)])
    assert json.loads(path.read_text())[0]["enrollment"]["samples"] == 10
    assert sum("请再读一次" in line for line in lines) == 2


def test_session_with_too_few_valid_samples_leaves_registry_untouched(tmp_path):
    old = [{"name": "user_old", "embedding": [1.0] * 16}]
    silent = [np.zeros(0, np.float32)] * (len(se.ENROLLMENT_PROMPTS) * enroll.ATTEMPTS_PER_PROMPT)
    with pytest.raises(se.EnrollmentError):
        run(tmp_path, silent, [], existing=old)
    assert json.loads((tmp_path / "speakers.json").read_text()) == old


def test_session_with_inconsistent_voices_leaves_registry_untouched(tmp_path):
    old = [{"name": "user_old", "embedding": [1.0] * 16}]
    mixed = [voice(i) for i in range(5)] + [other_voice(i) for i in range(5)]
    with pytest.raises(se.EnrollmentError):
        run(tmp_path, [speech(2.0)] * 10, mixed, existing=old)
    assert json.loads((tmp_path / "speakers.json").read_text()) == old


def test_session_treats_failed_embedding_as_a_rejected_sample(tmp_path):
    embeddings = [None, None, None] + [voice(i) for i in range(9)]
    _result, path, lines = run(tmp_path, [speech(2.0)] * 12, embeddings)
    assert json.loads(path.read_text())[0]["enrollment"]["samples"] == 9
    assert any("已跳过" in line for line in lines)


def test_session_never_writes_audio_or_prints_embeddings(tmp_path):
    _result, path, lines = run(tmp_path, [speech(2.0)] * 10, [voice(i) for i in range(10)])
    assert sorted(os.listdir(tmp_path)) == ["speakers.json"]
    text = "\n".join(lines)
    stored = json.loads(path.read_text())[0]
    assert f"{stored['embedding'][0]:.4f}" not in text


def test_prompts_are_long_enough_and_bilingual():
    assert len(se.ENROLLMENT_PROMPTS) >= se.MIN_ACCEPTED_SAMPLES + 2
    assert all(len(prompt) >= 8 for prompt in se.ENROLLMENT_PROMPTS)
    assert any(prompt.isascii() for prompt in se.ENROLLMENT_PROMPTS)
    assert any(not prompt.isascii() for prompt in se.ENROLLMENT_PROMPTS)


def test_isolated_edge_clicks_do_not_extend_speaker_context():
    clean = speech(2.0, lead=1.0, tail=1.0)
    noisy = clean.copy()
    noisy[0] = noisy[-1] = 0.95
    np.testing.assert_array_equal(se.prepare_speaker_audio(noisy, SR),
                                  se.prepare_speaker_audio(clean, SR))
