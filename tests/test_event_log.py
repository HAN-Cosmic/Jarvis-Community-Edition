import json
import subprocess
import sys
from pathlib import Path

from src.event_log import EventLogger


def test_only_safe_metadata_survives(tmp_path):
    logger = EventLogger(tmp_path)
    secret = "SENSITIVE_SENTINEL"
    logger.log(secret, raw=secret)
    logger.log("asr.final", turn_id=secret, text=secret, score=0.82, raw=secret,
               total_ms=secret, payload={"private": secret}, ok=secret)
    logger.log("action.completed", turn_id="abcdef123456", total_ms=17, ok=True)
    lines = (tmp_path / "logs/events/events.jsonl").read_text().splitlines()
    assert len(lines) == 2 and secret not in str(lines)
    assert set(json.loads(lines[0])) == {"timestamp", "event", "pid"}
    assert json.loads(lines[1])["total_ms"] == 17


def test_console_capture_is_silent(tmp_path):
    result = subprocess.run([sys.executable, "-c", """
from src.log_setup import setup_logging
import sys, logging
setup_logging(sys.argv[1])
print("SENSITIVE_SENTINEL")
print("SENSITIVE_SENTINEL", file=sys.stderr)
logging.error("SENSITIVE_SENTINEL")
""", str(tmp_path)], cwd=Path(__file__).parents[1], capture_output=True, check=True)
    assert not result.stdout and not result.stderr and not list(tmp_path.iterdir())
