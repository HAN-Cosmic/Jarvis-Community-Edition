import 'dart:convert';
import 'dart:io';

class JarvisTCPServer {
  final int port;
  ServerSocket? _server;
  Function(String)? onMessage;
  final Set<Socket> _clients = <Socket>{};

  JarvisTCPServer({this.port = 18889});

  Future<void> start() async {
    try {
      _server = await ServerSocket.bind(InternetAddress.loopbackIPv4, port);
      _server!.listen(_handleClient);
    } catch (_) {
    }
  }

  void _handleClient(Socket socket) {
    _clients.add(socket);
    socket.listen(
      (data) {
        final message = utf8.decode(data, allowMalformed: true).trim();
        if (message.isNotEmpty) {
          final lines = message.split('\n');
          for (var line in lines) {
            if (line.isNotEmpty) {
              onMessage?.call(line);
            }
          }
        }
      },
      onDone: () {
        _clients.remove(socket);
        socket.close();
      },
      onError: (_) {
        _clients.remove(socket);
        socket.close();
      },
    );
  }

  void send(String message) {
    final data = utf8.encode('$message\n');
    for (final socket in _clients.toList()) {
      try {
        socket.add(data);
      } catch (_) {
        _clients.remove(socket);
      }
    }
  }

  Future<void> stop() async {
    for (final socket in _clients.toList()) {
      await socket.close();
    }
    _clients.clear();
    await _server?.close();
    _server = null;
  }
}
