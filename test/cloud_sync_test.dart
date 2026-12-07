import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:intl/date_symbol_data_local.dart';
import 'package:streak/app/theme/color_themes.dart';
import 'package:streak/app/theme/dynamic_color_service.dart';
import 'package:streak/core/database/local_store.dart';
import 'package:streak/core/i18n/date_labels.dart';
import 'package:streak/features/settings/state/settings_controller.dart';
import 'package:streak/services/backup_archive.dart';
import 'package:streak/services/backup_service.dart';
import 'package:streak/services/cloud_sync/cloud_sync_service.dart';
import 'package:streak/services/folder_sync.dart';

import 'support/app_harness.dart';

void main() {
  useEmptyStore();

  setUpAll(() async {
    await initializeDateFormatting();
  });

  group('cloud sync storage and merge', () {
    test('cloudSyncEnabled activates LocalStore change tracking', () async {
      await LocalStore.writeSetting('autoBackupFolder', '');
      await LocalStore.writeSetting(CloudSyncService.enabledKey, true);

      await LocalStore.writeHabit(testHabit(id: 'read', name: 'Read'));

      expect(LocalStore.changedAt('read'), isNotNull);
    });

    test('cloud sync credentials are excluded from backupSettingKeys', () {
      expect(backupSettingKeys, isNot(contains(CloudSyncService.enabledKey)));
      expect(backupSettingKeys, isNot(contains(CloudSyncService.urlKey)));
      expect(backupSettingKeys, isNot(contains(CloudSyncService.tokenKey)));
      expect(backupSettingKeys, isNot(contains(CloudSyncService.revisionKey)));
      expect(backupSettingKeys, isNot(contains(CloudSyncService.lastAtKey)));
      expect(backupSettingKeys, contains('dynamicColor'));
      expect(backupSettingKeys, contains('dateFormat'));
    });

    test('normalizeUrl strips trailing slashes and whitespace', () {
      expect(
        CloudSyncService.normalizeUrl('  https://s-task.wisteriazy.moe/// '),
        'https://s-task.wisteriazy.moe',
      );
    });

    test('FolderSync.absorb merges remote payload when cloudSyncEnabled', () async {
      await LocalStore.writeSetting(CloudSyncService.enabledKey, true);
      final remote = BackupService.parse(
        '{"app":"streak","version":2,"exportedAt":"2026-12-06T12:00:00Z",'
        '"device":"server","changes":{"remote1":1700000000000},'
        '"habits":[{"id":"remote1","name":"Stretch","color":4286339836,"order":0}]}',
      );

      final brought = await FolderSync.absorb(remote);

      expect(brought, 1);
      expect(LocalStore.habit('remote1')?.name, 'Stretch');
    });
  });

  group('date format and Chinese weekday labels', () {
    test('Chinese narrow weekday labels are distinct characters', () {
      final labels = WeekdayLabels.narrowFrom('zh-CN', 1);
      expect(labels, ['一', '二', '三', '四', '五', '六', '日']);
    });

    test('AppDateFormat formats Chinese island & hero dates naturally', () {
      final sunday = DateTime(2026, 12, 6);
      final islandAuto = AppDateFormat.island(sunday, 'zh-CN', AppDateFormat.auto);
      expect(islandAuto, contains('12月6日'));
      expect(islandAuto.startsWith('周'), isFalse);

      expect(
        AppDateFormat.medium(sunday, 'zh-CN', AppDateFormat.isoYmd),
        '2026-12-06',
      );
      expect(
        AppDateFormat.medium(sunday, 'zh-CN', AppDateFormat.mdy),
        '12/06/2026',
      );
      expect(
        AppDateFormat.medium(sunday, 'zh-CN', AppDateFormat.dmy),
        '06/12/2026',
      );
    });
  });

  group('dynamic color theme', () {
    test('SettingsController resolves dynamic ColorTheme when enabled', () async {
      DynamicColorService.setSystemAccentForTest(const Color(0xFF0078D4));
      addTearDown(() => DynamicColorService.setSystemAccentForTest(null));

      final settings = SettingsController();
      await settings.setDynamicColor(true);

      expect(settings.dynamicColor, isTrue);
      expect(settings.colorTheme?.id, ColorTheme.dynamicId);
      expect(settings.accentColor, const Color(0xFF0078D4));

      await settings.setColorTheme(ColorTheme.nord);
      expect(settings.dynamicColor, isFalse);
      expect(settings.colorTheme?.id, ColorTheme.nord.id);
    });
  });
}
