# Jarvis Community

[English](README.en.md) · [安装与排错](docs/INSTALL.md) · [隐私](PRIVACY.md) · [参与开发](CONTRIBUTING.md)

说一句 **Hey Jarvis**，在 Mac 上用中文或英文提问、打开常用应用、控制播放或调整音量。唤醒、声纹验证、语音识别和合成默认在本机完成。需要云端问答时，所选服务会收到问题文字。

[![唤醒窗口展示示例问题 Can you hear me? 和本地回答 Loud and clear, sir.](docs/media/hud.webp)](docs/media/demo.mp4)

[查看 5 秒无声演示](docs/media/demo.mp4) · 画面使用社区版 Flutter 组件和固定示例文字渲染，演示从唤醒到回复的界面变化。未录制麦克风或真实对话。

> **源码预览版**　已在一台 Mac 上使用系统语音和 Codex 完成声纹录入与一轮真人问答。尚未验证全新 Mac 完整安装、其他问答服务和导入音色。项目不附带权重、仿声音色、录音或账号。下载前请先阅读[第三方资源清单](THIRD_PARTY_NOTICES.md)，仅使用有权使用的模型。

## 第一次使用

需要 Mac、Python 3.11、完整 Xcode、Flutter 和 CocoaPods。请先退出其他版本。以下命令使用控制中心默认查找的目录，若该目录已存在，请先看[安装说明](docs/INSTALL.md)。

在本仓库选择 **Code → Download ZIP**。解压后将包含 setup.sh 的文件夹命名为 JarvisCommunity，移到个人主目录。不要合并或覆盖已有目录。

```bash
cd "$HOME/JarvisCommunity"
./setup.sh --check
```

检查通过后运行 `./setup.sh`。安装程序会构建唤醒窗口，再引导你选择服务、称呼和英文音色。模型下载、可选音色依赖和首次录入声纹会分别征求同意。安装成功后运行 `./scripts/start.sh`。

| 可以这样说 | 会发生什么 |
| --- | --- |
| “Hey Jarvis”，等回应后说“能听见我吗” | 用本地固定回复检查收音和播报 |
| “用中文回答，为什么天空是蓝色的？” | 将问题文字发给所选问答服务，本轮用中文回答 |
| “请帮我打开访达” | 本机验证当前指令的声纹后尝试打开访达 |
| “退下” | 结束本轮对话，回到待机 |

## 控制中心与问答服务

<img src="docs/media/control-center.webp" alt="控制中心的待机画面，底部可切换唤醒、播报和勿扰" width="430">

控制中心是可选组件。上图使用固定待机状态和 Flutter 粒子渲染，实际 macOS 窗口使用原生动画。开启勿扰后暂停麦克风处理。退出应用、关闭窗口和受控文字输入需要在唤醒窗口点击确认，不能用语音代替点击。

| 服务 | 需要准备 | 交互方式 |
| --- | --- | --- |
| Codex（默认） | 已登录的 Codex CLI | 无工具问答，默认关闭跨会话续接 |
| Claude | 自己的 Anthropic API 密钥 | 仅发送当轮问题及固定指令 |
| DeepSeek | 自己的 DeepSeek API 密钥 | 仅发送当轮问题及固定指令 |

API 可能计费。密钥保存在 macOS 钥匙串。服务失败不会自动切换到另一家。云端问答没有电脑操作权限。请勿口述敏感信息，普通问答不要求逐句通过声纹验证。详见[配置约定](CONFIGURATION.md)和[隐私说明](PRIVACY.md)。

## 许可与反馈

本项目基于 [Assistant-X-OpenClaw](https://gitee.com/rubintry/assistant-x-openclaw) 修改，源码沿用 [MIT 许可](LICENSE)。项目用于学习、研究和个人娱乐，与相关影视公司和品牌无官方关联。源码许可不涵盖第三方商标、形象、声音或模型。

[安全与权利反馈](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [第三方资源清单](THIRD_PARTY_NOTICES.md)
