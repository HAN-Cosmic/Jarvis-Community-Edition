import 'dart:io';
import 'language.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter/material.dart';
import 'package:tray_manager/tray_manager.dart';
import 'package:window_manager/window_manager.dart';
import 'pages/home_page.dart';
import 'services/service_factory.dart';

void main(List<String> args) async {
  WidgetsFlutterBinding.ensureInitialized();
  await windowManager.ensureInitialized();

  if (Platform.isMacOS) await windowManager.setPreventClose(true);
  if (Platform.isWindows) {
    windowManager.waitUntilReadyToShow(
      WindowOptions(skipTaskbar: true, title: "Jarvis"),
    );
  }

  english.value = await loadLanguage(languageFile);
  runApp(
    ControlCenterApp(
      autostart: Platform.isMacOS || args.contains('--autostart'),
    ),
  );

  await TrayManager.instance.setIcon(
    Platform.isWindows ? 'assets/app_icon.ico' : 'assets/app_icon.png',
    isTemplate: Platform.isMacOS,
  );
  await TrayManager.instance.setToolTip('Jarvis');

  await updateTray();
  english.addListener(updateTray);
  TrayManager.instance.addListener(_TrayListener());
}

Future<void> updateTray() async {
  final menu = Menu(
    items: [
      MenuItem(
        label: tr('显示窗口', 'Show window'),
        onClick: (menuItem) async {
          await windowManager.show();
          await windowManager.focus();
        },
      ),
      MenuItem(
        label: tr('设置…', 'Settings…'),
        onClick: (_) async {
          await windowManager.show();
          await windowManager.focus();
          await _broadcastAction('settings');
        },
      ),
      MenuItem.separator(),
      MenuItem(
        label: tr('启动语音助手', 'Start assistant'),
        onClick: (menuItem) => _broadcastAction('start'),
      ),
      MenuItem(
        label: tr('停止语音助手', 'Stop assistant'),
        onClick: (menuItem) => _broadcastAction('stop'),
      ),
      MenuItem.separator(),
      MenuItem(
        label: tr('关于', 'About'),
        onClick: (menuItem) async {
          final context = navigatorKey.currentContext;
          if (context != null) {
            await showDialog(
              context: context,
              builder: (ctx) => const AboutDialog(
                applicationName: 'Jarvis',
                applicationVersion: '1.0.0',
                applicationLegalese: '© 2026',
              ),
            );
          }
        },
      ),
      MenuItem.separator(),
      MenuItem(
        label: tr('完全退出 Jarvis', 'Quit Jarvis'),
        onClick: (menuItem) async {
          final handled = await _broadcastAction('quit');
          if (!handled) {
            final service = ServiceFactory.voiceAssistantService;
            await service.forceCleanup();
            service.dispose();
            await windowManager.destroy();
          }
        },
      ),
    ],
  );

  await TrayManager.instance.setContextMenu(menu);
}

class _TrayListener with TrayListener {
  @override
  void onTrayIconMouseDown() {
    windowManager.show();
    windowManager.focus();
  }

  @override
  void onTrayIconRightMouseDown() {
    TrayManager.instance.popUpContextMenu();
  }
}

Future<bool> _broadcastAction(String action) async {
  final state = homePageKey.currentState;
  if (state == null) return false;
  await state.handleTrayAction(action);
  return true;
}

class ControlCenterApp extends StatelessWidget {
  final bool autostart;

  const ControlCenterApp({super.key, required this.autostart});

  @override
  Widget build(BuildContext context) {
    return ValueListenableBuilder<bool>(
      valueListenable: english,
      builder: (_, en, child) => MaterialApp(
        locale: Locale(en ? 'en' : 'zh'),
        supportedLocales: const [Locale('zh'), Locale('en')],
        localizationsDelegates: GlobalMaterialLocalizations.delegates,
        navigatorKey: navigatorKey,
        title: 'Jarvis',
        debugShowCheckedModeBanner: false,
        theme: ThemeData(
          colorScheme: ColorScheme.fromSeed(
            seedColor: const Color(0xff68f6ee),
            brightness: Brightness.dark,
          ),
          useMaterial3: true,
        ),
        home: HomePage(key: homePageKey, autostart: autostart),
      ),
    );
  }
}

final GlobalKey<NavigatorState> navigatorKey = GlobalKey<NavigatorState>();
final GlobalKey<HomePageState> homePageKey = GlobalKey<HomePageState>();
