"""Community diagnostics accept only known event names and numeric timings."""
import json
import math
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

_EVENTS = frozenset("""
turn.started turn.completed turn.authorization_rejected speaker.accepted
speaker.rejected speaker.deferred asr.final asr.retry_requested action.completed
action.latency action.latency.unavailable tts.segment.queued tts.segment.synthesized
tts.segment.played tts.segment.skipped voice.capture.completed voice.asr.completed
voice.action.latency codex.request.started codex.request.completed
""".split())
_TIMINGS = frozenset("""
utterance_to_asr_start_ms final_asr_ms asr_to_plan_ms plan_to_ack_ms
ack_to_execute_ms execute_to_verify_ms utterance_to_ack_ms total_ms
endpoint_wait_estimate_ms endpoint_to_speaker_completed_ms speech_to_execution_estimate_ms
""".split())


class EventLogger:
    def __init__(self, project_dir):
        self.directory = Path(project_dir) / "logs" / "events"
        self.lock = threading.Lock()

    def log(self, event, *, turn_id=None, **fields):
        if type(event) is not str or event not in _EVENTS:
            return
        now = datetime.now(timezone.utc)
        record = dict(event=event, timestamp=now.isoformat(), pid=os.getpid())
        if type(turn_id) is str and re.fullmatch("[0-9a-f]{12}", turn_id):
            record["turn_id"] = turn_id
        if type(fields.get("ok")) is bool:
            record["ok"] = fields["ok"]
        for key in _TIMINGS:
            value = fields.get(key)
            if type(value) in (int, float) and 0 <= value <= 3600000 and math.isfinite(value):
                record[key] = value
        try:
            with self.lock:
                self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = self.directory / "events.jsonl"
                if path.exists() and path.stat().st_size >= 1024 * 1024:
                    path.replace(self.directory / "previous.jsonl")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record) + "\n")
        except OSError:
            pass


def get_event_logger(project_dir):
    return EventLogger(project_dir)
