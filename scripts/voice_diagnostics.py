#!/usr/bin/env python3
"""Read existing event logs without importing the runtime or exporting transcripts."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path


EVENTS = {
    "turn.started", "turn.completed", "turn.authorization_rejected",
    "speaker.accepted", "speaker.rejected", "speaker.deferred",
    "asr.final", "asr.retry_requested", "action.completed",
    "action.latency", "action.latency.unavailable",
    "tts.segment.queued", "tts.segment.synthesized", "tts.segment.played",
    "tts.segment.skipped",
    "voice.capture.completed", "voice.asr.completed", "voice.action.latency",
}
LATENCIES = (
    "utterance_to_asr_start_ms", "final_asr_ms", "asr_to_plan_ms",
    "plan_to_ack_ms", "ack_to_execute_ms", "execute_to_verify_ms",
    "utterance_to_ack_ms", "total_ms",
)
VOICE_FIELDS = {
    "voice.capture.completed": ("endpoint_wait_estimate_ms", "endpoint_to_speaker_completed_ms"),
    "voice.action.latency": ("speech_to_execution_estimate_ms",),
}


def numeric(value):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and value >= 0
    )


def stats(values):
    if not values:
        return {"n": 0, "median_ms": None, "p95_ms": None}
    ordered = sorted(values)
    n = len(ordered)
    median = (ordered[(n - 1) // 2] + ordered[n // 2]) / 2
    return {
        "n": n,
        "median_ms": round(median, 1),
        "p95_ms": ordered[math.ceil(n * 0.95) - 1],
    }


def summarize(lines):
    counts = Counter()
    timings = defaultdict(list)
    malformed = 0
    invalid_metrics = 0
    verified = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, TypeError):
            malformed += 1
            continue
        if not isinstance(row, dict):
            malformed += 1
            continue
        event = row.get("event")
        if not isinstance(event, str) or event not in EVENTS:
            continue
        counts[event] += 1
        if event == "action.completed" and row.get("ok") is True and row.get("verified") is True:
            verified += 1
        fields = LATENCIES if event == "action.latency" else ()
        if event in ("asr.final", "voice.asr.completed"):
            fields = ("duration_ms",)
        if event in VOICE_FIELDS and row.get("timing_available") is True:
            # Human approval time must not enter the automatic execution distribution.
            if event != "voice.action.latency" or row.get("requires_confirmation") is False:
                fields = VOICE_FIELDS[event]
        for field in fields:
            value = row.get(field)
            if numeric(value):
                timings[f"{event}.{field}"].append(value)
            elif field in row:
                invalid_metrics += 1
    return {
        "schema_version": 1,
        "event_counts": dict(sorted(counts.items())),
        "malformed_lines": malformed,
        "invalid_metrics": invalid_metrics,
        "verified_action_events": verified,
        "latencies": {
            key: stats(timings[key])
            for key in ("asr.final.duration_ms", "voice.asr.completed.duration_ms", *(f"action.latency.{f}" for f in LATENCIES),
                        *(f"{event}.{field}" for event, fields in VOICE_FIELDS.items() for field in fields))
        },
        "limitations": [
            "历史事件统计，不代表固定语料通过率，也不代表当前运行状态。",
            "action.latency 从程序判定句末开始；不包含用户说完到判停的等待。",
            "新 voice 指标从最后 VAD 阳性块的处理时刻估算，含 VAD 拖尾/排队误差；不是人耳末字时间。",
            "execution 是计划派发边界，不是应用已产生可见动作；需真人核对。",
            "旧声纹事件无关联 ID；新命令事件用 capture_id 区分同一会话中的不同采集。",
            "没有人工参考文本，无法推断识别准确率或漏字。",
            "播放事件不能证明人耳听到的内容完整；仍需真人验收。",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, help="one explicit JSONL event file")
    args = parser.parse_args()
    with args.events.open(encoding="utf-8") as source:
        report = summarize(source)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
