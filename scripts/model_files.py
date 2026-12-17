"""Install only pinned runtime files, without unpacking examples or extra models."""
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
import tempfile

FILES = json.loads(Path(__file__).with_suffix(".json").read_text())


# Keep existing enrollments paired with the previously verified extractor.
LEGACY_SPEAKER = {
    "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx": (
        28281138, "f682b514c05d947ee3fa91cd6ec6c5c7543479a128373fa29b1faedccd21fd11"
    )
}


def matches(path, name, *, installed=True):
    if not path.is_file():
        return False
    pins = [FILES[name]]
    if installed and name in LEGACY_SPEAKER:
        pins.append(LEGACY_SPEAKER[name])
    size = path.stat().st_size
    expected = {digest for length, digest in pins if length == size}
    if not expected:
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() in expected


def verify(root, models, *, installed=True):
    ok = True
    for model in models:
        for name in model.required_paths:
            path = root / name
            if path.resolve() != path.absolute() or not matches(path, name, installed=installed):
                print(f"[invalid] {name}")
                ok = False
    return ok


def install_files(root, model, archive):
    required = set(model.required_paths)
    targets = [root / name for name in required]
    if any(item.resolve() != item.absolute() or
           (item.exists() and not item.is_file()) for item in targets):
        raise ValueError("Unsafe model destination")
    with tempfile.TemporaryDirectory(dir=root) as folder:
        stage = Path(folder)
        if model.extract:
            with tarfile.open(archive, "r|bz2") as bundle:
                for member in bundle:
                    if member.name not in required:
                        continue
                    if not member.isfile() or member.size != FILES[member.name][0]:
                        raise ValueError("Unexpected archive entry")
                    path = stage / member.name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.extractfile(member) as source, path.open("xb") as output:
                        shutil.copyfileobj(source, output)
        else:
            name, = required
            shutil.copyfile(archive, stage / name)
        if not verify(stage, [model], installed=False):
            raise ValueError("Model verification failed")
        for name in required:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            (stage / name).replace(target)



def install_missing(models_dir, keep_archives, models, download):
    models_dir = models_dir.resolve()
    registry = models_dir.parent / "data/enrollment/speakers.json"
    if registry.exists() or registry.is_symlink():
        for model in models:
            if model.name == "speaker-verification" and not verify(models_dir, [model]):
                raise ValueError("Restore the original speaker model before using existing enrollment")
    models_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = models_dir / ".downloads"
    if cache_dir.is_symlink():
        raise ValueError("Unsafe download directory")
    cache_dir.mkdir(exist_ok=True)
    for model in models:
        if all((models_dir / name).is_file() for name in model.required_paths):
            continue
        archive = cache_dir / model.archive_name
        partial = archive.with_suffix(archive.suffix + ".part")
        if archive.is_symlink() or partial.is_symlink():
            raise ValueError("Unsafe download path")
        if not archive.exists():
            print(f"[download] {model.name}")
            download(model.url, archive)
        try:
            install_files(models_dir, model, archive)
        except (tarfile.TarError, ValueError, EOFError) as exc:
            raise ValueError(f"Check or remove invalid cache file: {archive.name}") from exc
        if not keep_archives:
            archive.unlink(missing_ok=True)
    if not keep_archives:
        try:
            cache_dir.rmdir()
        except OSError:
            pass
