import unittest
from datetime import datetime
from unittest import mock

import report_date as r


class ReportDateTest(unittest.TestCase):
    def test_date_lines_are_corrected(self):
        for a, b in (('**검토 일자 :** 2026년 4월  ', '**검토 일자 :** 2030년 1월 2일  '), ('검토 일자: 2026년 4월 7일 (화)', '검토 일자: 2030년 1월 2일'), ('| 검토 일자 | 2026-04-07 |', '| 검토 일자 | 2030년 1월 2일 |'),
                     ('- 심사일: 2026.04.07', '- 심사일: 2030년 1월 2일'),
                     ('| 작성 일자 | 2026-04-07 |', '| 작성 일자 | 2030년 1월 2일 |'), ('**검토일자**: **2026년 4월 7일**', '**검토일자**: **2030년 1월 2일**')):
            self.assertEqual(r.fix(f'앞줄\n{a}\n뒷줄', '2030년 1월 2일'), f'앞줄\n{b}\n뒷줄')

    def test_other_dates_stay(self):
        for x in ('고시일: 2026년 4월 7일', '검토 일자: 2026년 4월 7일 게시 기준', '적용기준(2026.04.07 게시)에 따름', '착공 예정일 : 2026-04-07', '검토 일자 : 미기재'):
            self.assertEqual(r.fix(x, '2030년 1월 2일'), x)

    def test_today_is_korean_time(self):
        with mock.patch.object(r, 'datetime') as d:
            d.now.side_effect = lambda tz: datetime.fromisoformat('2029-12-31T15:30:00+00:00').astimezone(tz)
            self.assertEqual(r.today(), '2030년 1월 1일')


if __name__ == '__main__':
    unittest.main()
