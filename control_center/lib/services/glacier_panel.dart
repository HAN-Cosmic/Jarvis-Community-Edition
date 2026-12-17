import '../language.dart';
import 'dart:convert';
import 'dart:io';

class PanelState {
  final String phase;
  final double level;
  final bool muted, reserved, userDnd;
  final int seconds;
  const PanelState(
    this.phase, {
    this.level = 0,
    this.muted = false,
    this.reserved = false,
    this.userDnd = false,
    this.seconds = 30,
  });

  @override
  bool operator ==(Object other) =>
      other is PanelState &&
      phase == other.phase &&
      level == other.level &&
      muted == other.muted &&
      reserved == other.reserved &&
      userDnd == other.userDnd &&
      seconds == other.seconds;

  @override
  int get hashCode =>
      Object.hash(phase, level, muted, reserved, userDnd, seconds);

  factory PanelState.decode(Map<String, dynamic> data) {
    if (data['service'] != 'jarvis-community-voice' ||
        data['running'] != true) {
      throw const FormatException('No active Jarvis service');
    }
    return PanelState(
      data['phase'] as String,
      level: (data['level'] as num).toDouble().clamp(0, 1),
      muted: data['muted'] == true,
      reserved: data['reserved'] == true,
      userDnd: data['user_dnd'] == true,
      seconds: data['idle_seconds'] as int,
    );
  }

  (String, String) get copy => english.value
      ? switch (phase) {
          'standby' => ('Ready', 'Say “Hey Jarvis” or “Hi Jarvis”'),
          'listening' => (
            'Listening',
            'Return to standby after $seconds seconds',
          ),
          'thinking' => ('Thinking', 'Processing your request'),
          'speaking' => (
            'Speaking',
            muted ? 'Muted · See the captions' : 'Jarvis is replying',
          ),
          'dnd' =>
            reserved
                ? (
                    'Enrolling voiceprint',
                    'The microphone will be released when finished',
                  )
                : ('Do not disturb', 'Wake word paused'),
          'stopped' => ('Paused', 'Turn on Wake word to resume'),
          'error' => ('Startup failed', 'Check the logs in Settings'),
          'permission' => (
            'Microphone access',
            'Choose Allow in the macOS dialog',
          ),
          'denied' => (
            'Microphone disabled',
            'Enable Jarvis in System Settings → Privacy & Security → Microphone',
          ),
          'connecting' => ('Connecting', 'Waiting for the voice engine'),
          _ => ('Preparing', 'Waiting for the microphone'),
        }
      : switch (phase) {
          'standby' => ('等待唤醒', '说「嗨，贾维斯」或「Hey Jarvis」'),
          'listening' => ('正在聆听', '说「退下」或静默 $seconds 秒结束对话'),
          'thinking' => ('思考中', '正在处理你的请求'),
          'speaking' => ('正在回答', muted ? '播报已静音，请查看字幕' : 'Jarvis 正在播报'),
          'dnd' => reserved ? ('声纹录入中', '录入结束后自动释放麦克风') : ('勿扰模式', '语音唤醒已暂停'),
          'stopped' => ('已暂停', '恢复聆听后即可语音唤醒'),
          'error' => ('启动失败', '请在设置中查看运行日志'),
          'permission' => ('等待麦克风授权', '请在 macOS 弹窗中选择「允许」'),
          'denied' => ('麦克风未授权', '请在系统设置 → 隐私与安全性 → 麦克风中开启 Jarvis'),
          'connecting' => ('正在连接', '等待语音核心就绪'),
          _ => ('正在准备', '等待麦克风就绪'),
        };
}

class PanelClient {
  Future<PanelState> read([String? action]) async {
    final client = HttpClient()..findProxy = (_) => 'DIRECT';
    try {
      final uri = Uri.parse(
        'http://127.0.0.1:19790/panel${action == null ? "" : "/$action"}',
      );
      final req = await client
          .openUrl(action == null ? 'GET' : 'POST', uri)
          .timeout(const Duration(seconds: 1));
      req.followRedirects = false;
      req.headers.set('X-Jarvis-Panel', '1');
      final res = await req.close().timeout(const Duration(seconds: 2));
      if (res.statusCode != 200) throw const HttpException('Panel unavailable');
      final body = await res
          .transform(utf8.decoder)
          .join()
          .timeout(const Duration(seconds: 1));
      return PanelState.decode(jsonDecode(body) as Map<String, dynamic>);
    } finally {
      client.close(force: true);
    }
  }
}
