import 'dart:async';
import 'dart:convert';
import 'dart:io';
import '../base/speaker_service_base.dart';
import 'macos_project_path.dart';

class MacOSSpeakerService implements SpeakerServiceBase {
  final String? _projectPathOverride;

  MacOSSpeakerService({String? projectPath})
    : _projectPathOverride = projectPath;

  String get _expandedPath => _projectPathOverride ?? resolveMacOSProjectPath();

  String get _venvPythonPath => '$_expandedPath/venv/bin/python';
  String get _soundDir => '$_expandedPath/data/enrollment';
  String get _speakersFile => '$_soundDir/speakers.json';

  @override
  Future<List<String>> loadSpeakers() async {
    final file = File(_speakersFile);
    if (!await file.exists()) return [];
    final content = await file.readAsString();
    final List<dynamic> speakers = jsonDecode(content);
    return speakers.map((s) => s['name'] as String).toList();
  }

  @override
  Stream<String> enrollSpeakerStream() async* {
    final python = File(_venvPythonPath);
    final script = File('$_expandedPath/scripts/enroll_speaker.py');
    if (!await python.exists()) {
      throw StateError('声纹录入无法启动：未找到 Python 运行时 $_venvPythonPath');
    }
    if (!await script.exists()) {
      throw StateError('声纹录入无法启动：未找到录入脚本 ${script.path}');
    }

    final process = await Process.start(_venvPythonPath, [
      script.path,
    ], workingDirectory: _expandedPath);

    final output = StreamController<String>();
    var openStreams = 2;
    void closeWhenBothStreamsFinish() {
      openStreams -= 1;
      if (openStreams == 0) output.close();
    }

    process.stdout
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(
          output.add,
          onError: output.addError,
          onDone: closeWhenBothStreamsFinish,
        );
    process.stderr
        .transform(utf8.decoder)
        .transform(const LineSplitter())
        .listen(
          output.add,
          onError: output.addError,
          onDone: closeWhenBothStreamsFinish,
        );

    await for (final line in output.stream) {
      final message = line.trim();
      if (message.isNotEmpty) yield message;
    }

    final exitCode = await process.exitCode;
    if (exitCode != 0) {
      throw StateError('声纹录入失败（退出码：$exitCode）');
    }
  }

  @override
  Future<void> deleteSpeaker(String name) async {
    await _manageRegistry(['--delete=$name']);
  }

  @override
  Future<void> clearAllSpeakers() async {
    await _manageRegistry(['--clear']);
  }

  Future<void> _manageRegistry(List<String> arguments) async {
    final result = await Process.run(_venvPythonPath, [
      '$_expandedPath/scripts/enroll_speaker.py',
      ...arguments,
    ], workingDirectory: _expandedPath);
    if (result.exitCode != 0) {
      throw StateError(result.stderr.toString().trim());
    }
  }
}
