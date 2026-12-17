import 'dart:io';

bool _english = false;

void refreshLanguage() {
  final home = Platform.environment['HOME'];
  if (home == null) return;
  try {
    _english =
        File(
          '$home/Library/Application Support/JarvisCommunity/ui-language',
        ).readAsStringSync().trim() ==
        'en';
  } on FileSystemException {
    _english = false;
  }
}

String hudText(String zh, String en) => _english ? en : zh;
