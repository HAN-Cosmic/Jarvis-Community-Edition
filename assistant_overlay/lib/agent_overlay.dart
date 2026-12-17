import 'clear_hud.dart';
import 'hud_language.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'dart:async';
import 'dart:convert';
import 'agent_visual.dart';
import 'tcp_server.dart';

/// Agent 特效调度器 — 根据命令切换不同 Agent 的可视化特效
///
/// 新增 Agent 只需：
///   1. 创建新类实现 AgentVisual
///   2. 在 _initAgents 中注册
///   3. 通过 TCP 发送 `agent:xxx` 切换
class AgentOverlay extends StatefulWidget {
  final double screenHeight;

  const AgentOverlay({super.key, required this.screenHeight});

  @override
  State<AgentOverlay> createState() => _AgentOverlayState();
}

class _AgentOverlayState extends State<AgentOverlay>
    with TickerProviderStateMixin {
  final JarvisTCPServer _tcpServer = JarvisTCPServer();
  final Map<String, AgentVisual> _agents = {};
  String _currentAgentName = 'jarvis';
  DateTime? _lastWakeTime;
  static const _wakeCooldownMs = 1500;
  static const _overlayChannel = MethodChannel('jarvis/overlay');
  _PendingApproval? _pendingApproval;
  Timer? _approvalTimer;

  @override
  void initState() {
    super.initState();
    refreshLanguage();
    _initAgents();
    _initTCPServer();
  }

  void _initAgents() {
    _agents['jarvis'] = ClearHud();
  }

  void _initTCPServer() {
    _tcpServer.onMessage = _handleCommand;
    _tcpServer.start();
  }

  void _handleCommand(String command) {
    if (command == 'hide') {
      _lastWakeTime = null;
      final pending = _pendingApproval;
      if (pending != null) _cancelApproval(pending.id);
    }

    if (command.startsWith('approval:')) {
      refreshLanguage();
      _showApproval(command.substring('approval:'.length));
      return;
    }
    if (command.startsWith('approval_cancel:')) {
      _cancelApproval(command.substring('approval_cancel:'.length));
      return;
    }

    if (command == 'wake') {
      final now = DateTime.now();
      if (_lastWakeTime != null &&
          now.difference(_lastWakeTime!).inMilliseconds < _wakeCooldownMs) {
        return;
      }
      _lastWakeTime = now;
      refreshLanguage();
    }

    if (command.startsWith('agent:')) {
      final agentName = command.substring(6).trim();
      if (agentName != _currentAgentName && _agents.containsKey(agentName)) {
        setState(() {
          _agents[_currentAgentName]!.handleCommand('hide');
          _currentAgentName = agentName;
        });
      } else if (!_agents.containsKey(agentName)) {
      } else {
      }
      return;
    }

    setState(() {
      _agents[_currentAgentName]!.handleCommand(command);
    });
  }

  Future<void> _setInteractive(bool interactive) async {
    try {
      await _overlayChannel.invokeMethod('setInteractive', interactive);
    } catch (_) {
    }
  }

  void _showApproval(String encoded) {
    try {
      final padded = encoded.padRight((encoded.length + 3) ~/ 4 * 4, '=');
      final payload = jsonDecode(utf8.decode(base64Url.decode(padded)));
      if (payload is! Map<String, dynamic>) return;
      final id = payload['id'];
      final title = payload['title'];
      final detail = payload['detail'];
      if (id is! String || title is! String || detail is! String) return;
      _approvalTimer?.cancel();
      setState(() {
        _pendingApproval = _PendingApproval(id, title, detail);
      });
      _setInteractive(true);
      _approvalTimer = Timer(const Duration(seconds: 30), () {
        _finishApproval(false);
      });
    } catch (_) {
    }
  }

  void _cancelApproval(String approvalId) {
    final pending = _pendingApproval;
    if (pending == null || pending.id != approvalId) return;
    _approvalTimer?.cancel();
    setState(() {
      _pendingApproval = null;
    });
    _setInteractive(false);
  }

  Future<void> _finishApproval(bool approved) async {
    final pending = _pendingApproval;
    if (pending == null) return;
    _approvalTimer?.cancel();
    // Remove the HUD and relinquish focus before returning the one-shot
    // decision. The Python host still revalidates task/turn/deadline.
    setState(() {
      _pendingApproval = null;
    });
    await _setInteractive(false);
    _tcpServer.send(
      'approval_response:${pending.id}:${approved ? 'approve' : 'reject'}',
    );
  }

  @override
  void dispose() {
    _approvalTimer?.cancel();
    for (final agent in _agents.values) {
      agent.dispose();
    }
    _tcpServer.stop();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final screenWidth = MediaQuery.of(context).size.width;
    final screenHeight = widget.screenHeight;

    final agentList = _agents.entries.toList();
    final currentIndex = agentList.indexWhere(
      (e) => e.key == _currentAgentName,
    );

    return Stack(
      children: [
        IndexedStack(
          index: currentIndex,
          sizing: StackFit.expand,
          children: agentList.map((entry) {
            final agent = entry.value;
            return Stack(
              children: [
                agent.buildAiTerminal(context, screenWidth, screenHeight),
                agent.buildUserTerminal(context, screenWidth, screenHeight),
                agent.buildEffects(context, screenWidth, screenHeight),
                agent.buildOtherOne(context, screenWidth, screenHeight),
                agent.buildOtherTwo(context, screenWidth, screenHeight),
              ],
            );
          }).toList(),
        ),
        if (_pendingApproval != null)
          Center(
            child: Container(
              width: 460,
              padding: const EdgeInsets.all(24),
              decoration: BoxDecoration(
                color: const Color(0xF215100D),
                border: Border.all(color: const Color(0xFFE8A25A), width: 1.5),
                borderRadius: BorderRadius.circular(12),
                boxShadow: const [
                  BoxShadow(color: Color(0x80E8A25A), blurRadius: 24),
                ],
              ),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    _pendingApproval!.title,
                    style: const TextStyle(
                      color: Color(0xFFF2BD83),
                      fontSize: 20,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  const SizedBox(height: 12),
                  Text(
                    _pendingApproval!.detail,
                    style: const TextStyle(color: Colors.white, fontSize: 16),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    hudText(
                      '请在 30 秒内点击确认。语音不能批准电脑操作。',
                      'Click within 30 seconds. Voice approval is disabled.',
                    ),
                    style: const TextStyle(
                      color: Color(0xFFC5B8AA),
                      fontSize: 13,
                    ),
                  ),
                  const SizedBox(height: 22),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.end,
                    children: [
                      TextButton(
                        onPressed: () => _finishApproval(false),
                        child: Text(hudText('取消', 'Cancel')),
                      ),
                      const SizedBox(width: 12),
                      FilledButton(
                        onPressed: () => _finishApproval(true),
                        child: Text(hudText('确认执行', 'Confirm')),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
      ],
    );
  }
}

class _PendingApproval {
  final String id;
  final String title;
  final String detail;

  const _PendingApproval(this.id, this.title, this.detail);
}
