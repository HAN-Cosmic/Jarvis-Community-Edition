import 'dart:io';
import 'package:flutter/foundation.dart';

final english = ValueNotifier<bool>(false);

String tr(String zh, String en) => english.value ? en : zh;

File get languageFile {
  final home = Platform.environment['HOME'] ?? Platform.environment['APPDATA']!;
  return File('$home/Library/Application Support/JarvisCommunity/ui-language');
}

Future<bool> loadLanguage(File file) async {
  try {
    return (await file.readAsString()).trim() == 'en';
  } on FileSystemException {
    return false;
  }
}

Future<void> setLanguage(bool value, {File? destination}) async {
  final file = destination ?? languageFile;
  await file.parent.create(recursive: true);
  await file.writeAsString(value ? 'en' : 'zh');
  english.value = value;
}
