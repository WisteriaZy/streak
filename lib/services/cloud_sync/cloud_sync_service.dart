import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart' show debugPrint;
import 'package:streak/core/database/local_store.dart';
import 'package:streak/services/backup_service.dart';
import 'package:streak/services/folder_sync.dart';

class CloudSyncService {
  const CloudSyncService._();

  static const enabledKey = 'cloudSyncEnabled';
  static const urlKey = 'cloudSyncUrl';
  static const tokenKey = 'cloudSyncToken';
  static const revisionKey = 'cloudSyncRevision';
  static const lastAtKey = 'cloudSyncLastAt';

  static String? _lastError;
  static String? get lastError => _lastError;

  static bool get enabled => LocalStore.setting(enabledKey, false);
  static String get url => normalizeUrl(LocalStore.setting(urlKey, ''));
  static String get token => LocalStore.setting(tokenKey, '').trim();
  static int get revision => LocalStore.setting(revisionKey, 0);
  static DateTime? get lastAt =>
      DateTime.tryParse(LocalStore.setting(lastAtKey, ''));

  static bool get isConfigured =>
      enabled && url.isNotEmpty && token.isNotEmpty;

  static String normalizeUrl(String raw) {
    var trimmed = raw.trim();
    while (trimmed.endsWith('/')) {
      trimmed = trimmed.substring(0, trimmed.length - 1);
    }
    return trimmed;
  }

  /// Validates connectivity and Bearer token against `/api/v1/backup/export`.
  /// Returns `null` on success or a human-readable error message on failure.
  static Future<String?> testConnection({
    required String baseUrl,
    required String authToken,
  }) async {
    final cleanUrl = normalizeUrl(baseUrl);
    final cleanToken = authToken.trim();
    if (cleanUrl.isEmpty) return 'Server URL is empty.';
    if (cleanToken.isEmpty) return 'Sync Token is empty.';
    final Uri uri;
    try {
      uri = Uri.parse('$cleanUrl/api/v1/backup/export');
      if (!uri.hasScheme || (uri.scheme != 'http' && uri.scheme != 'https')) {
        return 'Server URL must start with http:// or https://';
      }
    } catch (_) {
      return 'Invalid server URL.';
    }

    final client = HttpClient()..connectionTimeout = const Duration(seconds: 8);
    try {
      final req = await client.getUrl(uri);
      req.headers.set(HttpHeaders.authorizationHeader, 'Bearer $cleanToken');
      final resp = await req.close().timeout(const Duration(seconds: 10));
      await resp.drain<void>();
      if (resp.statusCode == 200) return null;
      if (resp.statusCode == 401) return 'Unauthorized: invalid Sync Token.';
      return 'Server returned HTTP ${resp.statusCode}.';
    } catch (e) {
      return 'Connection failed: $e';
    } finally {
      client.close(force: true);
    }
  }

  /// Pushes local state and absorbs any remote changes.
  /// Returns number of absorbed items (`-1` if the request failed).
  static Future<int> syncNow() async {
    if (!isConfigured) return 0;
    final base = url;
    final authToken = token;
    final knownRev = revision;
    final payload = BackupService.buildPayload();

    final client = HttpClient()
      ..connectionTimeout = const Duration(seconds: 10);
    try {
      final req = await client.postUrl(Uri.parse('$base/api/v1/sync'));
      req.headers.set(HttpHeaders.authorizationHeader, 'Bearer $authToken');
      req.headers.contentType = ContentType.json;
      req.add(
        utf8.encode(
          json.encode({
            'knownRevision': knownRev,
            'payload': payload,
          }),
        ),
      );
      final resp = await req.close().timeout(const Duration(seconds: 20));
      final rawBody = await utf8.decodeStream(resp);
      if (resp.statusCode != 200) {
        _lastError = 'HTTP ${resp.statusCode}';
        debugPrint('Cloud sync HTTP ${resp.statusCode}: $rawBody');
        return -1;
      }

      final decoded = json.decode(rawBody);
      if (decoded is! Map) {
        _lastError = 'Invalid response';
        return -1;
      }

      var brought = 0;
      final snapshot = decoded['snapshot'];
      if (snapshot is Map) {
        try {
          final parsed = BackupService.parse(json.encode(snapshot));
          brought = await FolderSync.absorb(parsed);
        } catch (e) {
          // Empty server snapshot throws "No habits found"; ignore cleanly.
          debugPrint('Cloud sync snapshot skipped: $e');
        }
      }

      final rev = decoded['revision'];
      if (rev is int) {
        await LocalStore.writeSetting(revisionKey, rev);
      }
      await LocalStore.writeSetting(lastAtKey, DateTime.now().toIso8601String());
      _lastError = null;
      return brought;
    } catch (e) {
      _lastError = '$e';
      debugPrint('Cloud sync failed: $e');
      return -1;
    } finally {
      client.close(force: true);
    }
  }
}

/// Long-lived SSE listener for desktop clients to receive near-instant sync
/// notifications when another device or MCP tool mutates server state.
class SseWatcher {
  SseWatcher({required this.onRevision});

  final void Function(int revision) onRevision;

  HttpClient? _client;
  StreamSubscription<String>? _sub;
  Timer? _retryTimer;
  bool _running = false;
  int _backoffSeconds = 2;

  static bool get supported =>
      Platform.isWindows || Platform.isLinux || Platform.isMacOS;

  void start() {
    if (!supported || _running || !CloudSyncService.isConfigured) return;
    _running = true;
    _backoffSeconds = 2;
    unawaited(_connect());
  }

  void stop() {
    _running = false;
    _retryTimer?.cancel();
    _retryTimer = null;
    unawaited(_sub?.cancel());
    _sub = null;
    _client?.close(force: true);
    _client = null;
  }

  Future<void> _connect() async {
    if (!_running || !CloudSyncService.isConfigured) return;
    final base = CloudSyncService.url;
    final authToken = CloudSyncService.token;
    final client = HttpClient()
      ..connectionTimeout = const Duration(seconds: 10);
    _client = client;

    try {
      final req = await client.getUrl(Uri.parse('$base/api/v1/events'));
      req.headers.set(HttpHeaders.authorizationHeader, 'Bearer $authToken');
      req.headers.set(HttpHeaders.acceptHeader, 'text/event-stream');
      req.headers.set(HttpHeaders.cacheControlHeader, 'no-cache');
      final resp = await req.close().timeout(const Duration(seconds: 15));
      if (resp.statusCode != 200) {
        await resp.drain<void>();
        _scheduleReconnect();
        return;
      }

      _backoffSeconds = 2;
      _sub = resp
          .transform(utf8.decoder)
          .transform(const LineSplitter())
          .listen(
            _handleLine,
            onError: (_) => _scheduleReconnect(),
            onDone: _scheduleReconnect,
            cancelOnError: true,
          );
    } catch (_) {
      _scheduleReconnect();
    }
  }

  void _handleLine(String line) {
    if (!line.startsWith('data:')) return;
    final raw = line.substring(5).trim();
    if (raw.isEmpty) return;
    try {
      final decoded = json.decode(raw);
      if (decoded is Map && decoded['revision'] is int) {
        final rev = decoded['revision'] as int;
        if (rev > CloudSyncService.revision) {
          onRevision(rev);
        }
      }
    } catch (_) {}
  }

  void _scheduleReconnect() {
    if (!_running) return;
    unawaited(_sub?.cancel());
    _sub = null;
    _client?.close(force: true);
    _client = null;
    final delay = _backoffSeconds;
    _backoffSeconds = (_backoffSeconds * 2).clamp(2, 60);
    _retryTimer?.cancel();
    _retryTimer = Timer(Duration(seconds: delay), () {
      if (_running) unawaited(_connect());
    });
  }
}
