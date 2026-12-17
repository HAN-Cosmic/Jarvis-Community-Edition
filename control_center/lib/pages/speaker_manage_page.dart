import '../language.dart';
import 'package:flutter/material.dart';
import '../services/service_factory.dart';

class SpeakerManagePage extends StatefulWidget {
  final void Function(String)? onLog;

  const SpeakerManagePage({super.key, this.onLog});

  @override
  State<SpeakerManagePage> createState() => _SpeakerManagePageState();
}

class _SpeakerManagePageState extends State<SpeakerManagePage> {
  final _service = ServiceFactory.speakerService;
  final _speakers = <String>[];
  bool _isLoading = false;
  bool _loadFailed = false;

  @override
  void initState() {
    super.initState();
    _loadSpeakers();
  }

  Future<void> _loadSpeakers() async {
    setState(() => _isLoading = true);
    try {
      final list = await _service.loadSpeakers();
      if (!mounted) return;
      setState(() {
        _speakers
          ..clear()
          ..addAll(list);
        _loadFailed = false;
      });
    } catch (_) {
      if (mounted) setState(() => _loadFailed = true);
    } finally {
      if (mounted) setState(() => _isLoading = false);
    }
  }

  Future<void> _enrollSpeaker() async {
    await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => _EnrollDialog(onLog: widget.onLog),
    );
    if (mounted) await _loadSpeakers();
  }

  Future<void> _deleteSpeaker(int index) async {
    final name = _speakers[index];
    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(tr('确认删除', 'Delete voiceprint')),
        content: Text(tr('确定删除 "$name" 吗？', 'Delete "$name"?')),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text(tr('取消', 'Cancel')),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(tr('删除', 'Delete')),
          ),
        ],
      ),
    );
    if (confirm == true) {
      try {
        await _service.deleteSpeaker(name);
        if (mounted) await _loadSpeakers();
      } catch (_) {
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              tr(
                '无法删除声纹，请检查注册表。',
                'Unable to delete the voiceprint. Check the registry.',
              ),
            ),
          ),
        );
      }
    }
  }

  Future<void> _clearAll() async {
    final confirm = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(tr('确认清空', 'Clear voiceprints')),
        content: Text(tr('确定清空所有声纹吗？', 'Delete all voiceprints?')),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text(tr('取消', 'Cancel')),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(tr('清空', 'Clear')),
          ),
        ],
      ),
    );
    if (confirm == true) {
      try {
        await _service.clearAllSpeakers();
        await _loadSpeakers();
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text(tr('已清空所有声纹', 'All voiceprints cleared'))),
          );
        }
      } catch (e) {
        if (mounted) {
          showDialog(
            context: context,
            builder: (ctx) => AlertDialog(
              title: Text(tr('清空失败', 'Could not clear voiceprints')),
              content: SizedBox(
                width: 500,
                height: 200,
                child: Container(
                  decoration: BoxDecoration(
                    color: const Color(0xFF1E1E1E),
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: Colors.grey.shade800),
                  ),
                  padding: const EdgeInsets.all(12),
                  child: SingleChildScrollView(
                    child: SelectableText(
                      e.toString(),
                      style: const TextStyle(
                        fontFamily: 'monospace',
                        fontSize: 12,
                        color: Color(0xFFE0E0E0),
                      ),
                    ),
                  ),
                ),
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.pop(ctx),
                  child: Text(tr('我知道了', 'OK')),
                ),
              ],
            ),
          );
        }
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: Text(tr('声纹管理', 'Voiceprints')),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh),
            onPressed: _loadSpeakers,
            tooltip: tr('刷新', 'Refresh'),
          ),
        ],
      ),
      body: _isLoading
          ? const Center(child: CircularProgressIndicator())
          : _loadFailed
          ? Center(
              child: Text(
                tr(
                  '无法读取声纹注册表，请刷新后重试。',
                  'Could not load voiceprints. Refresh to try again.',
                ),
              ),
            )
          : _speakers.isEmpty
          ? Center(
              child: Column(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  Icon(Icons.person_off, size: 64, color: Colors.grey.shade400),
                  const SizedBox(height: 16),
                  Text(
                    tr('暂无已注册的声纹样本', 'No voiceprints yet'),
                    style: TextStyle(color: Colors.grey.shade600),
                  ),
                ],
              ),
            )
          : ListView.builder(
              padding: const EdgeInsets.all(16),
              itemCount: _speakers.length,
              itemBuilder: (ctx, i) {
                final speaker = _speakers[i];
                return Card(
                  child: ListTile(
                    leading: const CircleAvatar(child: Icon(Icons.person)),
                    title: Text(speaker),
                    trailing: IconButton(
                      icon: const Icon(Icons.delete, color: Colors.red),
                      onPressed: () => _deleteSpeaker(i),
                    ),
                  ),
                );
              },
            ),
      bottomNavigationBar: Padding(
        padding: const EdgeInsets.all(16),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            ElevatedButton.icon(
              onPressed: _enrollSpeaker,
              icon: const Icon(Icons.add),
              label: Text(tr('声纹注册', 'Enroll voiceprint')),
            ),
            const SizedBox(width: 16),
            OutlinedButton.icon(
              onPressed: _loadFailed || _speakers.isEmpty ? null : _clearAll,
              icon: const Icon(Icons.delete_sweep),
              label: Text(tr('清空全部', 'Clear all')),
            ),
          ],
        ),
      ),
    );
  }
}

class _EnrollDialog extends StatefulWidget {
  final void Function(String)? onLog;

  const _EnrollDialog({this.onLog});

  @override
  State<_EnrollDialog> createState() => _EnrollDialogState();
}

class _EnrollDialogState extends State<_EnrollDialog> {
  final _logs = <String>[];
  final _scrollController = ScrollController();
  bool _isRunning = true;
  bool _success = false;
  final _service = ServiceFactory.speakerService;

  @override
  void initState() {
    super.initState();
    _startEnroll();
  }

  @override
  void dispose() {
    _scrollController.dispose();
    super.dispose();
  }

  Future<void> _startEnroll() async {
    var completed = false;
    try {
      await for (final msg in _service.enrollSpeakerStream()) {
        widget.onLog?.call(msg);
        if (mounted) {
          setState(() {
            _logs.add(msg);
          });
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (_scrollController.hasClients) {
              _scrollController.animateTo(
                _scrollController.position.maxScrollExtent,
                duration: const Duration(milliseconds: 100),
                curve: Curves.easeOut,
              );
            }
          });
        }
      }
      completed = true;
    } catch (error) {
      final message = tr('声纹录入失败：$error', 'Enrollment failed: $error');
      widget.onLog?.call(message);
      if (mounted) {
        setState(() => _logs.add(message));
      }
    }

    if (mounted) {
      setState(() {
        _isRunning = false;
        _success = completed;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Row(
        children: [
          if (_isRunning)
            const SizedBox(
              width: 16,
              height: 16,
              child: CircularProgressIndicator(strokeWidth: 2),
            ),
          if (_isRunning) const SizedBox(width: 8),
          Text(
            _isRunning
                ? tr('声纹录入中...', 'Recording…')
                : (_success
                      ? tr('声纹已保存', 'Voiceprint saved')
                      : tr('录入失败', 'Enrollment failed')),
          ),
        ],
      ),
      content: SizedBox(
        width: 500,
        height: 300,
        child: Column(
          children: [
            Expanded(
              child: Container(
                decoration: BoxDecoration(
                  color: const Color(0xFF1E1E1E),
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(color: Colors.grey.shade800),
                ),
                child: _logs.isEmpty
                    ? Center(
                        child: Text(
                          _isRunning
                              ? tr('等待录入输出...', 'Waiting for enrollment…')
                              : tr('无输出', 'No output'),
                          style: TextStyle(
                            color: Colors.grey.shade600,
                            fontSize: 12,
                          ),
                        ),
                      )
                    : SingleChildScrollView(
                        controller: _scrollController,
                        padding: const EdgeInsets.all(12),
                        child: SelectableText(
                          _logs.join('\n'),
                          style: const TextStyle(
                            fontFamily: 'monospace',
                            fontSize: 12,
                            color: Color(0xFFE0E0E0),
                          ),
                        ),
                      ),
              ),
            ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: _isRunning ? null : () => Navigator.pop(context, _success),
          child: Text(tr('我知道了', 'OK')),
        ),
      ],
    );
  }
}
