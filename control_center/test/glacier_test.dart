import 'dart:io';
import 'package:control_center/language.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:control_center/pages/glacier.dart';
import 'package:control_center/pages/particle_core.dart';
import 'package:control_center/services/glacier_panel.dart';

void main() {
  test('only active Jarvis may provide the panel state', () {
    expect(
      () => PanelState.decode({'running': true, 'service': 'other'}),
      throwsFormatException,
    );
    final state = PanelState.decode({
      'service': 'jarvis-community-voice',
      'running': true,
      'phase': 'listening',
      'level': 1.3,
      'idle_seconds': 15,
    });
    expect(state.level, 1);
    expect(state.copy.$2, contains('15 秒'));
  });
  test('equal snapshots skip rebuilding without masking controls', () {
    final initial = PanelState('standby');
    expect(initial, PanelState('standby'));
    for (final change in const [
      PanelState('listening'),
      PanelState('standby', level: .2),
      PanelState('standby', muted: true),
      PanelState('standby', reserved: true),
      PanelState('standby', userDnd: true),
      PanelState('standby', seconds: 15),
    ]) {
      expect(change, isNot(initial));
    }
  });

  testWidgets('particles stop for reduced motion and inactive phases', (
    tester,
  ) async {
    Future<void> show(
      String phase, {
      double level = 0,
      bool reduce = false,
    }) async {
      await tester.pumpWidget(
        MediaQuery(
          data: MediaQueryData(disableAnimations: reduce),
          child: Directionality(
            textDirection: TextDirection.ltr,
            child: ParticleCore(state: PanelState(phase, level: level)),
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 200));
    }

    ParticlePainter painter() => tester
        .widgetList<CustomPaint>(find.byType(CustomPaint))
        .map((widget) => widget.painter)
        .whereType<ParticlePainter>()
        .single;
    for (final phase in [
      'standby',
      'thinking',
      'listening',
      'speaking',
      'dnd',
      'stopped',
      'connecting',
      'error',
    ]) {
      await show(phase);
      final before = painter().phase.value;
      await tester.pump(const Duration(milliseconds: 240));
      expect(
        painter().phase.value != before,
        ['standby', 'thinking', 'listening', 'speaking'].contains(phase),
        reason: phase,
      );
    }
    await show('thinking', reduce: true);
    final before = painter().phase.value;
    await tester.pump(const Duration(milliseconds: 240));
    expect(painter().phase.value, before);
    await show('listening', level: 1);
    expect(painter().level, 1);
    await show('dnd');
    expect(painter().level, 0);
  });

  testWidgets(
    'particles advance on each 60 Hz frame without jumping on resume',
    (tester) async {
      Future<void> show(String state, {bool visible = true}) =>
          tester.pumpWidget(
            Directionality(
              textDirection: TextDirection.ltr,
              child: MediaQuery(
                data: const MediaQueryData(),
                child: TickerMode(
                  enabled: visible,
                  child: ParticleCore(state: PanelState(state)),
                ),
              ),
            ),
          );
      double phase() => tester
          .widgetList<CustomPaint>(find.byType(CustomPaint))
          .map((widget) => widget.painter)
          .whereType<ParticlePainter>()
          .single
          .phase
          .value;
      const frame = Duration(microseconds: 16667);
      for (final state in ['standby', 'listening', 'speaking', 'thinking']) {
        await show(state);
        final seconds = state == 'standby'
            ? 32
            : state == 'thinking'
            ? 7
            : 14;
        for (int i = 0; i < 5; i++) {
          final before = phase();
          await tester.pump(frame);
          expect(
            phase() - before,
            closeTo(.016667 / seconds, .000001),
            reason: state,
          );
        }
      }
      await show('standby', visible: false);
      final frozen = phase();
      await tester.pump(frame); // Drain the last frame requested before hiding.
      expect(tester.binding.hasScheduledFrame, isFalse);
      await tester.pump(const Duration(seconds: 20));
      await show('standby');
      expect(phase(), frozen);
      await tester.pump(frame);
      expect(phase() - frozen, closeTo(.016667 / 32, .000001));
    },
  );

  testWidgets('small window states and controls', (tester) async {
    await tester.binding.setSurfaceSize(const Size(530, 406));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    final calls = <String>[];
    Future<void> show(PanelState state) async {
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: GlacierHome(
              state: state,
              pause: () => calls.add('pause'),
              mute: () => calls.add('mute'),
              dnd: () => calls.add('dnd'),
            ),
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 180));
      if (state.phase == 'standby') {
        expect(find.text('你好，我是贾维斯'), findsOneWidget);
        expect(find.text('Hello, I am JARVIS.'), findsOneWidget);
        expect(find.byTooltip(state.copy.$2), findsOneWidget);
      } else {
        expect(find.text(state.copy.$1), findsNWidgets(state.userDnd ? 2 : 1));
      }
      expect(tester.takeException(), isNull);
    }

    bool wakeEnabled() =>
        tester
            .widget<InkWell>(
              find.ancestor(
                of: find.text('唤醒监听'),
                matching: find.byType(InkWell),
              ),
            )
            .onTap !=
        null;
    for (final phase in [
      'preparing',
      'listening',
      'thinking',
      'speaking',
      'stopped',
      'standby',
    ]) {
      await show(PanelState(phase, level: .8));
    }
    await show(const PanelState('permission'));
    expect(wakeEnabled(), isFalse);
    await show(const PanelState('denied'));
    expect(find.text('重新检查'), findsOneWidget);
    await show(const PanelState('standby'));
    await tester.tap(find.text('唤醒监听'));
    await tester.tap(find.byTooltip('静音下一段及后续播报'));
    await tester.tap(find.byTooltip('勿扰模式'));
    await show(const PanelState('dnd', userDnd: true));
    await tester.tap(find.text('唤醒监听'));
    expect(calls, ['pause', 'mute', 'dnd', 'dnd']);
    await show(const PanelState('dnd', reserved: true));
    expect(wakeEnabled(), isFalse);
  });

  testWidgets('English labels and saved preference survive a reload', (
    tester,
  ) async {
    final folder = Directory.systemTemp.createTempSync('jarvis-lang-');
    addTearDown(() {
      english.value = false;
      folder.deleteSync(recursive: true);
    });
    final file = File('${folder.path}/ui-language');
    await tester.runAsync(() async {
      expect(await loadLanguage(file), false);
      await setLanguage(true, destination: file);
      expect(await loadLanguage(file), true);
    });
    await tester.binding.setSurfaceSize(const Size(530, 406));
    addTearDown(() => tester.binding.setSurfaceSize(null));
    await tester.pumpWidget(
      const MaterialApp(
        home: Scaffold(body: GlacierHome(state: PanelState('listening'))),
      ),
    );
    for (final name in [
      'Listening',
      'Wake word',
      'Voice reply',
      'Do not disturb',
    ]) {
      expect(find.text(name), findsOneWidget);
    }
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'hidden window keeps enrollment locked and suppresses hidden motion',
    (tester) async {
      await tester.binding.setSurfaceSize(const Size(760, 416));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      var calls = 0;
      Future<void> render(PanelState state) async {
        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: TickerMode(
                enabled: false,
                child: GlacierHome(
                  state: state,
                  pause: () => calls++,
                  dnd: () => calls++,
                  recognizer: 'SenseVoice',
                ),
              ),
            ),
          ),
        );
        await tester.pump(const Duration(milliseconds: 200));
        expect(tester.takeException(), isNull);
        expect(tester.binding.hasScheduledFrame, isFalse);
      }

      await render(const PanelState('thinking'));
      await render(const PanelState('dnd', reserved: true));
      await tester.tap(find.text('勿扰模式'));
      await tester.tap(find.text('唤醒监听'));
      expect(calls, 0);
    },
  );
}
