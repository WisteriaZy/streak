import 'dart:io';

import 'package:flutter/foundation.dart' show debugPrint;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// Reads the OS system accent color (Android 12+ Material You, Windows DWM)
/// via the `streak/platform` MethodChannel and listens for live changes.
class DynamicColorService {
  const DynamicColorService._();

  static const _channel = MethodChannel('streak/platform');

  static Color? _systemAccent;
  static bool _initialized = false;
  static VoidCallback? onChanged;

  static Color? get systemAccent => _systemAccent;

  static bool get supported => Platform.isWindows || Platform.isAndroid;

  static Future<void> init() async {
    if (_initialized) return;
    _initialized = true;
    _channel.setMethodCallHandler((call) async {
      if (call.method == 'onSystemAccentColorChanged') {
        final raw = call.arguments;
        if (raw is int) {
          final next = Color(raw);
          if (_systemAccent != next) {
            _systemAccent = next;
            onChanged?.call();
          }
        }
      }
      return null;
    });
    await refresh();
  }

  static Future<Color?> refresh() async {
    if (!supported) return _systemAccent;
    try {
      final raw = await _channel.invokeMethod<int>('getSystemAccentColor');
      if (raw != null) {
        _systemAccent = Color(raw);
      }
    } on MissingPluginException {
      // Ignored in unit tests or platforms without the native handler.
    } catch (e) {
      debugPrint('Could not read system accent color: $e');
    }
    return _systemAccent;
  }

  /// Test helper to inject a system accent color in widget/unit tests.
  static void setSystemAccentForTest(Color? color) {
    _systemAccent = color;
    onChanged?.call();
  }
}
