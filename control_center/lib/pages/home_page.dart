import '../language.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:window_manager/window_manager.dart';
import '../services/service_factory.dart';
import '../services/platform/macos_voice_assistant_service.dart';
import '../models/log_entry.dart';
import 'speaker_manage_page.dart';
import 'glacier.dart';
import 'particle_core.dart';
import '../services/glacier_panel.dart';

class HomePage extends StatefulWidget {
  final bool autostart;

  const HomePage({super.key, this.autostart = false});

  @override
  State<HomePage> createState() => HomePageState();
}

class HomePageState extends State<HomePage> with WindowListener {
  final _panel = PanelClient();
  PanelState _state = const PanelState('connecting');
  Timer? _poll;
  bool _busy = false, _visible = true, _starting = true;
  int _version = 0, _page = 0;
  StreamSubscription<String>? _output;

  @override
  void onWindowClose() {
    _hide();
    windowManager.hide();
  }

  @override
  void onWindowMinimize() => _hide();
  @override
  void onWindowRestore() => _show();
  @override
  void onWindowFocus() => _show();
  void _hide() {
    _poll?.cancel();
    _version++;
    if (mounted) setState(() => _visible = false);
  }

  void _show() {
    if (!mounted || _visible) return;
    setState(() => _visible = true);
    _refresh();
  }

  Future<void> _refresh([String? action]) async {
    if (!mounted ||
        !_visible ||
        _state.phase == 'permission' ||
        _state.phase == 'denied') {
      return;
    }
    _poll?.cancel();
    final version = ++_version;
    PanelState next;
    try {
      next = await _panel.read(action);
    } catch (_) {
      if (!mounted || version != _version) return;
      if (action != null) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              tr('未能确认操作，请稍后重试', 'Could not confirm this action. Try again.'),
            ),
          ),
        );
      }
      next = PanelState(
        _starting || _service.isRunning ? 'connecting' : 'stopped',
      );
    }
    if (!mounted || version != _version) return;
    if (_state != next) setState(() => _state = next);
    final fast = ['listening', 'thinking', 'speaking'].contains(next.phase);
    _poll = Timer(
      Duration(
        milliseconds: fast
            ? 120
            : next.phase == 'stopped'
            ? 1500
            : 480,
      ),
      _refresh,
    );
  }

  Future<void> _change(String action) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      if (action == 'power') {
        _version++;
        _poll?.cancel();
        if (_service.isRunning) {
          await _stop();
          await _refresh();
        } else {
          await _start();
        }
      } else {
        await _refresh(action);
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  final _service = ServiceFactory.voiceAssistantService;
  final _permissionService = ServiceFactory.permissionService;
  final _logs = <LogEntry>[];
  // 日志上限：只保留最近 N 行，超出时丢弃最旧的，防止无限增长导致内存与重排开销膨胀
  static const int _maxLogs = 1000;
  final _scrollController = ScrollController();
  bool _isRunning = false;
  int _logsParent = 1;
  void _openLogs() => setState(() {
    _logsParent = _page;
    _page = 2;
  });
  (String, String) get _engines {
    final service = _service;
    return service is MacOSVoiceAssistantService ? service.engines : ('—', '—');
  }

  (String, String) _shownEngines = ('—', '—');
  String _statusLabel = '';
  String get _currentLabel {
    final service = _service;
    return service is MacOSVoiceAssistantService ? service.statusLabel : '运行中';
  }

  // 「假全选」标志：虚拟化下无法原生选中屏幕外的行，改为给每一行渲染时刷选中底色。
  // 因底色在 itemBuilder 里按此标志绘制，滚动到任意行都是高亮的，视觉上等同全选。
  bool _allSelected = false;
  ServerSocket? _tcpServer;
  Timer? _statusTimer;
  static const int _notificationPort = 19792;

  // 系统通知插件：由本应用（control_center）弹出，通知图标即本应用 bundle 图标
  final FlutterLocalNotificationsPlugin _notifications =
      FlutterLocalNotificationsPlugin();
  bool _notificationsReady = false;

  @override
  void initState() {
    super.initState();
    windowManager.addListener(this);
    _initNotifications();
    _initializePermissionsAndAutostart();
    _output = _service.outputStream.listen((msg) {
      if (!mounted) return;
      _logs.add(LogEntry(timestamp: DateTime.now(), message: msg));
      if (_logs.length > _maxLogs) {
        _logs.removeRange(0, _logs.length - _maxLogs);
      }
      if (!_visible || _page != 2) return;
      setState(() {});
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (_scrollController.hasClients) {
          _scrollController.animateTo(
            _scrollController.position.maxScrollExtent,
            duration: const Duration(milliseconds: 100),
            curve: Curves.easeOut,
          );
        }
      });
    });
    _startTcpServer();
  }

  Future<void> _initializePermissionsAndAutostart() async {
    var running = await _service.refreshRunningState();
    if (mounted) setState(() => _isRunning = running);
    if (widget.autostart &&
        mounted &&
        !running &&
        await _requestPermissions() &&
        mounted) {
      await _service.start();
      running = await _service.refreshRunningState();
      if (mounted) setState(() => _isRunning = running);
    }
    if (!mounted) return;
    _starting = false;
    _refresh();
    _statusTimer = Timer.periodic(const Duration(seconds: 5), (_) async {
      final actual = await _service.refreshRunningState();
      if (mounted &&
          (_engines != _shownEngines ||
              actual != _isRunning ||
              _currentLabel != _statusLabel)) {
        setState(() {
          _shownEngines = _engines;
          _statusLabel = _currentLabel;
          _isRunning = actual;
        });
      }
    });
  }

  Future<void> _initNotifications() async {
    // flutter_local_notifications 仅支持 macOS/Linux，Windows 上调用会抛
    // LateInitializationError（platform instance 是 late 字段，无 Windows 实现）。
    if (!Platform.isMacOS && !Platform.isLinux) {
      debugPrint('通知初始化: 当前平台不支持系统通知，已跳过');
      return;
    }
    try {
      const darwin = DarwinInitializationSettings(
        requestAlertPermission: false,
        requestSoundPermission: false,
        requestBadgePermission: false,
      );
      const settings = InitializationSettings(macOS: darwin);
      await _notifications.initialize(settings);
      final macPlugin = _notifications
          .resolvePlatformSpecificImplementation<
            MacOSFlutterLocalNotificationsPlugin
          >();
      // Optional notifications must never interrupt voice startup.
      final opts = await macPlugin?.checkPermissions();
      _notificationsReady = opts?.isEnabled ?? false;
    } catch (e) {
      debugPrint('通知初始化失败: $e');
    }
  }

  Future<void> _showSystemNotification(
    String title,
    String text,
    bool sound,
  ) async {
    if (!_notificationsReady) return;
    try {
      final details = NotificationDetails(
        macOS: DarwinNotificationDetails(presentSound: sound),
      );
      // id 用时间戳低位，保证多条通知不互相覆盖
      final id = DateTime.now().millisecondsSinceEpoch & 0x7fffffff;
      await _notifications.show(id, title, text, details);
    } catch (e) {
      debugPrint('弹出通知失败: $e');
    }
  }

  Future<void> _startTcpServer() async {
    try {
      _tcpServer = await ServerSocket.bind('127.0.0.1', _notificationPort);
      _tcpServer!.listen((socket) {
        socket.listen((data) {
          // 必须按 UTF-8 解码：notify_bridge 发的 JSON 含中文，逐字节解码会乱码
          final message = utf8.decode(data, allowMalformed: true).trim();
          // 新协议：一行 JSON {"type":"notify",...} → 弹系统通知（本应用图标）
          if (message.startsWith('{')) {
            try {
              final obj = jsonDecode(message) as Map<String, dynamic>;
              if (obj['type'] == 'notify') {
                _showSystemNotification(
                  (obj['title'] ?? '').toString(),
                  (obj['text'] ?? '').toString(),
                  obj['sound'] != false,
                );
              }
            } catch (_) {}
          }
          socket.add('ok\n'.codeUnits);
          socket.close();
        });
      });
    } catch (e) {
      debugPrint('TCP server error: $e');
    }
  }

  Future<bool> _requestPermissions() async {
    if (!Platform.isMacOS && !Platform.isWindows) return true;
    _poll?.cancel();
    _version++;
    var granted = false;
    try {
      final status = await _permissionService.checkMicrophonePermission();
      if (!mounted) return false;
      granted = status == 'granted';
      if (!granted && status != 'denied') {
        setState(() => _state = const PanelState('permission'));
        granted = await _permissionService.requestMicrophonePermission();
      }
    } catch (error) {
      _service.addLog('麦克风权限检查失败：${error.runtimeType}');
    }
    if (!mounted) return false;
    setState(() => _state = PanelState(granted ? 'connecting' : 'denied'));
    return granted;
  }

  @override
  void dispose() {
    windowManager.removeListener(this);
    _output?.cancel();
    _poll?.cancel();
    _tcpServer?.close();
    _statusTimer?.cancel();
    _service.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  Future<void> _start() async {
    if (_starting || _state.phase == 'permission') return;
    if (!await _requestPermissions()) return;
    await _service.start();
    if (mounted) setState(() => _isRunning = _service.isRunning);
    await _refresh();
  }

  Future<void> _stop() async {
    await _service.stop();
    setState(() => _isRunning = false);
  }

  Future<void> _quitJarvis() async {
    await _forceStop();
    await windowManager.destroy();
  }

  void _clearConsole() {
    setState(() {
      _logs.clear();
      _allSelected = false;
    });
  }

  /// 全选（Cmd/Ctrl+A）：仅置高亮标志，让每行渲染时刷选中底色。
  void _selectAllLogs() {
    if (_page != 2 || _logs.isEmpty || _allSelected) return;
    setState(() => _allSelected = true);
  }

  /// 取消选中（点击控制台或 Esc）。
  void _clearSelection() {
    if (!_allSelected) return;
    setState(() => _allSelected = false);
  }

  /// 复制（Cmd/Ctrl+C）：仅在已全选时，把完整日志缓冲拷进剪贴板。
  void _copySelectedLogs() {
    if (_page != 2 || !_allSelected || _logs.isEmpty) return;
    final text = _logs
        .map((log) => '[${log.formattedTimestamp}] ${log.message}')
        .join('\n');
    Clipboard.setData(ClipboardData(text: text));
  }

  Future<void> handleTrayAction(String action) async {
    switch (action) {
      case 'settings':
        setState(() => _page = 1);
        break;
      case 'start':
        await _start();
        break;
      case 'stop':
        await _forceStop();
        break;
      case 'quit':
        await _forceStop();
        await windowManager.destroy();
        break;
    }
  }

  Future<void> _forceStop() async {
    if (Platform.isMacOS) {
      final service = _service as dynamic;
      await service.forceCleanup();
    } else if (Platform.isWindows) {
      final service = _service as dynamic;
      await service.forceCleanup();
    } else {
      await _service.stop();
    }
    if (mounted) setState(() => _isRunning = false);
  }

  @override
  Widget build(BuildContext context) {
    return Shortcuts(
      shortcuts: {
        LogicalKeySet(LogicalKeyboardKey.control, LogicalKeyboardKey.keyR):
            StartIntent(),
        LogicalKeySet(LogicalKeyboardKey.control, LogicalKeyboardKey.keyS):
            StopIntent(),
        // 全选 / 复制 / 取消选中：macOS 用 Cmd，Windows/Linux 用 Ctrl
        LogicalKeySet(LogicalKeyboardKey.meta, LogicalKeyboardKey.keyA):
            SelectAllLogsIntent(),
        LogicalKeySet(LogicalKeyboardKey.control, LogicalKeyboardKey.keyA):
            SelectAllLogsIntent(),
        LogicalKeySet(LogicalKeyboardKey.meta, LogicalKeyboardKey.keyC):
            CopyLogsIntent(),
        LogicalKeySet(LogicalKeyboardKey.control, LogicalKeyboardKey.keyC):
            CopyLogsIntent(),
        LogicalKeySet(LogicalKeyboardKey.escape): ClearSelectionIntent(),
      },
      child: Actions(
        actions: {
          StartIntent: CallbackAction<StartIntent>(
            onInvoke: (_) {
              if (!_isRunning) _start();
              return null;
            },
          ),
          StopIntent: CallbackAction<StopIntent>(
            onInvoke: (_) {
              if (_isRunning) _stop();
              return null;
            },
          ),
          SelectAllLogsIntent: CallbackAction<SelectAllLogsIntent>(
            onInvoke: (_) {
              _selectAllLogs();
              return null;
            },
          ),
          CopyLogsIntent: CallbackAction<CopyLogsIntent>(
            onInvoke: (_) {
              _copySelectedLogs();
              return null;
            },
          ),
          ClearSelectionIntent: CallbackAction<ClearSelectionIntent>(
            onInvoke: (_) {
              _clearSelection();
              return null;
            },
          ),
        },
        child: Focus(
          autofocus: true,
          child: Scaffold(
            backgroundColor: night,
            body: DecoratedBox(
              decoration: const BoxDecoration(
                gradient: RadialGradient(
                  center: Alignment(0, -.17),
                  radius: .68,
                  colors: [
                    Color(0xff00373b),
                    Color(0xff001619),
                    night,
                    Colors.black,
                  ],
                ),
              ),
              child: CustomPaint(
                painter: _page == 0 ? const EdgeTexture() : null,
                child: Column(
                  children: [
                    Container(
                      height: 54,
                      margin: const EdgeInsets.symmetric(horizontal: 14),
                      child: Stack(
                        children: [
                          Positioned.fill(
                            child: GestureDetector(
                              behavior: HitTestBehavior.translucent,
                              onPanStart: (_) => windowManager.startDragging(),
                            ),
                          ),
                          Row(
                            children: [
                              const SizedBox(width: 76),
                              Text(
                                [
                                  'Jarvis',
                                  tr('设置', 'Settings'),
                                  tr('运行日志', 'Logs'),
                                ][_page],
                                style: const TextStyle(
                                  color: ink,
                                  fontSize: 16,
                                  fontWeight: FontWeight.w400,
                                ),
                              ),
                              const Spacer(),
                              if (_page == 0) ...[
                                Icon(
                                  Icons.circle,
                                  color: _online ? aqua : mutedInk,
                                  size: 6,
                                ),
                                const SizedBox(width: 9),
                                Text(
                                  _online
                                      ? (_state.phase == 'standby'
                                            ? _state.copy.$1
                                            : tr('在线', 'Online'))
                                      : tr('离线', 'Offline'),
                                  style: const TextStyle(
                                    color: mutedInk,
                                    fontSize: 13,
                                  ),
                                ),
                                const SizedBox(width: 12),
                              ],
                              IconButton(
                                tooltip: _page == 0
                                    ? tr('设置', 'Settings')
                                    : tr('返回', 'Back'),
                                color: ink,
                                iconSize: 20,
                                onPressed: () => setState(() {
                                  _allSelected = false;
                                  _page = switch (_page) {
                                    0 => 1,
                                    2 => _logsParent,
                                    _ => 0,
                                  };
                                }),
                                icon: Icon(
                                  _page == 0
                                      ? Icons.settings_outlined
                                      : Icons.arrow_back_ios_new_rounded,
                                ),
                              ),
                            ],
                          ),
                        ],
                      ),
                    ),
                    Expanded(
                      child: _page == 0
                          ? TickerMode(
                              enabled: _visible,
                              child: GlacierHome(
                                state: _state,

                                recognizer: _online ? _engines.$1 : '—',
                                engine: _online ? _engines.$2 : '—',

                                pause:
                                    _busy ||
                                        _starting ||
                                        _state.phase == 'connecting'
                                    ? null
                                    : () => _change('power'),
                                mute: _busy || !_isRunning
                                    ? null
                                    : () => _change(
                                        _state.muted ? 'unmute' : 'mute',
                                      ),
                                dnd: _busy || !_isRunning
                                    ? null
                                    : () => _change(
                                        _state.userDnd ? 'resume' : 'dnd',
                                      ),
                              ),
                            )
                          : _page == 1
                          ? _settings()
                          : Column(
                              children: [
                                Row(
                                  mainAxisAlignment: MainAxisAlignment.center,
                                  children: [
                                    TextButton(
                                      onPressed: _selectAllLogs,
                                      child: Text(tr('全选', 'Select all')),
                                    ),
                                    TextButton(
                                      onPressed: _copySelectedLogs,
                                      child: Text(tr('复制所选', 'Copy selection')),
                                    ),
                                    TextButton(
                                      onPressed: _clearConsole,
                                      child: Text(tr('清空日志', 'Clear logs')),
                                    ),
                                  ],
                                ),
                                Expanded(child: _buildLogConsole()),
                              ],
                            ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  bool get _online => [
    'standby',
    'listening',
    'speaking',
    'thinking',
    'dnd',
  ].contains(_state.phase);
  Widget _settings() {
    final enabled = _isRunning && !_busy;
    return Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 490),
        child: ListView(
          padding: const EdgeInsets.fromLTRB(18, 6, 18, 18),
          children: [
            Material(
              color: const Color(0xff101e20),
              borderRadius: BorderRadius.circular(22),
              clipBehavior: Clip.antiAlias,
              child: Column(
                children: [
                  ListTile(
                    leading: const Icon(Icons.language),
                    title: Text(tr('界面语言', 'Interface language')),
                    trailing: DropdownButton<bool>(
                      value: english.value,
                      underline: const SizedBox.shrink(),
                      items: const [
                        DropdownMenuItem(value: false, child: Text('简体中文')),
                        DropdownMenuItem(value: true, child: Text('English')),
                      ],
                      onChanged: (value) async {
                        if (value == null) return;
                        try {
                          await setLanguage(value);
                        } on FileSystemException {
                          if (mounted) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(
                                content: Text(
                                  tr('无法保存语言设置', 'Could not save language'),
                                ),
                              ),
                            );
                          }
                        }
                      },
                    ),
                  ),
                  ListTile(
                    leading: const Icon(Icons.fingerprint),
                    title: Text(tr('声纹管理', 'Voiceprints')),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(
                        builder: (_) =>
                            SpeakerManagePage(onLog: _service.addLog),
                      ),
                    ),
                  ),
                  ListTile(
                    leading: const Icon(Icons.timer_outlined),
                    title: Text(tr('自动待机', 'Auto standby')),
                    trailing: DropdownButton<int>(
                      value: _state.seconds,
                      underline: const SizedBox.shrink(),
                      items: [
                        for (final n in [15, 30, 60])
                          DropdownMenuItem(
                            value: n,
                            child: Text(tr('$n 秒', '$n s')),
                          ),
                      ],
                      onChanged: enabled ? (n) => _change('idle/$n') : null,
                    ),
                  ),
                  SwitchListTile(
                    secondary: const Icon(Icons.volume_up_outlined),
                    title: Text(tr('语音播报', 'Voice reply')),
                    value: !_state.muted,
                    onChanged: enabled
                        ? (v) => _change(v ? 'unmute' : 'mute')
                        : null,
                  ),
                  ListTile(
                    leading: const Icon(Icons.receipt_long_outlined),
                    title: Text(tr('运行日志', 'Logs')),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: _openLogs,
                  ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.all(12),
              child: Text(
                tr(
                  '待机时长和播报设置在语音核心重启后恢复默认。关闭窗口后，Jarvis 仍在菜单栏运行。',
                  'Standby and voice reply reset on restart. Jarvis stays in the menu bar when you close this window.',
                ),
                style: const TextStyle(color: Color(0xffa0babd), fontSize: 13),
              ),
            ),
            Center(
              child: TextButton.icon(
                onPressed: _quitJarvis,
                icon: const Icon(Icons.power_settings_new),
                label: Text(tr('完全退出 Jarvis', 'Quit Jarvis')),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildLogConsole() {
    return Container(
      margin: const EdgeInsets.all(24),
      decoration: BoxDecoration(
        color: const Color(0xFF1E1E1E),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.grey.shade800),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            child: Text(
              tr('控制台输出', 'Console'),
              style: TextStyle(
                color: Colors.grey.shade400,
                fontSize: 12,
                fontWeight: FontWeight.w500,
              ),
            ),
          ),
          const Divider(height: 1, color: Colors.grey),
          Expanded(
            child: _logs.isEmpty
                ? Center(
                    child: Text(
                      tr('暂无日志输出', 'No logs yet'),
                      style: TextStyle(color: Colors.grey.shade600),
                    ),
                  )
                : GestureDetector(
                    // 点击控制台空白处取消「全选」高亮
                    onTap: _clearSelection,
                    behavior: HitTestBehavior.opaque,
                    child: ListView.builder(
                      controller: _scrollController,
                      padding: const EdgeInsets.all(16),
                      itemCount: _logs.length,
                      itemBuilder: (context, index) {
                        final log = _logs[index];
                        return Container(
                          color: _allSelected ? const Color(0x553B82F6) : null,
                          child: Text(
                            '[${log.formattedTimestamp}] ${log.message}',
                            style: const TextStyle(
                              fontFamily: 'monospace',
                              fontSize: 12,
                              color: Color(0xFFE0E0E0),
                            ),
                          ),
                        );
                      },
                    ),
                  ),
          ),
        ],
      ),
    );
  }
}

class StartIntent extends Intent {}

class StopIntent extends Intent {}

class SelectAllLogsIntent extends Intent {}

class CopyLogsIntent extends Intent {}

class ClearSelectionIntent extends Intent {}
