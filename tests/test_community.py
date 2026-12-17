"""Exercise exported setup and dialogue without network, credentials or audio."""
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
import community_dialogue as api
import community_profile as prefs
import configure
import voice_brain


@pytest.fixture
def local(tmp_path, monkeypatch):
    for module in (configure, prefs):
        monkeypatch.setattr(module, "ROOT", tmp_path)
        monkeypatch.setattr(module, "PROFILE", tmp_path / "data/community.json")
    prefs.runtime_profile.cache_clear()
    yield tmp_path
    prefs.runtime_profile.cache_clear()


@pytest.fixture
def service(local, monkeypatch):
    network = MagicMock()
    key = MagicMock()
    key.read.return_value = "example"
    monkeypatch.setattr(api, "HTTPSConnection", network)
    monkeypatch.setattr(api, "credential", lambda provider: key)
    monkeypatch.setattr(voice_brain, "get_bridge", lambda **kwargs: pytest.fail("Unexpected Codex"))
    response = network.return_value.getresponse.return_value.__enter__.return_value
    response.length = None
    response.status = 200
    return network, key, response


def brain(provider):
    configure.save(prefs.Profile(provider, "Taylor"))
    return voice_brain.get_voice_brain(agent_id="test", namespace="test")


@pytest.mark.parametrize("provider,host,path,body", [
    ("claude", "api.anthropic.com", "/v1/messages",
     dict(role="assistant", stop_reason="end_turn", content=[dict(type="text", text="Hi")])),
    ("deepseek", "api.deepseek.com", "/chat/completions",
     dict(choices=[dict(finish_reason="stop", message=dict(role="assistant", content="Hi"))])),
])
def test_selected_service(service, provider, host, path, body):
    network, key, response = service
    response.read.return_value = json.dumps(body).encode()
    chunks = []
    assert brain(provider).send_and_wait_stream("Hello", on_chunk=chunks.append) == "Hi"
    assert chunks == ["Hi"]
    network.assert_called_once_with(host, timeout=14)
    method, target, raw, headers = network.return_value.request.call_args.args
    assert (method, target) == ("POST", path)
    assert b"Taylor" not in raw and b"example" not in raw
    payload = json.loads(raw)
    assert "tools" not in payload
    assert payload["messages"][-1] == {"role": "user", "content": "Hello"}
    assert headers.get("x-api-key", headers.get("Authorization")).endswith("example")


@pytest.mark.parametrize("failure", ["key", "redirect", "auth", "timeout", "size", "json", "cancel"])
def test_no_fallback(service, failure):
    network, key, response = service
    client = brain("deepseek")
    chunks = []
    if failure == "key":
        key.read.side_effect = RuntimeError("private")
    elif failure in ("redirect", "auth"):
        response.status = 302 if failure == "redirect" else 401
    elif failure == "timeout":
        response.read.side_effect = TimeoutError()
    elif failure == "cancel":
        response.read.side_effect = lambda limit: client.cancel_current_request() and b"{}"
        assert client.send_and_wait_stream("Hi", on_chunk=chunks.append) == ""
    else:
        response.read.return_value = b"x" * (api._LIMIT + 1 if failure == "size" else 1)
    if failure != "cancel":
        with pytest.raises(RuntimeError, match="^Cloud reply unavailable$"):
            client.send_and_wait_stream("Hi", on_chunk=chunks.append)
    assert not chunks and network.call_count == 1
    assert network.return_value.request.call_count == int(failure != "key")


@pytest.mark.parametrize("reason,extra", [("length", {}), ("stop", {"tool_calls": [{}]}),
                                         ("stop", {"function_call": {}}), ("stop", {"content": []})])
def test_reject_nontext(reason, extra):
    message = {"role": "assistant", "content": "Hi", **extra}
    with pytest.raises(ValueError):
        api.response_text("deepseek", dict(choices=[dict(message=message, finish_reason=reason)]))
    with pytest.raises(ValueError):
        api.response_text("claude", dict(role="assistant", stop_reason="end_turn",
                                        content=[dict(type="tool_use", text="Hi")]))


@pytest.mark.parametrize("value", [{"provider": "other"}, {"name": "A\nB"}, {"voice": "../voice"},
                                   {"url": "https://example.org"}, {"provider": []}])
def test_bad_profile(local, value):
    prefs.PROFILE.parent.mkdir()
    prefs.PROFILE.write_text(json.dumps({**vars(prefs.Profile()), **value}))
    with pytest.raises(ValueError):
        prefs.runtime_profile()


def test_setup_twice(local, monkeypatch):
    assert prefs.load_profile().voice_path() is None
    answers = iter(["Taylor", "1", "1", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert configure.configure() and configure.configure()
    assert prefs.load_profile().address("Yes, sir?") == "Yes, Taylor?"
    assert prefs.PROFILE.stat().st_mode & 0o077 == 0
    assert set(json.loads(prefs.PROFILE.read_text())) == {"provider", "name", "voice"}


def test_voice_pair(local, monkeypatch):
    source = local / "test.onnx"
    source.write_bytes(b"model")
    with pytest.raises(ValueError):
        configure.import_voice(source)
    source.with_suffix(".onnx.json").write_text('{"phoneme_id_map":{}}')
    piper = MagicMock()
    piper.PiperVoice.load.return_value.synthesize.return_value = [MagicMock()]
    monkeypatch.setitem(sys.modules, "piper", piper)
    profile = prefs.Profile(voice=configure.import_voice(source))
    path = Path(profile.voice_path())
    assert path.read_bytes() == b"model"
    path.unlink()
    path.symlink_to(source)
    with pytest.raises(ValueError):
        configure.save(profile)


def test_consent(local, monkeypatch):
    install = MagicMock()
    run = MagicMock()
    monkeypatch.setattr(configure, "install", install)
    monkeypatch.setattr(configure.subprocess, "run", run)
    monkeypatch.setattr(configure, "confirm", lambda _: False)
    assert not configure.prepare()
    install.assert_not_called()
    run.assert_not_called()
    monkeypatch.setattr(configure, "MODELS", ())
    assert not configure.prepare()
    assert run.call_count == 1
    assert run.call_args.args[0][-1] == "scripts/generate_cues.py"
    registry = local / "data/enrollment/speakers.json"
    registry.parent.mkdir(parents=True)
    for invalid in ("{}", "[]", "{", '[{"name":"test","embedding":[1]}]'):
        registry.write_text(invalid)
        assert not configure.prepare()
        assert registry.read_text() == invalid
    registry.write_text(json.dumps([dict(name="test", embedding=[1] * 192)]))
    assert configure.prepare()
    assert all(call.args[0][-1] == "scripts/generate_cues.py" for call in run.call_args_list)


def test_incomplete_transport(service):
    network, key, response = service
    response.read.return_value = json.dumps(dict(role="assistant", stop_reason="end_turn",
        content=[dict(type="text", text="Hello")])).encode()
    response.length = len(response.read.return_value) + 1
    with pytest.raises(RuntimeError):
        brain("claude").send_and_wait_stream("Hi")


def test_declining_voice_does_not_replace_key(local, monkeypatch):
    key = MagicMock()
    monkeypatch.setattr(configure, "credential", lambda provider: key)
    answers = iter(["Taylor", "2", "2", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert not configure.configure()
    key.store_interactive.assert_not_called()
    assert not prefs.PROFILE.exists()


def test_no_optional_install_without_consent(monkeypatch):
    monkeypatch.setattr(configure.importlib.util, "find_spec", lambda _: None)
    monkeypatch.setattr(configure, "confirm", lambda _: False)
    run = MagicMock()
    monkeypatch.setattr(configure.subprocess, "run", run)
    assert not configure.ensure_piper()
    run.assert_not_called()


@pytest.mark.parametrize("choice,provider", [("2", "claude"), ("3", "deepseek")])
def test_setup_uses_keychain(local, monkeypatch, choice, provider):
    key = MagicMock()
    key.exists.side_effect = [False, True, True]
    monkeypatch.setattr(configure, "credential", lambda service: key)
    answers = iter(["Taylor", choice, "1", "", "", "", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert configure.configure() and configure.configure()
    key.store_interactive.assert_called_once_with()
    assert prefs.load_profile() == prefs.Profile(provider, "Taylor")


def test_reference_covers_runtime_files():
    import model_files
    names = {name for model in configure.MODELS for name in model.required_paths}
    assert set(model_files.FILES) == names and len(names) == 12


@pytest.mark.parametrize("bad", ["modified", "missing", "link", "duplicate", "none"])
def test_selective_install(tmp_path, monkeypatch, bad):
    import hashlib
    import io
    import tarfile
    import model_files
    from models import Model
    model = Model("demo", "", "test.tar.bz2", ("demo/a", "demo/b"))
    monkeypatch.setattr(model_files, "FILES", {
        name: (2, hashlib.sha256(b"ok").hexdigest()) for name in model.required_paths})
    (tmp_path / "demo").mkdir()
    previous = tmp_path / "demo/a"
    previous.write_bytes(b"previous")
    archive = tmp_path / model.archive_name
    with tarfile.open(archive, "w:bz2") as bundle:
        for name in ("demo/a", "demo/test.wav", "demo/b"):
            if name == "demo/b" and bad == "missing":
                continue
            member = tarfile.TarInfo(name)
            member.size = 2
            if name == "demo/b" and bad == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = "a"
                member.size = 0
            data = b"xx" if bad == "modified" and name == "demo/b" else b"ok"
            bundle.addfile(member, io.BytesIO(data))
            if name == "demo/b" and bad == "duplicate":
                bundle.addfile(member, io.BytesIO(data))
    if bad == "none":
        model_files.install_files(tmp_path, model, archive)
        assert model_files.verify(tmp_path, [model])
    else:
        with pytest.raises((ValueError, FileExistsError)):
            model_files.install_files(tmp_path, model, archive)
        assert previous.read_bytes() == b"previous"
        assert not (tmp_path / "demo/b").exists()
    assert not (tmp_path / "demo/test.wav").exists()


def test_raw_model_integrity(tmp_path, monkeypatch):
    import hashlib
    import model_files
    from models import Model
    model = Model("vad", "", "v5.onnx", ("vad.onnx",), extract=False)
    monkeypatch.setattr(model_files, "FILES", {"vad.onnx": (2, hashlib.sha256(b"ok").hexdigest())})
    archive = tmp_path / model.archive_name
    archive.write_bytes(b"xx")
    with pytest.raises(ValueError):
        model_files.install_files(tmp_path, model, archive)
    archive.write_bytes(b"ok")
    model_files.install_files(tmp_path, model, archive)
    assert (tmp_path / "vad.onnx").read_bytes() == b"ok"


def test_cached_model_checked_without_network(tmp_path, monkeypatch, capsys):
    import hashlib
    import model_files
    import models
    model = models.Model("raw", "", "file.onnx", ("runtime.onnx",), extract=False)
    monkeypatch.setattr(model_files, "FILES", {"runtime.onnx": (2, hashlib.sha256(b"ok").hexdigest())})
    cache = tmp_path / ".downloads"
    cache.mkdir()
    (cache / "file.onnx").write_bytes(b"ok")
    monkeypatch.setattr(models, "_download", lambda *_: pytest.fail("Unexpected download"))
    assert models.install(tmp_path, False, [model])
    assert not cache.exists()
    capsys.readouterr()
    (tmp_path / "runtime.onnx").write_bytes(b"xx")
    assert not models.validate(tmp_path, [model])
    output = capsys.readouterr().out
    assert "[invalid]" in output and "[ready]" not in output


def test_speaker_pin_migration(tmp_path, monkeypatch):
    import hashlib
    import model_files
    from models import Model

    name = "speaker.onnx"
    model = Model("speaker-verification", "", name, (name,), extract=False)
    monkeypatch.setattr(model_files, "FILES", {name: (3, hashlib.sha256(b"new").hexdigest())})
    monkeypatch.setattr(model_files, "LEGACY_SPEAKER", {name: (3, hashlib.sha256(b"old").hexdigest())})
    root = tmp_path / "models"
    root.mkdir()
    target = root / name
    target.write_bytes(b"old")
    assert model_files.verify(root, [model])
    archive = tmp_path / name
    archive.write_bytes(b"old")
    with pytest.raises(ValueError, match="verification failed"):
        model_files.install_files(root, model, archive)
    assert target.read_bytes() == b"old"
    target.write_bytes(b"bad")
    assert not model_files.verify(root, [model])
    archive.write_bytes(b"new")
    model_files.install_files(root, model, archive)
    assert target.read_bytes() == b"new"


def test_missing_extractor_with_enrollment_blocks_download(tmp_path):
    import model_files
    from models import Model

    registry = tmp_path / "data/enrollment/speakers.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("sentinel")
    model = Model("speaker-verification", "", "missing", ("missing",), extract=False)
    with pytest.raises(ValueError, match="Restore the original"):
        model_files.install_missing(tmp_path / "models", False, [model],
                                    lambda *_: pytest.fail("Unexpected download"))
    assert registry.read_text() == "sentinel"
