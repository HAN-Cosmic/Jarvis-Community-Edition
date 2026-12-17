import 'dart:math' as math;
import 'dart:ui' as ui;
import 'dart:typed_data';
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart' show defaultTargetPlatform;
import 'package:flutter/services.dart' show MethodChannel;
import 'package:flutter/scheduler.dart' show Ticker;
import '../services/glacier_panel.dart';

const aqua = Color(0xff68f6ee);

class ParticleCore extends StatefulWidget {
  final PanelState state;
  const ParticleCore({super.key, required this.state});
  @override
  State<ParticleCore> createState() => _ParticleCoreState();
}

class _ParticleCoreState extends State<ParticleCore>
    with SingleTickerProviderStateMixin {
  final phase = ValueNotifier<double>(0);
  late final Ticker _ticker = createTicker(_advance);
  Duration _previous = Duration.zero;
  int _period = 0;
  MethodChannel? _channel;
  bool get _native => defaultTargetPlatform == TargetPlatform.macOS;
  double get _level => _period == 14 ? widget.state.level : 0;
  void _updateLayer() {
    _channel?.invokeMethod<void>('update', {
      'period': _period,
      'level': _level,
    });
  }

  void _advance(Duration elapsed) {
    final delta = elapsed - _previous;
    // On high-refresh displays skip redundant paints, never slow the orbit.
    if (delta.inMicroseconds < 15000) return;
    _previous = elapsed;
    phase.value =
        (phase.value +
            delta.inMicroseconds / (_period * Duration.microsecondsPerSecond)) %
        1;
  }

  void sync() {
    _period = switch (widget.state.phase) {
      'standby' => 32,
      'thinking' => 7,
      'listening' || 'speaking' => 14,
      _ => 0,
    };
    final enabled =
        TickerMode.valuesOf(context).enabled &&
        !MediaQuery.disableAnimationsOf(context);
    if (!enabled) _period = 0;
    if (_native) {
      _updateLayer();
      return;
    }
    if (_period == 0) {
      _ticker.stop();
    } else if (!_ticker.isActive) {
      _previous = Duration.zero;
      _ticker.start();
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    sync();
  }

  @override
  void didUpdateWidget(ParticleCore oldWidget) {
    super.didUpdateWidget(oldWidget);
    sync();
  }

  @override
  void dispose() {
    _ticker.dispose();
    phase.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Stack(
      fit: StackFit.expand,
      children: [
        const RepaintBoundary(
          child: CustomPaint(painter: SpherePainter(), isComplex: true),
        ),
        if (_native)
          IgnorePointer(
            child: AppKitView(
              viewType: 'jarvis/particles',
              onPlatformViewCreated: (id) {
                if (!mounted) return;
                _channel = MethodChannel('jarvis/particles/$id');
                _updateLayer();
              },
            ),
          )
        else
          RepaintBoundary(
            child: CustomPaint(
              painter: ParticlePainter(phase, _level),
              willChange: true,
            ),
          ),
      ],
    );
  }
}

const _tau = math.pi * 2;

void _frame(Canvas c, Size size) {
  final scale = size.shortestSide / 600;
  c.translate(size.width / 2, size.height / 2);
  c.scale(scale);
}

Offset _polar(double a, double radius) =>
    Offset(math.cos(a) * radius, math.sin(a) * radius);

double _rim(double a, double band) =>
    273 -
    33 * band +
    5 * math.sin(5 * a + band) +
    4 * math.sin(9 * a - 2 * band) +
    2 * math.cos(17 * a);

class SpherePainter extends CustomPainter {
  const SpherePainter();
  @override
  void paint(Canvas c, Size size) {
    _frame(c, size);
    final rng = math.Random(17);
    final stroke = Paint()..style = PaintingStyle.stroke;
    final glow = Paint()
      ..shader = ui.Gradient.radial(
        Offset.zero,
        295,
        const [
          Color(0xaa001114),
          Color(0x7700181a),
          Color(0x55006d71),
          Color(0x00001011),
        ],
        [0, .45, .84, 1],
      );
    c.drawCircle(Offset.zero, 295, glow);
    // Dense static samples stay cached while the highlights animate.
    for (int layer = 0; layer < 4; layer++) {
      final points = <Offset>[];
      for (int i = 0; i < 4600; i++) {
        final a = rng.nextDouble() * _tau;
        final b = rng.nextDouble();
        final offset = (rng.nextDouble() - .5) * (layer == 0 ? 95 : 6);
        points.add(_polar(a, _rim(a, b) + offset));
      }
      c.drawPoints(
        ui.PointMode.points,
        points,
        Paint()
          ..strokeCap = StrokeCap.round
          ..strokeWidth = .8 + layer * .18
          ..color = aqua.withValues(alpha: .14 + layer * .12),
      );
    }
    for (final b in [0.0, 1.0]) {
      final path = Path();
      for (int i = 0; i <= 900; i++) {
        final a = i * _tau / 900;
        final p = _polar(a, _rim(a, b) + rng.nextDouble() * 2);
        if (i == 0) {
          path.moveTo(p.dx, p.dy);
        } else {
          path.lineTo(p.dx, p.dy);
        }
      }
      stroke
        ..color = aqua.withValues(alpha: .65)
        ..strokeWidth = 4
        ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 5);
      c.drawPath(path, stroke);
      stroke
        ..color = aqua
        ..strokeWidth = 1.4
        ..maskFilter = null;
      c.drawPath(path, stroke);
    }
    for (int i = 0; i < 12; i++) {
      final a = _tau * i / 12;
      stroke
        ..color = const Color(0x533fc5c1)
        ..strokeWidth = 2;
      c.drawArc(
        const Rect.fromLTWH(-141, -141, 282, 282),
        a,
        .49,
        false,
        stroke,
      );
      final p = _polar(a, 132),
          q = _polar(a + .47, 132),
          mid = _polar(a + .235, 104);
      c.drawPath(
        Path()
          ..moveTo(p.dx, p.dy)
          ..quadraticBezierTo(mid.dx, mid.dy, q.dx, q.dy),
        stroke,
      );
    }
    _sphere(c);
    _wordmark(c);
  }

  void _sphere(Canvas c) {
    final pen = Paint()
      ..style = PaintingStyle.stroke
      ..color = aqua
      ..strokeWidth = 1.7;
    c.drawCircle(Offset.zero, 87, pen);
    pen
      ..color = const Color(0x7847ebe1)
      ..strokeWidth = .85;
    c.drawCircle(Offset.zero, 82, pen);
    // Orthographic projection of staggered latitude rings on a sphere.
    Offset vertex(int row, int col) {
      final lat = (row / 16 - .5) * math.pi;
      final lon = (col + .5 * (row % 2)) * _tau / 28;
      final r = 84 * math.cos(lat);
      return Offset(
        r * math.sin(lon),
        84 * math.sin(lat) * .97 + r * math.cos(lon) * .243,
      );
    }

    for (int row = 0; row < 16; row++) {
      for (int col = 0; col < 28; col++) {
        final p = vertex(row, col);
        final near = math.cos(col * _tau / 28) > 0;
        pen.color = aqua.withValues(alpha: near ? .53 : .13);
        c.drawLine(p, vertex(row, col + 1), pen);
        c.drawLine(p, vertex(row + 1, col), pen);
        c.drawLine(p, vertex(row + 1, col + (row.isEven ? -1 : 1)), pen);
        if (near) c.drawCircle(p, 1.2, pen);
      }
    }
  }

  void _wordmark(Canvas c) {
    final text = TextPainter(
      text: const TextSpan(
        text: 'JARVIS',
        style: TextStyle(
          fontSize: 91,
          fontFamily: 'Helvetica Neue',
          fontWeight: FontWeight.w900,
          letterSpacing: 5,
          color: Color(0xffb2fffa),
        ),
      ),
      textDirection: TextDirection.ltr,
    )..layout();
    c.save();
    c.transform(Matrix4.skewX(-.26).storage);
    final bounds = Rect.fromCenter(
      center: Offset.zero,
      width: text.width + 8,
      height: text.height + 8,
    );
    c.saveLayer(bounds, Paint());
    text.paint(c, Offset(-text.width / 2, -text.height / 2));
    final dots = <Offset>[];
    final random = math.Random(78);
    for (double y = -50; y <= 50; y += 3) {
      for (double x = bounds.left; x < bounds.right; x += 2.9) {
        dots.add(
          Offset(x + random.nextDouble() * .7, y + random.nextDouble() * .6),
        );
      }
    }
    c.saveLayer(bounds, Paint()..blendMode = BlendMode.dstIn);
    c.drawPoints(
      ui.PointMode.points,
      dots,
      Paint()
        ..color = Colors.white
        ..strokeCap = StrokeCap.round
        ..strokeWidth = 2.65,
    );
    c.restore();
    c.restore();
    c.restore();
    text.dispose();
  }

  @override
  bool shouldRepaint(SpherePainter old) => false;
}

class ParticlePainter extends CustomPainter {
  final ValueNotifier<double> phase;
  final double level;
  final _points = Float32List(1200);
  ParticlePainter(this.phase, this.level) : super(repaint: phase);
  @override
  void paint(Canvas c, Size size) {
    _frame(c, size);
    final t = phase.value * _tau;
    final pen = Paint()
      ..color = const Color(0xffadfff8)
      ..strokeWidth = 1.6
      ..strokeCap = StrokeCap.round;
    final points = _points;
    for (int i = 0; i < 600; i++) {
      final a = i * 2.39996 + t;
      final band = .5 + .5 * math.sin(i * 12.9 + t * 2);
      final wave = math.sin(7 * a - 5 * t) + math.cos(4 * a + 2 * t);
      final r = _rim(a, band) + (4 + 11 * level) * wave;
      points[2 * i] = math.cos(a) * r;
      points[2 * i + 1] = math.sin(a) * r;
    }
    c.drawRawPoints(ui.PointMode.points, points, pen);
    pen
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.5
      ..color = aqua.withValues(alpha: .65 + level * .3);
    for (int i = 0; i < 3; i++) {
      c.drawArc(
        Rect.fromCircle(center: Offset.zero, radius: 92 + level * 10),
        -t + i * _tau / 3,
        .68,
        false,
        pen,
      );
    }
    c.drawCircle(
      Offset.zero,
      87 + level * 14,
      pen
        ..strokeWidth = 6
        ..color = aqua.withValues(alpha: .36 + level * .4)
        ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 8),
    );
  }

  @override
  bool shouldRepaint(ParticlePainter old) =>
      level != old.level || phase != old.phase;
}

class EdgeTexture extends CustomPainter {
  const EdgeTexture();

  @override
  void paint(Canvas canvas, Size size) {
    final radius = size.shortestSide * .41;
    for (final center in [
      Offset(0, size.height * .84),
      Offset(size.width * .85, 0),
    ]) {
      canvas.save();
      canvas.clipRect(Offset.zero & size);
      canvas.translate(center.dx, center.dy);
      canvas.drawCircle(
        Offset.zero,
        radius,
        Paint()
          ..shader = ui.Gradient.radial(Offset.zero, radius, const [
            Color(0x44009a9f),
            Color(0x00009a9f),
          ]),
      );
      final lattice = Path();
      const cell = 17.0;
      for (int i = -14; i <= 14; i++) {
        for (int j = -12; j <= 12; j++) {
          final origin = Offset(
            i * cell * 1.5,
            (j + (i.isOdd ? .5 : 0)) * cell * math.sqrt(3),
          );
          if (origin.distance > radius + cell) continue;
          lattice.addPolygon([
            for (int k = 0; k < 4; k++) origin + _polar(k * math.pi / 3, cell),
          ], false);
        }
      }
      canvas.drawPath(
        lattice,
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = .8
          ..shader = ui.Gradient.radial(Offset.zero, radius, const [
            Color(0x3657cbc9),
            Color(0x0057cbc9),
          ]),
      );
      canvas.restore();
    }
  }

  @override
  bool shouldRepaint(EdgeTexture old) => false;
}
