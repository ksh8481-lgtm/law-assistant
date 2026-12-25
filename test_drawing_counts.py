"""평면도 기호 개수 대조 시험(합성 자료만 사용)."""
import os
import tempfile
import unittest

import drawing_counts as dc
import drawing_pipeline as dp
from test_dxf_tables import _g, dxf, text
from test_estimate_check import make_xlsx


def T(s):
    return {'text': s, 'x': 0, 'y': 0, 'h': 1, 'w': 1}


def ins(name, n, dx=1.0):
    return [(name, i * dx, 0.0, 1) for i in range(n)]


class ExtractTests(unittest.TestCase):
    def test_counts_named_symbols_on_plans_only(self):
        r = dc.extract(ins('00락볼트', 12) + ins('_DOT', 50) + ins('xr_현황도', 5) + ins('A$C123', 9) + ins('가로등', 2), [T('랜덤 Rock Bolt(40%%%)'), T('경사 5%')], '보강 계획 평면도')
        self.assertEqual([(k['name'], k['count'], k['rates']) for k in r], [('락볼트', 12, [40.0])])
        self.assertEqual(dc.extract(ins('락볼트', 12), [], '횡단면도'), [])                    # 단면도의 기호는 전체 개수가 아니다

    def test_stacked_symbols_are_counted_once(self):
        k, = dc.extract(ins('락볼트', 10) + ins('락볼트', 4), [], '평면도')
        self.assertEqual((k['count'], k['stacked']), (10, 4))

    def test_array_insert(self):
        k, = dc.extract([('락볼트', 0, 0, 6), ('락볼트', 9, 0, 1)], [], '평면도')
        self.assertEqual(k['count'], 7)


class CountCellTests(unittest.TestCase):
    def test_price_after_the_unit_is_not_a_count(self):
        self.assertEqual(dc._counts_in({1: '락볼트', 2: 'L=3.0m', 3: 60, 4: '공', 5: 21000, 6: 1260000}), [60.0])
        self.assertEqual(dc._counts_in({1: '락볼트', 2: '공', 3: 60, 4: 21000}), [60.0])
        self.assertEqual(dc._counts_in({1: '락볼트', 2: 120, 3: '공', 4: '의', 5: 0.5, 6: '=', 7: 60, 8: '공'}), [120.0, 60.0])
        self.assertEqual(dc._counts_in({1: '락볼트 천공', 2: 180, 3: 'm'}), [])


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def verdict(self, n, rows, notes=('랜덤 Rock Bolt(40%)',), sheet='집계'):
        p = os.path.join(self.tmp.name, 'q.xlsx')
        make_xlsx(p, {sheet: rows})
        r = dc.compare([{'file': 'a.dxf', 'counts': dc.extract(ins('락볼트', n), [T(s) for s in notes], '평면도')}], [{'path': p, 'name': 'q.xlsx'}], [])
        return r['rows'][0]['verdict'], dc.markdown(r)

    def test_count_and_rate_match(self):
        self.assertEqual(self.verdict(100, [['락볼트', 100, '공', '의', 0.4, '=', 40, '공']])[0], '일치')
        self.assertEqual(self.verdict(101, [['Rock Bolt', None, '공', 41]])[0], '일치')                 # 40.4 를 올린 수
        self.assertIn('40% 적용', self.verdict(100, [['락볼트', 40, '공']])[1])

    def test_rate_must_be_written_on_the_drawing(self):
        self.assertEqual(self.verdict(100, [['락볼트', 40, '공']], notes=())[0], '다름(확인 필요)')

    def test_partly_and_not_matching(self):
        self.assertEqual(self.verdict(100, [['락볼트', 100, '공'], ['락볼트 설치', 90, '공']])[0], '일부만 같음(확인 필요)')
        self.assertEqual(self.verdict(100, [['락볼트', 90, '공']])[0], '다름(확인 필요)')

    def test_another_item_that_only_mentions_the_symbol(self):
        self.assertEqual(self.verdict(100, [['락볼트 설치용 앵커', 100, '개']])[0], '서류에서 못 찾음')
        self.assertEqual(self.verdict(100, [['b. ROCK BOLT 제작 및 설치', 100, '공']])[0], '일치')

    def test_symbols_split_over_two_plans(self):
        p = os.path.join(self.tmp.name, 'q.xlsx')
        make_xlsx(p, {'집계': [['락볼트', 100, '공']]})
        d = [{'file': f'{i}.dxf', 'counts': dc.extract(ins('락볼트', n), [], '평면도')} for i, n in enumerate((60, 40))]
        r = dc.compare(d, [{'path': p, 'name': 'q.xlsx'}], [])
        self.assertEqual([k['verdict'] for k in r['rows']], ['일치', '일치'])
        self.assertIn('평면도 2장 합계', dc.markdown(r))

    def test_a_late_different_value_is_not_lost(self):
        self.assertEqual(self.verdict(100, [['락볼트', 100, '공']] * 300 + [['락볼트', 90, '공']])[0], '일부만 같음(확인 필요)')

    def test_not_in_the_documents(self):
        v, md = self.verdict(100, [['맨홀', 3, '개소']])
        self.assertEqual((v, md), ('서류에서 못 찾음', ''))
        self.assertEqual(self.verdict(100, [['락볼트', 1, '개']], sheet='락볼트 단위수량')[0], '서류에서 못 찾음')      # 1공당 수량

    def test_none(self):
        self.assertIsNone(dc.compare([{'file': 'a', 'counts': []}], [], []))
        self.assertEqual(dc.markdown(None), '')

    def test_pipeline(self):
        blk = _g((0, 'BLOCK'), (2, '락볼트'), (10, 0), (20, 0), (0, 'LINE'), (10, 0), (20, 0), (11, 1), (21, 1), (0, 'ENDBLK'))
        ents = ''.join(_g((0, 'INSERT'), (2, '락볼트'), (10, i), (20, 0)) for i in range(8)) + text(0, 5, '비탈면 보강 계획평면도', 0.5)
        p, q = os.path.join(self.tmp.name, 'p.dxf'), os.path.join(self.tmp.name, 'q.xlsx')
        with open(p, 'wb') as f:
            f.write(dxf(ents, blocks=blk).encode('utf-8'))
        make_xlsx(q, {'집계': [['락볼트', 7, '공']]})
        md = dp.analyze_project([{'path': p, 'name': 'p.dxf'}], [{'path': q, 'name': 'q.xlsx'}], [])['markdown']
        self.assertIn('⑨', md)
        self.assertIn('| 락볼트 | 8 | 7: 물량산출서 집계 1행 | 다름(확인 필요) |', md)


if __name__ == '__main__':
    unittest.main()
