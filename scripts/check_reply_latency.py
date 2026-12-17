"""Summarize the last 20 dialogue attempts without displaying conversation text."""
from collections import deque
import json
from pathlib import Path
from statistics import median


def recent_attempts(folder):
    attempts = deque(maxlen=20)
    for path in sorted(folder.glob("events_*.jsonl"), reverse=True):
        with path.open(encoding="utf-8") as source:
            day = deque(maxlen=20)
            for line in source:
                if '"reply.timing"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("event") != "reply.timing" or entry.get("route") not in ("local", "cloud"):
                    continue
                ms = entry.get("vad_to_device_estimate_ms")
                day.append((entry["route"], ms if type(ms) is int and ms >= 0 else None))
        for attempt in reversed(day):
            attempts.append(attempt)
            if len(attempts) == 20:
                return attempts
    return attempts


if __name__ == "__main__":
    attempts = recent_attempts(Path(__file__).resolve().parents[1] / "logs/events")
    print("VAD to device submission estimates only. No acoustic verification.")
    for route in ("local", "cloud", "all"):
        selected = [ms for key, ms in attempts if route in ("all", key)]
        valid = [ms for ms in selected if ms is not None]
        print(route, "attempts", len(selected), "missing", len(selected) - len(valid),
              "within_2s", sum(ms <= 2000 for ms in valid),
              "median_ms", median(valid) if valid else "n/a")
