import 'dart:convert';
import 'dart:io';

import 'package:control_center/services/platform/macos_voice_assistant_service.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('runtime status is read from the real local service', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(server.close);
    server.listen((request) async {
      expect(request.uri.path, '/status');
      request.response.headers.contentType = ContentType.json;
      request.response.write(
        jsonEncode({
          'service': 'jarvis-community-voice',
          'running': true,
          'pid': 4242,
          'final_asr_provider': 'doubao',
          'engine': 'codex',
        }),
      );
      await request.response.close();
    });

    final service = MacOSVoiceAssistantService(
      statusUri: Uri.parse('http://127.0.0.1:${server.port}/status'),
    );
    addTearDown(service.dispose);

    expect(await service.refreshRunningState(), isTrue);
    expect(service.isRunning, isTrue);
    expect(service.engines, ('豆包', 'Codex'));
  });

  test('invalid runtime identity is rejected', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(server.close);
    server.listen((request) async {
      request.response.write(
        jsonEncode({'service': 'unknown', 'running': true}),
      );
      await request.response.close();
    });

    final service = MacOSVoiceAssistantService(
      statusUri: Uri.parse('http://127.0.0.1:${server.port}/status'),
    );
    addTearDown(service.dispose);

    expect(await service.refreshRunningState(), isFalse);
    expect(service.isRunning, isFalse);
  });
}
