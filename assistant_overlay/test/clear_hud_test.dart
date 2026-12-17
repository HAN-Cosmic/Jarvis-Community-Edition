import 'package:assistant_overlay/clear_hud.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('hide clears the session and blocks stale data', () {
    final hud = ClearHud();
    hud.handleCommand('wake');
    hud.handleCommand('user:hello');
    hud.handleCommand('audio_level:0.78');
    expect(hud.level, .78);
    hud.handleCommand('reset_scale');
    expect(hud.phase, HudPhase.thinking);
    hud.handleCommand('ai:hello');
    expect(hud.phase, HudPhase.reply);
    hud.handleCommand('hide');
    hud.handleCommand('ai:late');
    expect(hud.phase, HudPhase.hidden);
    expect(hud.level, 0);
    expect(hud.reply, isEmpty);
    expect(hud.transcript, isEmpty);
    hud.handleCommand('wake');
    hud.handleCommand('audio_level:NaN');
    expect(hud.level, 0);
    expect(hud.reply, isEmpty);
    hud.handleCommand('user:hello');
    hud.handleCommand('ai:answer');
    hud.handleCommand('user:');
    hud.handleCommand('ai:');
    expect(hud.transcript, isEmpty);
    expect(hud.reply, isEmpty);
  });
  testWidgets('renders only live text and stops animation on hide', (
    tester,
  ) async {
    final hud = ClearHud();
    Future<void> show() => tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) =>
              Stack(children: [hud.buildEffects(context, 800, 600)]),
        ),
      ),
    );
    hud.handleCommand('wake');
    hud.handleCommand('user:你好');
    hud.handleCommand('ai:${"sample " * 100}');
    await show();
    await tester.pump(const Duration(seconds: 1));
    expect(find.text('你好'), findsWidgets);
    expect(find.text('sample ' * 99 + 'sample'), findsWidgets);
    expect(find.text('SYSTEM STATUS'), findsWidgets);
    expect(tester.takeException(), isNull);
    hud.handleCommand('hide');
    await show();
    await tester.pumpAndSettle();
    expect(find.text('你好'), findsNothing);
  });
}
