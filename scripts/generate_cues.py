"""Regenerate the bundled notification tones without input recordings."""

import math
import struct
import wave
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "data" / "voices"
SAMPLE_RATE = 44100

# Each event has a distinct rhythm and contour. Zero denotes a rest.
CUES = {
    "wake": [(440, 70), (660, 100)],
    "continue": [(520, 90)],
    "error": [(280, 110), (0, 55), (205, 160)],
    "execute": [(700, 50), (0, 20), (700, 65)],
    "exit": [(520, 75), (390, 75), (260, 120)],
    "processing_jarvis": [(350, 65), (440, 75), (350, 90)],
    "success": [(523, 75), (659, 75), (784, 130)],
    "system_ready": [(330, 90), (495, 85), (660, 140)],
    "thinking": [(390, 70), (0, 100), (415, 85)],
    "waiting": [(490, 100), (0, 160), (490, 100)],
    "blaster": [(760, 40), (570, 45), (380, 60)],
}


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, notes in CUES.items():
        samples = bytearray()
        for frequency, duration_ms in notes:
            count = SAMPLE_RATE * duration_ms // 1000
            for i in range(count):
                envelope = min(1, i / 440, (count - 1 - i) / 660)
                tone = math.sin(2 * math.pi * frequency * i / SAMPLE_RATE)
                samples.extend(struct.pack("<h", round(5600 * envelope * tone)))
        with wave.open(str(OUTPUT / f"{name}.wav"), "wb") as output:
            output.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            output.writeframes(samples)


if __name__ == "__main__":
    main()
