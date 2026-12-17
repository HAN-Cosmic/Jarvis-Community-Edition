import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:control_center/services/platform/macos_project_path.dart';
import 'package:control_center/services/platform/macos_speaker_service.dart';

void main() {
  test('configured project path is the shared source of truth', () {
    final home = Directory.systemTemp.createTempSync('jarvis-home-');
    final project = Directory.systemTemp.createTempSync('jarvis-project-');
    addTearDown(() {
      home.deleteSync(recursive: true);
      project.deleteSync(recursive: true);
    });

    final config = File(
      '${home.path}/Library/Application Support/JarvisCommunity/project_path',
    );
    config.parent.createSync(recursive: true);
    config.writeAsStringSync('${project.path}\n');

    expect(resolveMacOSProjectPath(homeDirectory: home.path), project.path);
  });

  test('missing configured path falls back to the legacy location', () {
    final home = Directory.systemTemp.createTempSync('jarvis-home-');
    addTearDown(() => home.deleteSync(recursive: true));

    expect(
      resolveMacOSProjectPath(homeDirectory: home.path),
      '${home.path}/JarvisCommunity',
    );
  });

  test('speaker enrollment fails promptly when runtime is missing', () async {
    final project = Directory.systemTemp.createTempSync('jarvis-project-');
    addTearDown(() => project.deleteSync(recursive: true));

    final service = MacOSSpeakerService(projectPath: project.path);
    await expectLater(
      service.enrollSpeakerStream().drain<void>(),
      throwsA(
        isA<StateError>().having(
          (error) => error.message,
          'message',
          contains('未找到 Python 运行时'),
        ),
      ),
    );
  });
}
