import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'agent_visual.dart';

enum HudPhase { hidden, listening, input, thinking, reply }

class ClearHud implements AgentVisual {
  @override
  String get name => 'jarvis';
  HudPhase phase = HudPhase.hidden;
  String transcript = '', reply = '';
  double level = 0;
  int session = 0;

  @override
  void handleCommand(String command) {
    if (command == 'hide' || command == 'wake') {
      transcript = reply = '';
      level = 0;
      phase = command == 'hide' ? HudPhase.hidden : HudPhase.listening;
      session++;
      return;
    }
    if (phase == HudPhase.hidden) return;
    if (command.startsWith('user:')) {
      transcript = command.substring(5).trim();
      if (transcript.isNotEmpty) reply = '';
      phase = transcript.isEmpty ? HudPhase.listening : HudPhase.input;
    } else if (command.startsWith('ai:')) {
      reply = command.substring(3).trim();
      phase = switch (reply) {
        '' || 'Listening…' => HudPhase.listening,
        'Thinking…' => HudPhase.thinking,
        _ => HudPhase.reply,
      };
    } else if (command == 'processing' || command == 'reset_scale') {
      phase = HudPhase.thinking;
      level = 0;
    } else if (command.startsWith('audio_level:')) {
      final value = double.tryParse(command.substring(12));
      level = value != null && value.isFinite ? value.clamp(0.0, 1.0) : 0;
    }
  }

  @override
  Widget buildEffects(BuildContext context, double width, double height) {
    if (phase == HudPhase.hidden) return const SizedBox.shrink();
    return Positioned.fill(
      child: IgnorePointer(
        child: FittedBox(
          child: SizedBox(
            width: 1344,
            height: 756,
            child: _Visor(
              key: ValueKey(session),
              phase: phase,
              transcript: transcript,
              reply: reply,
              level: level,
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget buildAiTerminal(BuildContext context, double w, double h) =>
      const SizedBox.shrink();
  @override
  Widget buildUserTerminal(BuildContext context, double w, double h) =>
      const SizedBox.shrink();
  @override
  Widget buildOtherOne(BuildContext context, double w, double h) =>
      const SizedBox.shrink();
  @override
  Widget buildOtherTwo(BuildContext context, double w, double h) =>
      const SizedBox.shrink();
  @override
  void dispose() => handleCommand('hide');
}

const _aqua = Color(0xff68f6ee);
const _edge = Color(0xff003b40);
const _tau = 2 * math.pi;

class _Visor extends StatefulWidget {
  final HudPhase phase;
  final String transcript, reply;
  final double level;
  const _Visor({
    super.key,
    required this.phase,
    required this.transcript,
    required this.reply,
    required this.level,
  });
  @override
  State<_Visor> createState() => _VisorState();
}

class _VisorState extends State<_Visor> with SingleTickerProviderStateMixin {
  late final clock = AnimationController(
    vsync: this,
    duration: const Duration(seconds: 60),
  )..repeat();
  @override
  void dispose() {
    clock.dispose();
    super.dispose();
  }

  Widget label(
    double centerX,
    double y,
    String text, {
    double width = 172,
    double size = 11,
    int lines = 1,
    bool body = false,
    bool heading = false,
  }) {
    // The panel edges converge toward the core at the horizontal axis.
    // Project whole lines together so glyph shaping and wrapping stay intact.
    final side = (672 - centerX).sign;
    final projection = Matrix4.identity()..setEntry(3, 0, side * .00105);
    final height = lines * size * 1.46 + 4;
    final style = TextStyle(
      fontSize: size,
      fontWeight: body ? FontWeight.w400 : FontWeight.w500,
      letterSpacing: body
          ? .35
          : heading
          ? 2.45
          : 1.8,
      color: body
          ? const Color(0xffeffeff)
          : heading
          ? _aqua
          : const Color(0xffa2e4e2),
      height: 1.46,
      decoration: TextDecoration.none,
      shadows: const [
        Shadow(color: _edge, blurRadius: 1, offset: Offset(0, .6)),
        Shadow(color: Color(0xe000242a), blurRadius: 1.8),
        Shadow(color: _edge, blurRadius: 1, offset: Offset(0, -.4)),
      ],
    );
    return Positioned(
      left: centerX - width / 2,
      top: y,
      width: width,
      height: height,
      child: Transform(
        origin: Offset(width / 2, 390 - y),
        transform: projection,
        child: SingleChildScrollView(
          reverse: true,
          primary: false,
          physics: const NeverScrollableScrollPhysics(),
          child: ConstrainedBox(
            constraints: BoxConstraints(minHeight: height),
            child: Text(
              text,
              style: style,
              textScaler: TextScaler.noScaling,
              textAlign: heading ? TextAlign.center : TextAlign.start,
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final input = widget.transcript;
    final response = widget.reply;
    return Stack(
      children: [
        const Positioned.fill(
          child: RepaintBoundary(child: CustomPaint(painter: _Frame())),
        ),
        Positioned.fill(
          child: RepaintBoundary(
            child: CustomPaint(
              painter: _Core(clock, widget.phase, widget.level),
            ),
          ),
        ),
        label(672, 60, 'SYSTEM ONLINE', width: 160, size: 11, heading: true),
        label(209, 155, 'VOICE INPUT', width: 157, size: 14, heading: true),
        label(1096, 155, 'J.A.R.V.I.S.', width: 150, size: 14, heading: true),
        label(181, 290, 'TRANSCRIPT'),
        label(
          181,
          320,
          input.isEmpty ? 'Listening…' : input,
          size: 13.5,
          lines: 9,
          body: true,
        ),
        label(1163, 290, 'RESPONSE'),
        label(
          1163,
          320,
          response.isEmpty
              ? (widget.phase == HudPhase.thinking
                    ? 'Processing…'
                    : 'Awaiting input…')
              : response,
          size: 13.5,
          lines: 5,
          body: true,
        ),
        label(1163, 444, 'SYSTEM STATUS'),
        label(
          1163,
          468,
          switch (widget.phase) {
            HudPhase.listening => 'Listening',
            HudPhase.input => 'Receiving speech',
            HudPhase.thinking => 'Processing',
            HudPhase.reply => 'Reply received',
            HudPhase.hidden => '',
          },
          size: 13.5,
          body: true,
        ),
      ],
    );
  }
}

class _Frame extends CustomPainter {
  const _Frame();
  @override
  bool shouldRepaint(_Frame old) => false;
  @override
  void paint(Canvas c, Size size) {
    final line = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.5
      ..color = const Color(0xd443e6dc);
    final glass = Paint()
      ..shader = const LinearGradient(
        colors: [Color(0x2447fcef), Color(0x0c49e5e0), Color(0x1c73fff8)],
      ).createShader(const Rect.fromLTWH(38, 80, 332, 620));
    final wing = Path()
      ..moveTo(65, 212)
      ..quadraticBezierTo(86, 143, 124, 78)
      ..quadraticBezierTo(127, 74, 133, 76)
      ..quadraticBezierTo(250, 123, 371, 154)
      ..lineTo(375, 162)
      ..quadraticBezierTo(339, 208, 321, 262)
      ..close()
      ..moveTo(62, 224)
      ..lineTo(318, 273)
      ..quadraticBezierTo(279, 394, 319, 516)
      ..lineTo(65, 565)
      ..quadraticBezierTo(19, 395, 62, 224)
      ..close()
      ..moveTo(70, 576)
      ..lineTo(323, 527)
      ..quadraticBezierTo(342, 580, 375, 621)
      ..lineTo(370, 631)
      ..quadraticBezierTo(249, 657, 132, 704)
      ..quadraticBezierTo(126, 706, 122, 700)
      ..quadraticBezierTo(88, 635, 70, 576)
      ..close();
    for (final mirror in [false, true]) {
      c.save();
      if (mirror) {
        c.translate(1344, 0);
        c.scale(-1, 1);
      }
      c.drawPath(wing, glass);
      c.drawPath(wing, line);
      final divider = Paint()
        ..color = const Color(0xb879e2dc)
        ..strokeWidth = .85;
      for (final y in [312.0, 466.0]) {
        if (!mirror && y > 390) continue;
        final slope = (390 - y) * .00105;
        Offset point(double x) => Offset(x, y + (x - 181) * slope);
        c.drawLine(point(86), point(122), divider);
        c.drawLine(
          point(129),
          point(267),
          divider..color = const Color(0x5079e2dc),
        );
        divider.color = const Color(0xb879e2dc);
      }
      c.drawPath(
        Path()
          ..moveTo(371, 237)
          ..quadraticBezierTo(295, 389, 371, 544)
          ..moveTo(130, -8)
          ..quadraticBezierTo(401, 55, 672, 55)
          ..moveTo(160, 20)
          ..lineTo(409, 65)
          ..lineTo(423, 55)
          ..lineTo(558, 66)
          ..moveTo(554, 53)
          ..lineTo(580, 81)
          ..lineTo(672, 81),
        Paint()
          ..style = PaintingStyle.stroke
          ..color = const Color(0x904ecdc6),
      );
      c.drawPath(
        Path()
          ..moveTo(116, 104)
          ..lineTo(137, 87)
          ..lineTo(202, 110)
          ..lineTo(189, 112)
          ..lineTo(135, 95)
          ..close()
          ..moveTo(116, 678)
          ..lineTo(137, 694)
          ..lineTo(202, 671)
          ..lineTo(189, 669)
          ..lineTo(135, 686)
          ..close(),
        line,
      );
      c.drawPath(
        Path()
          ..moveTo(333, 285)
          ..quadraticBezierTo(302, 389, 333, 495),
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 3
          ..color = const Color(0x991bafa9),
      );
      for (final metric in wing.computeMetrics()) {
        for (final start in [0.0, metric.length - 24]) {
          c.drawPath(
            metric.extractPath(start, start + 24),
            Paint()
              ..color = _aqua
              ..strokeWidth = 4
              ..style = PaintingStyle.stroke,
          );
        }
      }
      for (int i = -19; i <= 19; i++) {
        final x = 56 + i * i * .035;
        c.drawLine(
          Offset(x, 390 + i * 6),
          Offset(x + (i % 5 == 0 ? 10 : 5), 390 + i * 6),
          line,
        );
      }
      c.restore();
    }
  }
}

class _Core extends CustomPainter {
  final AnimationController clock;
  final HudPhase phase;
  final double level;
  _Core(this.clock, this.phase, this.level) : super(repaint: clock);
  @override
  bool shouldRepaint(_Core old) =>
      old.phase != phase || old.level != level || old.clock != clock;
  static final dust = List.generate(
    2400,
    (i) => Offset.fromDirection(i * 2.399963, 14 * math.sin(i * 731.12)),
  );
  @override
  void paint(Canvas c, Size size) {
    final t = (clock.lastElapsedDuration?.inMicroseconds ?? 0) / 1000000;
    final opening = Curves.easeOutCubic.transform((t / .7).clamp(0, 1));
    final input = phase == HudPhase.input, output = phase == HudPhase.reply;
    final energy = level > 0
        ? level
        : (input || output ? .42 + .3 * math.sin(t * 7).abs() : .12);
    final pen = Paint()
      ..color = _aqua
      ..style = PaintingStyle.stroke
      ..strokeCap = StrokeCap.round;
    void wave(double x, double y, double angle, int count, bool active) {
      c.save();
      c.translate(x, y);
      c.rotate(angle);
      pen.strokeWidth = 2.5;
      for (int i = 0; i < count; i++) {
        final a =
            1 +
            math.sin(i * math.pi / (count - 1)) *
                (active ? 10 + energy * 23 : 4) *
                (.14 +
                    .86 *
                        (math.sin(i * .34 + t * 3) *
                                math.cos(i * .12 - t * 1.5))
                            .abs());
        c.drawLine(Offset(i * 5, -a), Offset(i * 5, a), pen);
      }
      c.restore();
    }

    wave(132, 631, -.244, 36, input);
    wave(1041, 590, .244, 36, output);
    wave(1189, 158, -.26, 8, output);
    c.drawCircle(const Offset(310, 198), input ? 7 : 4, Paint()..color = _aqua);
    c.save();
    c.translate(672, 386);
    c.scale(.2 + .8 * opening);
    for (final d in [-1.0, 1.0]) {
      for (int i = -2; i <= 2; i++) {
        c.drawPath(
          Path()
            ..moveTo(222 * d, 0)
            ..cubicTo(296 * d, i * 2, 309 * d, i * 17, 343 * d, i * 17),
          pen
            ..strokeWidth = i == 0 ? 1.6 : .7
            ..color = _aqua.withAlpha(i == 0 ? 190 : 90),
        );
      }
    }
    void arc(
      double radius,
      double start,
      double sweep,
      double width,
      int alpha,
    ) {
      c.drawArc(
        Rect.fromCircle(center: Offset.zero, radius: radius),
        start,
        sweep,
        false,
        pen
          ..strokeWidth = width
          ..color = _aqua.withAlpha(alpha),
      );
    }

    final spin = t * .12;
    for (int i = 0; i < 4; i++) {
      arc(269, i * _tau / 4 - .25, .5, 1, 180);
      arc(269, i * _tau / 4 - .064, .128, 3, 240);
      c.drawLine(
        Offset.fromDirection(i * _tau / 4, 274),
        Offset.fromDirection(i * _tau / 4, 286),
        pen..strokeWidth = 1.5,
      );
    }
    for (int i = 0; i < 120; i++) {
      final a = i * _tau / 120 + spin * .34;
      c.drawLine(
        Offset.fromDirection(a, 184),
        Offset.fromDirection(a, i % 10 == 0 ? 194 : 188),
        pen
          ..color = _aqua.withAlpha(i % 10 == 0 ? 245 : 135)
          ..strokeWidth = i % 10 == 0 ? 2 : 1,
      );
    }
    for (int i = 0; i < 6; i++) {
      final a = i * _tau / 6 - spin * .56 + (1 - opening) * .8;
      arc(169, a - .39, .78, 11, 68);
      arc(175, a - .425, .85, 1.2, 185);
      arc(164, a - .35, .7, 1, 180);
      arc(169, a - .28, .17, 2.6, 255);
      for (int j = 0; j < 7; j++) {
        arc(169, a + .13 + j * .03, .012, 4, 160);
      }
    }
    final points = <Offset>[];
    final rim = Path(), inner = Path(), ticks = Path();
    for (int i = 0; i < 360; i++) {
      final a = i * _tau / 360;
      final delta =
          (3 * math.sin(a * 7 + t) +
              2 * math.sin(a * 13 - t) +
              1.6 * math.sin(a * 21 + t * .5)) *
          (.6 + energy);
      final outer = 238 + delta + 3 * math.cos(5 * a + t);
      final dir = Offset.fromDirection(a);
      final p = dir * outer, q = dir * (210 + delta);
      if (i == 0) {
        rim.moveTo(p.dx, p.dy);
        inner.moveTo(q.dx, q.dy);
      } else {
        rim.lineTo(p.dx, p.dy);
        inner.lineTo(q.dx, q.dy);
      }
      final end =
          dir *
          (outer +
              3 +
              (9 + energy * 14) *
                  math.pow(math.cos(7 * a + t) * math.sin(i * 73 + t), 2));
      ticks
        ..moveTo(p.dx, p.dy)
        ..lineTo(end.dx, end.dy);
      for (int j = i; j < dust.length; j += 360) {
        points.add(
          dir * (224 + delta + dust[j].dx) +
              Offset(-dir.dy, dir.dx) * dust[j].dy * .42,
        );
      }
    }
    c.drawPoints(
      ui.PointMode.points,
      points,
      pen
        ..strokeWidth = 1
        ..color = const Color(0x9952dfd5),
    );
    c.drawPath(ticks, pen..strokeWidth = .9);
    for (final path in [rim..close(), inner..close()]) {
      c.drawPath(
        path,
        pen
          ..strokeWidth = 3
          ..color = const Color(0x88008589),
      );
      c.drawPath(
        path,
        pen
          ..strokeWidth = 1.4
          ..color = _aqua,
      );
    }
    arc(115, 0, _tau, 1, 180);
    for (int i = 0; i < 3; i++) {
      arc(130, i * _tau / 3 + spin, 1.55, 2, 175);
    }
    final r = 103 * (1 + .012 * math.sin(t * 2) + .058 * energy);
    final grid = <Offset>[], front = <Offset>[];
    for (int i = 0; i < 420; i++) {
      final y = 1 - 2 * (i + .5) / 420, d = math.sqrt(1 - y * y);
      final a = i * 2.399963 + t * .18 + .07 * math.sin(y * 6 + spin);
      final z = d * math.cos(a);
      final p = Offset(d * math.sin(a), y * .94 - z * .341) * r;
      grid.add(p);
      if (z * .94 + y * .341 > 0) front.add(p);
      for (final step in const [13, 21, 34, 55]) {
        if (i >= step && (p - grid[i - step]).distance < r * .3) {
          c.drawLine(
            p,
            grid[i - step],
            pen
              ..strokeWidth = .85
              ..color = z > 0
                  ? const Color(0x7312bcb5)
                  : const Color(0x3012bcb5),
          );
        }
      }
    }
    c.drawPoints(
      ui.PointMode.points,
      front,
      pen
        ..strokeWidth = 2
        ..color = _aqua,
    );
    final glow = Rect.fromCircle(center: Offset.zero, radius: 38 + energy * 20);
    c.drawOval(
      glow,
      Paint()
        ..shader = const RadialGradient(
          colors: [Colors.white, _aqua, Color(0x7713cecf), Color(0x0013cecf)],
          stops: [0, .09, .34, 1],
        ).createShader(glow),
    );
    c.restore();
  }
}
