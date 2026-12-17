#!/usr/bin/env python3
"""Download, extract, and validate the required Jarvis voice models."""

from __future__ import annotations

import argparse
if __package__:
    from .model_files import install_missing, verify
else:
    from model_files import install_missing, verify
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_MODELS_DIR = PROJECT_DIR / "models"


@dataclass(frozen=True)
class Model:
    name: str
    url: str
    archive_name: str
    required_paths: tuple[str, ...]
    extract: bool = True
    rename_to: str | None = None


MODELS = (
    Model(
        name="kws",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2",
        archive_name="sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2",
        required_paths=(
            "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/tokens.txt",
            "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/encoder-epoch-13-avg-2-chunk-16-left-64.onnx",
            "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/decoder-epoch-13-avg-2-chunk-16-left-64.onnx",
            "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/joiner-epoch-13-avg-2-chunk-16-left-64.onnx",
        ),
    ),
    Model(
        name="streaming-asr",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20.tar.bz2",
        archive_name="sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20.tar.bz2",
        required_paths=(
            "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/tokens.txt",
            "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/encoder-epoch-99-avg-1.onnx",
            "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/decoder-epoch-99-avg-1.onnx",
            "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/joiner-epoch-99-avg-1.onnx",
        ),
    ),
    Model(
        name="vad",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad_v5.onnx",
        archive_name="silero_vad_v5.onnx",
        required_paths=("silero_vad.onnx",),
        extract=False,
        rename_to="silero_vad.onnx",
    ),
    Model(
        name="sensevoice",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2",
        archive_name="sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2",
        required_paths=(
            "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx",
            "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt",
        ),
    ),
    Model(
        name="speaker-verification",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx",
        archive_name="3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx",
        required_paths=("3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx",),
        extract=False,
    ),
)

def missing_paths(models_dir: Path, model: Model) -> list[Path]:
    return [models_dir / path for path in model.required_paths if not (models_dir / path).is_file()]


def validate(models_dir: Path, models=MODELS) -> bool:
    ok = True
    for model in models:
        missing = missing_paths(models_dir, model)
        if missing:
            ok = False
            print(f"[missing] {model.name}")
            for path in missing:
                print(f"  - {path.relative_to(models_dir)}")
        elif not verify(models_dir.resolve(), [model]):
            ok = False
        else:
            print(f"[ready]   {model.name}")
    return ok


def _download(url: str, destination: Path) -> None:
    partial = destination.with_suffix(destination.suffix + ".part")
    start = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "assistant-x-model-installer/1.0"}
    if start:
        headers["Range"] = f"bytes={start}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        if start and response.status != 206:
            start = 0
            partial.unlink(missing_ok=True)
        mode = "ab" if start else "wb"
        total = response.headers.get("Content-Length")
        expected = start + int(total) if total else None
        downloaded = start
        with partial.open(mode) as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
                downloaded += len(chunk)
                if expected:
                    print(f"\r  {downloaded / 1024**2:.1f}/{expected / 1024**2:.1f} MiB", end="", flush=True)
    print()
    partial.replace(destination)


def _safe_extract(archive: Path, destination: Path) -> None:
    destination = destination.resolve()
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as bundle:
            for member in bundle.getmembers():
                if not (destination / member.name).resolve().is_relative_to(destination):
                    raise ValueError(f"unsafe archive member: {member.name}")
            bundle.extractall(destination, filter="data")
        return
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                if not (destination / member.filename).resolve().is_relative_to(destination):
                    raise ValueError(f"unsafe archive member: {member.filename}")
            bundle.extractall(destination)
        return
    raise ValueError(f"unsupported archive: {archive.name}")


def install(models_dir: Path, keep_archives: bool, models=MODELS) -> bool:
    install_missing(models_dir, keep_archives, models, _download)
    return validate(models_dir, models)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "download"))
    parser.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR)
    parser.add_argument("--keep-archives", action="store_true")
    args = parser.parse_args()
    models = MODELS
    if args.command == "check":
        return 0 if validate(args.models_dir, models) else 1
    try:
        return 0 if install(args.models_dir, args.keep_archives, models) else 1
    except (OSError, ValueError, urllib.error.URLError) as error:
        print(f"model installation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
