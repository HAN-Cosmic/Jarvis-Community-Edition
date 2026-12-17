# Jarvis Community

[中文](README.md) · [Setup and troubleshooting](docs/INSTALL.md#english) · [Contributing](CONTRIBUTING.md)

Say **Hey Jarvis** to ask a question, open a supported app, control playback or adjust volume on your Mac. Wake detection, speaker verification, speech recognition and synthesis run locally by default. Cloud questions send text to your selected provider.

[![The voice overlay showing a local sound check](docs/media/hud.webp)](docs/media/demo.mp4)

[Watch the five-second silent demo](docs/media/demo.mp4). The Flutter overlay renders a scripted exchange. No microphone input or real conversation was recorded.

> **Source preview.** On one Mac, a speaker enrolled and completed one live exchange using Codex and the system voice. A full installation on a clean Mac, other providers and imported voices remain unverified. The repository includes no model weights, cloned voices, recordings or accounts. Review the [model sources and licenses](THIRD_PARTY_NOTICES.md) before downloading. Use only assets you have permission to use.

## Quick start

Quit other versions of Jarvis. You need macOS, Python 3.11, full Xcode, Flutter and CocoaPods. See the [installation guide](docs/INSTALL.md#english) for details.

### 1. Move the folder in Finder

1. Select **Code → Download ZIP**. In Downloads, double-click the ZIP to extract it.
2. Find the folder that directly contains `setup.sh`. Rename that folder to `JarvisCommunity`.
3. In Finder, press **Command + N** to open a second window, then **Shift + Command + H** to open your home folder.
4. Drag `JarvisCommunity` from the first window into the second, alongside Downloads. If the folder already exists, stop to avoid merging or overwriting an installation.

### 2. Check your tools in Terminal

Press **Command + Space**, search for Terminal and open it. Paste this line and press Return.

```bash
cd "$HOME/JarvisCommunity" && ./setup.sh --check
```

`$HOME` means your home folder. The `cd` command changes Terminal’s working directory. **It does not move files.** The check runs only if that directory exists. It installs nothing and does not record audio.

If you see `No such file or directory`, check the folder name and make sure `setup.sh` is directly inside it. If you see `缺失或不可用`, install the missing tools and repeat the check.

### 3. Install and start

When you see `基础环境检查完成`, run the following in the same Terminal window. The Chinese setup wizard asks for a name, provider and voice. Try the system voice first. Model downloads and voice enrollment require separate consent.

```bash
./setup.sh
```

When you see `准备完成`, run the following and leave Terminal open.

```bash
./scripts/start.sh
```

### 4. Try a conversation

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
