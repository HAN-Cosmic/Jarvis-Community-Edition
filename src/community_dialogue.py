"""Single-turn HTTPS adapters. No tools, custom endpoints, redirects or retries."""
from http.client import HTTPSConnection
import json
import threading

from community_profile import credential
from reply_language import reply_language_instruction

_HOSTS = {"claude": "api.anthropic.com", "deepseek": "api.deepseek.com"}
_LIMIT = 131072


def request_parts(provider, text, key):
    if not isinstance(text, str) or not text.strip() or len(text) > 8000:
        raise ValueError("Invalid question")
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("Invalid credential")
    instruction = (
        "You are Jarvis, a voice assistant. Answer in one or two short spoken sentences. "
        "You cannot access tools or operate the computer. Never claim an action succeeded. "
        "Do not use titles or personal names to address the listener. "
        + reply_language_instruction(text)
    )
    headers = {"Content-Type": "application/json"}
    messages = [{"role": "user", "content": text}]
    if provider == "claude":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        return "/v1/messages", headers, dict(model="claude-haiku-5-5", max_tokens=384,
                                             system=instruction, messages=messages)
    if provider != "deepseek":
        raise ValueError("Unsupported provider")
    headers["Authorization"] = "Bearer " + key
    messages.insert(0, {"role": "system", "content": instruction})
    return "/chat/completions", headers, dict(model="deepseek-flash", max_tokens=384,
                                              thinking={"type": "disabled"}, messages=messages)


def response_text(provider, data):
    if provider == "claude":
        if data["role"] != "assistant" or data["stop_reason"] != "end_turn" or not data["content"]:
            raise ValueError("Incomplete response")
        if any(item["type"] != "text" for item in data["content"]):
            raise ValueError("Unsupported response")
        result = " ".join(item["text"] for item in data["content"])
    elif provider == "deepseek":
        choice, = data["choices"]
        message = choice["message"]
        if (choice["finish_reason"] != "stop" or message.get("tool_calls") is not None
                or message.get("function_call") is not None or message.get("role") != "assistant"):
            raise ValueError("Unsupported response")
        result = message["content"]
    else:
        raise ValueError("Unsupported provider")
    if not isinstance(result, str) or not result.strip() or len(result) > 3000:
        raise ValueError("Invalid response")
    return " ".join(result.split())


class TextDialogue:
    def __init__(self, provider):
        self.provider = provider
        self.host = _HOSTS[provider]
        self.key = credential(provider)
        self.cancelled = threading.Event()
        self.connection = None
        self.state = "unknown"

    def precheck_async(self):
        def check():
            try:
                self.state = "configured" if self.key.exists() else "unavailable"
            except Exception:
                self.state = "unavailable"
        threading.Thread(target=check, daemon=True).start()

    def readiness_snapshot(self):
        return {"state": self.state, "reason": None}

    def cancel_current_request(self):
        self.cancelled.set()
        conn = self.connection
        if conn is not None:
            conn.close()
        return True

    close = send_clear_command = cancel_current_request

    def send_and_wait_stream(self, text, *, on_chunk=None, on_start=None, on_end=None):
        self.cancelled.clear()
        if on_start:
            on_start()
        conn = HTTPSConnection(self.host, timeout=14)
        self.connection = conn
        try:
            path, headers, body = request_parts(self.provider, text, self.key.read())
            if self.cancelled.is_set():
                return ""
            conn.request("POST", path, json.dumps(body).encode(), headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ValueError("Service unavailable")
                expected = response.length
                raw = response.read(_LIMIT + 1)
                if len(raw) > _LIMIT or (expected is not None and len(raw) != expected):
                    raise ValueError("Invalid response size")
                reply = response_text(self.provider, json.loads(raw))
        except Exception:
            if self.cancelled.is_set():
                return ""
            self.state = "unavailable"
            raise RuntimeError("Cloud reply unavailable") from None
        finally:
            self.connection = None
            conn.close()
            if on_end:
                on_end()
        if self.cancelled.is_set():
            return ""
        self.state = "ready"
        if on_chunk:
            on_chunk(reply)
        return reply
