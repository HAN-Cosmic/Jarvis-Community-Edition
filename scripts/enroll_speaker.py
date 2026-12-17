#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Explicit voiceprint enrollment for Jarvis.

Reads ten everyday command sentences one at a time and captures each through
the same chain the runtime uses for commands (48 kHz input -> soxr HQ -> 16 kHz
-> VAD-gated capture -> speech trim -> CAMPPlus). The enrolled voiceprint is
the centroid of the accepted samples.

Audio stays in memory. Only embeddings are written, and only after every
quality and consistency check passes; otherwise the existing registry is left
exactly as it was. Enrollment never changes the runtime threshold.
"""

import argparse
import fcntl
import json
import os
import queue
import statistics
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_DIR, "src"))

from speaker_enrollment import (  # noqa: E402
    CAPTURE_SAMPLE_RATE,
    ENROLLMENT_PROMPTS,
    MIN_ACCEPTED_SAMPLES,
    RESAMPLER_QUALITY,
    SPEAKER_SAMPLE_RATE,
    SPEAKER_THRESHOLD,
    EnrollmentError,
    PromptCapture,
    build_enrollment,
    prepare_speaker_audio,
    registry_entry,
    sample_rejection_reason,
    write_registry,
)

SAMPLE_DIR = os.path.join(PROJECT_DIR, "data", "enrollment")
SPEAKERS_FILE = os.path.join(SAMPLE_DIR, "speakers.json")
MODEL_PATH = os.path.join(
    PROJECT_DIR, "models", "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)
VAD_MODEL_PATH = os.path.join(PROJECT_DIR, "models", "silero_vad.onnx")
ATTEMPTS_PER_PROMPT = 3

_REJECTION_HINTS = {
    "no_speech": "没有听到声音",
    "invalid_audio": "录音无效",
    "too_short": "太短了，请完整读出整句",
    "too_long": "太长了，请只读这一句",
    "too_quiet": "声音太小，请靠近麦克风或提高音量",
    "clipped": "声音过载失真，请离麦克风远一点",
    "embedding_failed": "无法提取声纹",
}


def log(msg):
    print(msg)
    sys.stdout.flush()


def set_dnd_mode(enabled: bool):
    """Take or release microphone ownership from a running Jarvis core."""
    import http.client

    # Never send local microphone controls to a system proxy or a redirect.
    client = http.client.HTTPConnection("127.0.0.1", 19790, timeout=5)
    try:
        try:
            client.connect()
        except ConnectionRefusedError:
            return None
        client.request("POST", "/dnd" if enabled else "/dnd/disable")
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Unexpected core status")
        body = response.read(4097)
        if len(body) > 4096 or response.length:
            raise ValueError("Invalid core response size")
        data = json.loads(body)
        if (not isinstance(data, dict) or data.get("status") != "ok"
                or not isinstance(data.get("dnd"), bool)):
            raise ValueError("Invalid core response")
        return data
    except (http.client.HTTPException, RecursionError) as error:
        raise ValueError("Malformed core response") from error
    finally:
        client.close()


def report_activation():
    try:
        status = set_dnd_mode(False)
    except (OSError, ValueError):
        log("未能确认当前核心已恢复监听，请在控制中心检查核心状态。")
        return
    if status is None:
        log("语音核心未运行，下次启动时会加载已保存的声纹。")
    elif status.get("dnd"):
        log("声纹注册已结束，保留手动勿扰。")
    elif status.get("speaker_verification") == "ready":
        log("当前语音核心已加载声纹并恢复监听。")
    else:
        log("当前语音核心尚未确认加载声纹，请检查核心状态。")


def load_speakers():
    if os.path.exists(SPEAKERS_FILE):
        with open(SPEAKERS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("invalid speaker registry")
        return data
    return []


def run_enrollment(
    capture_prompt,
    extract_embedding,
    *,
    prompts=ENROLLMENT_PROMPTS,
    registry_path=SPEAKERS_FILE,
    now_ms=lambda: int(time.time() * 1000),
    emit=log,
):
    """Collect samples, validate them and replace the registry, or raise.

    ``capture_prompt(text)`` returns 16 kHz mono audio for one spoken prompt
    (empty when nothing was heard). ``extract_embedding(audio)`` returns the
    embedding or ``None``. Both are injected so the policy runs without a
    microphone or model in tests.
    """
    embeddings = []
    for index, prompt in enumerate(prompts, start=1):
        accepted = False
        for attempt in range(1, ATTEMPTS_PER_PROMPT + 1):
            emit("")
            emit(f"[{index}/{len(prompts)}] 请用平时对 Jarvis 说话的语气朗读：")
            emit(f"    {prompt}")
            raw = capture_prompt(prompt)
            audio = prepare_speaker_audio(raw, SPEAKER_SAMPLE_RATE)
            reason = "no_speech" if not len(audio) else sample_rejection_reason(audio)
            embedding = None
            if reason is None:
                embedding = extract_embedding(audio)
                if embedding is None:
                    reason = "embedding_failed"
            if reason is None:
                embeddings.append(embedding)
                emit(f"    ✓ 已记录（{len(audio) / SPEAKER_SAMPLE_RATE:.1f} 秒）")
                accepted = True
                break
            hint = _REJECTION_HINTS.get(reason, reason)
            remaining = ATTEMPTS_PER_PROMPT - attempt
            emit(f"    ✗ {hint}" + (f"，请再读一次（还可重试 {remaining} 次）" if remaining else ""))
        if not accepted:
            emit("    已跳过这一句")

    if len(embeddings) < MIN_ACCEPTED_SAMPLES:
        raise EnrollmentError(
            f"只有 {len(embeddings)} 句有效，至少需要 {MIN_ACCEPTED_SAMPLES} 句"
        )
    result = build_enrollment(embeddings)
    timestamp = now_ms()
    entry = registry_entry(result, name=f"user_{timestamp}", timestamp_ms=timestamp)
    # Jarvis serves one person: a successful explicit enrollment replaces the
    # previous voiceprint instead of accumulating additional accepted voices.
    write_registry(registry_path, [entry])

    scores = result.leave_one_out_scores
    emit("")
    emit("=" * 50)
    emit(f"✓ 声纹注册成功：采用 {len(scores)} 句样本")
    if result.rejected_indexes:
        emit(f"  因与其余样本不一致而剔除：{len(result.rejected_indexes)} 句")
    emit(
        f"  样本互验分数：最低 {min(scores):.3f}，"
        f"中位 {statistics.median(scores):.3f}，最高 {max(scores):.3f}"
    )
    emit(
        f"  按运行阈值 {SPEAKER_THRESHOLD:.2f}："
        f"{result.would_pass_runtime_threshold}/{len(scores)} 句可通过"
    )
    emit("=" * 50)
    return result


def _open_capture():
    """Return ``(capture_prompt, close)`` backed by the real microphone."""
    import numpy as np
    import sherpa_onnx
    import sounddevice as sd
    import soxr

    if not os.path.isfile(VAD_MODEL_PATH):
        raise EnrollmentError(f"未找到 VAD 模型：{VAD_MODEL_PATH}")
    # Same Silero settings the runtime uses to gate command audio.
    vad_config = sherpa_onnx.VadModelConfig(
        silero_vad=sherpa_onnx.SileroVadModelConfig(
            model=VAD_MODEL_PATH,
            threshold=0.1,
            min_silence_duration=0.3,
            min_speech_duration=0.1,
            max_speech_duration=30,
            window_size=512,
        ),
        sample_rate=SPEAKER_SAMPLE_RATE,
        num_threads=1,
        provider="cpu",
    )
    frames: "queue.Queue" = queue.Queue()

    def callback(indata, _frames, _time_info, _status):
        frames.put(indata.reshape(-1).copy())

    stream = sd.InputStream(
        channels=1, dtype="float32", samplerate=CAPTURE_SAMPLE_RATE, callback=callback
    )
    stream.start()

    def drain():
        while True:
            try:
                frames.get_nowait()
            except queue.Empty:
                return

    def capture_prompt(_prompt):
        time.sleep(0.4)  # let the reader look up before listening starts
        drain()
        resampler = soxr.ResampleStream(
            CAPTURE_SAMPLE_RATE, SPEAKER_SAMPLE_RATE, 1,
            dtype="float32", quality=RESAMPLER_QUALITY,
        )
        vad = sherpa_onnx.VoiceActivityDetector(config=vad_config, buffer_size_in_seconds=30)
        capture = PromptCapture(SPEAKER_SAMPLE_RATE)
        log("    正在听…")
        while not capture.done:
            try:
                chunk = frames.get(timeout=2.0)
            except queue.Empty:
                raise EnrollmentError("麦克风没有送出音频，请检查输入设备和麦克风权限")
            samples = resampler.resample_chunk(chunk, last=False).astype(np.float32)
            if not samples.size:
                continue
            vad.accept_waveform(samples)
            capture.feed(samples, speech_detected=vad.is_speech_detected())
        return capture.audio()

    def close():
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass

    return capture_prompt, close


def _open_extractor():
    import numpy as np
    import sherpa_onnx

    if not os.path.isfile(MODEL_PATH):
        raise EnrollmentError(f"未找到声纹模型：{MODEL_PATH}")
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=MODEL_PATH, num_threads=2)
    )

    def extract(audio):
        stream = extractor.create_stream()
        # Same call shape as the runtime's _extract_embedding.
        stream.accept_waveform(sample_rate=SPEAKER_SAMPLE_RATE, waveform=audio.tolist())
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        return np.array(extractor.compute(stream))

    return extract


def enroll_speaker() -> int:
    log("=" * 50)
    log("声纹录入")
    log(f"接下来请依次朗读 {len(ENROLLMENT_PROMPTS)} 句话，每句读完停顿一秒。")
    log("请在平时使用 Jarvis 的位置，用平时的音量和语气说话。")
    log("录音只在内存中处理，不会保存。")
    log("=" * 50)

    try:
        dnd = set_dnd_mode(True)
    except (OSError, ValueError) as error:
        log(f"无法确认语音核心已暂停监听（{type(error).__name__}），录入尚未开始。")
        return 1
    if dnd is not None and dnd.get("dnd") is not True:
        log("无法确认语音核心已暂停监听，录入尚未开始。")
        return 1

    close = None
    try:
        extract = _open_extractor()
        capture_prompt, close = _open_capture()
        run_enrollment(capture_prompt, extract)
        return 0
    except EnrollmentError as error:
        log("")
        log(f"✗ 声纹录入未完成：{error}")
        log("原有声纹未被修改。")
        return 1
    finally:
        if close is not None:
            close()
        if dnd is not None:
            report_activation()


def clear_all_speakers():
    log("正在清空所有声纹...")
    write_registry(SPEAKERS_FILE, [])
    if os.path.exists(SAMPLE_DIR):
        for file in os.listdir(SAMPLE_DIR):
            if file.endswith('.wav'):
                os.remove(os.path.join(SAMPLE_DIR, file))
                log(f"  已删除: {file}")
    log("✓ 所有声纹已清空")


def delete_speaker(name):
    speakers = load_speakers()
    removed = [entry for entry in speakers if isinstance(entry, dict) and entry.get("name") == name]
    kept = [entry for entry in speakers if entry not in removed]
    if len(kept) == len(speakers):
        return
    write_registry(SPEAKERS_FILE, kept)
    for entry in removed:
        filename = entry.get("wav_file")
        if (isinstance(filename, str) and os.path.basename(filename) == filename
                and filename.lower().endswith(".wav")
                and not any(isinstance(other, dict) and other.get("wav_file") == filename
                            for other in kept)):
            try:
                os.unlink(os.path.join(SAMPLE_DIR, filename))
            except FileNotFoundError:
                pass


def list_speakers():
    speakers = load_speakers()
    if not speakers:
        log("暂无已注册的声纹")
        return
    log(f"已注册声纹 ({len(speakers)} 个):")
    for speaker in speakers:
        info = speaker.get("enrollment") or {}
        detail = f"（{info.get('samples')} 句样本）" if info.get("samples") else "（旧格式，建议重新录入）"
        log(f"  - {speaker.get('name')}{detail}")


def main():
    parser = argparse.ArgumentParser(description="声纹录入工具")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--clear", action="store_true", help="清空所有声纹")
    actions.add_argument("--list", action="store_true", help="列出所有声纹")
    actions.add_argument("--delete", metavar="NAME", help="删除指定声纹")
    args = parser.parse_args()

    if args.list:
        list_speakers()
        return 0
    os.makedirs(SAMPLE_DIR, exist_ok=True)
    lock_path = os.path.join(SAMPLE_DIR, ".speakers.lock")
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("已有声纹录入或管理任务在进行。", file=sys.stderr)
            return 1
        if args.clear:
            clear_all_speakers()
        elif args.delete is not None:
            delete_speaker(args.delete)
        else:
            return enroll_speaker()
    return 0


if __name__ == "__main__":
    sys.exit(main())
