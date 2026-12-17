import 'package:flutter/material.dart';
import '../language.dart';
import '../services/glacier_panel.dart';
import 'particle_core.dart';

const ink = Color(0xfff1ffff);
const mutedInk = Color(0xffa0babd);
const night = Color(0xff010505);

class GlacierHome extends StatelessWidget {
  final PanelState state;
  final VoidCallback? pause, mute, dnd;
  final String recognizer, engine;
  const GlacierHome({
    super.key,
    required this.state,
    this.pause,
    this.mute,
    this.dnd,
    this.recognizer = '—',
    this.engine = '—',
  });

  Widget toggle(String name, bool on, VoidCallback? action, String tip) {
    final color = action == null
        ? const Color(0xff638081)
        : on
        ? aqua
        : mutedInk;
    return Tooltip(
      message: tip,
      child: Semantics(
        toggled: on,
        enabled: action != null,
        button: true,
        child: InkWell(
          onTap: action,
          borderRadius: BorderRadius.circular(20),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 19, vertical: 8),
            decoration: BoxDecoration(
              color: on ? aqua.withValues(alpha: .065) : null,
              borderRadius: BorderRadius.circular(20),
              border: Border.all(
                color: color.withValues(alpha: on ? 0.77 : .5),
                width: .8,
              ),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.circle, size: 7, color: color),
                const SizedBox(width: 10),
                Text(
                  name,
                  style: TextStyle(
                    color: color,
                    fontSize: 13,
                    fontWeight: FontWeight.w400,
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final (title, hint) = state.copy;
    final ready = state.phase == 'standby';
    final denied = state.phase == 'denied';
    final wake = [
      'standby',
      'listening',
      'thinking',
      'speaking',
      'preparing',
    ].contains(state.phase);
    final locked =
        state.reserved || ['permission', 'connecting'].contains(state.phase);
    return LayoutBuilder(
      builder: (context, box) {
        final compact = box.maxHeight < 500;
        return Column(
          children: [
            Expanded(child: ParticleCore(state: state)),
            Tooltip(
              message: ready ? hint : '',
              child: Text(
                ready ? tr('你好，我是贾维斯', 'Hello, I am JARVIS.') : title,
                textAlign: TextAlign.center,
                style: TextStyle(
                  fontWeight: FontWeight.w600,
                  fontSize: compact ? 20 : 27,
                  color: ink,
                  letterSpacing: 1,
                ),
              ),
            ),
            const SizedBox(height: 4),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16),
              child: Text(
                ready ? tr('Hello, I am JARVIS.', '你好，我是贾维斯') : hint,
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: ready ? ink : mutedInk,
                  fontSize: compact ? 14 : 18,
                  letterSpacing: .4,
                ),
              ),
            ),
            SizedBox(height: compact ? 14 : 23),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 18),
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: Row(
                  children: [
                    toggle(
                      denied ? tr('重新检查', 'Retry') : tr('唤醒监听', 'Wake word'),
                      wake,
                      locked
                          ? null
                          : state.userDnd
                          ? dnd
                          : pause,
                      denied
                          ? tr('重新检查麦克风权限', 'Check microphone permission')
                          : state.userDnd
                          ? tr('退出勿扰', 'Turn off Do not disturb')
                          : wake
                          ? tr('暂停聆听', 'Pause listening')
                          : tr('恢复聆听', 'Resume listening'),
                    ),
                    const SizedBox(width: 22),
                    toggle(
                      tr('语音播报', 'Voice reply'),
                      !state.muted,
                      mute,
                      state.muted
                          ? tr('恢复语音播报', 'Enable voice reply')
                          : tr('静音下一段及后续播报', 'Mute voice reply'),
                    ),
                    const SizedBox(width: 22),
                    toggle(
                      tr('勿扰模式', 'Do not disturb'),
                      state.userDnd,
                      state.reserved ? null : dnd,
                      state.userDnd
                          ? tr('退出勿扰模式', 'Turn off Do not disturb')
                          : tr('勿扰模式', 'Do not disturb'),
                    ),
                  ],
                ),
              ),
            ),
            Align(
              alignment: Alignment.center,
              child: Padding(
                padding: EdgeInsets.fromLTRB(12, compact ? 10 : 15, 12, 12),
                child: Text(
                  'Zipformer · $recognizer · $engine · 48 kHz',
                  style: const TextStyle(
                    fontSize: 10,
                    fontFamily: 'Menlo',
                    color: mutedInk,
                  ),
                ),
              ),
            ),
          ],
        );
      },
    );
  }
}
