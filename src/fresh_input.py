"""Local recovery input. Only emit mono float32 samples to the parent pipe."""
import os
import sys
import threading
import time


def run(parent, rate, block):
    import sounddevice as sd

    def watch():
        while os.getppid() == parent:
            time.sleep(0.25)
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()
    with sd.RawInputStream(channels=1, dtype="float32", samplerate=rate,
                           blocksize=block) as stream:
        while os.getppid() == parent:
            data, overflow = stream.read(block)
            if overflow:
                continue
            sys.stdout.buffer.write(bytes(data))


if __name__ == "__main__":
    if sys.stdout.isatty() or len(sys.argv) != 4:
        raise SystemExit(2)
    run(*(int(value) for value in sys.argv[1:]))
