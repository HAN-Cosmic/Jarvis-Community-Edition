# 参与开发 · Contributing

从干净的分支开始。每次提交聚焦一个问题，说明复现步骤、预期行为和验证结果。用虚构文本或合成信号编写回归测试。提交前检查暂存的文件名和内容，排除本地配置、日志、录音、声纹和权重。界面截图请使用固定示例数据。

Start from a clean branch. Keep each change focused. Describe the failure, expected behavior and verification. Use synthetic fixtures. Review the staged diff and exclude local settings, logs, audio, voiceprints and weights. Use fictional data for screenshots.

## 本地检查 · Local checks

Use Python 3.11 on macOS. These tests need neither an API key nor enrolled speech. 运行测试无需 API 密钥或真人声纹。

```bash
python3.11 -m venv venv
venv/bin/python -m pip install -r requirements.txt 'pytest>=9,<10'
venv/bin/python -m compileall -q src scripts tests
venv/bin/python -m pytest -q
```

For UI changes, run the following from the repository root. 界面变更请在仓库根目录执行以下检查。

```bash
for app in assistant_overlay control_center; do
  (cd "$app" && flutter pub get && flutter analyze --no-fatal-infos && flutter test && flutter build macos --release) || exit 1
done
```

## 必须保留的边界 · Required boundaries

- 每条电脑指令都要独立验证说话人。退出、关闭及受控文字输入须由用户实体点击确认。验证失败不得执行。
- 云端只负责文本问答。不要增加工具、任意命令执行、自动切换服务或未授权音频上传。
- Verify the speaker for each computer action. Require a physical confirmation for quitting, closing, or text entry. Reject failed verification.
- Keep cloud answers separate from local actions. Do not add tools, arbitrary commands, provider fallback, or unapproved audio uploads.

请在 PR 中说明无法实测的部分。Report untested scenarios explicitly. See [SECURITY.md](SECURITY.md) for private reports.
