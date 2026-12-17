import os
import time

# 输出设备原生采样率缓存。TTS 模型多为 22050Hz，而声卡常工作在 44100/48000Hz，
# 直接以 22050Hz 调用 sd.play 会让 PortAudio/CoreAudio 实时变采样，在部分机器上
# 产生明显的电流杂音/咝咝声。播放前先用 soxr 高质量重采样到设备原生采样率，
# 让 PortAudio 打开一个采样率匹配的流，从根源上消除这种杂音。
_output_sr = None
muted = False
playback_at = 0.0
playback_level = 0.0


def _device_output_samplerate() -> int:
    """查询并缓存默认输出设备的原生采样率，失败返回 0。"""
    global _output_sr
    if _output_sr is None:
        try:
            import sounddevice as sd

            info = sd.query_devices(kind="output")
            _output_sr = int(info["default_samplerate"])
        except Exception:
            _output_sr = 0
    return _output_sr


def play_array(audio, sr, volume: float = 1.0, blocking: bool = True, stop_check=None,
               start_guard=None):
    """播放 float32 音频数组（统一播放出口）。

    1. 先重采样到输出设备原生采样率，避免实时变采样引入电流杂音；
    2. 增益后做硬限幅兜底，杜绝越界削波；
    3. blocking 且提供 stop_check（可调用，返回 True 表示请求打断）时，可中断等待。
    """
    import numpy as np
    import sounddevice as sd

    if audio is None or len(audio) == 0:
        return False

    audio = np.ascontiguousarray(audio, dtype=np.float32)

    dev_sr = _device_output_samplerate()
    if dev_sr and dev_sr != sr:
        try:
            import soxr

            audio = soxr.resample(audio, sr, dev_sr).astype(np.float32)
            sr = dev_sr
        except Exception:
            pass  # 没装 soxr 时退回原采样率播放

    if muted:
        audio = np.zeros_like(audio)
    elif volume != 1.0:
        audio = audio * np.float32(volume)
    np.clip(audio, -1.0, 1.0, out=audio)  # 兜底防削波

    global playback_at, playback_level
    if start_guard is None:
        if stop_check is not None and stop_check():
            return False
        sd.play(audio, samplerate=sr)
    else:
        with start_guard() as admitted:
            if not admitted:
                return False
            sd.play(audio, samplerate=sr)
    if blocking:
        started = playback_at = time.monotonic()
        try:
            return _drain(sd, audio, sr, stop_check, start_guard, started)
        finally:
            if playback_at == started:
                playback_at = playback_level = 0.0
    return True


def _drain(sd, audio, sr, stop_check, start_guard, started):
    global playback_level
    import numpy as np
    if stop_check is None:
        sd.wait()
    else:
        # Do not infer completion from sample duration. CoreAudio keeps a
        # small device buffer after the theoretical duration; starting the
        # next sd.play() during that drain replaces the current stream and
        # audibly cuts off its final words.
        stream = sd.get_stream()
        deadline = time.monotonic() + len(audio) / float(sr) + 3.0
        while getattr(stream, "active", False):
            if stop_check():
                # Cancellation already stopped the owned stream. A late
                # worker must never stop a newer generation's playback.
                if start_guard is None:
                    sd.stop()
                return False
            if time.monotonic() >= deadline:
                if start_guard is None:
                    sd.stop()
                else:
                    with start_guard() as admitted:
                        if admitted:
                            sd.stop()
                return False
            # Approximate the current visual envelope only. Completion is
            # still determined exclusively by the stream and sd.wait().
            offset = max(0, int((time.monotonic() - started) * sr))
            segment = audio[offset:offset + int(sr * .05)]
            if playback_at == started and segment.size:
                playback_level = min(1.0, float(np.max(np.abs(segment))) * 1.5)
            time.sleep(0.05)
        # Surface asynchronous PortAudio errors and ensure callback cleanup
        # has completed before another segment starts.
        if stop_check():
            return False
        if start_guard is None:
            sd.wait()
        else:
            with start_guard() as admitted:
                if not admitted:
                    return False
                sd.wait()
    return True


def play_audio_file(file_path: str, volume: float = 0.5, blocking: bool = False,
                    stop_check=None, start_guard=None):
    if not os.path.exists(file_path):
        return False
    try:
        import soundfile as sf

        data, sr = sf.read(file_path, dtype="float32")
        return play_array(data, sr, volume=volume, blocking=blocking,
                          stop_check=stop_check, start_guard=start_guard)
    except Exception:
        return False


def stop_audio():
    try:
        import sounddevice as sd

        sd.stop()
    except Exception:
        pass
