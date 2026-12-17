import socket
import threading
import time
import logging
import base64
import json
import uuid

from assistants.visual import AssistantVisual

logger = logging.getLogger(__name__)


class JarvisVisual(AssistantVisual):
    """贾维斯特效 — 通过 TCP 控制 Flutter overlay（JARVIS 风格环形动画 + 终端）"""

    def __init__(self, host="127.0.0.1", port=18889):
        self.host = host
        self.port = port
        self.socket = None
        self.lock = threading.Lock()
        self.connected = False
        self._connect_thread = None
        self._running = True
        self._approval_lock = threading.Lock()
        self._approvals = {}
        # 特效调试模式：true 时召唤出来的特效不再被隐藏/清空（便于调样式）
        self.debug_mode = False

    def set_debug_mode(self, enabled: bool):
        self.debug_mode = bool(enabled)
        if self.debug_mode:
            logger.info("Overlay 调试模式开启：特效召唤后不再隐藏/清空")

    def _connect(self):
        while self._running:
            try:
                self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.socket.settimeout(1.0)
                self.socket.connect((self.host, self.port))
                self.connected = True
                logger.info(f"Connected to JARVIS overlay at {self.host}:{self.port}")

                receive_buffer = ""
                while self._running and self.connected:
                    try:
                        data = self.socket.recv(4096)
                        if not data:
                            break
                        receive_buffer += data.decode("utf-8", errors="replace")
                        while "\n" in receive_buffer:
                            line, receive_buffer = receive_buffer.split("\n", 1)
                            self._handle_response(line.strip())
                    except socket.timeout:
                        continue
                    except Exception:
                        break

            except Exception as e:
                if self._running:
                    logger.debug(f"Overlay connection attempt: {e}")

            self.connected = False
            self._release_pending_approvals()
            if self._running:
                time.sleep(1.0)

    def start(self):
        if self._connect_thread is None or not self._connect_thread.is_alive():
            self._running = True
            self._connect_thread = threading.Thread(target=self._connect, daemon=True)
            self._connect_thread.start()

    def stop(self):
        self._running = False
        if self.socket:
            try:
                self.socket.close()
            except:
                pass
        self.connected = False

    def send(self, message: str):
        if not self.connected or not self.socket:
            print(f"[JARVIS_VISUAL] Not connected, cannot send: {message}")
            return False
        try:
            clean_msg = message.strip()
            data = (clean_msg + "\n").encode("utf-8")
            print(f"[JARVIS_VISUAL] Sending: {data!r} (message='{clean_msg}')")
            with self.lock:
                self.socket.sendall(data)
            return True
        except Exception as e:
            print(f"[JARVIS_VISUAL] Send error: {e}")
            self.connected = False
            return False

    def _handle_response(self, message: str):
        if not message.startswith("approval_response:"):
            return
        parts = message.split(":", 2)
        if len(parts) != 3 or parts[2] not in {"approve", "reject"}:
            return
        with self._approval_lock:
            # The first valid response atomically consumes the pending request.
            # Replays or a later opposite decision therefore have no effect.
            pending = self._approvals.pop(parts[1], None)
            if pending is not None:
                pending["result"] = parts[2] == "approve"
                pending["event"].set()

    def _release_pending_approvals(self):
        with self._approval_lock:
            pending_items = tuple(self._approvals.items())
            self._approvals.clear()
        for _approval_id, pending in pending_items:
            pending["event"].set()

    def cancel_pending_confirmations(self):
        """Invalidate every HUD decision and wake all Python waiters."""
        with self._approval_lock:
            pending_items = tuple(self._approvals.items())
            self._approvals.clear()
        for approval_id, pending in pending_items:
            pending["event"].set()
            self.send(f"approval_cancel:{approval_id}")

    def request_confirmation(self, title: str, detail: str, timeout: float = 30.0):
        """Request a physical HUD click; None means unavailable/timeout."""
        if not self.connected:
            return None
        approval_id = uuid.uuid4().hex
        pending = {"event": threading.Event(), "result": None}
        with self._approval_lock:
            self._approvals[approval_id] = pending
        payload = json.dumps(
            {"id": approval_id, "title": title, "detail": detail},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        try:
            if not self.send(f"approval:{encoded}"):
                return None
            pending["event"].wait(timeout=max(0.1, timeout))
            return pending["result"]
        finally:
            with self._approval_lock:
                removed = self._approvals.pop(approval_id, None)
            if removed is pending and pending["result"] is None:
                self.send(f"approval_cancel:{approval_id}")

    def show_wake_effect(self):
        """唤醒特效 — 先切换 agent，再唤醒"""
        # 先发送 agent 切换命令
        self.send("agent:jarvis")
        # 然后发送唤醒
        self.send("wake")

    def hide_effects(self):
        if self.debug_mode:
            return  # 调试模式：召唤后保持显示，不隐藏
        self.send("hide")

    def clear_texts(self):
        if self.debug_mode:
            return  # 调试模式：保留文本，便于调终端框样式
        self.send("user:")
        self.send("ai:")

    def show_user_text(self, text: str):
        clean_text = text.strip().replace("\n", " ")
        self.send(f"user:{clean_text}")

    def show_ai_text(self, text: str):
        clean_text = text.strip().replace("\n", " ")
        self.send(f"ai:{clean_text}")

    def reset_speaking_scale(self):
        """用户讲完话，恢复特效大小"""
        self.send("reset_scale")

    def send_audio_level(self, level: float):
        """推送音频电平 (0.0~1.0) 给 Flutter overlay"""
        level = max(0.0, min(1.0, level))
        self.send(f"audio_level:{level:.3f}")
