import 'dart:async';
import 'dart:ui' show AppExitResponse;

import 'package:flutter/widgets.dart';
import 'package:streak/core/database/local_store.dart';
import 'package:streak/services/cloud_sync/cloud_sync_service.dart';
import 'package:streak/services/folder_sync.dart';

class AutoSync {
  const AutoSync._();

  static const _folderSettle = Duration(seconds: 15);
  static const _cloudSettle = Duration(seconds: 2);
  static const _every = Duration(minutes: 2);

  static bool Function() _enabled = () => false;
  static Future<void> Function() _reload = () async {};
  static Future<bool> Function() _save = () async => false;
  static AppLifecycleListener? _exit;
  static SseWatcher? _sse;
  static Timer? _soon;
  static Timer? _ticker;
  static bool _dirty = false;
  static bool _active = false;
  static bool _busy = false;
  static bool _again = false;

  static bool get _cloudOn => CloudSyncService.isConfigured;

  static bool get _anyEnabled => _enabled() || _cloudOn;

  static Duration get _settle => _cloudOn ? _cloudSettle : _folderSettle;

  static void start({
    required bool Function() enabled,
    required Future<void> Function() reload,
    required Future<bool> Function() save,
  }) {
    _enabled = enabled;
    _reload = reload;
    _save = save;
    LocalStore.onChanged = changed;
    _exit ??= AppLifecycleListener(
      onExitRequested: () async {
        await flush();
        return AppExitResponse.exit;
      },
    );
    _sse ??= SseWatcher(onRevision: (_) => unawaited(run()));
    _dirty = true;
    resume();
  }

  static void resume() {
    _active = true;
    _ticker?.cancel();
    _ticker = null;
    if (!_anyEnabled) {
      _sse?.stop();
      return;
    }
    if (_cloudOn) {
      _sse?.start();
    } else {
      _sse?.stop();
    }
    _ticker = Timer.periodic(_every, (_) => run());
    unawaited(run());
  }

  static Future<void> pause() async {
    _active = false;
    _ticker?.cancel();
    _ticker = null;
    _sse?.stop();
    await flush();
  }

  static void stop() {
    _ticker?.cancel();
    _ticker = null;
    _soon?.cancel();
    _sse?.stop();
    LocalStore.onChanged = null;
  }

  static Future<void> flush() async {
    _soon?.cancel();
    if (_dirty) await run();
  }

  static void changed() {
    _dirty = true;
    if (!_anyEnabled) return;
    if (_active && _ticker == null) resume();
    _soon?.cancel();
    _soon = Timer(_settle, run);
  }

  static void reconfigure() {
    if (!_active) return;
    if (_anyEnabled) {
      resume();
    } else {
      _ticker?.cancel();
      _ticker = null;
      _soon?.cancel();
      _sse?.stop();
    }
  }

  static Future<void> run() async {
    if (!_anyEnabled) return;
    if (_busy) {
      _again = true;
      return;
    }
    _busy = true;
    try {
      var brought = 0;
      if (_enabled()) {
        brought += await LocalStore.guardWrites(FolderSync.pull);
      }
      if (_cloudOn) {
        final cloudBrought = await LocalStore.guardWrites(
          CloudSyncService.syncNow,
        );
        if (cloudBrought > 0) brought += cloudBrought;
      }
      if (brought > 0) {
        await LocalStore.idle();
        await _reload();
      }
      if (_dirty) {
        _dirty = false;
        if (_enabled() && !await _save()) _dirty = true;
      }
    } catch (e) {
      debugPrint('Auto sync failed: $e');
    } finally {
      _busy = false;
      if (_again) {
        _again = false;
        unawaited(run());
      }
    }
  }
}
