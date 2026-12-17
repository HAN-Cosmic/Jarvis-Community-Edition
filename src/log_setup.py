"""Keep recognition, device and exception text out of console and log files."""
import logging
import os
import sys


def get_diag_logger():
    return logging.getLogger("jarvis.diag")


def setup_logging(project_dir, keep=0):
    logging.disable(logging.CRITICAL)
    # Both the shell and the control center can capture these streams.
    sink = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stderr = sink
