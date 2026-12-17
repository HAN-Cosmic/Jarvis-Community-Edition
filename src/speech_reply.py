"""Bounded streaming reply pipeline with explicit cancellation and deadlines."""

from __future__ import annotations

import queue
import re
import threading
import time


class ReplyPipeline:
    # A digit followed by a trailing dot may still receive a fraction.
    SENTENCE_END = re.compile(r"[。！？!?；;…\n]|(?<!\d)\.(?!\w)|(?<=\d)\.(?=\s)")

    @staticmethod
    def _first_pause(text, *, complete):
        for pause in re.finditer(r",(?=\s)|，", text[:500]):
            prefix = text[:pause.start()]
            if "://" in prefix or ReplyPipeline.SENTENCE_END.search(prefix):
                return None
            if pause[0] == "，":
                substantial = len(re.findall(r"[\u4e00-\u9fff]", prefix)) >= 12
                minimum_tail = 10
            else:
                substantial = len(prefix) >= 24 and len(prefix.split()) >= 5
                minimum_tail = 24
            if substantial and (not complete or len(text) - pause.end() >= minimum_tail):
                return pause.end()
        return None

    def __init__(self, *, synthesize, play, canceled, clean=lambda text: text,
                 log=lambda *args, **kwargs: None, debounce=1.5, timeout=60.0):
        self._synthesize = synthesize
        self._play = play
        self.canceled = canceled
        self._clean = clean
        self._log = log
        self._debounce = debounce
        self._timeout = timeout
        self._text = ""
        self._last_chunk = time.monotonic()
        self._last_progress = self._last_chunk
        self._lock = threading.RLock()
        self._segments = queue.Queue(maxsize=8)
        self._audio = queue.Queue(maxsize=2)
        self._input_done = threading.Event()
        self.done = threading.Event()
        self.error = None
        self._sequence = 0
        for target in (self._synth_loop, self._play_loop, self._flush_loop):
            threading.Thread(target=target, daemon=True).start()

    def _fail(self, exc):
        self.error = exc
        self.canceled.set()
        self.done.set()

    def _put(self, target, value):
        deadline = time.monotonic() + self._timeout
        while not self.canceled.is_set():
            try:
                target.put(value, timeout=0.05)
                return True
            except queue.Full:
                if time.monotonic() >= deadline:
                    self._fail(TimeoutError("Speech queue backpressure timed out"))
        return False

    def feed(self, chunk):
        with self._lock:
            if self.canceled.is_set() or self._input_done.is_set():
                return
            self._text += chunk
            self._last_chunk = time.monotonic()
            self._flush(False)

    def _flush(self, force):
        with self._lock:
            boundary = len(self._text) - 1 if force else max(
                (stop.start() for stop in self.SENTENCE_END.finditer(self._text)), default=-1
            )
            if boundary < 0 and self._sequence == 0:
                pause = self._first_pause(self._text, complete=False)
                if pause:
                    boundary = pause - 1
            # Bound punctuation-free model output as well as queued segments.
            if boundary < 0 and len(self._text) >= 500:
                boundary = 499
            if boundary < 0:
                return
            text = self._clean(self._text[:boundary + 1]).strip()
            self._text = self._text[boundary + 1:]
            # Keep synthesis jobs bounded independently of sentence count.
            while text and not self.canceled.is_set():
                limit = 500
                # A single model delta can contain multiple complete sentences.
                # Synthesize the first while the rest queues, without delaying
                # the remainder until the next delta. Keep short replies intact.
                if self._sequence == 0:
                    stop = re.search(r"[。！？]|(?:[!?]|(?<=[a-z]{4})\.)(?=\s+[A-Z])", text[:500])
                    if stop:
                        minimum = 8 if stop[0] in "。！？" else 24
                        if stop.end() >= minimum and len(text) - stop.end() >= minimum:
                            limit = stop.end()
                    if limit == 500:
                        limit = self._first_pause(text, complete=True) or limit
                segment, text = text[:limit], text[limit:].lstrip()
                # A streamed punctuation suffix has no audio of its own.
                if not any(char.isalnum() for char in segment):
                    continue
                sequence = self._sequence
                self._sequence += 1
                self._log("tts.segment.queued", sequence=sequence, chars=len(segment))
                self._put(self._segments, (sequence, segment))

    def finish_input(self):
        with self._lock:
            if self._input_done.is_set():
                return
            self._flush(True)
            self._input_done.set()
            # EOF must follow the last segment in the same FIFO. A concurrent
            # queue timeout does not prove that the producer finished empty.
            self._put(self._segments, None)

    def wait(self):
        while not self.done.wait(0.05):
            if self.canceled.is_set():
                return False
            if time.monotonic() - self._last_progress > self._timeout:
                self._fail(TimeoutError("Speech synthesis/playback stopped progressing"))
        return not self.canceled.is_set() and self.error is None

    def _synth_loop(self):
        try:
            while not self.canceled.is_set():
                try:
                    item = self._segments.get(timeout=0.05)
                except queue.Empty:
                    continue
                if item is None:
                    self._put(self._audio, None)
                    return
                sequence, text = item
                result = self._synthesize(text)
                if self.canceled.is_set():
                    return
                if result is None:
                    raise RuntimeError("Speech synthesis produced no audio")
                self._last_progress = time.monotonic()
                self._log("tts.segment.synthesized", sequence=sequence, ok=result is not None)
                self._put(self._audio, (sequence, result))
        except Exception as exc:
            self._fail(exc)

    def _play_loop(self):
        try:
            while not self.canceled.is_set():
                try:
                    item = self._audio.get(timeout=0.05)
                except queue.Empty:
                    continue
                if item is None:
                    return
                sequence, result = item
                if self.canceled.is_set():
                    return
                completed = result is not None and self._play(*result)
                self._last_progress = time.monotonic()
                self._log("tts.segment.played" if completed else "tts.segment.skipped",
                          sequence=sequence)
                if result is not None and not completed:
                    self._fail(RuntimeError("Speech playback incomplete"))
        except Exception as exc:
            self._fail(exc)
        finally:
            self.done.set()

    def _flush_loop(self):
        try:
            while not self.canceled.wait(0.05):
                if self._input_done.is_set():
                    return
                if time.monotonic() - self._last_chunk >= self._debounce:
                    self._flush(True)
        except Exception as exc:
            self._fail(exc)
