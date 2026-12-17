import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  test('tray quit is an explicit complete Jarvis shutdown', () {
    final source = File('lib/main.dart').readAsStringSync();
    expect(source, contains("label: tr('完全退出 Jarvis', 'Quit Jarvis')"));
    expect(source, contains("_broadcastAction('quit')"));
    expect(source, contains('await service.forceCleanup()'));
  });

  test('macOS tray icon is a visible adaptive template icon', () {
    final source = File('lib/main.dart').readAsStringSync();
    expect(source, contains('isTemplate: Platform.isMacOS'));
  });

  test('main window exposes a complete quit button', () {
    final source = File('lib/pages/home_page.dart').readAsStringSync();
    expect(source, contains("label: Text(tr('完全退出 Jarvis', 'Quit Jarvis'))"));
    expect(source, contains('onPressed: _quitJarvis'));
    expect(source, contains('await _forceStop()'));
    expect(source, contains('await windowManager.destroy()'));
  });

  test('quit action stops the runtime before destroying the window', () {
    final source = File('lib/pages/home_page.dart').readAsStringSync();
    final quitCase = source.substring(source.indexOf("case 'quit':"));
    expect(quitCase.indexOf('await _forceStop()'), greaterThanOrEqualTo(0));
    expect(
      quitCase.indexOf('await windowManager.destroy()'),
      greaterThan(quitCase.indexOf('await _forceStop()')),
    );
  });
}
