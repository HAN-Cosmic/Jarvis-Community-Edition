import 'dart:io';

/// Resolve the installed Jarvis source tree from one shared source of truth.
///
/// The installer writes this file because the source tree may live anywhere;
/// the legacy OpenClaw location remains only as a backwards-compatible fallback.
String resolveMacOSProjectPath({String? homeDirectory}) {
  final home = homeDirectory ?? Platform.environment['HOME'] ?? '';
  if (homeDirectory == null) {
    final release = File(
      Platform.resolvedExecutable,
    ).parent.parent.uri.resolve('Resources/jarvis-release');
    final marker = File.fromUri(release);
    if (marker.existsSync()) {
      final id = marker.readAsStringSync().trim();
      if (!RegExp(r'^[0-9]{14}$').hasMatch(id)) {
        throw const FormatException('Invalid Jarvis release');
      }
      return '$home/Library/Application Support/JarvisCommunity/releases/$id';
    }
  }
  final configuredPathFile = File(
    '$home/Library/Application Support/JarvisCommunity/project_path',
  );

  try {
    final configuredPath = configuredPathFile.readAsStringSync().trim();
    if (configuredPath.isNotEmpty && Directory(configuredPath).existsSync()) {
      return configuredPath;
    }
  } catch (_) {}

  return '$home/JarvisCommunity';
}
