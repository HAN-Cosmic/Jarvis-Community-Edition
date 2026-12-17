import 'dart:async';
import 'dart:convert';
import 'dart:io';
import '../base/voice_assistant_service_base.dart';
import 'macos_project_path.dart';

class MacOSVoiceAssistantService implements VoiceAssistantServiceBase {
  Process? _pythonProcess;
  final Uri _statusUri;
  final _outputController = StreamController<String>.broadcast();
  bool _shouldKeepRunning = false;
  Timer? _monitorTimer;
  bool _processExited = false;
  bool _isStarting = false;
  bool _isProbing = false;
  bool _externalRunning = false;
  int? _runtimePid;
  (String, String) engines = ('—', '—');
  String statusLabel = '正在准备语音模型';
  Completer<void>? _startCompleter;

  MacOSVoiceAssistantService({Uri? statusUri})
    : _statusUri = statusUri ?? Uri.parse('http://127.0.0.1:19790/status');

  @override
  Stream<String> get outputStream => _outputController.stream;
  @override
  bool get isRunning =>
      (_pythonProcess != null && !_processExited) || _externalRunning;

  String get expandedPath => resolveMacOSProjectPath();

  @override
  Future<bool> refreshRunningState() async {
    if (_isProbing) return isRunning;
    _isProbing = true;
    final client = HttpClient()..findProxy = (_) => 'DIRECT';
    try {
      final request = await client
          .getUrl(_statusUri)
          .timeout(const Duration(seconds: 1));
      final response = await request.close().timeout(
        const Duration(seconds: 1),
      );
      final body = await utf8.decoder.bind(response).join();
      if (response.statusCode != 200) throw const FormatException();
      final status = jsonDecode(body) as Map<String, dynamic>;
      final valid = status['service'] == 'jarvis-community-voice';
      _externalRunning = valid && status['running'] == true;
      engines = _externalRunning
          ? (
              switch (status['final_asr_provider']) {
                'sensevoice' => 'SenseVoice',
                'doubao' => '豆包',
                _ => '—',
              },
              switch (status['engine']) {
                'codex' => 'Codex',
                'claude' => 'Claude',
                'deepseek' => 'DeepSeek',
                _ => '—',
              },
            )
          : ('—', '—');
      if (_externalRunning) {
        statusLabel = status['dnd'] == true
            ? '免打扰'
            : status['audio_capture_healthy'] != true
            ? '正在准备麦克风'
            : status['processing'] == true
            ? '正在处理'
            : status['awake'] == true
            ? '连续对话中'
            : '待机 · 说 Hi Jarvis 或 Hey Jarvis 唤醒';
      }
      _runtimePid = _externalRunning && status['pid'] is int
          ? status['pid'] as int
          : null;
    } catch (_) {
      _externalRunning = false;
      engines = ('—', '—');
      statusLabel = '正在连接语音核心';
      _runtimePid = null;
    } finally {
      client.close(force: true);
      _isProbing = false;
    }
    return isRunning;
  }

  @override
  Future<void> start() async {
    if (_isStarting) return;
    if (await refreshRunningState()) {
      _shouldKeepRunning = true;
      _addLog('语音助手已在运行 (PID: ${_runtimePid ?? '未知'})');
      _startMonitoringTimer();
      return;
    }
    _isStarting = true;
    _shouldKeepRunning = true;
    _processExited = false;
    _startCompleter = Completer<void>();

    if (!_shouldKeepRunning) {
      _isStarting = false;
      _startCompleter?.complete();
      return;
    }

    _addLog('正在启动语音助手...');

    try {
      _pythonProcess = await Process.start(
        '/bin/bash',
        ['scripts/start.sh'],
        workingDirectory: expandedPath,
        environment: {
          'JARVIS_PARENT_PID': pid.toString(),
          'JARVIS_HOST': File(Platform.resolvedExecutable).parent.parent.path,
        },
      );

      if (!_shouldKeepRunning) {
        _pythonProcess!.kill();
        _pythonProcess = null;
        _processExited = true;
        _isStarting = false;
        _addLog('语音助手已停止');
        _startCompleter?.complete();
        return;
      }

      _pythonProcess!.stdout.transform(utf8.decoder).listen((data) {
        final output = data.trim();
        if (output.isNotEmpty) _addLog(output);
      });

      _pythonProcess!.stderr.transform(utf8.decoder).listen((data) {
        final output = data.trim();
        if (output.isNotEmpty) _addLog(output);
      });

      _pythonProcess!.exitCode.then((code) {
        _processExited = true;
        _externalRunning = false;
        _runtimePid = null;
        if (_shouldKeepRunning) {
          _addLog('语音助手进程已退出 (code: $code)');
        }
      });

      _addLog('语音助手已启动 (PID: ${_pythonProcess!.pid})');
    } catch (e) {
      if (!_shouldKeepRunning) {
        _isStarting = false;
        _startCompleter?.complete();
        return;
      }
      _addLog('启动失败: $e');
    }

    _isStarting = false;
    if (_shouldKeepRunning) {
      _startMonitoringTimer();
    }
    _startCompleter?.complete();
  }

  @override
  Future<void> stop() async {
    _shouldKeepRunning = false;
    _isStarting = false;
    _monitorTimer?.cancel();
    _monitorTimer = null;

    if (_startCompleter != null && !_startCompleter!.isCompleted) {
      await _startCompleter!.future;
    }

    _addLog('正在停止语音助手...');

    await _requestGracefulShutdown();
    if (_pythonProcess != null) {
      _pythonProcess!.kill(ProcessSignal.sigterm);
      _pythonProcess = null;
    }
    _externalRunning = false;
    _runtimePid = null;
    _processExited = true;

    await _killJarvisOverlay();

    _addLog('语音助手已停止');
  }

  @override
  Future<void> forceCleanup() async {
    _shouldKeepRunning = false;
    _monitorTimer?.cancel();
    _monitorTimer = null;
    _processExited = true;

    await _requestGracefulShutdown();
    if (_pythonProcess != null) {
      _pythonProcess!.kill(ProcessSignal.sigterm);
      _pythonProcess = null;
    }
    _externalRunning = false;
    _runtimePid = null;

    await _killJarvisOverlay();
  }

  Future<void> _requestGracefulShutdown() async {
    final client = HttpClient()..findProxy = (_) => 'DIRECT';
    try {
      final request = await client
          .postUrl(_statusUri.replace(path: '/shutdown'))
          .timeout(const Duration(seconds: 1));
      final response = await request.close().timeout(
        const Duration(seconds: 1),
      );
      await response.drain<void>();
      if (response.statusCode == 200) {
        for (var attempt = 0; attempt < 20; attempt++) {
          await Future<void>.delayed(const Duration(milliseconds: 100));
          if (!await refreshRunningState()) return;
        }
      }
    } catch (_) {
      // Older runtimes do not expose /shutdown. The scoped PID cleanup below
      // remains the compatibility fallback.
    } finally {
      client.close(force: true);
    }
  }

  void _startMonitoringTimer() {
    _monitorTimer?.cancel();
    _monitorTimer = Timer.periodic(const Duration(seconds: 5), (timer) async {
      final running = await refreshRunningState();
      if (_shouldKeepRunning && !running && !_isStarting) {
        _addLog('检测到语音助手已停止，正在重启...');
        await start();
      }
    });
  }

  Future<void> _killJarvisOverlay() async {
    await Process.run('/usr/bin/osascript', [
      '-e',
      'if application id "org.community.jarvis.overlay" is running then tell application id "org.community.jarvis.overlay" to quit',
    ]);
  }

  void _addLog(String message) {
    _outputController.add(message);
  }

  @override
  void addLog(String message) {
    _outputController.add(message);
  }

  @override
  void dispose() {
    _monitorTimer?.cancel();
    _outputController.close();
  }
}
