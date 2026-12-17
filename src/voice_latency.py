"""Optional diagnostic estimates; never participate in authorization decisions."""

import math


def estimated_voice_latency(last_vad_positive_at, endpoint_at, speaker_completed_at,
                            execution_started_at=None):
    values = [last_vad_positive_at, endpoint_at, speaker_completed_at]
    if execution_started_at is not None:
        values.append(execution_started_at)
    if any(type(v) not in (float, int) or not math.isfinite(v) or v < 0 for v in values):
        return {"timing_available": False, "reason": "missing_or_invalid_boundary"}
    if any(b < a for a, b in zip(values, values[1:])):
        return {"timing_available": False, "reason": "out_of_order_boundary"}
    result = {
        "timing_available": True,
        "timing_source": "vad_positive_processing_time_estimate",
        "endpoint_wait_estimate_ms": round((endpoint_at - last_vad_positive_at) * 1000),
        "endpoint_to_speaker_completed_ms": round((speaker_completed_at - endpoint_at) * 1000),
    }
    if execution_started_at is not None:
        result["speech_to_execution_estimate_ms"] = round(
            (execution_started_at - last_vad_positive_at) * 1000
        )
    return result


def reply_timing(last_voice, dispatched, submitted):
    """Device submission is a proxy only. Never substitute a cue or timeout."""
    def valid(value):
        return type(value) in (float, int) and math.isfinite(value) and value >= 0

    if not valid(dispatched) or not valid(submitted) or submitted < dispatched:
        return {}
    fields = {"dispatch_to_device_ms": round((submitted - dispatched) * 1000)}
    if valid(last_voice) and last_voice <= dispatched:
        fields["vad_to_device_estimate_ms"] = round((submitted - last_voice) * 1000)
    return fields
