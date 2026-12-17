# 安装与排错 · Installation

[中文首页](../README.md) · [English](#english)

## 安装前

| 项目 | 要求和限制 |
| --- | --- |
| 系统 | 两个 Xcode 工程的部署目标为 macOS 12.0。所选 Xcode、Flutter 和 Python 依赖可能要求更高版本 |
| 处理器 | 已构建 arm64 和 x86_64 Flutter 框架。尚未完成两类 Mac 的全流程验证 |
| 内存 | 尚未测得可靠的最低内存要求。模型文件体积不能代表运行时峰值 |
| 存储 | 12 个必需模型文件合计约 611 MiB。开发工具、依赖、构建产物、下载缓存及可选音色另计 |
| 工具 | [Python 3.11](https://www.python.org/downloads/macos/)、[Xcode](https://developer.apple.com/xcode/)、[Flutter](https://docs.flutter.dev/install)、[CocoaPods](https://guides.cocoapods.org/using/getting-started.html)。本项目验证使用 Flutter 3.44.8 |
| 权限 | 声纹注册及日常监听需要麦克风。部分电脑操作需要单独的 macOS 权限 |

1. 按[首页步骤](../README.md#第一次使用)下载并放好文件夹。在访达按 Shift + Command + H 可打开个人主文件夹。打开终端，运行 `cd "$HOME/JarvisCommunity"` 进入已放好的文件夹，再运行 `ls` 确认能看到 `setup.sh`。如果使用其他位置，输入 `cd` 加一个空格，把源码文件夹拖入终端后按回车。拖入终端只会填入路径，不会移动文件。
2. 运行 `./setup.sh --check`。它只检查基础工具，不安装、录音或验证云端账号。若缺少工具，补齐后重新打开终端并复查。
3. 阅读[模型清单](../THIRD_PARTY_NOTICES.md)和[隐私说明](../PRIVACY.md)，再运行 `./setup.sh`。脚本在项目内创建 Python 环境并构建唤醒窗口。构建失败会在录入前停止。
4. 选择称呼、问答服务和音色。使用 Codex 时先安装 CLI 并执行 `codex login`。另两种服务使用自己的 API 密钥，仅在钥匙串提示中输入。初次体验建议选系统语音。导入 Piper 需提供可信且有权使用的 `.onnx` 和同名 `.onnx.json`。
5. 确认有权使用所需模型后再同意下载。首次录入请在常用距离按提示朗读。只保存声纹特征。不同意时可中止，稍后重跑安装。不要把声纹或运行目录发给别人。
6. 运行 `venv/bin/python scripts/models.py check`。五组模型均显示 `[ready]` 后运行 `./scripts/start.sh`。保持终端打开，先尝试“Hey Jarvis”和“能听见我吗”。“退下”回到待机。前台运行时可在终端按 Control+C 停止核心。

## 可选控制中心

从源码根目录执行以下命令。使用默认目录 `~/JarvisCommunity` 时无需额外配置。其他位置需要在 `~/Library/Application Support/JarvisCommunity/project_path` 中保存一行源码根目录的绝对路径。保留原有设置的备份。若核心已经在运行，避免重复启动。

```bash
(cd control_center && flutter pub get && flutter build macos --release)
open control_center/build/macos/Build/Products/Release/control_center.app
```

### 已录入声纹的版本升级

请保留原有声纹模型，安装器识别旧版和新版的完整校验值。已有声纹但缺失对应模型时，请先恢复原模型。无法恢复时，请在新的独立目录安装并重新录入，不要复制旧声纹。

## 排错

| 现象 | 排查顺序 |
| --- | --- |
| 无法构建 | 检查完整 Xcode 和 macOS SDK，分别运行 `xcodebuild -version`、`flutter doctor -v`、`pod --version`。不要把包含私人路径的完整输出贴到 Issue |
| 模型缺失或损坏 | 在项目根目录运行 `venv/bin/python scripts/models.py check`。缺失时重跑安装。校验失败时先备份并核对来源和版本，勿跳过校验 |
| 没有声音 | 检查系统输出设备、语音播报开关、勿扰和系统语音。运行 `say -v Samantha "Ready"` 会实际播放测试语音 |
| 能听见但问答失败 | 检查所选服务的登录或密钥。退出核心后执行 `venv/bin/python scripts/configure.py`，再重新启动。换服务不会清除旧钥匙串记录 |
| 能问答但不能操作 | 检查声纹、支持的指令和系统权限。仅当明确要替换现有声纹时运行 `venv/bin/python scripts/enroll_speaker.py` |
| 端口冲突 | 先退出其他实例。控制、唤醒窗口、通知分别使用本机 19790、18889、19792。不要终止未知进程 |

## English

Keep the original speaker model with its enrollment. If the original model is missing, restore it or install in a separate directory and enroll again. Do not transfer voiceprints between model versions.

The macOS deployment target is 12.0. Your toolchain may require a newer version. Both arm64 and x86_64 Flutter frameworks have been built. Full compatibility and minimum RAM have not been measured. Allow about 611 MiB for the 12 model files, plus space for developer tools, environments, downloads and builds.

1. Install Python 3.11, full Xcode, Flutter and CocoaPods using the links above. Flutter 3.44.8 was used for local checks. Clone or extract into a fresh directory. Open Terminal in the folder containing `setup.sh`.
2. Run `./setup.sh --check`, then `./setup.sh` after reviewing the [model notices](../THIRD_PARTY_NOTICES.md). The setup wizard currently uses Chinese. The prompts ask for your preferred name, provider (1 Codex, 2 Claude, 3 DeepSeek), and English voice (1 system, 2 local Piper). Use `codex login` for Codex. For API providers enter your key only at the Keychain prompt.
3. Confirm only downloads you are authorized to use. Allow microphone access for enrollment and read the prompts. Only voice features are saved. Rerunning the installer keeps valid enrollment data.
4. Verify all five groups with `venv/bin/python scripts/models.py check`. Start with `./scripts/start.sh` and keep the terminal open. Use Control+C to stop the foreground core. To change preferences, stop the core and run `venv/bin/python scripts/configure.py`.
5. For the optional control center, use the two build and open commands above. Its default source path is `~/JarvisCommunity`. For another location, put its absolute path on one line in `~/Library/Application Support/JarvisCommunity/project_path`.

If setup fails, check `flutter doctor -v` locally and review the first error. Never post raw diagnostics. For missing audio check output routing, mute, Do Not Disturb and installed voices. If chat works but actions fail, check enrollment and system permissions. Explicit re-enrollment replaces the existing voiceprint.
