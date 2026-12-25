"""상세도 1m당·개당 재료표 ↔ 산출서 단위수량 시험(합성 자료만 사용)."""
import os
import tempfile
import unittest

import drawing_units as du
from test_estimate_check import make_xlsx


def table(**kw):
    """집수거(개당, 경사마다 값) + 도수로(M당, 토사값과 괄호 값)가 한 표에 있는 모양."""
    t = {'columns': ['도수로 (Bxh)', '공종', '', '집 수 거( 개 당 )', '', '', '도 수 로( M 당 )', ''],
         'rows': [['', '구분', '콘크리트', '거푸집', '터파기', '콘크리트', '거푸집', '철근'],
                  ['', '규격', '21MPa M³', '유로폼 M²', 'M³', '21MPa M³', '유로폼 M²', 'D13 (kgf)'],
                  ['700x600', '1:1.0', '1.214', '7.111', '5.222', '0.310', '2.50', '20.400'],
                  ['', '1:1.5', '1.106', '6.333', '4.444', '(0.450)', '(1.20)', '(20.400)'],
                  ['', '1:2.0', '1.052', '6.015', '4.101', '', '', ''],
                  ['500x400', '1:1.0', '0.900', '5.000', '3.000', '0.250', '2.00', '15.000'],
                  ['', '1:1.5', '0.800', '4.500', '2.500', '(0.380)', '(0.80)', '(15.000)'],
                  ['', '1:2.0', '0.700', '4.000', '2.000', '', '', '']]}
    t.update(kw)
    return t


HEAD = [['공종', None, None, '콘크리트', None, '거푸집', '철 근', '터 파 기'], [None, '규 격', '수 량', '25-21-12', '25-18-8', '합판', 'D13', '토사'],
        ['구분', None, None, '㎥', '㎥', '㎡', 'TON', '㎥']]


class ExtractTests(unittest.TestCase):
    def test_groups_sizes_and_parentheses(self):
        x = du.extract([table()])
        self.assertEqual(len(x), 10)
        chute = [v for v in x if '수로' in v['name'].replace(' ', '')]
        self.assertEqual([(v['size'], v['paren'], v['values']['콘크리트']) for v in chute],
                         [((700, 600), False, (0.31, 'm3')), ((700, 600), True, (0.45, 'm3')), ((500, 400), False, (0.25, 'm3')), ((500, 400), True, (0.38, 'm3'))])
        self.assertEqual({v['slope'] for v in chute}, {''})                 # 여러 경사에 걸친 칸은 옆 경사의 값이 아니다
        self.assertEqual([v['slope'] for v in x if v not in chute][:3], ['1.0', '1.5', '2.0'])

    def test_heading_that_can_be_split_two_ways_is_not_guessed(self):
        self.assertIsNone(du._segments({0: '콘크리트', 1: '거푸집', 2: '터파기', 3: '되메우기', 4: '철근'}, [1, 4]))
        self.assertEqual(du._segments({0: '콘크리트', 1: '거푸집', 2: '터파기', 3: '콘크리트', 4: '거푸집'}, [1, 4]), [[0, 1, 2], [3, 4]])
        self.assertIsNone(du._segments({c: '콘크리트' for c in range(12)}, list(range(12))))

    def test_ambiguous_heading_is_not_guessed(self):
        t = table()
        t['rows'][0] = ['', '구분', '콘크리트', '거푸집', '터파기', '철근', '되메우기', '']
        self.assertEqual(du.extract([t]), [])

    def test_table_without_sizes_or_basis_is_ignored(self):
        self.assertEqual(du.extract([table(columns=['', '', '', '', '', '', '', ''])]), [])
        self.assertEqual(du.extract([{'columns': ['공종', '규격', '수량'], 'rows': [['콘크리트', '25-21-12', '3.0']]}]), [])
        self.assertEqual(du.extract([{'columns': [], 'rows': []}]), [])


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_rows(self, rows):
        p = os.path.join(self.tmp.name, 'q.xlsx')
        make_xlsx(p, {'산출근거': HEAD + rows})
        return du.compare([{'file': 'a.dxf', 'lines': du.extract([table()])}], [{'path': p, 'name': 'q.xlsx'}])

    def pair(self, name, size, qty, vals):
        return [[name, size, qty] + vals, [None, None, None] + [None if v is None else round(v * qty, 4) for v in vals]]

    def test_matching_rows(self):
        r = self.run_rows(self.pair('도수로 (1:2.0)', '700x600', 12.5, [0.31, None, 2.5, 0.0204, None]) + self.pair('집수거', '700x600', 1, [1.11, None, 6.33, None, 4.44]))
        self.assertEqual([(len(x['diffs']), len(x['same']), x['unsure']) for x in r['rows']], [(0, 3, False), (0, 3, False)])
        self.assertIn('모두 같음 2개', du.markdown(r))

    def test_wrong_value_is_found_with_where_it_also_appears(self):
        r = self.run_rows(self.pair('도수로', '700x600', 10, [0.38, None, 2.5, 0.0204, None]))
        d, = r['rows'][0]['diffs']
        self.assertEqual((d['item'], d['draw'], d['take'], d['also']), ('콘크리트', (0.31, 'm3'), (0.38, 'm3'), '500x400 괄호'))
        self.assertIn('0.7m3 많음 (x 10)', du.markdown(r))

    def test_item_missing_from_the_takeoff(self):
        r = self.run_rows(self.pair('도수로', '700x600', 10, [0.31, None, 2.5, None, None]))
        self.assertEqual([(d['item'], d['take']) for d in r['rows'][0]['diffs']], [('철근', None)])

    def test_zero_is_not_the_same_as_missing(self):
        r = self.run_rows(self.pair('도수로', '700x600', 10, [0.0, 0.31, 2.5, 0.0, None]))
        self.assertEqual([(d['item'], d['take']) for d in r['rows'][0]['diffs']], [('철근', (0.0, 'ton'))])        # 다른 배합 칸의 0 은 방해하지 않는다
        self.assertIn('0.204ton 적음', du.markdown(r))

    def test_only_rounding_is_tolerated(self):
        same = lambda d, t, du_='m3', tu='m3': du._same((d, du_), (t, tu))
        self.assertTrue(same(1.106, 1.11))
        self.assertTrue(same(20.4, 0.0204, 'kg', 'ton'))
        self.assertFalse(same(1.0, 1.004))
        self.assertFalse(same(0.31, 0.3))                                 # 자릿수를 줄였어도 3% 차이는 알린다
        self.assertIsNone(same(1.0, 1.0, 'm3', 'm2'))
        self.assertTrue(same(0.0, 0.0))

    def test_missing_unit_is_mentioned(self):
        t = table()
        t['rows'][1] = [''] * 8
        p = os.path.join(self.tmp.name, 'q.xlsx')
        make_xlsx(p, {'산출근거': HEAD + self.pair('도수로', '700x600', 10, [0.31, None, 2.5, None, None])})
        r = du.compare([{'file': 'a.dxf', 'lines': du.extract([t])}], [{'path': p, 'name': 'q.xlsx'}])
        self.assertIn('콘크리트(한쪽에 단위 표기 없음)', r['rows'][0]['same'])

    def test_rows_that_are_not_unit_quantities_are_not_used(self):
        self.assertEqual(self.run_rows([['도수로', '700x600', 10, 3.1, None, 25, 0.204, None]])['rows'], [])          # 아랫줄에 곱셈이 없다
        bad = self.pair('도수로', '700x600', 10, [0.31, None, 2.5, 0.0204, None])
        bad[1][3] = 9.9
        self.assertEqual(self.run_rows(bad)['rows'], [])

    def test_other_facility_or_size_is_not_compared(self):
        self.assertEqual(self.run_rows(self.pair('U형측구', '700x600', 10, [0.31, None, 2.5, None, None]) + self.pair('도수로', '900x900', 10, [0.31, None, 2.5, None, None]))['rows'], [])

    def test_nothing_in_common_is_marked_unsure(self):
        r = self.run_rows(self.pair('도수로', '700x600', 10, [9.0, None, 9.0, None, None]))
        self.assertTrue(r['rows'][0]['unsure'])
        self.assertIn('분명하지 않음', du.markdown(r))

    def test_no_drawing_lines(self):
        self.assertIsNone(du.compare([{'file': 'a', 'lines': []}], []))
        self.assertEqual(du.markdown(None), '')


if __name__ == '__main__':
    unittest.main()
