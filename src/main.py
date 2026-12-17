#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
语音助手程序 - 基于 sherpa-onnx
语音唤醒 + 流式语音识别
为 OpenClaw 联动预留接口
"""

import argparse
import copy
import json
import math
import os
import platform
import random
import signal
import sys
import time
import threading
import queue
import tempfile
import uuid
from dataclasses import dataclass
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Optional


def _detect_best_provider() -> str:
    """根据硬件平台自动选择最优 provider"""
    if platform.system() != "Darwin":
        return "cpu"
    if platform.machine() == "arm64":
        return "coreml"
    return "mps"

_assistant_instance = None
PID_FILE = os.path.join(tempfile.gettempdir(), "voice_assistant.pid")
API_PORT = 19790
INPUT_BLOCK_MS = 48
MAX_QUEUED_BLOCKS = 2000 // INPUT_BLOCK_MS


class _ExitAPIHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        global _dnd_mode, _registration_dnd, _user_dnd
        if self.path.startswith("/panel/"):
            if self.headers.get("X-Jarvis-Panel") != "1":
                self.send_error(403)
                return
            assistant = _assistant_instance
            if assistant is None:
                self.send_error(503)
                return
            action = self.path[len("/panel/"):]
            if action in ("mute", "unmute"):
                panel_audio.muted = action == "mute"
            elif action in ("dnd", "resume"):
                _user_dnd = action == "dnd"
                _dnd_mode = _registration_dnd or _user_dnd
                if _user_dnd:
                    assistant.enter_dnd_mode()
            elif action in ("idle/15", "idle/30", "idle/60"):
                assistant.idle_timeout = int(action.split("/")[1])
            else:
                self.send_error(404)
                return
            self._panel_response()
        elif self.path == "/exit":
            if _assistant_instance is not None:
                _assistant_instance._invalidate_action_authorization("api_exit")
                threading.Thread(
                    target=_assistant_instance.exit_standby, daemon=True
                ).start()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok"}).encode())
            else:
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "assistant not ready"}).encode())
        elif self.path == "/shutdown":
            if _assistant_instance is not None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "stopping"}).encode())
                threading.Thread(
                    target=_assistant_instance.shutdown_runtime, daemon=True
                ).start()
            else:
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "assistant not ready"}).encode())
        elif self.path == "/dnd":
            _registration_dnd = _dnd_mode = True
            if _assistant_instance is not None:
                _assistant_instance.enter_dnd_mode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "dnd": True}).encode())
        elif self.path == "/dnd/disable":
            speaker_state = (
                _assistant_instance._refresh_speaker_verification()
                if _assistant_instance is not None else "starting"
            )
            _registration_dnd = False
            _dnd_mode = _user_dnd
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "status": "ok", "dnd": _dnd_mode, "speaker_verification": speaker_state,
            }).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def _panel_response(self):
        if _assistant_instance is None:
            self.send_error(503)
            return
        data = json.dumps(_assistant_instance.panel_snapshot()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path == "/panel":
            self._panel_response()
            return
        if self.path == "/status":
            assistant = _assistant_instance
            payload = {
                "service": "jarvis-community-voice",
                "running": assistant is not None and not assistant.stop_event.is_set(),
                "pid": os.getpid(),
                "ready": assistant is not None,
                "dnd": bool(_dnd_mode),
            }
            if assistant is not None:
                payload.update(assistant.status_snapshot())
                payload["speaker_verification"] = assistant._refresh_speaker_verification()
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # The polling client can time out while a model is loading.
                pass
            return

        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        pass


try:
    import sounddevice as sd
except ImportError:
    print("请先安装 sounddevice：pip install sounddevice")
    sys.exit(1)

try:
    import numpy as np
except ImportError:
    print("请先安装 numpy：pip install numpy")
    sys.exit(1)

try:
    import sherpa_onnx
    from asr_endpoint import (
        CommandSilence,
        FAST_COMMAND_SILENCE_SECONDS,
        is_closed_command,
        online_endpoint_options,
        should_finalize_utterance,
    )
    from asr_entity_corrections import correct_known_entities
    from asr_refinement import choose_final_transcript
    from barge_in import BargeInBuffer
    from doubao_asr import DoubaoASRClient, DoubaoASRConfig
    from final_asr_provider import transcribe_doubao_primary
    from macos_keychain import default_doubao_keychain
    from utterance_capture import SpeechGatedAudioBuffer, WakeHistory
    from wake_phrase import (
        PERSONAL_WAKE_PHRASES, contradicts_live_wake, is_wake_only_phrase, match_personal_wake,
    )
except ImportError:
    print("请先安装 sherpa-onnx：pip install sherpa-onnx")
    sys.exit(1)

try:
    import soxr as _soxr
except ImportError:
    _soxr = None  # 无 soxr 时退回原始采样率，ASR 精度会下降

import audio as panel_audio
from tts import (
    text_to_speech_play,
    is_tts_playing,
    play_prebuilt_voice,
    stop_tts,
    set_tts,
)
from log_setup import setup_logging, get_diag_logger
from lifecycle import get_lifecycle_manager
from dock_control import DockAutohideHook
from computer_actions import ActionPreparationError, ComputerActionService
from action_contracts import (
    ActionPlan,
    CommandLatencyTrace,
    ContractValidationError,
    PlanLane,
    VerifiedCommand,
)
from macos_voice_input import FreshInputStream, MacOSVoiceInputStream
from local_responses import local_conversation_reply, local_identity_reply, local_weather_clarification
from voice_text import clean_for_tts
from reply_language import wants_chinese_reply
from event_log import get_event_logger
from voice_latency import estimated_voice_latency, reply_timing
from speaker_enrollment import (
    SPEAKER_THRESHOLD,
    prepare_speaker_audio,
    valid_registry_embedding,
)


@dataclass(frozen=True)
class CommandAuthorizationContext:
    """Immutable identity snapshot for one fully verified utterance."""

    task_id: str
    turn_id: str
    principal_id: str
    action_epoch: int = 0
    utterance_ended_at: Optional[float] = None
    final_asr_started_at: Optional[float] = None
    final_asr_completed_at: Optional[float] = None
    capture_id: Optional[str] = None
    last_vad_positive_at: Optional[float] = None
    speaker_completed_at: Optional[float] = None

# 文件级诊断/错误日志（只落盘，不进控制中心）
_diag = get_diag_logger()
from assistants import (
    AssistantManager,
    AssistantInstance,
    get_manager,
)

# ── assistants.json 配置加载 ─────────────────────────────────
_PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ASSISTANTS_CFG_PATH = os.path.join(_PROJECT_DIR, "assistants.json")
_events = get_event_logger(_PROJECT_DIR)


def _load_codex_mcp_allowlist() -> list[str]:
    """Return display-only MCP status from the validated project config."""
    try:
        with open(_ASSISTANTS_CFG_PATH, "r", encoding="utf-8") as f:
            values = (json.load(f).get("codex") or {}).get("mcp_allowlist") or []
        if isinstance(values, list):
            return sorted(value for value in values if isinstance(value, str))
    except Exception:
        pass
    return []


def _load_overlay_debug() -> bool:
    """读取 assistants.json 顶层 overlay_debug_mode：true 时特效召唤后不隐藏。"""
    try:
        with open(_ASSISTANTS_CFG_PATH, "r", encoding="utf-8") as f:
            return bool(json.load(f).get("overlay_debug_mode", False))
    except Exception:
        return False


def _load_dock_autohide() -> bool:
    """读取 assistants.json 顶层 dock_autohide_on_wake：true 时激活期自动隐藏 Dock。"""
    try:
        with open(_ASSISTANTS_CFG_PATH, "r", encoding="utf-8") as f:
            return bool(json.load(f).get("dock_autohide_on_wake", False))
    except Exception:
        return False


from community_profile import LABELS, runtime_profile
_ENGINE = runtime_profile().provider
_ENGINE_LABEL = LABELS[_ENGINE]
print(f"[引擎] 主脑：{_ENGINE_LABEL} 问答（无工具）")

# ── 声纹验证配置 ────────────────────────────────────────────
_SPEAKER_MODEL_PATH = os.path.join(_PROJECT_DIR, "models", "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx")
_SPEAKER_DIR = os.path.join(_PROJECT_DIR, "data", "enrollment")
_SPEAKER_FILE = os.path.join(_SPEAKER_DIR, "speakers.json")
_SPEAKER_THRESHOLD = SPEAKER_THRESHOLD  # 声纹相似度阈值（定义见 speaker_enrollment）

# 音频流假死看门狗：macOS CoreAudio 在反复关停/重开 InputStream 后偶发
# "start 成功但回调不再送帧"。健康时即使无人说话也会持续产生静音帧，
# 因此"持续 N 秒拿不到任何帧"是死流的可靠信号，不会被正常静默误触发。
_AUDIO_STALL_TIMEOUT = 2.0
_LIVE_WAKE_LIMIT_SECONDS = 2.1


class StandbyKeywordGate:
    """Keep VAD continuous and run live keyword decoding only during speech."""

    def __init__(self, rate, history):
        self.rate = rate
        self.history = history
        self.speech = self.quiet = 0

    def feed(self, spotter, stream, chunk, active):
        if _dnd_mode:
            self.speech = self.quiet = 0
            return 0
        if not active:
            if self.speech:
                spotter.reset_stream(stream)
            self.speech = 0
            self.quiet = min(self.rate // 2, self.quiet + len(chunk))
            return 0

        # The shared wake buffer includes this frame. Never replay audio from
        # the previous utterance or count pre-roll toward the live speech limit.
        size = len(chunk)
        self.speech += size
        # Beyond this point a live hit cannot be admitted. Keep measuring
        # until VAD falls so a long sentence never becomes a new short one.
        if self.speech > self.rate * _LIVE_WAKE_LIMIT_SECONDS:
            self.quiet = 0
            return 0
        if self.quiet:
            remaining = self.quiet + size
            tail = []
            for frame in reversed(self.history):
                tail.append(frame[-remaining:])
                remaining -= len(frame)
                if remaining <= 0:
                    break
            if tail:
                chunk = np.concatenate(tail[::-1]).astype(np.float32, copy=False)
        self.quiet = 0
        if _dnd_mode:
            self.speech = 0
            return 0
        stream.accept_waveform(self.rate, chunk)
        return self.speech


class CaptureRetry:
    """Back off repeated empty captures without delaying the first recovery."""

    def __init__(self):
        self.received()

    def received(self):
        self.delay = _AUDIO_STALL_TIMEOUT

    def reopening(self):
        self.delay = min(16.0, self.delay * 2)

_REPLY_CAPTURE_GUARD_SECONDS = 0.25

_user_dnd = _registration_dnd = False
_dnd_mode = False  # Do Not Disturb 模式，注册时不响应唤醒词


# ── 文本纠错表（兜底修复 sherpa-onnx ASR 误识别人名/术语）──────────────────
# 加载逻辑：读取 text_corrections.txt，每行格式 `<错误> : <正确>`，
# 在 ASR 最终结果（_process_recognition_result）送视觉/送 LLM 之前整词大小写
# 不敏感替换。sherpa hotwords 对 cjkchar+bpe 模型下 OOV 英文整词的偏置几乎
# 无效（整词 token 找不到就静默跳过），所以这条兜底是真正的可靠修复路径。
# 文件与 hotwords.txt 同级，main 启动时一次性加载，运行期可热重载（按需）。
import re as _re_corrections

_TEXT_CORRECTIONS_PATH = os.path.join(_PROJECT_DIR, "text_corrections.txt")
_TEXT_CORRECTIONS = []  # list[(compiled_pattern, replacement)]


def _load_text_corrections(path=None):
    """加载 text_corrections.txt 到 _TEXT_CORRECTIONS，返回加载条数。

    文件不存在时静默返回 0（纠错是可选功能）。运行期可重复调用做热重载。
    """
    global _TEXT_CORRECTIONS
    p = path or _TEXT_CORRECTIONS_PATH
    rules = []
    if not os.path.exists(p):
        _TEXT_CORRECTIONS = []
        return 0
    try:
        with open(p, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if ":" not in line:
                    continue
                bad, good = line.split(":", 1)
                bad = bad.strip()
                good = good.strip()
                if not bad:
                    continue
                # 整词大小写不敏感：re.escape 后用 \b...\b 包裹
                # flags 设为 re.IGNORECASE，匹配时保形替换为 good（good 自带期望大小写）
                pat = _re_corrections.compile(
                    r"(?<![A-Za-z0-9_])" + _re_corrections.escape(bad) + r"(?![A-Za-z0-9_])",
                    _re_corrections.IGNORECASE,
                )
                rules.append((pat, good))
    except Exception as e:
        print(f"[文本纠错] 加载失败: {e}")
        _TEXT_CORRECTIONS = []
        return 0
    _TEXT_CORRECTIONS = rules
    return len(rules)


def _apply_text_corrections(text):
    """应用所有纠错规则到 text，返回修正后字符串。无规则时返回原串。"""
    if not _TEXT_CORRECTIONS or not text:
        return text
    out = text
    for pat, repl in _TEXT_CORRECTIONS:
        out = pat.sub(repl, out)
    return out


_load_text_corrections()


def _check_speaker_model():
    """检查声纹模型是否存在"""
    return os.path.exists(_SPEAKER_MODEL_PATH)


def _load_speakers():
    """加载已注册的声纹列表"""
    try:
        with open(_SPEAKER_FILE, encoding="utf-8") as handle:
            speakers = json.load(handle)
    except FileNotFoundError:
        return []
    if not isinstance(speakers, list):
        raise ValueError("invalid speaker registry")
    return speakers


def _speaker_file_version(path):
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _create_speaker_extractor():
    """创建声纹提取器"""
    if not _check_speaker_model():
        return None
    try:
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=_SPEAKER_MODEL_PATH, num_threads=2
        )
        return sherpa_onnx.SpeakerEmbeddingExtractor(config)
    except Exception as e:
        print(f"[声纹] 初始化提取器失败: {e}")
        return None


def _create_speaker_manager(dim):
    """创建声纹管理器"""
    return sherpa_onnx.SpeakerEmbeddingManager(dim)


def _extract_embedding(extractor, samples, sample_rate=16000):
    """从音频样本中提取声纹嵌入"""
    try:
        # 检查样本是否有效
        if not samples or len(samples) == 0:
            print("[声纹] 提取嵌入失败: 样本为空")
            return None
        
        # 确保样本是列表类型
        if hasattr(samples, 'tolist'):
            samples = samples.tolist()
        elif not isinstance(samples, list):
            samples = list(samples)
        
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate=sample_rate, waveform=samples)
        stream.input_finished()
        
        # 检查是否就绪
        if not extractor.is_ready(stream):
            print(f"[声纹调试] 提取嵌入失败: 流未就绪 (样本过短)，samples={len(samples)}")
            return None

        embedding = extractor.compute(stream)
        embedding = np.array(embedding)
        return embedding
    except Exception as e:
        print(f"[声纹] 提取嵌入失败: {e}")
        import traceback
        traceback.print_exc()
        return None


def _verify_speaker(extractor, manager, samples, sample_rate=16000):
    """验证说话人身份
    
    Returns:
        (is_verified, speaker_name, score)
    """
    if extractor is None or manager is None:
        return False, None, 0.0
    
    # Same shaping as enrollment; see speaker_enrollment.prepare_speaker_audio.
    speaker_samples = prepare_speaker_audio(samples, sample_rate)
    embedding = _extract_embedding(extractor, speaker_samples.tolist(), sample_rate)
    if embedding is None:
        return False, None, 0.0
    
    # 搜索最匹配的声纹
    try:
        emb_list = embedding.tolist()
        print(f"[声纹调试] 已注册声纹: {manager.all_speakers}")
        best_name = None
        best_score = float("-inf")
        for name in manager.all_speakers:
            score = float(manager.score(name, emb_list))
            print(f"[声纹调试] score for '{name}': {score}")
            if score > best_score:
                best_name = name
                best_score = score
        print(
            f"[声纹调试] best match: '{best_name}', score: {best_score:.3f}, "
            f"threshold: {_SPEAKER_THRESHOLD}"
        )
        if best_name is not None and best_score >= _SPEAKER_THRESHOLD:
            return True, best_name, best_score
        return False, best_name, max(0.0, best_score)
    except Exception as e:
        print(f"[声纹] 验证失败: {e}")
    
    return False, None, 0.0


def _load_all_assistant_configs() -> tuple[dict, list]:
    """加载所有启用的 assistant 配置

    Returns:
        (default_config, list_of_all_enabled_configs)
    """
    with open(_ASSISTANTS_CFG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    default_id = cfg.get("default")
    all_assistants = cfg.get("assistants", [])

    # 过滤启用的 assistant
    enabled_assistants = [a for a in all_assistants if a.get("enabled", True)]

    if not enabled_assistants:
        raise ValueError("assistants.json 中没有启用的 assistant")

    # 找到默认配置
    default_config = None
    for a in enabled_assistants:
        if a["id"] == default_id:
            default_config = a
            break

    # 如果默认不在启用列表中，使用第一个启用的
    if default_config is None:
        default_config = enabled_assistants[0]

    return default_config, enabled_assistants


def _load_assistant_config(assistant_id: str = None) -> dict:
    """从 assistants.json 加载指定 assistant 的配置，返回 dict（兼容旧代码）"""
    with open(_ASSISTANTS_CFG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    target_id = assistant_id or cfg.get("default")
    for a in cfg.get("assistants", []):
        if a["id"] == target_id:
            return a
    raise ValueError(f"assistants.json 中未找到 assistant: {target_id}")


# ── 运行时变量（由 _apply_assistant_config 填充） ────────────
EXIT_KEYWORDS: set = set()
INSTANT_EXIT_KEYWORDS: set = set()
INSTANT_EXIT_FUZZY: tuple = ()
RESTART_KEYWORDS: set = set()
WAKE_LINES: list = []
EXIT_LINES: list = []


def _apply_assistant_config(cfg: dict):
    """将 assistant 配置写入模块级变量"""
    global EXIT_KEYWORDS, INSTANT_EXIT_KEYWORDS, INSTANT_EXIT_FUZZY
    global RESTART_KEYWORDS
    global WAKE_LINES, EXIT_LINES

    EXIT_KEYWORDS = set(cfg.get("exit_keywords", []))
    EXIT_KEYWORDS.update({"QUIT", "quit", "EXIT", "exit"})
    INSTANT_EXIT_KEYWORDS = set(cfg.get("instant_exit_keywords", []))
    INSTANT_EXIT_FUZZY = tuple(cfg.get("instant_exit_fuzzy", []))
    RESTART_KEYWORDS = set(cfg.get("restart_keywords", []))
    WAKE_LINES = list(cfg.get("wake_lines", []))
    EXIT_LINES = list(cfg.get("exit_lines", []))


def _is_instant_exit(text: str) -> bool:
    return text in INSTANT_EXIT_KEYWORDS or text in INSTANT_EXIT_FUZZY


def _is_exit_command(text: str) -> bool:
    """Match only configured exit commands after harmless ASR punctuation."""
    normalized = "".join(
        char for char in text.strip() if char not in " \t\r\n，。！？,!?"
    )
    normalized_exit = {
        "".join(char for char in keyword if char not in " \t\r\n，。！？,!?" )
        for keyword in EXIT_KEYWORDS
    }
    normalized_fuzzy = {
        "".join(char for char in keyword if char not in " \t\r\n，。！？,!?" )
        for keyword in INSTANT_EXIT_FUZZY
    }
    return normalized in normalized_exit or normalized in normalized_fuzzy


# ── 唤醒 / 退出随机话术 ──────────────────────────────────────


def _random_wake_line() -> str:
    return random.choice(WAKE_LINES)


def _random_exit_line() -> str:
    return runtime_profile().address(random.choice(EXIT_LINES) if EXIT_LINES else "Standing by, sir.")


def _clean_for_tts(text: str) -> str:
    """清理文本，适合 TTS 朗读"""
    return clean_for_tts(text)


def _batch_sentences(text: str, sent_end: str, max_sentences: int = 4):
    """把一段文本按句末标点切分，每 max_sentences 句合成一批。

    长句/长段落不再一次性整段合成，而是每 4 句切一刀，逐批送去合成播放，
    降低首句延迟并避免长文合成阻塞。返回若干文本片段（保留原标点）。
    """
    batches = []
    cur = []
    count = 0
    for ch in text:
        cur.append(ch)
        if ch in sent_end:
            count += 1
            if count >= max_sentences:
                batches.append("".join(cur))
                cur = []
                count = 0
    tail = "".join(cur)
    if tail.strip():
        batches.append(tail)
    return batches


class VoiceAssistant:
    def __init__(
        self, args, default_cfg: dict, all_assistants: list, keyword_mapping: dict
    ):
        self.args = args
        self.default_cfg = default_cfg
        self.all_assistants = {a["id"]: a for a in all_assistants}
        self.keyword_mapping = keyword_mapping  # keyword_text -> assistant_id

        # 初始化 assistant manager
        self.assistant_manager = get_manager()

        # 注册所有启用的 assistant
        for cfg in all_assistants:
            assistant_id = cfg["id"]
            self.assistant_manager.register(
                assistant_id,
                cfg,
                sound_enabled=True,
                hud_enabled=True,
                notification_enabled=True,
            )

        # 切换到默认 assistant
        self.current_cfg = default_cfg
        self._switch_assistant(default_cfg["id"])

        self.sample_rate = 48000
        # sherpa-onnx 模型训练采样率为 16kHz，accept_waveform 必须喂 16kHz 数据；
        # 输入流保持 48kHz 兼容其他应用，在处理循环里用 soxr 重采样到 16kHz 再喂模型。
        self._asr_rate = 16000
        self._asr_resampler = None
        # Install lifecycle observers before the initial standby transition.
        self._is_awake = False
        self._lifecycle = get_lifecycle_manager()
        # Waking is not authority to pause or resume another application.
        if _load_dock_autohide():
            self._lifecycle.register(DockAutohideHook())
            print("[Dock] 激活期自动隐藏 Dock：已启用（dock_autohide_on_wake）")
        self.is_awake = False
        self.continuous_mode = False
        self.audio_queue = queue.SimpleQueue()
        self.stop_event = threading.Event()
        self.last_voice_time = time.time()
        self.idle_timeout = 30
        self.last_activity_time = time.time()
        self._wake_buffer_max_samples = int(self._asr_rate * 3)
        self._wake_audio_buffer = WakeHistory(self._wake_buffer_max_samples)
        self._prev_dnd_mode = False  # 上一轮勿扰状态，用于检测 DND 解除瞬间清流

        self._utterance_audio_buffer = SpeechGatedAudioBuffer(
            self._asr_rate,
            preroll_seconds=0.5,
            max_seconds=20,
        )
        self._utterance_buffer_max_samples = int(self._asr_rate * 20)
        self._speaker_verified = False  # 标记唤醒者是否已通过声纹验证
        self._wake_speaker_verified = False
        self._verified_speaker_name = None  # 当前验证通过的说话人

        self._is_openclaw_busy = False
        self._command_capture_after = 0.0
        self._is_processing = False  # True: 从指令发出到TTS播报完毕的全流程
        self._openclaw_request_active = threading.Event()
        self._stop_openclaw_request = threading.Event()
        self._reply_lock = threading.RLock()
        self._reply_session = None
        self._capture_lock = threading.RLock()
        self._capture_epoch = 0
        self._last_audio_frame_at = None
        self._audio_frames_received = 0
        self.computer_actions = ComputerActionService()
        self._action_lock = threading.RLock()
        self._active_action_task_id = None
        self._active_action_cancel = None
        self._action_epoch = 0
        self._action_admission_open = False
        self.events = _events
        self._turn_id = None
        self._turn_started_at = None
        self._ignore_next_result = False
        self._suppress_recognition_until_tts_done = False
        self._last_diag_log = 0.0  # 监听循环诊断日志节流时间戳（文件级，不进控制中心）
        self._last_interrupt_time = 0  # 记录上次打断时间，用于防止误触发
        self._last_wake_time = 0  # 记录上次唤醒时间，唤醒后保护期内跳过退出检测
        self._last_asr_needs_retry = False
        self._last_final_asr_started_at = None
        self._last_final_asr_completed_at = None
        self._keyword_stream_reset_event = (
            threading.Event()
        )  # 用于通知主循环重置 keyword_stream

        self.keyword_spotter = self._create_keyword_spotter()
        # 始终创建流式识别器（用于连续对话模式）
        self.recognizer = self._create_recognizer()

        self.final_asr_recognizer = None
        final_asr_config = self.current_cfg.get("final_asr", {})
        if not isinstance(final_asr_config, dict):
            final_asr_config = {}
        self._final_asr_provider = str(
            final_asr_config.get("provider", "sensevoice")
        ).strip().lower()
        self._doubao_asr_client = None

        # 根据 assistant 配置决定使用哪种识别模式
        asr_mode = self.current_cfg.get("asr_mode", "streaming")
        if asr_mode == "sense_voice_en":
            # 使用 SenseVoice 英文模式
            sense_result = self._create_sense_voice_recognizer(language="en")
            if sense_result and sense_result[0] is not None:
                self.offline_recognizer, self.vad_config = sense_result
                self._use_offline_asr = True
                print("[配置] 贾维斯使用 SenseVoice 英文识别模式 (English only)")
            else:
                self._use_offline_asr = False
                print("[配置] SenseVoice 不可用，使用流式识别模式（热词增强）")
        elif asr_mode == "sense_voice":
            # 使用 SenseVoice 自动语言检测
            sense_result = self._create_sense_voice_recognizer(language="auto")
            if sense_result and sense_result[0] is not None:
                self.offline_recognizer, self.vad_config = sense_result
                self._use_offline_asr = True
                print("[配置] 使用 SenseVoice 多语言识别模式")
            else:
                self._use_offline_asr = False
                print("[配置] SenseVoice 不可用，使用流式识别模式（热词增强）")
        elif asr_mode == "offline":
            # 尝试创建 Qwen3-ASR 离线识别器
            offline_result = self._create_offline_recognizer()
            if offline_result and offline_result[0] is not None:
                self.offline_recognizer, self.vad_config, _ = offline_result
                self._use_offline_asr = True
                print("[配置] 使用 Qwen3-ASR 离线识别模式")
            else:
                self._use_offline_asr = False
                print("[配置] Qwen3-ASR 不可用，使用流式识别模式（热词增强）")
        else:
            self._use_offline_asr = False
            print("[配置] 使用流式识别模式（热词增强）")
            if self._final_asr_provider == "doubao":
                try:
                    failure_policy = str(
                        final_asr_config.get("failure_policy", "retry")
                    ).strip().lower()
                    if failure_policy != "retry":
                        raise ValueError("Doubao final ASR must use retry failure policy")
                    resource_id = str(
                        final_asr_config.get(
                            "resource_id", "volc.seedasr.sauc.duration"
                        )
                    ).strip()
                    api_key = default_doubao_keychain().read()
                    self._doubao_asr_client = DoubaoASRClient(
                        api_key,
                        config=DoubaoASRConfig(resource_id=resource_id),
                    )
                    print("[配置] 豆包 Seed ASR 2.0 已设为主最终识别器")
                except Exception as error:
                    # Keep the selected provider but leave its client absent.
                    # This intentionally fails closed at command time instead
                    # of silently restoring a lower-confidence local result.
                    print(f"[配置] 豆包主识别器不可用，将拒绝最终指令: {error}")
            elif self.current_cfg.get("final_asr_refinement", False):
                sense_result = self._create_sense_voice_recognizer(language="auto")
                if sense_result and sense_result[0] is not None:
                    self.final_asr_recognizer = sense_result[0]
                    print("[配置] 已启用 SenseVoice 句末二次复核")
                else:
                    print("[配置] SenseVoice 复核不可用，仅使用流式结果")

        self._check_microphone()

        # ── 声纹验证初始化 ──────────────────────────────────────
        self._speaker_extractor = None
        self._speaker_manager = None
        # Speaker verification is mandatory. Availability failures must reject
        # voice authorization instead of silently changing the security policy.
        self._speaker_enabled = True
        self._speaker_lock = threading.Lock()
        self._speaker_registry_version = None
        self._speaker_state = "starting"
        self._refresh_speaker_verification()

        # ── VAD 配置初始化（用于待机时轻量级语音检测）───────────
        self._init_vad_config()

        # OpenClaw bridge 会在切换 assistant 时动态创建
        self.openclaw = None
        self._init_openclaw()

        print("语音助手初始化完成！")
        self.events.log(
            "runtime.ready",
            engine=_ENGINE,
            assistant=self.current_cfg["id"],
            asr_mode=asr_mode,
            provider=self.args.provider,
        )
        print(
            f"已加载 {len(all_assistants)} 个 assistant: {[a['name'] for a in all_assistants]}"
        )
        print(f"唤醒词: {self._get_keywords()}")
        print(f"正在检测 {_ENGINE_LABEL} 连接...")
        print("Say Hi Jarvis or Hey Jarvis. After the greeting, speak until standby or 30s of silence.")

    def _refresh_speaker_verification(self):
        """Load the current registry before granting authority."""
        with self._speaker_lock:
            try:
                version = (
                    _speaker_file_version(_SPEAKER_FILE),
                    _speaker_file_version(_SPEAKER_MODEL_PATH),
                )
            except OSError:
                self._speaker_registry_version = None
                self._speaker_manager = None
                self._speaker_state = "registry_unavailable"
                return self._speaker_state
            if version != self._speaker_registry_version:
                self._speaker_manager = None
                if (self._speaker_registry_version is None
                        or version[1] != self._speaker_registry_version[1]):
                    self._speaker_extractor = None
                self._speaker_state = self._init_speaker_verification()
                # A replacement during loading must never authorize the previous registry.
                try:
                    stable = version == (
                        _speaker_file_version(_SPEAKER_FILE),
                        _speaker_file_version(_SPEAKER_MODEL_PATH),
                    )
                except OSError:
                    stable = False
                if not stable:
                    self._speaker_manager = None
                    self._speaker_state = "registry_unavailable"
                retry = self._speaker_state in ("registry_unavailable", "model_unavailable")
                self._speaker_registry_version = version if stable and not retry else None
                print(f"[声纹] 验证器状态: {self._speaker_state}")
                self.events.log("speaker.registry_state", state=self._speaker_state)
            return self._speaker_state

    def _init_speaker_verification(self):
        try:
            speakers = _load_speakers()
        except OSError:
            return "registry_unavailable"
        except ValueError:
            return "invalid_registry"
        if not speakers:
            return "enrollment_required"

        extractor = self._speaker_extractor
        if extractor is None:
            extractor = _create_speaker_extractor()
            if extractor is None:
                return "model_unavailable"
            self._speaker_extractor = extractor
        try:
            manager = _create_speaker_manager(extractor.dim)
        except Exception:
            return "model_unavailable"

        loaded = False
        for entry in speakers:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or f"user_{entry.get('timestamp', 0)}"
            if not isinstance(name, str):
                continue
            try:
                embedding = valid_registry_embedding(entry, extractor.dim)
                if embedding is None and "embedding" not in entry:
                    embedding = self._read_legacy_voiceprint(entry, extractor)
                if embedding is not None and manager.add(name, embedding):
                    loaded = True
            except (OSError, OverflowError, TypeError, ValueError, RuntimeError):
                continue

        if not loaded:
            return "invalid_registry"
        self._speaker_manager = manager
        return "ready"

    @staticmethod
    def _read_legacy_voiceprint(entry, extractor):
        """Keep WAV-only upstream profiles readable without rewriting the registry."""
        from soundfile import read

        filename = entry.get("wav_file")
        if not isinstance(filename, str) or Path(filename).name != filename:
            return None
        root = Path(_SPEAKER_DIR).resolve()
        path = (root / filename).resolve()
        if path.parent != root or path.suffix.lower() != ".wav" or not path.is_file():
            return None
        samples, rate = read(path, dtype="float32")
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        embedding = _extract_embedding(extractor, samples.tolist(), rate)
        if embedding is None:
            return None
        return valid_registry_embedding({"embedding": embedding.tolist()}, extractor.dim)

    @property
    def is_awake(self) -> bool:
        return self._is_awake

    @is_awake.setter
    def is_awake(self, value: bool):
        """激活态写入口：仅在 False↔True 边沿派发生命周期联动钩子。

        全项目所有 `self.is_awake = X` 都经由此处，重复赋值不会重复触发，
        看门狗强制回待机、重启等角落也天然纳管。新增联动只需 register，
        主流程无需改动。
        """
        value = bool(value)
        changed = value != self._is_awake
        self._is_awake = value
        if changed:
            self._lifecycle.notify(value)

    def _init_vad_config(self):
        """初始化 VAD 配置（用于待机时轻量级语音检测）"""
        vad_model = os.path.expanduser(self.args.vad_model)
        if not os.path.exists(vad_model):
            print("[VAD] VAD 模型不存在: {}，待机时将不使用 VAD 预检测".format(vad_model))
            self.vad_config = None
            return

        try:
            self.vad_config = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=vad_model,
                    threshold=0.1,
                    min_silence_duration=0.3,
                    min_speech_duration=0.1,
                    max_speech_duration=30,
                    window_size=512,
                ),
                sample_rate=16000,
                num_threads=1,
                provider=self.args.provider,
            )
            print("[VAD] VAD 配置创建成功（待机预检测模式）")
        except Exception as e:
            print("[VAD] provider={} 不可用，回退到 cpu: {}".format(self.args.provider, e))
            try:
                self.vad_config = sherpa_onnx.VadModelConfig(
                    silero_vad=sherpa_onnx.SileroVadModelConfig(
                        model=vad_model,
                        threshold=0.1,
                        min_silence_duration=0.3,
                        min_speech_duration=0.1,
                        max_speech_duration=30,
                        window_size=512,
                    ),
                    sample_rate=16000,
                    num_threads=1,
                    provider="cpu",
                )
                print("[VAD] VAD 配置创建成功（cpu fallback）")
            except Exception as e2:
                print("[VAD] VAD 配置创建失败: {}".format(e2))
                self.vad_config = None

    def _verify_speaker_on_wake(self, samples, sample_rate=16000, stage="wake", capture_id=None):
        """唤醒时验证声纹
        
        Returns:
            bool: 验证是否通过
        """
        if _dnd_mode:
            return False
        if not self._speaker_enabled:
            print("[声纹] 强制验证被异常禁用，拒绝语音授权")
            return False
        
        state = self._refresh_speaker_verification()
        extractor, manager = self._speaker_extractor, self._speaker_manager
        if state != "ready" or extractor is None or manager is None:
            self.events.log(
                "speaker.unavailable", stage=stage, capture_id=capture_id, reason=state,
            )
            return False

        # 检查音频样本是否有效
        if not samples or len(samples) == 0:
            deferred = stage == "wake"
            print(
                "[声纹] 警告: 音频样本为空，"
                + ("延期到完整指令验证" if deferred else "拒绝本次授权")
            )
            self.events.log(
                "speaker.deferred" if deferred else "speaker.rejected",
                turn_id=getattr(self, "_turn_id", None) if stage != "wake" else None,
                capture_id=capture_id,
                score=0.0,
                threshold=_SPEAKER_THRESHOLD,
                stage=stage,
                reason="empty_audio",
                audio_ms=0,
            )
            return deferred
        
        # 样本过短时允许唤醒（暂不强制验证，唤醒词本身已提供基本安全）
        min_samples = int(sample_rate * 0.1)  # 0.1秒最低要求（约1600采样点）
        if len(samples) < min_samples:
            deferred = stage == "wake"
            print(
                f"[声纹] 警告: 音频样本过短 ({len(samples)} samples, "
                f"需要{min_samples})，"
                + ("延期到完整指令验证" if deferred else "拒绝本次授权")
            )
            self.events.log(
                "speaker.deferred" if deferred else "speaker.rejected",
                turn_id=getattr(self, "_turn_id", None) if stage != "wake" else None,
                capture_id=capture_id,
                score=0.0,
                threshold=_SPEAKER_THRESHOLD,
                stage=stage,
                reason="audio_too_short",
                audio_ms=round(len(samples) * 1000 / sample_rate),
            )
            return deferred
        
        is_verified, speaker_name, score = _verify_speaker(
            extractor, manager, samples, sample_rate
        )
        if (_dnd_mode or self._refresh_speaker_verification() != "ready"
                or manager is not self._speaker_manager):
            return False
        try:
            safe_score = float(score)
        except (TypeError, ValueError):
            safe_score = 0.0
        score_is_valid = math.isfinite(safe_score)
        if not score_is_valid:
            safe_score = 0.0

        if is_verified and speaker_name and score_is_valid:
            print(f"[声纹] 验证通过: {speaker_name} (score: {safe_score:.3f})")
            self._verified_speaker_name = speaker_name
            self.events.log(
                "speaker.accepted",
                turn_id=getattr(self, "_turn_id", None) if stage != "wake" else None,
                capture_id=capture_id,
                speaker=speaker_name,
                score=round(safe_score, 4),
                threshold=_SPEAKER_THRESHOLD,
                stage=stage,
                audio_ms=round(len(samples) * 1000 / sample_rate),
            )
            return True
        else:
            print(f"[声纹] 验证失败: 未识别到已注册声纹 (score: {safe_score:.3f})")
            self.events.log(
                "speaker.rejected",
                turn_id=getattr(self, "_turn_id", None) if stage != "wake" else None,
                capture_id=capture_id,
                score=round(safe_score, 4),
                threshold=_SPEAKER_THRESHOLD,
                stage=stage,
                audio_ms=round(len(samples) * 1000 / sample_rate),
            )
            return False

    def _switch_assistant(self, assistant_id: str):
        """切换到指定的 assistant"""
        if assistant_id not in self.all_assistants:
            print(f"[错误] 未知的 assistant: {assistant_id}")
            return False

        # 切换到新的 assistant
        instance = self.assistant_manager.switch_to(assistant_id)
        if not instance:
            return False

        self.current_cfg = self.all_assistants[assistant_id]
        _apply_assistant_config(self.current_cfg)

        # 根据 assistant 配置决定使用哪种识别模式
        asr_mode = self.current_cfg.get("asr_mode", "streaming")
        if asr_mode == "sense_voice_en":
            if (
                hasattr(self, "offline_recognizer")
                and self.offline_recognizer is not None
            ):
                self._use_offline_asr = True
                print(f"[配置] {self.current_cfg['name']} 使用 SenseVoice 英文模式")
            else:
                sense_result = self._create_sense_voice_recognizer(language="en")
                if sense_result and sense_result[0] is not None:
                    self.offline_recognizer, self.vad_config = sense_result
                    self._use_offline_asr = True
                    print(
                        f"[配置] {self.current_cfg['name']} 使用 SenseVoice 英文模式 (English only)"
                    )
                else:
                    self._use_offline_asr = False
                    print(
                        f"[配置] {self.current_cfg['name']} SenseVoice 不可用，使用流式识别"
                    )
        elif asr_mode == "sense_voice":
            if (
                hasattr(self, "offline_recognizer")
                and self.offline_recognizer is not None
            ):
                self._use_offline_asr = True
                print(f"[配置] {self.current_cfg['name']} 使用 SenseVoice 多语言模式")
            else:
                sense_result = self._create_sense_voice_recognizer(language="auto")
                if sense_result and sense_result[0] is not None:
                    self.offline_recognizer, self.vad_config = sense_result
                    self._use_offline_asr = True
                    print(
                        f"[配置] {self.current_cfg['name']} 使用 SenseVoice 多语言模式"
                    )
                else:
                    self._use_offline_asr = False
                    print(
                        f"[配置] {self.current_cfg['name']} SenseVoice 不可用，使用流式识别"
                    )
        elif asr_mode == "offline":
            if (
                hasattr(self, "offline_recognizer")
                and self.offline_recognizer is not None
            ):
                self._use_offline_asr = True
                print(f"[配置] {self.current_cfg['name']} 使用 Qwen3-ASR 离线识别模式")
            else:
                offline_result = self._create_offline_recognizer()
                if offline_result and offline_result[0] is not None:
                    self.offline_recognizer, self.vad_config, _ = offline_result
                    self._use_offline_asr = True
                    print(
                        f"[配置] {self.current_cfg['name']} 使用 Qwen3-ASR 离线识别模式"
                    )
                else:
                    self._use_offline_asr = False
                    print(
                        f"[配置] {self.current_cfg['name']} Qwen3-ASR 不可用，使用流式识别"
                    )
        else:
            self._use_offline_asr = False
            print(f"[配置] {self.current_cfg['name']} 使用流式识别模式")

        # 更新当前使用的组件
        self.jarvis = instance.feedback
        self.visual = instance.visual
        self.tts = instance.tts
        set_tts(self.tts)
        self._chinese_voice_requested = False
        from tts import warm_default_voice
        threading.Thread(target=warm_default_voice, daemon=True).start()

        # 特效调试模式（assistants.json 顶层 overlay_debug_mode）：
        # 开启后，召唤出来的特效不再被隐藏/清空，方便调样式
        if hasattr(self.visual, "set_debug_mode"):
            self.visual.set_debug_mode(_load_overlay_debug())

        print(f"[切换] 已切换到: {self.current_cfg['name']} ({assistant_id})")
        return True

    def _init_openclaw(self):
        """初始化当前主脑 bridge。"""
        assistant_id = self.current_cfg["id"]
        if self.openclaw:
            # 如果有旧的，先发送停止，再关闭其 WebSocket 长连接（避免切换时连接泄漏）
            self.openclaw.send_stop_command()
            close = getattr(self.openclaw, "close", None)
            if callable(close):
                close()
        # namespace 与 agent_id 一致 → session key = agent:<id>:<id>（如 agent:jarvis:jarvis），
        # 与历史会话 lane 保持一致；WS 桥用 chat.abort/sessions.reset 控制面 RPC，
        # 不再把 /stop、/clear 作为聊天消息排进同一 lane，从根上消除 "Command lane cleared"。
        agent_id = assistant_id.replace("-", "_")
        from voice_brain import get_voice_brain
        self.openclaw = get_voice_brain(agent_id=agent_id, namespace=agent_id)
        self.openclaw.precheck_async()

    def _detect_assistant_from_keyword(self, keyword_result: str) -> str:
        """从唤醒词检测结果识别是哪个 assistant"""
        if not keyword_result:
            return self.current_cfg["id"]

        # 在 keyword_mapping 中查找
        for keyword_text, assistant_id in self.keyword_mapping.items():
            if keyword_text in keyword_result or keyword_result in keyword_text:
                return assistant_id

        # 如果没找到，返回当前 assistant
        return self.current_cfg["id"]

    def _check_microphone(self):
        """检查麦克风设备"""
        devices = sd.query_devices()
        if len(devices) == 0:
            print("未找到麦克风设备")
            sys.exit(0)

        print("可用设备:")
        for i, device in enumerate(devices):
            name = (
                device.get("name", f"设备 {i}")
                if hasattr(device, "get")
                else f"设备 {i}"
            )
            print(f"  {i}: {name}")

        default_idx = sd.default.device[0]
        if default_idx is not None and default_idx < len(devices):
            dev = devices[default_idx]
            name = (
                dev.get("name", f"设备 {default_idx}")
                if hasattr(dev, "get")
                else f"设备 {default_idx}"
            )
            print(f"使用默认设备: {name}")

    def _create_keyword_spotter(self):
        """创建关键词检测器"""
        try:
            spotter = sherpa_onnx.KeywordSpotter(
                tokens=self.args.kws_tokens,
                encoder=self.args.kws_encoder,
                decoder=self.args.kws_decoder,
                joiner=self.args.kws_joiner,
                num_threads=1,
                keywords_file=self.args.keywords_file,
                keywords_score=self.args.keywords_score,
                keywords_threshold=self.args.keywords_threshold,
                max_active_paths=16,
                num_trailing_blanks=2,
                provider=self.args.provider,
            )
            print(f"[KWS] 使用 provider: {self.args.provider}")
            return spotter
        except Exception as e:
            print(f"[KWS] provider={self.args.provider} 不可用，回退到 cpu: {e}")
            return sherpa_onnx.KeywordSpotter(
                tokens=self.args.kws_tokens,
                encoder=self.args.kws_encoder,
                decoder=self.args.kws_decoder,
                joiner=self.args.kws_joiner,
                num_threads=1,
                keywords_file=self.args.keywords_file,
                keywords_score=self.args.keywords_score,
                keywords_threshold=self.args.keywords_threshold,
                max_active_paths=16,
                num_trailing_blanks=2,
                provider="cpu",
            )

    def _create_recognizer(self):
        """创建语音识别器"""
        hotwords_file = os.path.expanduser(self.args.hotwords_file)
        use_hotwords = os.path.exists(hotwords_file)
        if use_hotwords:
            print(f"[ASR] 加载热词文件: {hotwords_file}")
        else:
            print(f"[ASR] 热词文件不存在: {hotwords_file}，不启用热词")

        return sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=self.args.asr_tokens,
            encoder=self.args.asr_encoder,
            decoder=self.args.asr_decoder,
            joiner=self.args.asr_joiner,
            num_threads=1,
            sample_rate=self._asr_rate,
            feature_dim=80,
            decoding_method="modified_beam_search" if use_hotwords else "greedy_search",
            hotwords_file=hotwords_file if use_hotwords else "",
            hotwords_score=self.args.hotwords_score,
            modeling_unit="cjkchar+bpe",
            bpe_vocab=self.args.asr_tokens,
            provider=self.args.provider,
            **online_endpoint_options(),
        )

    def _create_sense_voice_recognizer(self, language="auto"):
        """创建 SenseVoice 离线识别器和 VAD 配置

        Args:
            language: 语言参数，auto/zh/en/ko/ja/yue
        """
        sense_voice_model = os.path.expanduser(self.args.sense_voice_model)
        sense_voice_tokens = os.path.expanduser(self.args.sense_voice_tokens)
        vad_model = os.path.expanduser(self.args.vad_model)

        if not os.path.exists(sense_voice_model):
            print(f"[警告] SenseVoice 模型不存在: {sense_voice_model}")
            return None, None

        print(f"[SenseVoice] 初始化离线识别器 (language={language})...")
        print(f"  model: {sense_voice_model}")
        print(f"  tokens: {sense_voice_tokens}")
        print(f"  use_itn: {self.args.sense_voice_use_itn}")

        try:
            recognizer = (
                sherpa_onnx.offline_recognizer.OfflineRecognizer.from_sense_voice(
                    model=sense_voice_model,
                    tokens=sense_voice_tokens,
                    # Avoid a spinning second worker on frequent short standby clips.
                    num_threads=1,
                    use_itn=bool(self.args.sense_voice_use_itn),
                    language=language,
                )
            )
            print("[SenseVoice] 离线识别器创建成功")
        except Exception as e:
            print(f"[SenseVoice] 创建离线识别器失败: {e}")
            return None, None

        if not os.path.exists(vad_model):
            print(f"[警告] VAD 模型不存在: {vad_model}")
            print("[警告] 无法使用 SenseVoice")
            return recognizer, None

        print(f"[VAD] 初始化 VAD...")
        try:
            vad_config = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=vad_model,
                    threshold=0.1,
                    min_silence_duration=0.3,
                    min_speech_duration=0.1,
                    max_speech_duration=30,
                    window_size=512,
                ),
                sample_rate=16000,
                num_threads=1,
                provider=self.args.provider,
            )
            print("[VAD] VAD 配置创建成功")
        except Exception as e:
            print(f"[VAD] provider={self.args.provider} 不可用，回退到 cpu: {e}")
            vad_config = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=vad_model,
                    threshold=0.1,
                    min_silence_duration=0.3,
                    min_speech_duration=0.1,
                    max_speech_duration=30,
                    window_size=512,
                ),
                sample_rate=16000,
                num_threads=1,
                provider="cpu",
            )

        return recognizer, vad_config

    def _create_offline_recognizer(self):
        """创建 Qwen3-ASR 离线识别器和 VAD 配置"""
        qwen3_conv_frontend = os.path.expanduser(self.args.qwen3_conv_frontend)
        qwen3_encoder = os.path.expanduser(self.args.qwen3_encoder)
        qwen3_decoder = os.path.expanduser(self.args.qwen3_decoder)
        qwen3_tokenizer = os.path.expanduser(self.args.qwen3_tokenizer)
        vad_model = os.path.expanduser(self.args.vad_model)

        if not os.path.exists(qwen3_encoder):
            print(f"[警告] Qwen3-ASR 模型不存在: {qwen3_encoder}")
            print("[警告] 使用流式识别器替代")
            return None, None, None

        print(f"[Qwen3-ASR] 初始化离线识别器...")
        print(f"  conv_frontend: {qwen3_conv_frontend}")
        print(f"  encoder: {qwen3_encoder}")
        print(f"  decoder: {qwen3_decoder}")
        print(f"  tokenizer: {qwen3_tokenizer}")

        try:
            recognizer = (
                sherpa_onnx.offline_recognizer.OfflineRecognizer.from_qwen3_asr(
                    conv_frontend=qwen3_conv_frontend,
                    encoder=qwen3_encoder,
                    decoder=qwen3_decoder,
                    tokenizer=qwen3_tokenizer,
                    num_threads=2,
                )
            )
            print("[Qwen3-ASR] 离线识别器创建成功")
        except Exception as e:
            print(f"[Qwen3-ASR] 创建离线识别器失败: {e}")
            return None, None, None

        if not os.path.exists(vad_model):
            print(f"[警告] VAD 模型不存在: {vad_model}")
            print("[警告] 无法使用 Qwen3-ASR")
            return None, None, None

        print(f"[VAD] 初始化 VAD...")
        try:
            vad_config = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=vad_model,
                    threshold=0.1,
                    min_silence_duration=0.3,
                    min_speech_duration=0.1,
                    max_speech_duration=30,
                    window_size=512,
                ),
                sample_rate=16000,
                num_threads=1,
                provider=self.args.provider,
            )
            print("[VAD] VAD 配置创建成功")
        except Exception as e:
            print(f"[VAD] provider={self.args.provider} 不可用，回退到 cpu: {e}")
            vad_config = sherpa_onnx.VadModelConfig(
                silero_vad=sherpa_onnx.SileroVadModelConfig(
                    model=vad_model,
                    threshold=0.1,
                    min_silence_duration=0.3,
                    min_speech_duration=0.1,
                    max_speech_duration=30,
                    window_size=512,
                ),
                sample_rate=16000,
                num_threads=1,
                provider="cpu",
            )

        return recognizer, vad_config, None

    def _process_recognition_result(
        self,
        recognition_result,
        command_context: Optional[CommandAuthorizationContext] = None,
    ):
        """处理识别结果，返回是否继续循环"""
        if not recognition_result:
            return True

        _recog = recognition_result.strip()
        # 文本纠错：兜底修复 sherpa hotwords 救不了的 OOV 英文整词误识别
        # （如 "TONY STOCK" → "Tony Stark"）。幂等安全，流式中间态替换不影响 final。
        _corrected = _apply_text_corrections(_recog)
        _corrected = correct_known_entities(_corrected)
        if _corrected != _recog:
            print(f"[文本纠错] {_recog!r} → {_corrected!r}")
        _recog = _corrected
        _is_exit = _is_exit_command(_recog)
        if _is_exit:
            print(f"收到退出指令: {recognition_result.strip()}")
            self._interrupt_openclaw()
            # self._clear_openclaw_context()
            self.jarvis.on_exit()
            self.visual.clear_texts()
            self.visual.hide_effects()
            if not _is_instant_exit(_recog):
                play_prebuilt_voice("exit", _random_exit_line())
                while is_tts_playing():
                    time.sleep(0.05)
            self._clear_queue()
            self.is_awake = False
            self.continuous_mode = False
            self._clear_voice_authorization()
            self._complete_turn("standby")
            print("\n已退出监听，等待唤醒词...")
            return False

        self.visual.show_user_text(_recog)
        if not self._ignore_next_result:
            threading.Thread(
                target=self._on_recognized,
                args=(_recog, command_context),
                daemon=True,
            ).start()
        else:
            self._ignore_next_result = False
            print("[打断] 已忽略识别结果")
        return True

    def _allow_live_keyword(self, speech_samples):
        # Longer speech can contain an incidental name. Defer to exact ASR.
        allowed = 0 < speech_samples <= self._asr_rate * _LIVE_WAKE_LIMIT_SECONDS
        outcome = "long_speech" if speech_samples else "outside_speech"
        if allowed and not _dnd_mode:
            outcome = "accepted"
            # Only inspect a positive live candidate. A conflicting partial
            # can still be resolved by the completed exact-phrase path.
            history = tuple(getattr(self, "_wake_audio_buffer", ()))
            if history and self.final_asr_recognizer is not None:
                try:
                    # Include the same lead-in as the completed phrase check.
                    # A short greeting can fall before the VAD rising edge.
                    limit = speech_samples + int(self._asr_rate * 0.8)
                    audio = np.concatenate(history)[-limit:]
                    if _dnd_mode:
                        return False
                    stream = self.final_asr_recognizer.create_stream()
                    stream.accept_waveform(self._asr_rate, audio)
                    self.final_asr_recognizer.decode_stream(stream)
                    if contradicts_live_wake(stream.result.text):
                        allowed, outcome = False, "conflicting_phrase"
                except Exception:
                    allowed, outcome = False, "decode_error"
        if not _dnd_mode:
            self.events.log("wake.keyword", outcome=outcome,
                            audio_ms=round(speech_samples * 1000 / self._asr_rate))
        return allowed and not _dnd_mode

    def _standby_phrase(self, vad_stream, pending_stream=None, speech_samples=0) -> str:
        """Use only a short, completed local speech segment. Never log its text."""
        if vad_stream is None:
            return ""
        while not vad_stream.empty():
            count = len(vad_stream.front.samples)
            vad_stream.pop()
            if _dnd_mode:
                return ""
            duration = round(count * 1000 / self._asr_rate)
            if not self.final_asr_recognizer or not self._asr_rate * 0.2 <= count <= self._asr_rate * 2.4:
                self.events.log("wake.segment", audio_ms=duration,
                                outcome="unavailable" if not self.final_asr_recognizer else "duration")
                continue
            # The VAD start can clip "Hey". Include 0.5s preroll plus the
            # 0.3s endpoint lag, bounded by the existing 3s standby buffer.
            limit = count + int(self._asr_rate * 0.8)
            history = tuple(self._wake_audio_buffer)
            buffered = np.concatenate(history) if history else []
            audio = buffered[-limit:]
            if _dnd_mode:
                return ""
            if len(audio) < count:
                self.events.log("wake.segment", audio_ms=duration, outcome="incomplete")
                continue
            try:
                stream = self.final_asr_recognizer.create_stream()
                stream.accept_waveform(self._asr_rate, audio)
                self.final_asr_recognizer.decode_stream(stream)
                keyword = match_personal_wake(stream.result.text)
                # A pause after the greeting can put it just outside the
                # usual preroll. A bare name never grants admission, even on
                # retry. Require an exact complete phrase in the longer clip.
                if (not keyword and not _dnd_mode and len(buffered) > limit
                        and is_wake_only_phrase(stream.result.text, ("贾维斯", "Jarvis", "Javis"))):
                    extended = buffered[-(limit + int(self._asr_rate * 0.15)):]
                    retry = self.final_asr_recognizer.create_stream()
                    retry.accept_waveform(self._asr_rate, extended)
                    self.final_asr_recognizer.decode_stream(retry)
                    keyword = match_personal_wake(retry.result.text)
                # VAD can fall before the keyword decoder has seen its final
                # blank frames. Drain once before reset, without borrowing any
                # audio from the next utterance or re-running the recognizer.
                if (not keyword and pending_stream is not None and not _dnd_mode
                        and 0 < speech_samples <= self._asr_rate * _LIVE_WAKE_LIMIT_SECONDS
                        and not contradicts_live_wake(stream.result.text)):
                    pending_stream.accept_waveform(
                        self._asr_rate, np.zeros(int(self._asr_rate * 0.4), dtype=np.float32)
                    )
                    while not _dnd_mode and self.keyword_spotter.is_ready(pending_stream):
                        self.keyword_spotter.decode_stream(pending_stream)
                        candidate = self.keyword_spotter.get_result(pending_stream)
                        if candidate in ("Hi_Jarvis", "Hey_Jarvis"):
                            keyword = candidate
                            break
            except Exception:
                self.events.log("wake.segment", audio_ms=duration, outcome="decode_error")
                _diag.warning("Local wake fallback unavailable")
                continue
            if _dnd_mode:
                return ""
            self.events.log("wake.segment", audio_ms=duration,
                            outcome="matched" if keyword else "no_match")
            if keyword:
                return keyword
        return ""

    def _route_capture(self, text, samples, capture_id):
        """Return transcript and admission. Only verified actions get authority."""
        self._speaker_verified = False
        if _dnd_mode or len(samples) < self._asr_rate // 10:
            return "", False
        remote = self._final_asr_provider == "doubao"
        if not remote:
            text = self._refine_final_recognition(text, self._utterance_audio_buffer)
            if is_wake_only_phrase(text, PERSONAL_WAKE_PHRASES):
                return text, False
            # The legacy dictation router stages pending text. Never mutate the
            # live router while classifying unauthenticated speech.
            if (text.strip() not in RESTART_KEYWORDS
                    and copy.copy(self.computer_actions).propose(text) is None):
                return text, not _dnd_mode
        verified = self._verify_speaker_on_wake(
            samples, self._asr_rate, stage="command", capture_id=capture_id,
        )
        if not verified or _dnd_mode:
            return text, False
        self._speaker_verified = True
        if remote:
            text = self._refine_final_recognition(text, self._utterance_audio_buffer)
        return text, not _dnd_mode

    def _speak_before_listening(self, text):
        """Keep the input stream alive but discard every chunk spanning output."""
        if _dnd_mode:
            return
        self.visual.show_ai_text(text)
        try:
            text_to_speech_play(text)
        finally:
            self._command_capture_after = time.monotonic() + _REPLY_CAPTURE_GUARD_SECONDS
            self.last_voice_time = time.time() + _REPLY_CAPTURE_GUARD_SECONDS
            self._clear_queue()

    def _refine_final_recognition(self, streaming_result, audio_chunks):
        """Local transcription needs no authority. Remote transcription checks it."""
        started = time.monotonic()
        self._last_final_asr_started_at = started
        self._last_final_asr_completed_at = None

        def _finish(value: str) -> str:
            self._last_final_asr_completed_at = time.monotonic()
            return value

        self._last_asr_needs_retry = False
        raw = (streaming_result or "").strip()
        if self._final_asr_provider == "doubao":
            outcome = transcribe_doubao_primary(
                self._doubao_asr_client,
                audio_chunks,
                sample_rate=self._asr_rate,
                speaker_verified=bool(
                    self._speaker_verified and self._verified_speaker_name
                ),
            )
            self._last_asr_needs_retry = outcome.needs_retry
            selected = ""
            if not outcome.needs_retry:
                selected = correct_known_entities(
                    _apply_text_corrections(outcome.text)
                )
            self.events.log(
                "asr.final",
                turn_id=self._turn_id,
                provider="doubao",
                streaming=raw,
                refined=outcome.text or None,
                selected=selected,
                reason=outcome.reason,
                error=outcome.error or None,
                duration_ms=outcome.duration_ms,
                audio_ms=outcome.audio_ms,
            )
            if outcome.needs_retry:
                print(f"[ASR 豆包] 最终识别失败关闭: {outcome.reason}")
                return _finish("")
            print(
                f"[ASR 豆包] 最终结果 {selected!r} "
                f"({outcome.duration_ms}ms)"
            )
            return _finish(selected)
        if not self.final_asr_recognizer or not audio_chunks:
            self.events.log(
                "asr.final",
                turn_id=self._turn_id,
                streaming=raw,
                refined=None,
                selected=raw,
                reason="refiner_unavailable",
                duration_ms=0,
            )
            return _finish(raw)

        try:
            samples = np.concatenate(
                [np.asarray(chunk, dtype=np.float32).reshape(-1) for chunk in audio_chunks]
            )
            if len(samples) < int(self._asr_rate * 0.2):
                raise ValueError("utterance audio too short")

            # Remove long leading/trailing room silence while preserving 200 ms
            # of context so the final recognizer sees the first/last phoneme.
            peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
            threshold = max(0.003, peak * 0.04)
            voiced = np.flatnonzero(np.abs(samples) >= threshold)
            if len(voiced):
                padding = int(self._asr_rate * 0.2)
                start = max(0, int(voiced[0]) - padding)
                end = min(len(samples), int(voiced[-1]) + padding + 1)
                samples = samples[start:end]

            stream = self.final_asr_recognizer.create_stream()
            stream.accept_waveform(self._asr_rate, samples.tolist())
            self.final_asr_recognizer.decode_stream(stream)
            refined = (stream.result.text or "").strip()
            # Compare semantic actions only after the same bounded entity
            # normalization that will be applied before routing. Otherwise
            # variants such as “优兔” and “YouTubetube” are incorrectly
            # treated as two different commands and terminate the session.
            normalized_raw = correct_known_entities(_apply_text_corrections(raw))
            normalized_refined = correct_known_entities(
                _apply_text_corrections(refined)
            )
            streaming_proposal = copy.copy(self.computer_actions).propose(normalized_raw)
            refined_proposal = copy.copy(self.computer_actions).propose(normalized_refined)
            streaming_action = streaming_proposal is not None
            refined_action = refined_proposal is not None
            choice = choose_final_transcript(
                normalized_raw,
                normalized_refined,
                streaming_is_command=streaming_action,
                refined_is_command=refined_action,
                streaming_action_id=(
                    streaming_proposal.action_id if streaming_proposal else None
                ),
                refined_action_id=(
                    refined_proposal.action_id if refined_proposal else None
                ),
            )
            self._last_asr_needs_retry = choice.needs_retry
            selected = correct_known_entities(_apply_text_corrections(choice.text))
            reason = choice.reason
            if selected != choice.text:
                reason += "+text_correction"
            duration_ms = round((time.monotonic() - started) * 1000)
            self.events.log(
                "asr.final",
                turn_id=self._turn_id,
                streaming=raw,
                refined=refined,
                selected=selected,
                reason=reason,
                duration_ms=duration_ms,
                audio_ms=round(len(samples) * 1000 / self._asr_rate),
            )
            if selected != raw:
                print(
                    f"[ASR 复核] {raw!r} → {selected!r} "
                    f"({reason}, {duration_ms}ms)"
                )
            else:
                print(f"[ASR 复核] 保留流式结果 ({reason}, {duration_ms}ms)")
            return _finish(selected)
        except Exception as error:
            self.events.log(
                "asr.final",
                turn_id=self._turn_id,
                streaming=raw,
                refined=None,
                selected=raw,
                reason="refiner_error",
                error=str(error)[:500],
                duration_ms=round((time.monotonic() - started) * 1000),
            )
            print(f"[ASR 复核] 失败，保留流式结果: {error}")
            return _finish(raw)

    def _recognize_barge_in(self, samples) -> str:
        """Recognize an already speaker-authorized interruption segment.

        Fail closed when the complete-utterance recognizer is unavailable. A
        streaming partial captured under loudspeaker echo is not reliable
        enough to become a computer command.
        """
        if self.final_asr_recognizer is None or samples is None or len(samples) == 0:
            return ""
        try:
            stream = self.final_asr_recognizer.create_stream()
            sample_values = (
                samples.tolist() if hasattr(samples, "tolist") else list(samples)
            )
            stream.accept_waveform(self._asr_rate, sample_values)
            self.final_asr_recognizer.decode_stream(stream)
            text = _apply_text_corrections((stream.result.text or "").strip())
            text = correct_known_entities(text)
            if len(text) > 500 or any(
                ord(char) < 32 and char not in "\n\t" for char in text
            ):
                return ""
            return text
        except Exception as exc:
            _diag.warning("barge-in ASR failed: %s", exc)
            return ""

    def _recognize_local_stop(self, samples) -> str:
        """Decode only a bounded local cancellation candidate, never a command."""
        stream = self.recognizer.create_stream()
        stream.accept_waveform(self._asr_rate, samples.tolist())
        stream.accept_waveform(self._asr_rate, np.zeros(int(self._asr_rate * 0.3)))
        while self.recognizer.is_ready(stream):
            self.recognizer.decode_stream(stream)
        return self.recognizer.get_result(stream) or ""

    def _get_keywords(self):
        """获取关键词列表"""
        keywords = []
        if os.path.exists(self.args.keywords_file):
            with open(self.args.keywords_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and "@" in line:
                        keyword = line.split("@")[-1].strip()
                        keywords.append(keyword)
        return keywords

    def _resample_for_asr(self, samples):
        """将输入流采样率的音频重采样到 ASR 模型期望的 16kHz。
        输入流保持 48kHz 兼容其他应用，sherpa-onnx 模型训练时为 16kHz，
        必须重采样才能正确提取 fbank 特征。"""
        if self.sample_rate == self._asr_rate:
            return samples
        if _soxr is not None:
            stream = getattr(self, "_asr_resampler", None)
            if stream is None and hasattr(_soxr, "ResampleStream"):
                stream = _soxr.ResampleStream(
                    self.sample_rate,
                    self._asr_rate,
                    1,
                    dtype="float32",
                    quality="HQ",
                )
                self._asr_resampler = stream
            if stream is not None:
                return stream.resample_chunk(samples, last=False).astype(np.float32, copy=False)
            return _soxr.resample(
                samples, self.sample_rate, self._asr_rate
            ).astype(np.float32)
        # 无 soxr 时退回：简单每 N 取 1（粗略降采样，精度差但不会像错采样率那样完全乱套）
        ratio = self.sample_rate // self._asr_rate
        return samples[::ratio]

    def _audio_callback(self, indata, frames, time_info, status, *, capture_epoch=None):
        """音频回调函数"""
        if status:
            print(status)
        with self._capture_lock:
            if _dnd_mode or (
                capture_epoch is not None and capture_epoch != self._capture_epoch
            ):
                return
            self._last_audio_frame_at = time.monotonic()
            self._audio_frames_received += frames
            # Always retain input during replies so interruption remains possible.
            if self.audio_queue.qsize() < MAX_QUEUED_BLOCKS:
                # Use capture time, not dequeue time, to reject queued playback.
                self.audio_queue.put((self._last_audio_frame_at, indata.copy()))

    def _clear_queue(self):
        """清空音频队列"""
        # Dropped samples break stream continuity. Recreate the stateful
        # resampler so filter history from a previous authorization/DND segment
        # cannot bleed into the next segment.
        self._asr_resampler = None
        self._panel_level = 0.0
        try:
            while True:
                self.audio_queue.get_nowait()
        except queue.Empty:
            pass

    def enter_dnd_mode(self):
        """Enter a silent capture-isolation state before acknowledging DND.

        DND is used while another process owns the microphone. Merely ignoring a
        decoded wake result is too late: buffered audio can cross the DND release
        boundary and wake Jarvis. Reset all conversational authorization state
        immediately; the audio loop independently drops every DND sample and the
        first sample after release.
        """
        invalidate_actions = getattr(
            self, "_invalidate_action_authorization", None
        )
        if callable(invalidate_actions):
            invalidate_actions("dnd_entered")
        self._interrupt_openclaw_silent()
        self.is_awake = False
        self.continuous_mode = False
        self._clear_voice_authorization()
        self.visual.clear_texts()
        self.visual.hide_effects()
        self._clear_queue()
        self._keyword_stream_reset_event.set()
        self._complete_turn("dnd_entered")

    def _process_audio(self):
        """主音频处理循环 - 支持 Qwen3-ASR + VAD 模式"""

        recognition_stream = None
        recognition_result = ""
        keyword_stream = self.keyword_spotter.create_stream()
        audio_stream = None
        vad_stream = None
        pending_barge_text = None
        pending_barge_context = None
        pending_barge_ready_at = 0.0
        barge_buffer = BargeInBuffer()
        barge_vad_stream = None
        capture_boundary = self._command_capture_after
        recovering_input = False
        retry = CaptureRetry()

        def start_audio_stream():
            nonlocal audio_stream
            if audio_stream is None:
                with self._capture_lock:
                    self._capture_epoch += 1
                    capture_epoch = self._capture_epoch

                def capture_callback(indata, frames, time_info, status):
                    self._audio_callback(indata, frames, time_info, status,
                                         capture_epoch=capture_epoch)
                if recovering_input and platform.system() == "Darwin":
                    candidate = FreshInputStream(
                        blocksize=self.sample_rate * INPUT_BLOCK_MS // 1000,
                        callback=capture_callback, samplerate=self.sample_rate,
                    )
                    candidate.start()
                    audio_stream = candidate
                    self.events.log("audio.input.reconnecting", backend="fresh_portaudio")
                    return
                if (
                    platform.system() == "Darwin"
                    and self.current_cfg.get("macos_voice_processing_input", False)
                    and MacOSVoiceInputStream.available()
                ):
                    try:
                        audio_stream = MacOSVoiceInputStream(
                            callback=capture_callback,
                            samplerate=self.sample_rate,
                        )
                        audio_stream.start()
                        print(
                            "[音频] 使用 macOS Voice Processing 输入（AEC/降噪）："
                            f"{audio_stream.ready_line}"
                        )
                        self.events.log(
                            "audio.input.started",
                            backend="macos_voice_processing",
                            aec=True,
                            sample_rate=self.sample_rate,
                        )
                        return
                    except Exception as exc:
                        print(f"[音频] 原生 Voice Processing 启动失败，回退 PortAudio: {exc}")
                        self.events.log(
                            "audio.input.fallback",
                            backend="sounddevice",
                            error=str(exc)[:300],
                        )
                        audio_stream = None
                audio_stream = sd.InputStream(
                    # Batch capture independently of the internal Silero window.
                    blocksize=self.sample_rate * INPUT_BLOCK_MS // 1000,
                    channels=1,
                    dtype="float32",
                    samplerate=self.sample_rate,
                    callback=capture_callback,
                )
                audio_stream.start()

        def stop_audio_stream():
            # 【不要再调用 PortAudio 的 stop()/close()】——它们在 macOS CoreAudio 上
            # 会偶发永久死锁（卡在 C 调用里，try/except 兜不住），是"说完话后一直卡在
            # listening、不重启不恢复"的根因（尤其打断后 stop→start→端点→又 stop 的
            # 快速开关流场景）。而 _audio_callback 本就【始终入队】（TTS/处理期间也要
            # 检测唤醒词打断），即麦克风流本应常开。故这里改为"保持流常开、只清空已
            # 缓冲音频"——语义等价于原来的"丢弃这段输入"，并彻底规避死锁。
            # 真正的释放在进程退出时由系统回收。
            self._clear_queue()

        def reset_audio_stream():
            # 错误恢复路径：可能卡住的 stop()/close() 丢到后台守护线程执行（不阻塞
            # 主循环），立即置空并重建一个新流。即使旧流的 close 在后台卡死，主循环也
            # 不受影响。
            nonlocal audio_stream, recovering_input
            recovering_input = True
            retry.reopening()
            old = audio_stream
            with self._capture_lock:
                self._capture_epoch += 1
            audio_stream = None
            if old is not None:
                def _close_old(s):
                    try:
                        s.stop()
                        s.close()
                    except Exception:
                        pass
                threading.Thread(target=_close_old, args=(old,), daemon=True).start()
            self._clear_queue()
            if not _dnd_mode and not self.stop_event.is_set():
                try:
                    start_audio_stream()
                except OSError:
                    self.events.log("audio.input.retry_pending")

        standby_gate = None
        command_silence = None

        def _create_vad_stream():
            nonlocal vad_stream, standby_gate, command_silence
            command_silence = CommandSilence(self._asr_rate)
            standby_gate = StandbyKeywordGate(self._asr_rate, self._wake_audio_buffer)
            if self.vad_config:
                try:
                    vad_stream = sherpa_onnx.VoiceActivityDetector(
                        config=self.vad_config,
                        buffer_size_in_seconds=60,
                    )
                    return True
                except Exception as e:
                    print("[VAD] 创建失败: {}".format(e))
                    return False
            return False

        def _reset_barge_in():
            nonlocal barge_vad_stream
            barge_buffer.reset()
            barge_vad_stream = None
            if self.vad_config:
                try:
                    barge_vad_stream = sherpa_onnx.VoiceActivityDetector(
                        config=self.vad_config,
                        buffer_size_in_seconds=12,
                    )
                except Exception as exc:
                    _diag.warning("barge-in VAD unavailable: %s", exc)

        start_audio_stream()
        self.last_activity_time = time.time()
        ready_announced = False
        print("开始监听...")
        print("Say Hi Jarvis or Hey Jarvis. After the greeting, speak until standby or 30s of silence.")

        # 创建 VAD 流（用于待机时轻量级语音检测）
        vad_stream = None
        if _create_vad_stream():
            print("[VAD] VAD 流已创建（待机预检测模式）")
        else:
            print("[VAD] VAD 流创建失败，待机时将不使用预检测")

        while not self.stop_event.is_set():
            try:
                # Enforce microphone ownership before the processing/interrupt
                # branch as well as the normal recognition branch below.
                if _dnd_mode or self._keyword_stream_reset_event.is_set():
                    pending_barge_text = None
                    pending_barge_context = None
                if _dnd_mode:
                    self._prev_dnd_mode = True
                    self._clear_queue()
                    barge_buffer.reset()
                    self.stop_event.wait(0.05)
                    continue
                if pending_barge_text and time.monotonic() < pending_barge_ready_at:
                    self._clear_queue()
                    time.sleep(0.02)
                    continue
                if pending_barge_text and not self._is_processing:
                    interrupted_text = pending_barge_text
                    interrupted_context = pending_barge_context
                    pending_barge_text = None
                    pending_barge_context = None
                    self._stop_openclaw_request = threading.Event()
                    self.is_awake = True
                    self.continuous_mode = True
                    self._speaker_verified = True
                    self.last_voice_time = time.time()
                    recognition_result = ""
                    recognition_stream = self.recognizer.create_stream()
                    self.events.log(
                        "barge_in.dispatched",
                        turn_id=self._turn_id,
                        text=interrupted_text,
                    )
                    self._is_processing = True
                    self._process_recognition_result(
                        interrupted_text, interrupted_context
                    )
                    continue

                # 检查是否需要重置 keyword_stream（由 exit_standby 触发）
                if self._keyword_stream_reset_event.is_set():
                    self._keyword_stream_reset_event.clear()
                    vad_stream = None
                    _create_vad_stream()
                    self._asr_resampler = None
                    recognition_stream = None
                    recognition_result = ""
                    print(
                        "[重置] 检测到退出信号，正在重置 keyword_stream 和 audio_stream..."
                    )
                    stop_audio_stream()
                    time.sleep(0.05)
                    self._clear_queue()
                    keyword_stream = self.keyword_spotter.create_stream()
                    start_audio_stream()
                    time.sleep(0.05)
                    self._clear_queue()
                    print("[重置] 已完成，继续等待唤醒词...")
                    continue

                # 处理中（OpenClaw请求→TTS播报完毕），只检测唤醒词以支持打断
                if self._is_processing:
                    try:
                        _captured_at, audio_data = self.audio_queue.get(timeout=0.5)
                        if _dnd_mode or self._keyword_stream_reset_event.is_set():
                            continue
                    except queue.Empty:
                        # 处理期间麦克风假死会让打断监听失效；重建音频流以恢复，
                        # 但不动 _is_processing 等标志（由请求/TTS 线程负责复位）。
                        if time.time() - self.last_activity_time > retry.delay:
                            print("[看门狗] 处理期间音频流假死，重建以恢复打断监听...")
                            self._interrupt_openclaw_silent()
                            self._reset_to_standby("audio_stall_recovery")
                            recognition_stream = None
                            recognition_result = ""
                            _reset_barge_in()
                            vad_stream = None
                            _create_vad_stream()
                            reset_audio_stream()
                            keyword_stream = self.keyword_spotter.create_stream()
                            self.last_activity_time = time.time()
                        continue

                    retry.received()
                    self.last_activity_time = time.time()
                    samples = audio_data.reshape(-1)
                    asr_samples = self._resample_for_asr(samples)
                    if not asr_samples.size:
                        continue
                    self._wake_audio_buffer.append(asr_samples)
                    keyword_stream.accept_waveform(self._asr_rate, asr_samples)

                    while self.keyword_spotter.is_ready(keyword_stream):
                        self.keyword_spotter.decode_stream(keyword_stream)
                        kw_result = self.keyword_spotter.get_result(keyword_stream)
                        if kw_result:
                            detected_id = self._detect_assistant_from_keyword(kw_result)
                            if detected_id != self.current_cfg["id"]:
                                continue
                            history = tuple(self._wake_audio_buffer)
                            interrupt_samples = np.concatenate(history).tolist() if history else []
                            if not self._verify_speaker_on_wake(
                                interrupt_samples,
                                self._asr_rate,
                                stage="interrupt",
                            ):
                                print("[打断] 忽略未通过声纹验证的唤醒词")
                                self._wake_audio_buffer.clear()
                                self.keyword_spotter.reset_stream(keyword_stream)
                                keyword_stream = self.keyword_spotter.create_stream()
                                continue
                            self._wake_audio_buffer.clear()
                            print(f"\n[打断] 检测到唤醒词: {kw_result}")
                            # 打断整个处理流程：停止TTS + 中断OpenClaw
                            stop_tts()
                            self._interrupt_openclaw(preserve_turn=True)
                            # 保持唤醒状态，允许直接继续说话
                            self.is_awake = True
                            self.continuous_mode = True
                            # 打断后重置空闲计时：否则 silence_duration 仍是打断前
                            # 的陈旧值（任务可能已执行数十秒），会立即触发 30s 空闲超时退出
                            self.last_voice_time = time.time()
                            # 重置识别器，准备接收新指令
                            recognition_stream = self.recognizer.create_stream()
                            recognition_result = ""
                            self.keyword_spotter.reset_stream(keyword_stream)
                            keyword_stream = self.keyword_spotter.create_stream()
                            print("\n请说出指令...")
                            break

                    # Natural barge-in is active only while speech is actually
                    # being played. The microphone may also hear Jarvis, so VAD
                    # alone is never authority to stop playback: a bounded
                    # candidate must pass the enrolled-speaker check first.
                    if (
                        is_tts_playing()
                        and self.is_awake
                        and self._speaker_enabled
                    ):
                        if barge_vad_stream is None:
                            _reset_barge_in()
                        speech_detected = False
                        if barge_vad_stream is not None:
                            try:
                                barge_vad_stream.accept_waveform(asr_samples)
                                speech_detected = barge_vad_stream.is_speech_detected()
                            except Exception as exc:
                                _diag.warning("barge-in VAD failed: %s", exc)
                                _reset_barge_in()
                        candidate_chunks = barge_buffer.feed(
                            asr_samples.copy(),
                            speech_detected=speech_detected,
                            now=time.monotonic(),
                            chunk_seconds=len(asr_samples) / self._asr_rate,
                        )
                        # Do not wait for silence while Jarvis is speaking: its
                        # own loudspeaker output can keep VAD continuously open.
                        # Probe a sliding window instead; only the enrolled
                        # speaker is allowed to stop playback. Once accepted,
                        # pre-seed the normal command recognizer with the recent
                        # audio and let it finish the user's complete utterance.
                        probe_chunks = barge_buffer.probe(time.monotonic())
                        stop_chunks = candidate_chunks or probe_chunks
                        if stop_chunks:
                            from voice_stop import authorized_speech_stop
                            stop_audio_candidate = np.concatenate(stop_chunks)
                            if authorized_speech_stop(
                                stop_audio_candidate[-int(self._asr_rate * 2.5):],
                                self._asr_rate,
                                self._recognize_local_stop,
                                lambda value: self._verify_speaker_on_wake(
                                    value.tolist(), self._asr_rate, stage="interrupt"
                                ),
                            ):
                                self.events.log("voice.stop.accepted", turn_id=self._turn_id)
                                self._interrupt_openclaw_silent()
                                self._reset_to_standby("speech_stopped")
                                recognition_stream = None
                                recognition_result = ""
                                keyword_stream = self.keyword_spotter.create_stream()
                                _reset_barge_in()
                                self._clear_queue()
                                continue
                        if not self.current_cfg.get("natural_barge_in", False):
                            continue
                        if probe_chunks:
                            probe_audio = np.concatenate(probe_chunks)
                            probe_audio = probe_audio[-int(self._asr_rate * 2.5):]
                            if self._verify_speaker_on_wake(
                                probe_audio.tolist(),
                                self._asr_rate,
                                stage="barge_in_probe",
                            ):
                                self.events.log(
                                    "barge_in.detected",
                                    turn_id=self._turn_id,
                                    audio_ms=round(
                                        len(probe_audio) * 1000 / self._asr_rate
                                    ),
                                )
                                print("\n[自然打断] 已确认用户语音，停止当前播报")
                                self._interrupt_openclaw(preserve_turn=True)
                                self.is_awake = True
                                self.continuous_mode = True
                                self._speaker_verified = True
                                self.last_voice_time = time.time()
                                recognition_stream = self.recognizer.create_stream()
                                recognition_stream.accept_waveform(
                                    self._asr_rate, probe_audio.tolist()
                                )
                                while self.recognizer.is_ready(recognition_stream):
                                    self.recognizer.decode_stream(recognition_stream)
                                recognition_result = (
                                    self.recognizer.get_result(recognition_stream) or ""
                                )
                                self._utterance_audio_buffer.clear()
                                self._utterance_audio_buffer.append(probe_audio.copy())
                                vad_stream = None
                                _create_vad_stream()
                                if recognition_result:
                                    self.visual.show_user_text(recognition_result)
                                _reset_barge_in()
                                self._clear_queue()
                                continue
                        if candidate_chunks:
                            candidate = np.concatenate(candidate_chunks)
                            speaker_window = candidate[-int(self._asr_rate * 3):]
                            if self._verify_speaker_on_wake(
                                speaker_window.tolist(),
                                self._asr_rate,
                                stage="barge_in",
                            ):
                                interrupt_text = self._recognize_barge_in(candidate)
                                if interrupt_text:
                                    self._speaker_verified = True
                                    self.events.log(
                                        "barge_in.accepted",
                                        turn_id=self._turn_id,
                                        text=interrupt_text,
                                        audio_ms=round(
                                            len(candidate) * 1000 / self._asr_rate
                                        ),
                                    )
                                    print(f"\n[自然打断] {interrupt_text}")
                                    pending_barge_text = interrupt_text
                                    self._interrupt_openclaw(preserve_turn=True)
                                    pending_barge_context = (
                                        self._snapshot_command_authorization()
                                    )
                                    # Let the interrupted worker observe its stop
                                    # flag and finish before a new worker clears
                                    # that same flag for the next command.
                                    pending_barge_ready_at = time.monotonic() + 0.4
                                else:
                                    self.events.log(
                                        "barge_in.rejected",
                                        turn_id=self._turn_id,
                                        reason="empty_transcript",
                                    )
                            else:
                                self.events.log(
                                    "barge_in.rejected",
                                    turn_id=self._turn_id,
                                    reason="speaker_mismatch",
                                )
                            _reset_barge_in()
                    else:
                        barge_buffer.reset()

                    continue

                if audio_stream is None:
                    start_audio_stream()

                try:
                    captured_at, audio_data = self.audio_queue.get(timeout=0.5)
                except queue.Empty:
                    # 音频流假死兜底：不论待机还是已唤醒，只要持续拿不到帧就重建。
                    # 旧逻辑仅在 not is_awake 时重建，导致"唤醒态麦克风假死"时主循环
                    # 在此处静默空转——既不打印日志、回不了待机、也唤不醒。
                    stalled = time.time() - self.last_activity_time
                    if stalled > retry.delay:
                        was_awake = self.is_awake
                        print(
                            f"[看门狗] 音频流 {stalled:.0f}s 无数据，判定假死，正在重建"
                            + ("（并强制回到待机）..." if was_awake else "...")
                        )
                        # 死流期间可能卡住的状态全部复位，确保能重新被唤醒
                        self._reset_to_standby("audio_stall_recovery")
                        recognition_stream = None
                        recognition_result = ""
                        _reset_barge_in()
                        reset_audio_stream()
                        keyword_stream = self.keyword_spotter.create_stream()
                        vad_stream = None
                        _create_vad_stream()
                        self.last_activity_time = time.time()
                        print("[看门狗] 音频流已重建，等待唤醒词...")
                    continue

                retry.received()
                self.last_activity_time = time.time()
                if capture_boundary != self._command_capture_after:
                    capture_boundary = self._command_capture_after
                    recognition_stream = None
                    recognition_result = ""
                    keyword_stream = self.keyword_spotter.create_stream()
                    self._wake_audio_buffer.clear()
                    self._utterance_audio_buffer.clear()
                    self._asr_resampler = None
                    vad_stream = None
                    _create_vad_stream()
                    _reset_barge_in()
                chunk_started_at = captured_at - len(audio_data) / self.sample_rate
                if chunk_started_at < capture_boundary:
                    continue

                samples = audio_data.reshape(-1)
                asr_samples = self._resample_for_asr(samples)

                # DND is a microphone ownership boundary, not a late KWS result
                # filter. Never feed capture from another process into any Jarvis
                # recognizer. On release, rebuild every stream and discard the
                # boundary chunk so queued tail audio cannot wake the assistant.
                if _dnd_mode:
                    if not self._prev_dnd_mode:
                        recognition_stream = None
                        recognition_result = ""
                        keyword_stream = self.keyword_spotter.create_stream()
                        vad_stream = None
                        _create_vad_stream()
                    self._prev_dnd_mode = True
                    self._wake_audio_buffer.clear()
                    self._utterance_audio_buffer.clear()
                    self._clear_queue()
                    continue
                if self._prev_dnd_mode:
                    self._prev_dnd_mode = False
                    recognition_stream = None
                    recognition_result = ""
                    keyword_stream = self.keyword_spotter.create_stream()
                    vad_stream = None
                    _create_vad_stream()
                    self._wake_audio_buffer.clear()
                    self._utterance_audio_buffer.clear()
                    self._clear_queue()
                    continue

                # Streaming resamplers buffer several small callbacks before
                # returning a frame. Empty results cannot advance either model.
                if not asr_samples.size:
                    continue
                if not ready_announced and not _dnd_mode and not self.stop_event.is_set():
                    ready_announced = True
                    self.jarvis.system_ready()
                if not self.is_awake:
                    # 持续缓冲音频用于声纹验证（16kHz，与模型匹配）
                    self._wake_audio_buffer.append(asr_samples)

                    # VAD 检测：有语音时才继续处理，抑制非人声（如电脑播放的人声/TTS）
                    vad_has_speech = False
                    if vad_stream is not None:
                        vad_stream.accept_waveform(asr_samples)
                        if vad_stream.is_speech_detected():
                            vad_has_speech = True

                    standby_keyword = self._standby_phrase(
                        vad_stream, None if vad_has_speech else keyword_stream, standby_gate.speech
                    )
                    standby_samples = standby_gate.feed(
                        self.keyword_spotter, keyword_stream, asr_samples, vad_has_speech
                    )
                    # A delayed KWS decision can arrive after the VAD falling
                    # edge. Accept an exact full phrase from local ASR then.
                    while standby_keyword or (
                        standby_samples and self.keyword_spotter.is_ready(keyword_stream)
                    ):
                        from_segment = bool(standby_keyword)
                        if from_segment:
                            result = standby_keyword
                            standby_keyword = ""
                            vad_has_speech = True
                        else:
                            self.keyword_spotter.decode_stream(keyword_stream)
                            result = self.keyword_spotter.get_result(keyword_stream)
                        if result:
                            if _dnd_mode:
                                keyword_stream = self.keyword_spotter.create_stream()
                                continue
                            if result.strip() in EXIT_KEYWORDS:
                                print(f"\n检测到退出指令: {result}")
                                stop_audio_stream()
                                self._clear_queue()
                                play_prebuilt_voice("exit", "Standing by.")
                                while is_tts_playing():
                                    time.sleep(0.05)
                                time.sleep(0.1)
                                self._clear_queue()
                                keyword_stream = self.keyword_spotter.create_stream()
                                start_audio_stream()
                                time.sleep(0.05)
                                self._clear_queue()
                                continue

                            # VAD 前置过滤：KWS 检测到候选唤醒词时，用 VAD 确认是否有真实语音
                            if not from_segment and (vad_stream is None or not self._allow_live_keyword(standby_samples)):
                                self.keyword_spotter.reset_stream(keyword_stream)
                                keyword_stream = self.keyword_spotter.create_stream()
                                continue

                            print(f"\n检测到唤醒词: {result}")

                            # ── 声纹验证 ──────────────────────────────────────
                            # Wake verification is preview-only, never action authority.
                            history = tuple(self._wake_audio_buffer)
                            wake_samples = np.concatenate(history).tolist() if history else []
                            if len(wake_samples) > self._wake_buffer_max_samples:
                                wake_samples = wake_samples[-self._wake_buffer_max_samples:]
                            print(f"[声纹] 唤醒词检测成功，准备验证声纹 (样本长度: {len(wake_samples)})")
                            is_verified = self._verify_speaker_on_wake(
                                wake_samples, self._asr_rate, stage="wake"
                            )
                            if _dnd_mode:
                                self._clear_voice_authorization()
                                continue
                            self._wake_speaker_verified = is_verified
                            # A short wake phrase is insufficient for speaker
                            # authorization. Wake immediately either way, retain it only in
                            # memory, and require the complete command to pass verification
                            # before any downstream computer action.
                            if not is_verified:
                                print(
                                    "[声纹] 短唤醒词未稳定通过，已唤醒；"
                                    "将在完整指令后复核"
                                )
                            self._wake_audio_buffer.clear()
                            self._speaker_verified = False

                            # 识别是哪个 assistant 的唤醒词，并切换
                            detected_assistant_id = self._detect_assistant_from_keyword(
                                result
                            )
                            if detected_assistant_id != self.current_cfg["id"]:
                                print(
                                    f"[切换] 检测到 {self.keyword_mapping.get(result, detected_assistant_id)} 的唤醒词，正在切换..."
                                )
                                self._switch_assistant(detected_assistant_id)
                                self._init_openclaw()

                            print("唤醒成功，请说出一条指令...")

                            self._begin_turn(result)
                            self._utterance_audio_buffer.clear()
                            self.is_awake = True
                            self.continuous_mode = True
                            self.last_voice_time = time.time()

                            recognition_result = ""
                            recognition_stream = self.recognizer.create_stream()
                            self.recognizer.reset(recognition_stream)
                            keyword_stream = self.keyword_spotter.create_stream()

                            # Start a fresh VAD timeline for the command. The
                            # previous stream contains room audio from standby and
                            # cannot reliably describe whether the user is still
                            # speaking after wake acknowledgement.
                            vad_stream = None
                            _create_vad_stream()

                            self.visual.show_wake_effect()
                            self._speak_before_listening(runtime_profile().address("Yes, sir?"))
                            if _dnd_mode or not self.is_awake:
                                continue
                            self.visual.show_ai_text("Listening…")
                            self._suppress_recognition_until_tts_done = False
                            self._ignore_next_result = False
                            self._last_wake_time = (
                                time.time()
                            )  # 记录唤醒时间，唤醒后保护期内跳过退出检测

                            recognition_result = ""
                            start_audio_stream()
                            continue
                    if not self.is_awake:
                        continue

                else:
                    # 已唤醒且不在处理中，正常处理语音识别
                    if recognition_stream is None:
                        recognition_stream = self.recognizer.create_stream()

                    # Track actual voice activity independently from decoder text.
                    # A decoder may emit no new characters during a hesitation or
                    # elongated syllable; treating that as silence caused commands
                    # to be finalized in the middle of speech.
                    command_speech_detected = False
                    if vad_stream is not None:
                        try:
                            vad_stream.accept_waveform(asr_samples)
                            command_speech_detected = vad_stream.is_speech_detected()
                            command_silence.advance(len(asr_samples), command_speech_detected)
                            while not vad_stream.empty():
                                segment = vad_stream.front
                                command_silence.complete(segment.start + len(segment.samples))
                                vad_stream.pop()
                                del segment
                            if command_speech_detected:
                                self.last_voice_time = time.time()
                        except Exception as exc:
                            _diag.warning("command VAD failed; using ASR timing: %s", exc)
                            vad_stream = None

                    # Expose only an aggregate level from admitted command frames.
                    if asr_samples.size:
                        rms = float(np.sqrt(np.mean(np.square(asr_samples))))
                        self._panel_level = min(1.0, rms * 16) if math.isfinite(rms) else 0.0
                    first_voice = command_speech_detected and not self._utterance_audio_buffer
                    self._utterance_audio_buffer.feed(
                        asr_samples,
                        speech_detected=command_speech_detected,
                        vad_available=vad_stream is not None,
                        observed_at=time.monotonic(),
                    )

                    if first_voice and not recognition_result:
                        # Recover the onset when an empty endpoint coincides with
                        # speech after a pause. Replay bounded preroll exactly once.
                        recognition_stream = self.recognizer.create_stream()
                        for chunk in self._utterance_audio_buffer:
                            recognition_stream.accept_waveform(self._asr_rate, chunk)
                    else:
                        recognition_stream.accept_waveform(self._asr_rate, asr_samples)

                    while self.recognizer.is_ready(recognition_stream):
                        self.recognizer.decode_stream(recognition_stream)

                    result = self.recognizer.get_result(recognition_stream)
                    if result and result != recognition_result:
                        recognition_result = result
                        self._prepare_reply_voice(result)
                        self.last_voice_time = time.time()
                        if not self._suppress_recognition_until_tts_done:
                            print(f"\r✓ 识别: {result}", end="", flush=True)
                        # Never expose an unverified bystander's transcript. A
                        # previously verified wake may authorize preview only;
                        # executing the completed command still requires the
                        # full-utterance speaker check below.
                        if self._speaker_verified:
                            self.visual.show_user_text(result)
                        elif self._wake_speaker_verified:
                            self.visual.show_user_text(result)

                    _early_recog = (
                        recognition_result.strip() if recognition_result else ""
                    )
                    # 打断后 2 秒内、唤醒后 2 秒内跳过退出检测，避免残留音频误触发
                    _recent_interrupt = (time.time() - self._last_interrupt_time) < 2.0
                    _recent_wake = (time.time() - self._last_wake_time) < 2.0
                    _early_exit = (
                        _early_recog
                        and not _recent_interrupt
                        and not _recent_wake
                        and (
                            _is_exit_command(_early_recog)
                        )
                    )
                    if _early_exit:
                        _is_instant = _is_instant_exit(_early_recog)
                        if _is_instant:
                            print(f"\n收到退出指令（立即执行）: {_early_recog}")
                        else:
                            print(f"\n收到退出指令（延时1s执行）: {_early_recog}")
                            time.sleep(1.0)
                        self.exit_standby(instant=_is_instant)
                        recognition_result = ""
                        recognition_stream = self.recognizer.create_stream()
                        stop_audio_stream()
                        self._clear_queue()
                        start_audio_stream()
                        keyword_stream = self.keyword_spotter.create_stream()
                        continue

                    current_time = time.time()
                    silence_duration = current_time - self.last_voice_time
                    idle_duration = current_time - self.last_activity_time

                    if (
                        self.continuous_mode
                        and silence_duration > self.idle_timeout
                        # 任务执行中（OpenClaw 请求/TTS 播报）不计空闲超时，
                        # 防止线程标志设置窗口或回复延迟期间被误判待机
                        and not self._is_processing
                        and not self._is_openclaw_busy
                    ):
                        print(
                            f"\n连续对话超时（{self.idle_timeout}秒无活动），自动退出"
                        )
                        self.exit_standby()
                        recognition_result = ""
                        self.keyword_spotter.reset_stream(keyword_stream)
                        keyword_stream = self.keyword_spotter.create_stream()
                        continue

                    _ep = self.recognizer.is_endpoint(recognition_stream)
                    # 文件级诊断（节流 2s，仅落盘、不进控制中心）：专抓"说完话后
                    # 一直卡在 listening"的现行——记录决定断句的全部变量，下次卡住
                    # 看 jarvis_diag_*.log 即可判明是哪个条件没满足。
                    if self.is_awake and (current_time - self._last_diag_log) > 2.0:
                        self._last_diag_log = current_time
                        _diag.info(
                            "LISTEN ep=%s sil=%.1f res_len=%d sup=%s proc=%s busy=%s cont=%s",
                            _ep, silence_duration, len(recognition_result or ""),
                            self._suppress_recognition_until_tts_done,
                            self._is_processing, self._is_openclaw_busy,
                            self.continuous_mode,
                        )

                    fast_endpoint = self._is_closed_command_text(
                        recognition_result, silence_duration
                    )
                    last_positive = self._utterance_audio_buffer.last_vad_positive_at
                    elapsed = time.monotonic() - last_positive if last_positive is not None else None
                    confirmed = command_silence.confirmed(elapsed)
                    if should_finalize_utterance(
                        vad_silence=confirmed if confirmed is not None else elapsed,
                        segment_complete=confirmed is not None,
                        model_endpoint=_ep,
                        recognition_result=recognition_result or "",
                        silence_duration=silence_duration,
                        closed_command=fast_endpoint,
                        vad_available=vad_stream is not None,
                    ):
                        utterance_ended_at = time.monotonic()
                        capture_id = self._utterance_audio_buffer.capture_id
                        last_vad_positive_at = self._utterance_audio_buffer.last_vad_positive_at
                        if recognition_result:
                            should_suppress = self._suppress_recognition_until_tts_done

                            if should_suppress:
                                print("[打断] TTS播放中/等待稳定，忽略识别结果")
                                _diag.warning(
                                    "断句命中但 suppress=True → 丢弃结果(%r)并继续监听"
                                    "（若反复出现即 suppress 标志卡死）",
                                    (recognition_result or "")[:40],
                                )
                                recognition_result = ""
                                self._utterance_audio_buffer.clear()
                                recognition_stream = self.recognizer.create_stream()
                                start_audio_stream()
                                continue

                            stop_audio_stream()
                            self._clear_queue()

                            command_audio = []
                            for chunk in self._utterance_audio_buffer:
                                command_audio.extend(
                                    chunk.tolist() if hasattr(chunk, "tolist") else chunk
                                )
                            active_turn = self._turn_id
                            recognition_result, admitted = self._route_capture(
                                recognition_result, command_audio, capture_id,
                            )
                            if _dnd_mode or not self.is_awake or active_turn != self._turn_id:
                                self._clear_voice_authorization()
                                recognition_result = ""
                                continue
                            speaker_completed_at = time.monotonic()
                            self.events.log(
                                "voice.capture.completed",
                                turn_id=self._turn_id,
                                capture_id=capture_id,
                                speaker_verified=self._speaker_verified,
                                endpoint=(
                                    "closed_command"
                                    if fast_endpoint and vad_stream is not None
                                    else "standard"
                                ),
                                audio_ms=round(len(command_audio) * 1000 / self._asr_rate),
                                **estimated_voice_latency(
                                    last_vad_positive_at, utterance_ended_at, speaker_completed_at
                                ),
                            )
                            if not admitted:
                                # In continuous mode the user may repeat the wake
                                # word to check whether Jarvis is still
                                # listening. A wake-only utterance has no
                                # execution authority, so acknowledge it and
                                # keep waiting instead of treating the short
                                # sample as a failed computer command.
                                wake_repeat = is_wake_only_phrase(
                                    recognition_result,
                                    PERSONAL_WAKE_PHRASES,
                                )
                                print("[声纹] 完整指令未通过验证，保持唤醒并请求重说")
                                if wake_repeat:
                                    self.events.log(
                                        "wake.reacknowledged",
                                        turn_id=self._turn_id,
                                        text=recognition_result,
                                    )
                                    self.visual.show_wake_effect()
                                    self.visual.show_ai_text("Listening…")
                                else:
                                    self.events.log(
                                        "turn.authorization_rejected",
                                        turn_id=self._turn_id,
                                        recognized=(recognition_result or "")[:200],
                                    )
                                    retry_voice_message = (
                                        "I couldn't verify your voice. Please say it again."
                                    )
                                    self.visual.clear_texts()
                                    self.visual.show_ai_text(retry_voice_message)
                                self._clear_voice_authorization()
                                self.is_awake = True
                                self.continuous_mode = True
                                self.last_voice_time = time.time()
                                recognition_result = ""
                                recognition_stream = self.recognizer.create_stream()
                                self.recognizer.reset(recognition_stream)
                                vad_stream = None
                                _create_vad_stream()
                                start_audio_stream()
                                continue
                            self.visual.show_ai_text(runtime_profile().address("Got it, sir."))
                            self.events.log(
                                "voice.asr.completed", turn_id=self._turn_id,
                                capture_id=capture_id,
                                needs_retry=bool(self._last_asr_needs_retry),
                                duration_ms=round(
                                    ((self._last_final_asr_completed_at or speaker_completed_at) - self._last_final_asr_started_at) * 1000
                                ),
                            )
                            self._utterance_audio_buffer.clear()
                            if self._last_asr_needs_retry or not recognition_result.strip():
                                retry_message = "I didn't catch that. Please say it again."
                                self.events.log(
                                    "asr.retry_requested",
                                    turn_id=self._turn_id,
                                )
                                print("\n[ASR] 两套识别结果冲突，本轮不执行")
                                self._speak_before_listening(retry_message)
                                self.visual.show_wake_effect()
                                self.is_awake = True
                                self.continuous_mode = True
                                self.last_voice_time = time.time()
                                self._clear_voice_authorization()
                                self._clear_queue()
                                recognition_result = ""
                                recognition_stream = self.recognizer.create_stream()
                                self.recognizer.reset(recognition_stream)
                                vad_stream = None
                                _create_vad_stream()
                                start_audio_stream()
                                continue
                            print("\n识别结果:", recognition_result)

                            _recog = recognition_result.strip()
                            # 打断后 2 秒内、唤醒后 2 秒内跳过退出检测，避免残留音频误触发
                            _recent_interrupt = (
                                time.time() - self._last_interrupt_time
                            ) < 2.0
                            _recent_wake = (time.time() - self._last_wake_time) < 2.0
                            _is_exit = (
                                not _recent_interrupt
                                and not _recent_wake
                                and (
                                    _is_exit_command(_recog)
                                )
                            )
                            if _is_exit:
                                print(f"收到退出指令: {recognition_result.strip()}")
                                self._interrupt_openclaw()
                                # self._clear_openclaw_context()
                                stop_audio_stream()
                                self._clear_queue()
                                self.jarvis.on_exit()
                                self.visual.clear_texts()
                                self.visual.hide_effects()
                                if not _is_instant_exit(_recog):
                                    play_prebuilt_voice("exit", _random_exit_line())
                                    while is_tts_playing():
                                        time.sleep(0.05)
                                self._clear_queue()
                                self.is_awake = False
                                self.continuous_mode = False
                                self._clear_voice_authorization()
                                self._complete_turn("standby")
                                recognition_result = ""
                                print("\n已退出监听，等待唤醒词...")
                                start_audio_stream()
                                time.sleep(0.05)
                                self._clear_queue()
                                keyword_stream = self.keyword_spotter.create_stream()
                                continue

                            # 检测重启关键词
                            _is_restart = self._speaker_verified and _recog in RESTART_KEYWORDS
                            if _is_restart:
                                print(f"收到重启指令: {recognition_result.strip()}")
                                self._restart_assistant()
                                recognition_result = ""
                                continue

                            self.visual.show_user_text(recognition_result)
                            if not self._ignore_next_result:
                                command_context = (
                                    self._snapshot_command_authorization(
                                        utterance_ended_at=utterance_ended_at,
                                        capture_id=capture_id,
                                        last_vad_positive_at=last_vad_positive_at,
                                        speaker_completed_at=speaker_completed_at,
                                        final_asr_started_at=(
                                            self._last_final_asr_started_at
                                        ),
                                        final_asr_completed_at=(
                                            self._last_final_asr_completed_at
                                        ),
                                    )
                                )
                                # Set the processing gate before starting the worker. Without
                                # this, the audio loop can open a second recognition stream in
                                # the small window before the worker sets the flag.
                                self._is_processing = True
                                threading.Thread(
                                    target=self._on_recognized,
                                    args=(recognition_result, command_context, active_turn),
                                    kwargs={"last_voice_at": last_vad_positive_at},
                                    daemon=True,
                                ).start()
                                # Authorization is per command, not per wake session.
                                # Hide the next partial transcript until that complete
                                # follow-up command passes speaker verification again.
                                self._speaker_verified = False
                            else:
                                self._ignore_next_result = False
                                print("[打断] 已忽略识别结果")

                            command_lower = recognition_result.lower()
                            exit_continuous = any(
                                kw in command_lower
                                for kw in [
                                    "退出连续对话",
                                    "退出连续模式",
                                    "退出对话模式",
                                ]
                            )

                            self._clear_queue()
                            start_audio_stream()

                            if (
                                self._continuous_follow_up_enabled()
                                and self.continuous_mode
                                and not exit_continuous
                            ):
                                recognition_result = ""
                                recognition_stream = self.recognizer.create_stream()
                                print("\n请继续说出指令...")
                            else:
                                recognition_result = ""
                                recognition_stream = None
                                print("\n正在处理本轮指令；仅监听唤醒词打断...")
                                keyword_stream = self.keyword_spotter.create_stream()
                        else:
                            if self._utterance_audio_buffer or not self.continuous_mode:
                                self._utterance_audio_buffer.clear()
                            if self.continuous_mode:
                                recognition_stream = self.recognizer.create_stream()
                            else:
                                if not self._is_openclaw_busy:
                                    self.visual.hide_effects()
                                self.visual.clear_texts()
                                self.is_awake = False
                                self._clear_voice_authorization()
                                self._complete_turn("completed")
                                print("\n请说出唤醒词来激活...")
                                keyword_stream = self.keyword_spotter.create_stream()

            except queue.Empty:
                continue
            except KeyboardInterrupt:
                break
            except Exception as e:
                print(f"错误: {e}")
                import traceback

                traceback.print_exc()
                print("[恢复] 正在尝试重建音频流...")
                # Recovery must fail closed to wake-word gating. Preserving an
                # active authorization/session across a broken capture stream
                # can associate later audio with stale speaker or ASR state.
                self._reset_to_standby("audio_recovery")
                reset_audio_stream()
                self._clear_queue()
                keyword_stream = self.keyword_spotter.create_stream()
                recognition_stream = self.recognizer.create_stream()
                recognition_result = ""
                vad_stream = None
                _create_vad_stream()
                time.sleep(1)
                try:
                    start_audio_stream()
                    print("[恢复] 音频流已重建，继续监听...")
                    continue
                except Exception as ne:
                    print(f"[恢复] 音频流重建失败: {ne}")
                    print("[恢复] 将尝试在下一循环重建...")
                    time.sleep(2)
                    continue

        stop_audio_stream()
        if isinstance(audio_stream, FreshInputStream):
            audio_stream.close()

    def _interrupt_openclaw(self, *, preserve_turn: bool = False):
        """执行打断操作：发送 /stop、取消当前请求、停止 TTS"""
        self._invalidate_action_authorization(
            "interrupted", close_admission=not preserve_turn
        )
        print("\n[打断] 检测到唤醒词，执行打断...")
        with self._reply_lock:
            self._stop_openclaw_request.set()
            session = self._reply_session
            self._reply_session = None
            stop_tts()
            self._is_openclaw_busy = False
            VoiceAssistant._resume_command_capture(self, session)
            self.continuous_mode = False
            if hasattr(self, "_waiting_active"):
                self._waiting_active.clear()
            self.openclaw.cancel_current_request()
            self.openclaw.send_stop_command()
        # 记录打断时间，用于防止后续误触发退出检测
        self._last_interrupt_time = time.time()
        print("[打断] 已发出中断信号，状态已重置")

    def _interrupt_openclaw_silent(self):
        """静默中断：仅取消请求和重置状态，不发送 /stop 命令
        用于 exit_standby 等已经明确要退出的场景，避免重复发送 /stop
        """
        self._invalidate_action_authorization("interrupted_silent")
        with self._reply_lock:
            self._stop_openclaw_request.set()
            session = self._reply_session
            self._reply_session = None
            stop_tts()
            self._is_openclaw_busy = False
            VoiceAssistant._resume_command_capture(self, session)
            self.continuous_mode = False
            if hasattr(self, "_waiting_active"):
                self._waiting_active.clear()
            self.openclaw.cancel_current_request()
        # 同样记录打断时间，防止误触发退出检测
        self._last_interrupt_time = time.time()

    def _clear_openclaw_context(self):
        """退下时通知当前主脑清空会话上下文。"""
        try:
            self.openclaw.send_clear_command()
            print(f"[{_ENGINE_LABEL}] 已清空会话上下文")
        except Exception as e:
            print(f"[{_ENGINE_LABEL}] 清空会话失败: {e}")

    def _resume_command_capture(self, session):
        """Publish a fresh input boundary before releasing the processing gate."""
        tail = _REPLY_CAPTURE_GUARD_SECONDS if session and session.playback_started else 0.0
        self._command_capture_after = time.monotonic() + tail
        self.last_voice_time = time.time() + tail
        self._is_processing = False

    def _on_recognized(
        self,
        text: str,
        command_context: Optional[CommandAuthorizationContext] = None,
        expected_turn: Optional[str] = None,
        *, last_voice_at: Optional[float] = None,
    ):
        """Give every reply, including local feedback, an immutable owner."""
        from tts import begin_speech_session, finish_speech_session, speech_scope
        with self._reply_lock:
            if expected_turn is not None and (
                self._turn_id != expected_turn or _dnd_mode or not self.is_awake
            ):
                return
            if command_context is not None and (
                command_context.turn_id != self._turn_id
                or command_context.action_epoch != self._action_epoch
            ):
                return
            session = begin_speech_session()
            self._reply_session = session
            self._stop_openclaw_request = session.canceled
            self._is_processing = True
        try:
            with speech_scope(session):
                self._on_recognized_impl(text, command_context, last_voice_at=last_voice_at)
        finally:
            finish_speech_session(session)
            with self._reply_lock:
                if self._reply_session is session:
                    self._reply_session = None
                    VoiceAssistant._resume_command_capture(self, session)
                    self._finish_voice_turn()

    def _report_reply_failure(self, session, *, chinese: bool, timeout: float = 5.0):
        """Replace failed output only while this turn still owns speech."""
        from tts import begin_speech_session, speech_scope, speech_session_owned
        message = (
            "暂时无法回答，请稍后重试。" if chinese
            else "My reply failed. Please try again."
        )
        with self._reply_lock:
            if (
                self._reply_session is not session
                or not speech_session_owned(session)
            ):
                return None
            self.openclaw.cancel_current_request()
            stop_tts()
            feedback = begin_speech_session()
            self._reply_session = feedback
            self._stop_openclaw_request = feedback.canceled
            self._is_processing = True
            self.visual.show_ai_text(message)
        # The failed token must never be cleared or reused for feedback.
        completed = threading.Event()

        def speak():
            try:
                with speech_scope(feedback):
                    text_to_speech_play(message)
            except Exception as exc:
                # A broken output backend must not recurse into another reply.
                self.events.log("voice.feedback.failed", reason=type(exc).__name__)
            finally:
                completed.set()

        threading.Thread(target=speak, daemon=True, name="reply-failure-feedback").start()
        deadline = time.monotonic() + timeout
        while not completed.wait(0.05):
            if feedback.canceled.is_set():
                break
            if time.monotonic() >= deadline:
                feedback.canceled.set()
                self.events.log("voice.feedback.failed", reason="TimeoutError")
                break
        return feedback

    def _prepare_reply_voice(self, text):
        """Overlap Chinese model loading with the rest of the spoken request."""
        if getattr(self, "_chinese_voice_requested", False) or not wants_chinese_reply(text):
            return
        warmup = getattr(getattr(self, "tts", None), "warmup_async", None)
        if callable(warmup):
            self._chinese_voice_requested = True
            try:
                warmup()
            except Exception:
                self._chinese_voice_requested = False
                _diag.warning("Voice warmup unavailable; using on-demand loading")

    def _on_recognized_impl(
        self,
        text: str,
        command_context: Optional[CommandAuthorizationContext] = None,
        *, last_voice_at: Optional[float] = None,
    ):
        """识别结果 → 发送给当前主脑 → 合成播报回复。"""
        chinese_reply = wants_chinese_reply(text)
        if chinese_reply:
            VoiceAssistant._prepare_reply_voice(self, text)
        for intent, respond in (
            ("identity", local_identity_reply),
            ("weather_location_required", local_weather_clarification),
            ("conversation", local_conversation_reply),
        ):
            answer = respond(text, chinese=chinese_reply)
            if answer:
                answer = runtime_profile().address(answer)
            if answer is None:
                continue
            dispatched = time.monotonic()
            turn_id = self._turn_id
            owner = getattr(self, "_reply_session", None)
            self.events.log("local.response", turn_id=turn_id, intent=intent)
            self.visual.show_ai_text(answer)
            try:
                text_to_speech_play(answer)
            finally:
                self.events.log(
                    "reply.timing", turn_id=turn_id, route="local",
                    **reply_timing(last_voice_at, dispatched, getattr(owner, "first_playback_at", None)),
                )
            return
        if self._handle_local_computer_action(text, command_context):
            return
        from speech_reply import ReplyPipeline
        from tts import (
            finish_speech_session, play_session_array,
            synthesize_for_session,
        )

        request_started = time.monotonic()
        turn_id = self._turn_id
        with self._reply_lock:
            if command_context is not None and (
                command_context.turn_id != self._turn_id
                or command_context.action_epoch != self._action_epoch
            ):
                return
            session = self._reply_session
            if session is None or session.canceled.is_set():
                return
            # Never clear/reuse a canceled token: old callbacks retain their own.
            self._stop_openclaw_request = session.canceled
            self._is_processing = True
            self._is_openclaw_busy = True
            self._openclaw_request_active.set()
            self._reply_phase = "waiting_for_brain"
            self.visual.show_ai_text("Thinking…")
        self.events.log("codex.request.started", turn_id=turn_id, text=text, engine=_ENGINE)
        self.visual.reset_speaking_scale()
        result_queue = queue.Queue(maxsize=1)
        waiting = threading.Event()
        waiting.set()
        self._waiting_active = waiting

        def log(event, **fields):
            if event == "tts.segment.played" and fields.get("sequence") == 0:
                submitted = session.first_playback_at
                # Ordinary conversation has timing but no action authority.
                last_voice = last_voice_at
                if last_voice is None:
                    last_voice = getattr(command_context, "last_vad_positive_at", None)
                if submitted is not None and submitted >= request_started:
                    fields["request_to_device_ms"] = round((submitted - request_started) * 1000)
                    if last_voice is not None and 0 <= last_voice <= request_started:
                        fields["vad_to_device_estimate_ms"] = round((submitted - last_voice) * 1000)
            if event == "tts.segment.synthesized" and fields.get("sequence") == 0:
                fields["request_to_audio_ready_ms"] = round(
                    (time.monotonic() - request_started) * 1000
                )
            self.events.log(event, turn_id=turn_id, **fields)

        pipeline = ReplyPipeline(
            synthesize=lambda segment: synthesize_for_session(segment, session),
            play=lambda data, sr: play_session_array(data, sr, session),
            canceled=session.canceled,
            clean=_clean_for_tts,
            log=log,
        )
        chunks = []

        def on_chunk(chunk):
            with self._reply_lock:
                if self._reply_session is not session or session.canceled.is_set():
                    return
                chunks.append(chunk)
                self._reply_phase = "replying"
                if len(chunks) == 1:
                    log("voice.reply.first_text", duration_ms=round(
                        (time.monotonic() - request_started) * 1000))
                self.visual.show_ai_text("".join(chunks))
            pipeline.feed(chunk)

        def request():
            try:
                reply = self.openclaw.send_and_wait_stream(
                    text,
                    on_chunk=on_chunk,
                    on_start=waiting.clear,
                    on_end=waiting.clear,
                )
                result_queue.put(("success", reply))
            except Exception as exc:
                result_queue.put(("error", str(exc)))
            finally:
                waiting.clear()
                with self._reply_lock:
                    if self._reply_session is session:
                        self._is_openclaw_busy = False
                        self._openclaw_request_active.clear()

        threading.Thread(target=request, daemon=True).start()
        cleanup_session = session
        try:
            deadline = request_started + 120.0
            while not session.canceled.is_set():
                try:
                    status, data = result_queue.get(timeout=0.05)
                    break
                except queue.Empty:
                    if not chunks and time.monotonic() - request_started >= 20.0:
                        raise TimeoutError("No speech reply arrived within 20 seconds")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Voice reply exceeded its request deadline")
            else:
                if pipeline.error is not None:
                    raise pipeline.error
                return
            log("codex.request.completed", ok=status == "success",
                duration_ms=round((time.monotonic() - request_started) * 1000),
                response_chars=len(data or "") if status == "success" else 0)
            if status != "success":
                raise RuntimeError(str(data))
            if data and not chunks:
                on_chunk(data)
            pipeline.finish_input()
            if not pipeline.wait() and pipeline.error is not None:
                raise pipeline.error
        except Exception as exc:
            log("voice.reply.failed", reason=type(exc).__name__, error=str(exc)[:300])
            feedback = self._report_reply_failure(session, chinese=chinese_reply)
            if feedback is not None:
                cleanup_session = feedback
        finally:
            self.events.log(
                "reply.timing", turn_id=turn_id, route="cloud",
                **reply_timing(last_voice_at, request_started, session.first_playback_at),
            )
            session.canceled.set()
            finish_speech_session(session)
            if cleanup_session is not session:
                cleanup_session.canceled.set()
                finish_speech_session(cleanup_session)
            with self._reply_lock:
                if self._reply_session is cleanup_session:
                    self._reply_session = None
                    VoiceAssistant._resume_command_capture(self, cleanup_session)
                    self._is_openclaw_busy = False
                    self._openclaw_request_active.clear()
                    self._finish_voice_turn()

    def _is_closed_command_text(self, text, silence_duration: float) -> bool:
        """Whether the live caption is already a complete closed fixed command.

        Only influences endpoint timing. Evaluated lazily, once per caption,
        and only when the short threshold could actually apply.
        """
        if not self.current_cfg.get("fast_command_endpoint", True):
            return False
        candidate = (text or "").strip()
        if not candidate or silence_duration < FAST_COMMAND_SILENCE_SECONDS:
            return False
        cached = getattr(self, "_closed_command_cache", None)
        if cached is not None and cached[0] == candidate:
            return cached[1]
        try:
            normalized = correct_known_entities(_apply_text_corrections(candidate))
            closed = is_closed_command(self.computer_actions.peek_action_id(normalized))
        except Exception as exc:
            _diag.warning("closed-command check failed: %s", exc)
            closed = False
        self._closed_command_cache = (candidate, closed)
        return closed

    def _clear_voice_authorization(self) -> None:
        """Drop speaker authorization and every audio buffer it was based on.

        The single place that revokes voice authority. Every path that leaves
        or restarts a command (standby, DND, stop, retry, watchdog, recovery,
        shutdown) calls this instead of clearing fields one by one, so a new
        field cannot be forgotten on one of them.
        """
        self._speaker_verified = False
        self._wake_speaker_verified = False
        self._verified_speaker_name = None
        self._wake_audio_buffer.clear()
        self._utterance_audio_buffer.clear()

    def _reset_to_standby(self, outcome: str) -> None:
        """Return to wake-word gating with no authorization, HUD or turn left."""
        self.is_awake = False
        self.continuous_mode = False
        self._clear_voice_authorization()
        self.visual.clear_texts()
        self.visual.hide_effects()
        self._complete_turn(outcome)

    def _continuous_follow_up_enabled(self) -> bool:
        return bool(self.current_cfg.get("continuous_follow_up", False))

    def _snapshot_command_authorization(
        self,
        *,
        utterance_ended_at: Optional[float] = None,
        final_asr_started_at: Optional[float] = None,
        final_asr_completed_at: Optional[float] = None,
        capture_id: Optional[str] = None,
        last_vad_positive_at: Optional[float] = None,
        speaker_completed_at: Optional[float] = None,
    ) -> Optional[CommandAuthorizationContext]:
        """Capture identity immediately after full-command speaker verification."""
        with self._action_lock:
            admission_open = self._action_admission_open
            action_epoch = self._action_epoch
            turn_id = self._turn_id
        if (
            not admission_open
            or not self._speaker_verified
            or not self._verified_speaker_name
            or not turn_id
        ):
            return None
        return CommandAuthorizationContext(
            task_id=uuid.uuid4().hex,
            turn_id=turn_id,
            principal_id=self._verified_speaker_name,
            action_epoch=action_epoch,
            utterance_ended_at=utterance_ended_at,
            final_asr_started_at=final_asr_started_at,
            final_asr_completed_at=final_asr_completed_at,
            capture_id=capture_id,
            last_vad_positive_at=last_vad_positive_at,
            speaker_completed_at=speaker_completed_at,
        )

    @staticmethod
    def _fast_action_completion_budget_ms(
        action_id: str,
        *,
        requires_confirmation: bool,
    ) -> Optional[int]:
        if requires_confirmation:
            return None
        if action_id.startswith("browser:"):
            return 6_000
        if action_id.startswith("youtube:"):
            return 10_000
        if action_id.startswith("open:"):
            return 3_000
        return 2_000

    def _log_fast_action_latency(
        self,
        *,
        context: CommandAuthorizationContext,
        command: VerifiedCommand,
        plan: ActionPlan,
        acknowledged_at: Optional[float],
        action_id: str,
        requires_confirmation: bool,
    ) -> None:
        report = self.computer_actions.last_plan_result
        if report is not None:
            self.events.log(
                "voice.action.latency", task_id=context.task_id,
                turn_id=context.turn_id, capture_id=context.capture_id,
                plan_id=plan.plan_id,
                requires_confirmation=requires_confirmation,
                execution_boundary="plan_dispatch_not_observed_app_change",
                **estimated_voice_latency(
                    context.last_vad_positive_at, context.utterance_ended_at,
                    context.speaker_completed_at, report.started_at,
                ),
            )
        stages = (
            context.utterance_ended_at,
            context.final_asr_started_at,
            context.final_asr_completed_at,
            acknowledged_at,
        )
        if report is None or any(value is None for value in stages):
            self.events.log(
                "action.latency.unavailable",
                task_id=context.task_id,
                turn_id=context.turn_id,
                plan_id=plan.plan_id,
                reason="missing_stage_boundary",
            )
            return
        try:
            trace = CommandLatencyTrace(
                utterance_ended_at=context.utterance_ended_at,
                final_asr_started_at=context.final_asr_started_at,
                final_asr_completed_at=context.final_asr_completed_at,
                command_issued_at=command.issued_at,
                plan_created_at=plan.created_at,
                acknowledged_at=acknowledged_at,
                execution_started_at=report.started_at,
                verification_completed_at=report.completed_at,
            )
        except ContractValidationError as exc:
            self.events.log(
                "action.latency.unavailable",
                task_id=context.task_id,
                turn_id=context.turn_id,
                plan_id=plan.plan_id,
                reason="invalid_stage_order",
                error=str(exc),
            )
            return
        metrics = trace.metrics()
        completion_budget_ms = self._fast_action_completion_budget_ms(
            action_id,
            requires_confirmation=requires_confirmation,
        )
        self.events.log(
            "action.latency",
            task_id=context.task_id,
            turn_id=context.turn_id,
            plan_id=plan.plan_id,
            lane=plan.lane.value,
            action_id=action_id,
            acknowledgement_budget_ms=1_000,
            completion_budget_ms=completion_budget_ms,
            acknowledgement_within_budget=(
                metrics["utterance_to_ack_ms"] <= 1_000
            ),
            completion_within_budget=(
                None
                if completion_budget_ms is None
                else metrics["total_ms"] <= completion_budget_ms
            ),
            **metrics,
        )

    def _activate_action_context(
        self, context: CommandAuthorizationContext
    ) -> threading.Event:
        with self._action_lock:
            cancel_event = threading.Event()
            if (
                not self._action_admission_open
                or context.action_epoch != self._action_epoch
                or context.turn_id != self._turn_id
            ):
                cancel_event.set()
                return cancel_event
            previous_task = self._active_action_task_id
            previous_cancel = self._active_action_cancel
            if previous_cancel is not None:
                previous_cancel.set()
            if previous_task:
                self.computer_actions.invalidate_authorizations(
                    task_id=previous_task
                )
            self._active_action_task_id = context.task_id
            self._active_action_cancel = cancel_event
            return cancel_event

    def _action_context_is_current(
        self,
        context: CommandAuthorizationContext,
        *,
        deadline: Optional[float] = None,
    ) -> bool:
        with self._action_lock:
            active = self._active_action_task_id == context.task_id
            same_epoch = context.action_epoch == self._action_epoch
            admission_open = self._action_admission_open
            cancelled = (
                self._active_action_cancel is None
                or self._active_action_cancel.is_set()
            )
        return (
            active
            and same_epoch
            and admission_open
            and not cancelled
            and self._turn_id == context.turn_id
            and self.is_awake
            and not _dnd_mode
            and not self.stop_event.is_set()
            and (deadline is None or time.monotonic() <= deadline)
        )

    def _invalidate_action_authorization(
        self,
        reason: str,
        *,
        task_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        close_admission: bool = True,
    ) -> None:
        with self._action_lock:
            if task_id is None:
                self._action_epoch += 1
                if close_admission:
                    self._action_admission_open = False
            matches_active = (
                task_id is None or self._active_action_task_id == task_id
            )
            if matches_active and self._active_action_cancel is not None:
                self._active_action_cancel.set()
            if matches_active:
                self._active_action_task_id = None
                self._active_action_cancel = None
        self.computer_actions.invalidate_authorizations(
            task_id=task_id, turn_id=turn_id
        )
        cancel_pending = getattr(
            self.visual, "cancel_pending_confirmations", None
        )
        if callable(cancel_pending):
            try:
                cancel_pending()
            except Exception:
                pass
        self.events.log(
            "action.authorization_invalidated",
            task_id=task_id,
            turn_id=turn_id,
            reason=reason,
        )

    def _begin_turn(self, wake_word: str) -> None:
        if self._turn_id:
            self._complete_turn("superseded")
        new_turn_id = uuid.uuid4().hex[:12]
        with self._action_lock:
            self._action_epoch += 1
            self._action_admission_open = True
            self._turn_id = new_turn_id
        self._turn_started_at = time.monotonic()
        self.events.log(
            "turn.started",
            turn_id=self._turn_id,
            wake_word=wake_word,
            assistant=self.current_cfg["id"],
            speaker=self._verified_speaker_name,
        )

    def _complete_turn(self, outcome: str) -> None:
        if not self._turn_id:
            return
        current_turn_id = self._turn_id
        self._invalidate_action_authorization(
            outcome, turn_id=current_turn_id
        )
        duration_ms = None
        if self._turn_started_at is not None:
            duration_ms = round((time.monotonic() - self._turn_started_at) * 1000)
        self.events.log(
            "turn.completed",
            turn_id=current_turn_id,
            outcome=outcome,
            duration_ms=duration_ms,
        )
        self._turn_id = None
        self._turn_started_at = None

    def panel_snapshot(self):
        now = time.monotonic()
        last = self._last_audio_frame_at
        age = now - last if last is not None else float("inf")
        if _dnd_mode:
            phase = "dnd"
        elif age >= 2:
            phase = "preparing"
        elif panel_audio.playback_at:
            phase = "speaking"
        elif self._is_processing:
            phase = "thinking"
        else:
            phase = "listening" if self.is_awake else "standby"
        return {
            "service": "jarvis-community-voice", "running": not self.stop_event.is_set(),
            "phase": phase, "muted": panel_audio.muted,
            "user_dnd": _user_dnd, "reserved": _registration_dnd,
            "idle_seconds": self.idle_timeout,
            "level": panel_audio.playback_level if phase == "speaking" else
            getattr(self, "_panel_level", 0.0)
            if phase == "listening" and age < 0.35 else 0.0,
        }

    def status_snapshot(self) -> dict:
        last_frame = self._last_audio_frame_at
        frame_age = None if last_frame is None else time.monotonic() - last_frame
        return {
            "assistant": self.current_cfg["id"],
            "engine": _ENGINE,
            "codex_mcp_allowlist": (
                _load_codex_mcp_allowlist()
            ),
            "final_asr_provider": self._final_asr_provider,
            "brain_readiness": (
                self.openclaw.readiness_snapshot()
                if callable(getattr(self.openclaw, "readiness_snapshot", None))
                else {"state": "unknown", "reason": None}
            ),
            "final_asr_ready": bool(
                self._doubao_asr_client
                if self._final_asr_provider == "doubao"
                else self.final_asr_recognizer
            ),
            "awake": bool(self.is_awake),
            "processing": bool(self._is_processing),
            "codex_busy": bool(self._is_openclaw_busy),
            "reply_phase": (
                getattr(self, "_reply_phase", None) if self._is_processing else None
            ),
            "turn_id": self._turn_id,
            "audio_frame_age_ms": (
                round(frame_age * 1000) if frame_age is not None else None
            ),
            "audio_capture_healthy": bool(
                not _dnd_mode and frame_age is not None and frame_age < 2.0
            ),
            "audio_frames_received": self._audio_frames_received,
            "audio_queue_depth": self.audio_queue.qsize(),
            "speech_active": is_tts_playing(),
        }

    def _finish_voice_turn(self) -> None:
        """Return to wake-word gating after one turn unless explicitly enabled."""
        if self._continuous_follow_up_enabled() or not self.is_awake:
            return
        self.is_awake = False
        self.continuous_mode = False
        self._clear_voice_authorization()
        self.visual.clear_texts()
        self.visual.hide_effects()
        self._keyword_stream_reset_event.set()
        self._complete_turn("completed")
        print("[对话] 已回到单轮唤醒模式；下一条指令需要再次唤醒")

    def _handle_local_computer_action(
        self,
        text: str,
        command_context: Optional[CommandAuthorizationContext],
    ) -> bool:
        """Handle exact allowlisted mutations only after a physical HUD click."""
        router = self.computer_actions if command_context else copy.copy(self.computer_actions)
        proposal = router.propose(text)
        if proposal is None:
            return False
        chinese_reply = wants_chinese_reply(text)
        if command_context is None:
            message = (
                "本次完整指令没有通过声纹授权，操作未执行。"
                if chinese_reply
                else "I couldn't verify this command's speaker, so no action was taken."
            )
            self.events.log(
                "action.authorization_rejected",
                turn_id=self._turn_id,
                action_id=proposal.action_id,
                reason="missing_command_context",
            )
            self.visual.show_ai_text(message)
            text_to_speech_play(message)
            return True

        cancel_event = self._activate_action_context(command_context)
        approved: Optional[bool] = None
        authorization = None
        prepared = None
        plan = None
        verified_command = None
        acknowledged_at = None

        self.visual.reset_speaking_scale()
        self._is_processing = True
        try:
            if not self._action_context_is_current(command_context):
                raise ActionPreparationError(
                    "stale_action_context", "本次操作授权已失效。"
                )
            verified_command = VerifiedCommand(
                text=text,
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                principal_id=command_context.principal_id,
                action_epoch=command_context.action_epoch,
                issued_at=time.monotonic(),
            )
            self.events.log(
                "action.command.verified",
                task_id=verified_command.task_id,
                turn_id=verified_command.turn_id,
                principal=verified_command.principal_id,
                command_digest=verified_command.digest(),
                text=verified_command.text,
            )
            authorization = self.computer_actions.authorize_action(
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                principal_id=command_context.principal_id,
            )
            prepared = self.computer_actions.prepare(
                proposal, authorization=authorization
            )
            proposal = prepared.proposal
            plan = ActionPlan.from_command(
                verified_command,
                lane=PlanLane.FAST,
                steps=(prepared.tool_call,),
                summary=proposal.detail,
            )
            policy = self.computer_actions.action_kernel.preview(
                plan.steps[0]
            )
            self.events.log(
                "action.plan.created",
                task_id=plan.task_id,
                turn_id=plan.turn_id,
                plan_id=plan.plan_id,
                plan_digest=plan.digest(),
                command_digest=plan.command_digest,
                lane=plan.lane.value,
                tools=[step.name for step in plan.steps],
                policy_allowed=policy.allowed,
                policy_reason=policy.reason,
                requires_confirmation=policy.requires_confirmation,
            )
            self.events.log(
                "action.proposed",
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                principal=command_context.principal_id,
                text=text,
                action_id=proposal.action_id,
                detail=proposal.detail,
                requires_confirmation=prepared.requires_confirmation,
            )
            approval_deadline = min(
                authorization.expires_at, time.monotonic() + 30.0
            )
            approval_timeout = max(
                0.1, approval_deadline - time.monotonic()
            )
            if prepared.requires_confirmation:
                self.visual.show_ai_text(
                    f"等待确认：{proposal.detail}"
                    if chinese_reply
                    else "Awaiting your confirmation."
                )
                acknowledged_at = time.monotonic()
                request_confirmation = getattr(self.visual, "request_confirmation", None)
                approved = (
                    request_confirmation(
                        proposal.title,
                        proposal.detail,
                        timeout=approval_timeout,
                    )
                    if callable(request_confirmation)
                    else None
                )
            else:
                # Opening an exact allowlisted app or public URL is reversible
                # and contains no user-controlled shell/path data. Execute it
                # immediately after wake-word speaker verification.
                self.visual.show_ai_text(
                    f"正在执行：{proposal.detail}"
                    if chinese_reply
                    else "Executing now."
                )
                acknowledged_at = time.monotonic()
                approved = True
            if approved is True and not self._action_context_is_current(
                command_context, deadline=approval_deadline
            ):
                approved = None
                cancel_event.set()
            if approved is True:
                confirmation = (
                    self.computer_actions.issue_confirmation(
                        prepared, authorization=authorization
                    )
                    if prepared.requires_confirmation
                    else None
                )
                plan_result = self.computer_actions.execute_plan(
                    plan,
                    command=verified_command,
                    authorization=authorization,
                    confirmations=(
                        {0: confirmation} if confirmation is not None else None
                    ),
                    cancel_event=cancel_event,
                )
                succeeded = plan_result.success
                raw_message = plan_result.message
                self._log_fast_action_latency(
                    context=command_context,
                    command=verified_command,
                    plan=plan,
                    acknowledged_at=acknowledged_at,
                    action_id=proposal.action_id,
                    requires_confirmation=prepared.requires_confirmation,
                )
                if chinese_reply:
                    message = raw_message
                elif succeeded:
                    message = runtime_profile().address("Done, sir.")
                elif "Exactly one note" in raw_message or "选中一条笔记" in raw_message:
                    message = "Please select exactly one note in Notes, then try again."
                elif (
                    self.computer_actions.last_execution_result is not None
                    and self.computer_actions.last_execution_result.error
                    == "js_automation_disabled"
                ):
                    message = (
                        "Please enable Chrome's Allow JavaScript from Apple Events setting, then try again."
                    )
                else:
                    message = "I couldn't complete that action."
            elif approved is False:
                succeeded = False
                message = "操作已取消。" if chinese_reply else "The action was cancelled."
            else:
                succeeded = False
                message = (
                    "确认已超时或授权状态已变化，操作未执行。"
                    if chinese_reply
                    else "The confirmation expired or its authorization changed, so no action was taken."
                )
            self.events.log(
                "action.completed",
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                action_id=proposal.action_id,
                plan_id=plan.plan_id if plan is not None else None,
                lane=plan.lane.value if plan is not None else None,
                approved=approved,
                ok=succeeded,
                message=message,
                duration_ms=(
                    self.computer_actions.last_plan_result.duration_ms
                    if self.computer_actions.last_plan_result is not None
                    else None
                ),
                verified=(
                    self.computer_actions.last_execution_result.verified
                    if self.computer_actions.last_execution_result is not None
                    else None
                ),
                tool=(
                    prepared.tool_call.name if prepared is not None else None
                ),
            )
            self.visual.show_ai_text(message)
            # These two visible actions support immediate voice follow-ups.
            if not succeeded or proposal.action_id not in {"open:Google Chrome", "browser:back"}:
                text_to_speech_play(message)
            return True
        except ContractValidationError as exc:
            message = (
                "识别结果未通过本地操作合同校验，操作未执行。"
                if chinese_reply
                else "The command failed local action-contract validation, so no action was taken."
            )
            self.events.log(
                "action.contract_rejected",
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                action_id=proposal.action_id,
                error=str(exc),
            )
            self.visual.show_ai_text(message)
            text_to_speech_play(message)
            return True
        except ActionPreparationError as exc:
            succeeded = False
            message = str(exc) if chinese_reply else (
                "That action is not safely available yet."
                if exc.code == "target_binding_not_implemented"
                else "I couldn't bind this action to a verified target."
            )
            self.events.log(
                "action.preparation_rejected",
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                action_id=proposal.action_id,
                error=exc.code,
            )
            self.visual.show_ai_text(message)
            text_to_speech_play(message)
            return True
        except ValueError:
            message = (
                "本次操作授权已过期，操作未执行。"
                if chinese_reply
                else "This action authorization expired, so no action was taken."
            )
            self.events.log(
                "action.authorization_expired",
                task_id=command_context.task_id,
                turn_id=command_context.turn_id,
                action_id=proposal.action_id,
            )
            self.visual.show_ai_text(message)
            text_to_speech_play(message)
            return True
        finally:
            self._invalidate_action_authorization(
                "action_finished", task_id=command_context.task_id
            )
            # Reply ownership, not an action worker, controls conversation cleanup.

    def run(self):
        """运行语音助手"""
        try:
            self._process_audio()
        except KeyboardInterrupt:
            print("\n收到中断信号，正在退出...")
            self.stop_event.set()
        finally:
            self.stop()

    def stop(self):
        """停止语音助手"""
        self._invalidate_action_authorization("runtime_stopping")
        self.events.log("runtime.stopping", turn_id=self._turn_id)
        self._complete_turn("runtime_stopped")
        self.stop_event.set()
        close_brain = getattr(self.openclaw, "close", None)
        if callable(close_brain):
            close_brain()
        print("语音助手已关闭。")

    def shutdown_runtime(self):
        """Stop the complete local runtime instead of merely returning to standby."""
        self._interrupt_openclaw_silent()
        stop_tts()
        self.is_awake = False
        self.continuous_mode = False
        self._clear_voice_authorization()
        self.visual.clear_texts()
        self.visual.hide_effects()
        self._invalidate_action_authorization("runtime_shutdown_requested")
        self._complete_turn("runtime_shutdown_requested")
        self.stop_event.set()

    def exit_standby(self, instant: bool = False):
        """执行退下操作：从连续对话模式回到待机模式"""
        # 已经处于待机状态，跳过重复退出（防止 TTS 回声反复触发）
        if not self.is_awake and not self.continuous_mode:
            print("[exit_standby] 已在待机状态，跳过")
            return
        print("\n[收到退下信号]")
        # 使用静默中断，避免重复发送 /stop 命令
        self._interrupt_openclaw_silent()
        # self._clear_openclaw_context()
        if hasattr(self, "_waiting_active"):
            self._waiting_active.clear()
        self.jarvis.on_exit()
        # Revoke first, speak afterwards: a failure while playing the farewell
        # must not leave the turn or its authorization alive.
        self._reset_to_standby("standby")
        play_prebuilt_voice("exit", _random_exit_line())
        while is_tts_playing():
            time.sleep(0.05)
        self._clear_queue()
        # 通知主循环重置 keyword_stream 和 audio_stream
        self._keyword_stream_reset_event.set()
        # 清除停止标志，确保不影响后续唤醒
        self._stop_openclaw_request = threading.Event()
        print("\n已退出监听，等待唤醒词...")

    def _restart_assistant(self):
        """重启语音助手：执行 start.sh 或 start.bat 脚本"""
        # 幂等保护：回声 / 重复识别可能在极短时间内再次触发重启，
        # 避免拉起多个 start.sh 导致出现多个助手进程
        if getattr(self, "_restarting", False):
            print("[重启] 已在重启流程中，忽略重复的重启指令")
            return
        self._restarting = True

        print("\n[重启] 检测到重启指令，正在重启语音助手...")

        self._interrupt_openclaw_silent()
        self.is_awake = False
        self.continuous_mode = False
        self._clear_voice_authorization()
        self._clear_queue()
        self.stop_event.set()

        import subprocess
        import platform
        import os
        from pathlib import Path

        project_dir = Path(__file__).parent.parent
        is_windows = platform.system() == "Windows"

        if is_windows:
            script_path = project_dir / "scripts" / "start.bat"
        else:
            script_path = project_dir / "scripts" / "start.sh"

        if not script_path.exists():
            print(f"[重启] 错误: 找不到启动脚本 {script_path}")
            return

        print(f"[重启] 执行脚本: {script_path}")

        try:
            if is_windows:
                subprocess.Popen(
                    ["cmd", "/c", "start", "/b", str(script_path)],
                    cwd=str(project_dir),
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.DETACHED_PROCESS,
                )
            else:
                subprocess.Popen(
                    ["bash", str(script_path)],
                    cwd=str(project_dir),
                    start_new_session=True,
                )
            print("[重启] 重启进程已启动，当前实例退出。")
            time.sleep(0.3)
            os._exit(0)
        except Exception as e:
            print(f"[重启] 执行重启脚本失败: {e}")


def assert_file_exists(filename):
    """检查文件是否存在"""
    filename = os.path.expanduser(filename)
    assert Path(filename).is_file(), (
        f"{filename} 不存在！\n"
        "请参考 https://k2-fsa.github.io/sherpa/onnx/pretrained_models/index.html 下载模型"
    )


def get_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        description="语音助手 - 基于 sherpa-onnx 的语音唤醒 + 识别",
    )

    # 关键词检测模型参数（sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20，中英双语）
    parser.add_argument(
        "--kws-tokens",
        type=str,
        default="models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/tokens.txt",
    )
    parser.add_argument(
        "--kws-encoder",
        type=str,
        default="models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/encoder-epoch-13-avg-2-chunk-16-left-64.onnx",
    )
    parser.add_argument(
        "--kws-decoder",
        type=str,
        default="models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/decoder-epoch-13-avg-2-chunk-16-left-64.onnx",
    )
    parser.add_argument(
        "--kws-joiner",
        type=str,
        default="models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/joiner-epoch-13-avg-2-chunk-16-left-64.onnx",
    )
    parser.add_argument(
        "--keywords-file",
        type=str,
        default=os.path.join(_PROJECT_DIR, "keywords", "jarvis.txt"),
    )
    parser.add_argument("--keywords-score", type=float, default=0.15)
    parser.add_argument("--keywords-threshold", type=float, default=0.10)

    # 语音识别模型参数
    parser.add_argument(
        "--asr-tokens",
        type=str,
        default="models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/tokens.txt",
    )
    parser.add_argument(
        "--asr-encoder",
        type=str,
        default="models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/encoder-epoch-99-avg-1.onnx",
    )
    parser.add_argument(
        "--asr-decoder",
        type=str,
        default="models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/decoder-epoch-99-avg-1.onnx",
    )
    parser.add_argument(
        "--asr-joiner",
        type=str,
        default="models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/joiner-epoch-99-avg-1.onnx",
    )

    # SenseVoice 模型参数（离线识别）
    _project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _sense_voice_model_dir = os.path.join(
        _project_dir,
        "models",
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17",
    )
    parser.add_argument(
        "--sense-voice-model",
        type=str,
        default=os.path.join(_sense_voice_model_dir, "model.int8.onnx"),
    )
    parser.add_argument(
        "--sense-voice-tokens",
        type=str,
        default=os.path.join(_sense_voice_model_dir, "tokens.txt"),
    )
    parser.add_argument(
        "--sense-voice-use-itn",
        type=int,
        default=1,
        help="是否启用反向文本规范化（标点符号）",
    )
    parser.add_argument(
        "--sense-voice-language",
        type=str,
        default="auto",
        help="语言：auto, zh, en, ko, ja, yue",
    )

    # Qwen3-ASR 模型参数（离线识别）
    _qwen3_model_dir = os.path.join(
        _project_dir, "models", "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
    )
    parser.add_argument(
        "--qwen3-conv-frontend",
        type=str,
        default=os.path.join(_qwen3_model_dir, "conv_frontend.onnx"),
    )
    parser.add_argument(
        "--qwen3-encoder",
        type=str,
        default=os.path.join(_qwen3_model_dir, "encoder.int8.onnx"),
    )
    parser.add_argument(
        "--qwen3-decoder",
        type=str,
        default=os.path.join(_qwen3_model_dir, "decoder.int8.onnx"),
    )
    parser.add_argument(
        "--qwen3-tokenizer",
        type=str,
        default=os.path.join(_qwen3_model_dir, "tokenizer"),
    )
    parser.add_argument(
        "--vad-model",
        type=str,
        default=os.path.join(_project_dir, "models", "silero_vad.onnx"),
    )

    parser.add_argument(
        "--hotwords-file", type=str, default=os.path.join(_project_dir, "hotwords.txt")
    )
    parser.add_argument("--hotwords-score", type=float, default=1.5)

    parser.add_argument("--provider", type=str, default=_detect_best_provider())

    return parser.parse_args()


def _watch_host(assistant, owner):
    """Release capture even if the menu bar process exits without a tray action."""
    while not assistant.stop_event.wait(0.5):
        if os.getppid() != owner:
            assistant.stop_event.set()
            assistant.shutdown_runtime()
            return


def main():
    # Bind before loading any model. Never signal a process from a stale PID file.
    server = HTTPServer(("127.0.0.1", API_PORT), _ExitAPIHandler)
    global _assistant_instance
    threading.Thread(target=server.serve_forever, daemon=True).start()

    setup_logging(_PROJECT_DIR)

    args = get_args()

    # 加载所有 assistant 配置
    default_cfg, all_assistants = _load_all_assistant_configs()
    print(f"[配置] 激活 assistant: {default_cfg['name']} ({default_cfg['id']})")

    # 构建 keyword_to_assistant_id 映射（从所有 assistant 配置中读取）
    keyword_mapping = {}
    for assistant in all_assistants:
        assistant_id = assistant["id"]
        keywords_file = assistant.get("keywords_file")
        if keywords_file:
            full_path = os.path.join(_PROJECT_DIR, keywords_file)
            if os.path.exists(full_path):
                with open(full_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        if "@" in line:
                            keyword_text = line.split("@")[-1].strip()
                            keyword_mapping[keyword_text] = assistant_id
                print(f"[配置] 加载 {assistant['name']} ({assistant_id}) 的唤醒词映射")

    print(f"[配置] 使用唤醒词文件: {args.keywords_file}")
    print(f"[配置] 唤醒词映射: {keyword_mapping}")

    for f in [
        args.kws_tokens,
        args.kws_encoder,
        args.kws_decoder,
        args.kws_joiner,
        args.keywords_file,
        args.asr_tokens,
        args.asr_encoder,
        args.asr_decoder,
        args.asr_joiner,
    ]:
        assert_file_exists(f)

    assistant = VoiceAssistant(args, default_cfg, all_assistants, keyword_mapping)
    _assistant_instance = assistant
    owner = os.environ.get("JARVIS_PARENT_PID")
    if owner and owner.isdecimal():
        threading.Thread(target=_watch_host, args=(assistant, int(owner)), daemon=True).start()


    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    try:
        assistant.run()
    finally:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n程序被用户中断")
    except Exception as e:
        print(f"发生错误: {e}")
