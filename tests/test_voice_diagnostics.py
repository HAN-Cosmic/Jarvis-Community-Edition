"""Diagnostics must not leak text or claim unavailable measurements."""

import importlib.util
import json
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "voice_diagnostics", Path(__file__).parents[1] / "scripts/voice_diagnostics.py"
)
diagnostics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostics)


def test_empty_log_keeps_missing_values_unknown():
    report = diagnostics.summarize([])
    assert report["latencies"]["asr.final.duration_ms"]["p95_ms"] is None


def test_transcripts_and_unknown_fields_never_exported():
    report = diagnostics.summarize([
        json.dumps({"event": "asr.final", "selected": "private transcript",
                    "error": "private credential", "duration_ms": 500}),
        json.dumps({"event": "private event name", "duration_ms": 5}),
    ])
    assert "private" not in json.dumps(report)
    assert report["latencies"]["asr.final.duration_ms"]["n"] == 1


def test_malformed_and_nonfinite_data_do_not_become_measurements():
    report = diagnostics.summarize([
        "{", "[]", '{"event": []}',
        '{"event":"asr.final","duration_ms":NaN}',
        '{"event":"asr.final","duration_ms":true}',
        '{"event":"asr.final","duration_ms":-1}',
    ])
    assert report["malformed_lines"] == 2
    assert report["invalid_metrics"] == 3
    assert report["latencies"]["asr.final.duration_ms"]["n"] == 0


def test_only_explicit_verified_success_counts():
    rows = [{"ok": True}, {"ok": True, "verified": True},
            {"ok": False, "verified": True}, {"ok": "true", "verified": True}]
    report = diagnostics.summarize(
        json.dumps({"event": "action.completed", **row}) for row in rows
    )
    assert report["verified_action_events"] == 1


def test_percentiles_preserve_tail_latency():
    result = diagnostics.stats(list(range(1, 21)))
    assert result == {"n": 20, "median_ms": 10.5, "p95_ms": 19}


def test_human_confirmation_and_unavailable_estimates_are_excluded():
    rows = [
        {"timing_available": True, "requires_confirmation": False, "speech_to_execution_estimate_ms": 1500},
        {"timing_available": True, "requires_confirmation": True, "speech_to_execution_estimate_ms": 15000},
        {"timing_available": False, "requires_confirmation": False, "speech_to_execution_estimate_ms": 0},
    ]
    report = diagnostics.summarize(
        json.dumps({"event": "voice.action.latency", **row}) for row in rows
    )
    assert report["latencies"]["voice.action.latency.speech_to_execution_estimate_ms"] == {
        "n": 1, "median_ms": 1500.0, "p95_ms": 1500,
    }
