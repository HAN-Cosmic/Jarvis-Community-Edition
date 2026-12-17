# 第三方资源清单

基于 [Rubintry 的 Assistant-X-OpenClaw](https://gitee.com/rubintry/assistant-x-openclaw) 修改，沿用上游 [MIT 声明](LICENSE)。本包包括源码、项目配置、程序绘制的声波图标以及使用固定示例数据渲染的界面图片和无声演示。11 个提示音由本地脚本生成，不使用外部录音。

## 运行所需模型

[模型脚本](scripts/models.py) 列出各版本和下载地址。五组权重均未随包分发。以下为上游标注，不能直接推定转换文件、训练素材或样例音频可再分发。

| 用途 | 来源和版本 | 许可核查 |
|---|---|---|
| 唤醒 | [Zipformer KWS 3M 2025-12-20](https://k2-fsa.github.io/sherpa/onnx/kws/pretrained_models/index.html) | [上游维护者确认](https://github.com/k2-fsa/sherpa-onnx/issues/3802)该版本整个模型目录适用 Apache-2.0。参见[模型来源](https://www.modelscope.cn/models/pkufool/icefall-kws-zipformer-zh-en-3M-2025-12-20) |
| 实时识别 | [双语 Zipformer 2023-02-20](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20) | 模型卡标注 Apache-2.0 |
| 人声检测 | [Silero VAD v5](https://github.com/snakers4/silero-vad) | 上游项目 MIT，下载版本来自 sherpa-onnx |
| 最终识别 | [SenseVoiceSmall](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) 2024-07-17 int8 | FunAudioLLM 模型卡指向 [FunASR 模型条款](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE)。第 2.2 节要求注明来源、作者并保留模型名。请阅读完整条款，另核对转换版本 |
| 声纹 | [CAMPPlus 16k](https://www.modelscope.cn/models/damo/speech_campplus_sv_zh-cn_16k-common) | ModelScope 上游标注 Apache-2.0。[sherpa-onnx 示例](https://k2-fsa.github.io/sherpa/onnx/c-api/html/speaker_embedding.html) 采用该文件名，[下载页](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models)指向各自的上游许可。[3D-Speaker](https://github.com/modelscope/3D-Speaker) 标注 Apache-2.0，未单独确认转换权重的再分发许可 |

[文件清单](scripts/model_files.json) 固定了 12 个新安装运行文件的字节数和 SHA-256，基于本地通过加载测试的版本。它只用于比对版本和发现损坏，不能证明发布者身份或许可。下载的压缩包可能包含样例音频和其他模型，默认只提取清单内文件，校验通过后删除下载缓存。

## 依赖与可选组件

运行依赖见 [Python 清单](requirements.txt)、[HUD 锁文件](assistant_overlay/pubspec.lock) 和 [控制中心锁文件](control_center/pubspec.lock)。使用者自行安装，未打包第三方运行库。分发二进制前需核对实际解析版本、传递依赖、原生组件以及对应的许可和源码提供要求。

默认使用 macOS 系统语音。源码保留可选的本地语音接口，未附带仿声权重、参考音频或其下载入口。[Piper](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/LICENSING.md) 当前引擎为 GPL-3.0-or-later，音色许可独立；[FFmpeg](https://ffmpeg.org/legal.html) 取决于实际编译配置。两者均未列入默认依赖。若要启用或组合分发，应先完成对应的许可审查。
