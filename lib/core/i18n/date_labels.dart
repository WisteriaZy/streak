import 'package:intl/intl.dart';

class WeekdayLabels {
  const WeekdayLabels._();

  static List<String> shortMonFirst(String locale) {
    final s = DateFormat('', _resolve(locale)).dateSymbols.SHORTWEEKDAYS;
    return [s[1], s[2], s[3], s[4], s[5], s[6], s[0]];
  }

  static List<String> shortSunFirst(String locale) =>
      List<String>.from(DateFormat('', _resolve(locale)).dateSymbols.SHORTWEEKDAYS);

  static List<String> narrowFrom(String locale, int weekStart) {
    final n = DateFormat('', _resolve(locale)).dateSymbols.NARROWWEEKDAYS;
    return _rotate(n, weekStart);
  }

  static List<String> shortFrom(String locale, int weekStart) {
    final s = DateFormat('', _resolve(locale)).dateSymbols.SHORTWEEKDAYS;
    return _rotate(s, weekStart);
  }

  static List<String> _rotate(List<String> sunFirst, int weekStart) =>
      List.generate(7, (i) {
        final weekday = ((weekStart - 1 + i) % 7) + 1;
        return sunFirst[weekday % 7];
      });

  static String _resolve(String locale) => locale.isEmpty ? 'en' : locale;
}

class MonthLabels {
  const MonthLabels._();

  static List<String> short(String locale) => [
        for (final month
            in DateFormat('', WeekdayLabels._resolve(locale)).dateSymbols.SHORTMONTHS)
          month.replaceAll('.', ''),
      ];

  static List<String> full(String locale) => List<String>.from(
        DateFormat('', WeekdayLabels._resolve(locale)).dateSymbols.MONTHS,
      );
}

/// Global locale-aware date formatter honoring the user's `dateFormat` setting.
class AppDateFormat {
  const AppDateFormat._();

  static const int auto = 0;
  static const int isoYmd = 1;
  static const int longYmd = 2;
  static const int mdy = 3;
  static const int dmy = 4;

  static const List<int> all = [auto, isoYmd, longYmd, mdy, dmy];

  static bool _cjk(String locale) {
    final lower = locale.toLowerCase();
    return lower.startsWith('zh') ||
        lower.startsWith('ja') ||
        lower.startsWith('ko');
  }

  static String _resolve(String? locale) =>
      (locale == null || locale.isEmpty) ? 'en' : locale;

  static String _p(int value) => value < 10 ? '0$value' : '$value';

  static String _weekdayShort(DateTime date, String locale) =>
      DateFormat.E(locale).format(date);

  static String _weekdayFull(DateTime date, String locale) =>
      DateFormat.EEEE(locale).format(date);

  /// Today hero header (e.g. `12月6日 星期日` / `Sunday, Dec 6`).
  static String hero(DateTime date, String? locale, [int format = auto]) {
    final loc = _resolve(locale);
    switch (format) {
      case isoYmd:
        return '${date.year}-${_p(date.month)}-${_p(date.day)} ${_weekdayShort(date, loc)}';
      case longYmd:
        return '${DateFormat.yMMMd(loc).format(date)} ${_weekdayShort(date, loc)}';
      case mdy:
        return '${_p(date.month)}/${_p(date.day)}/${date.year} ${_weekdayShort(date, loc)}';
      case dmy:
        return '${_p(date.day)}/${_p(date.month)}/${date.year} ${_weekdayShort(date, loc)}';
      default:
        if (_cjk(loc)) {
          return '${DateFormat.MMMd(loc).format(date)} ${_weekdayFull(date, loc)}';
        }
        return '${_weekdayFull(date, loc)}, ${DateFormat.MMMd(loc).format(date)}';
    }
  }

  /// Compact date with weekday for Windows Desk Island card & panel header.
  static String island(DateTime date, String? locale, [int format = auto]) {
    final loc = _resolve(locale);
    switch (format) {
      case isoYmd:
        return '${_p(date.month)}-${_p(date.day)} ${_weekdayShort(date, loc)}';
      case longYmd:
        return '${DateFormat.MMMd(loc).format(date)} ${_weekdayShort(date, loc)}';
      case mdy:
        return '${_p(date.month)}/${_p(date.day)} ${_weekdayShort(date, loc)}';
      case dmy:
        return '${_p(date.day)}/${_p(date.month)} ${_weekdayShort(date, loc)}';
      default:
        if (_cjk(loc)) {
          return '${DateFormat.MMMd(loc).format(date)} ${_weekdayShort(date, loc)}';
        }
        return DateFormat.MMMEd(loc).format(date);
    }
  }

  /// Short month+day without year (e.g. `12月6日` / `12-06` / `Dec 6`).
  static String short(DateTime date, String? locale, [int format = auto]) {
    final loc = _resolve(locale);
    switch (format) {
      case isoYmd:
        return '${_p(date.month)}-${_p(date.day)}';
      case longYmd:
        return DateFormat.MMMd(loc).format(date);
      case mdy:
        return '${_p(date.month)}/${_p(date.day)}';
      case dmy:
        return '${_p(date.day)}/${_p(date.month)}';
      default:
        return DateFormat.MMMd(loc).format(date);
    }
  }

  /// Full date with year (e.g. `2026年12月6日` / `2026-12-06` / `Dec 6, 2026`).
  static String medium(DateTime date, String? locale, [int format = auto]) {
    final loc = _resolve(locale);
    switch (format) {
      case isoYmd:
        return '${date.year}-${_p(date.month)}-${_p(date.day)}';
      case longYmd:
        return DateFormat.yMMMd(loc).format(date);
      case mdy:
        return '${_p(date.month)}/${_p(date.day)}/${date.year}';
      case dmy:
        return '${_p(date.day)}/${_p(date.month)}/${date.year}';
      default:
        return DateFormat.yMMMd(loc).format(date);
    }
  }

  /// Short date with weekday (e.g. for due dates in Desk Island).
  static String shortWithWeekday(
    DateTime date,
    String? locale, [
    int format = auto,
  ]) {
    final loc = _resolve(locale);
    if (format == auto) {
      if (_cjk(loc)) {
        return '${DateFormat.MMMd(loc).format(date)} ${_weekdayShort(date, loc)}';
      }
      return DateFormat.MMMEd(loc).format(date);
    }
    return '${short(date, loc, format)} ${_weekdayShort(date, loc)}';
  }

  /// Month & year header (e.g. `2026年12月` / `December 2026`).
  static String monthYear(
    DateTime date,
    String? locale, {
    bool shortMonth = false,
  }) {
    final loc = _resolve(locale);
    return shortMonth
        ? DateFormat.yMMM(loc).format(date)
        : DateFormat.yMMMM(loc).format(date);
  }
}
