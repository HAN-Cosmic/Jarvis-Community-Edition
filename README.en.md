# Jarvis Community

[中文](README.md) · [Setup and troubleshooting](docs/INSTALL.md#english) · [Contributing](CONTRIBUTING.md)

Say **Hey Jarvis** to ask a question, open a supported app, control playback or adjust volume on your Mac. Wake detection, speaker verification, speech recognition and synthesis run locally by default. Cloud questions send text to your selected provider.

[![The voice overlay showing a local sound check](docs/media/hud.webp)](docs/media/demo.mp4)

[Watch the five-second silent demo](docs/media/demo.mp4). The Flutter overlay renders a scripted exchange. No microphone input or real conversation was recorded.

> **Source preview.** On one Mac, a speaker enrolled and completed one live exchange using Codex and the system voice. A full installation on a clean Mac, other providers and imported voices remain unverified. The repository includes no model weights, cloned voices, recordings or accounts. Review the [model sources and licenses](THIRD_PARTY_NOTICES.md) before downloading. Use only assets you have permission to use.

## Quick start

You need macOS, Python 3.11, full Xcode, Flutter and CocoaPods. Quit other versions first. If the destination already exists, see [installation options](docs/INSTALL.md#english).

Choose **Code → Download ZIP** in this repository. Extract the folder containing setup.sh, rename it JarvisCommunity and move it into your home directory. Do not merge it with an existing installation.

```bash
cd "$HOME/JarvisCommunity"
./setup.sh --check
```

After the check passes, run `./setup.sh`. It builds the overlay before asking for preferences. Model downloads, optional Piper installation and voice enrollment have separate prompts. When setup finishes, run `./scripts/start.sh`.

1. Say “Hey Jarvis” and wait for the acknowledgment.
2. Ask “Can you hear me?” for a local reply.
3. Ask “Why is the sky blue?” for a cloud answer. Responses default to English. An explicit request for Chinese applies to the current turn.
4. Say “Stand down” to return to standby.

## Controls and privacy

<img src="docs/media/control-center.webp" alt="Optional control center showing the standby state" width="430">

This preview uses the Flutter particle renderer with a fixed standby state. The macOS window uses native animation. Do Not Disturb suspends microphone processing.

The local executor verifies the speaker for every computer command. Quitting an app, closing a window or entering text also requires a physical click. The chat model has no computer tools. Ordinary questions can reach the selected provider without a fresh voiceprint check. Avoid speaking secrets.

| Provider | Setup | Conversation |
| --- | --- | --- |
| Codex (default) | Signed-in Codex CLI | Tool-free chat, session resumption off by default |
| Claude | Anthropic API key | Current question and fixed instructions |
| DeepSeek | DeepSeek API key | Current question and fixed instructions |

API requests may incur charges. Keys stay in macOS Keychain. A failed request is never retried with another provider. Online search and music features contact external services. The optional Doubao recognizer sends verified command audio to its service when explicitly enabled. It is off by default. See [privacy details in Chinese](PRIVACY.md).

## Credits and reporting

Derived from [Assistant-X-OpenClaw](https://gitee.com/rubintry/assistant-x-openclaw) under the [MIT license](LICENSE). This independent learning and personal entertainment project has no affiliation with film studios or brands. Third-party voices, trademarks, imagery and models have separate rights.

[Security and rights reports](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)
