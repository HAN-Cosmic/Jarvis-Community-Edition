"""Interactive macOS setup. Only run from a community source export."""
from dataclasses import asdict
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from community_profile import LABELS, PROFILE, Profile, credential, load_profile
from models import MODELS, install, missing_paths
from model_files import verify


def confirm(question):
    return input(question + " [y/N] ").strip().lower() == "y"


def save(profile):
    profile.voice_path()
    PROFILE.parent.mkdir(mode=0o700, exist_ok=True)
    if PROFILE.parent.resolve() != PROFILE.parent:
        raise ValueError("Invalid data directory")
    with tempfile.NamedTemporaryFile(mode="w", dir=PROFILE.parent, delete=False) as out:
        json.dump(asdict(profile), out)
    os.replace(out.name, PROFILE)


def import_voice(source):
    config = Path(str(source) + ".json")
    if (source.suffix != ".onnx" or not source.is_file() or source.is_symlink()
            or not config.is_file() or config.is_symlink()
            or not 0 < config.stat().st_size <= 2_000_000
            or not 0 < source.stat().st_size <= 512 * 1024**2):
        raise ValueError("Invalid voice files")
    spec = json.loads(config.read_text())
    if not isinstance(spec, dict) or not isinstance(spec.get("phoneme_id_map"), dict):
        raise ValueError("Invalid voice config")
    from piper import PiperVoice
    folder = ROOT / "models/piper"
    if folder.resolve() != folder:
        raise ValueError("Invalid voice directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    ident = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        model = Path(tmp) / "voice.onnx"
        shutil.copyfile(source, model)
        shutil.copyfile(config, str(model) + ".json")
        voice = PiperVoice.load(str(model), config_path=str(model) + ".json")
        if not any(chunk.audio_float_array.size for chunk in voice.synthesize("Ready.")):
            raise ValueError("Voice synthesis failed")
        os.rename(tmp, folder / ident)
    return ident


def ensure_piper():
    if importlib.util.find_spec("piper"):
        return True
    if not confirm("从 PyPI 安装可选的 piper-tts 1.6.0（GPL-3.0-or-later）？"):
        return False
    subprocess.run([sys.executable, "-m", "pip", "install", "piper-tts==1.6.0"], check=True)
    importlib.invalidate_caches()
    return True


def configure():
    previous = load_profile()
    name = input("本地称呼（回车沿用，默认 sir） ").strip() or previous.name
    print("1 Codex CLI   2 Claude API   3 DeepSeek API")
    provider = {"": previous.provider, "1": "codex", "2": "claude", "3": "deepseek"}[
        input("问答服务（回车沿用） ").strip()]
    Profile(provider, name)
    print(f"问答文字将发给 {LABELS[provider]}，使用自己的账号，可能产生费用。")
    voice = previous.voice
    choice = input("英文音色  1 系统语音  2 导入 Piper  回车沿用 ").strip()
    if choice == "1":
        voice = "system"
    elif choice == "2":
        if not confirm("仅加载可信模型。已确认有权使用该音色及其配置？"):
            return False
        source = Path(input("输入 .onnx 路径，旁边需有同名 .onnx.json 文件 ").strip()).expanduser()
        if not source.is_file() or not Path(str(source) + ".json").is_file():
            raise ValueError("Missing voice files")
        if not ensure_piper():
            return False
        voice = import_voice(source)
    elif choice:
        raise ValueError("Invalid voice choice")
    profile = Profile(provider, name, voice)
    if profile.voice_path() and not ensure_piper():
        return False
    if provider != "codex":
        key = credential(provider)
        if not key.exists() or confirm("更新已保存的 API 密钥？"):
            print("请在 macOS 钥匙串提示中输入密钥。")
            key.store_interactive()
            if not key.exists():
                raise RuntimeError("Credential not stored")
    else:
        print("请确保已安装 Codex CLI 并执行 codex login。")
    save(profile)
    print("本地偏好已保存。重启语音核心后生效。")
    return True


def valid_registration(registry):
    from speaker_enrollment import valid_registry_embedding
    if not registry.is_file() or registry.stat().st_size > 1_000_000:
        return False
    try:
        entries = json.loads(registry.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return False
    # The pinned CAMPPlus model outputs 192-dimensional speaker embeddings.
    return (isinstance(entries, list) and len(entries) == 1
            and valid_registry_embedding(entries[0], 192) is not None
            and isinstance(entries[0].get("name"), str) and bool(entries[0]["name"].strip()))


def prepare():
    if load_profile().voice_path() and not ensure_piper():
        return False
    models = ROOT / "models"
    if models.resolve() != models:
        raise ValueError("Invalid models directory")
    missing = [m for m in MODELS if missing_paths(models, m)]
    if missing:
        print("缺少以下本地模型，所需模型约占 611 MiB，下载缓存另计。")
        for model in missing:
            print(model.name, model.url)
        print("请查看 THIRD_PARTY_NOTICES.md。声纹模型转换版本的许可仍待核实。")
        if not confirm("已确认有权使用并同意从 GitHub 下载缺失模型？"):
            return False
        if not install(models, False, missing):
            return False
    if not verify(models, MODELS):
        print("模型校验失败，已停止。请对照 THIRD_PARTY_NOTICES.md 检查文件版本。")
        return False
    subprocess.run([sys.executable, "scripts/generate_cues.py"], cwd=ROOT, check=True)
    registry = ROOT / "data/enrollment/speakers.json"
    if registry.resolve() != registry:
        raise ValueError("Invalid enrollment path")
    if registry.exists() and not valid_registration(registry):
        print("已有声纹文件无效，未覆盖。请检查备份或主动运行 venv/bin/python scripts/enroll_speaker.py 重新录入。")
        return False
    if not registry.exists():
        if not confirm("允许启动本地麦克风录入声纹？只保存声纹特征。"):
            return False
        subprocess.run([sys.executable, "scripts/enroll_speaker.py"], cwd=ROOT, check=True)
    return valid_registration(registry)


if __name__ == "__main__":
    try:
        if not (ROOT / "CONFIGURATION.md").is_file() or sys.prefix == sys.base_prefix:
            raise RuntimeError("Use exported virtual environment")
        if sys.argv[1:] == ["--first-run"]:
            ok = (PROFILE.exists() or configure()) and prepare()
        elif not sys.argv[1:]:
            ok = configure()
        else:
            ok = False
        sys.exit(0 if ok else 1)
    except (KeyboardInterrupt, EOFError):
        sys.exit("已取消配置。")
    except Exception as error:
        sys.exit(f"配置中止（{type(error).__name__}）。请检查输入、模型文件、网络和钥匙串权限。")
