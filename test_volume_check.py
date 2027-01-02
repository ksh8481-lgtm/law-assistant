"""부피 환산을 두 번 한 곳 찾기 시험. 이름·수량·금액은 모두 지어낸 값이다."""
import os
import tempfile
import unittest
from unittest import mock

import volume_check as v
from test_estimate_check import make_xlsx


def block(*lines):
    return {'lines': [(i + 1, t, {}) for i, t in enumerate(lines)]}


class TextTest(unittest.TestCase):
    def test_converted_quantity(self):
        for text, want in (('매립 토사 500 715 L/C 1.25/0.875 적용', (1.25, 0.875)), ('매립 500 625 L/C 1.25/1 적용', (1.25, 1.0)), ('보조기층 47.1 X(1.175÷0.95)= 58.3', (1.175, 0.95)), ('운반토 100 × 1.25 (L값) = 125', (1.25, 1.0)), ('매립 L/C 1.25/0.80 적용', (1.25, 0.8))):
            self.assertEqual(v.converted(text)[1:], want, text)
        for text in ('1.2 x 1.2 x 1.5', '3. 잔토 2.99 - 2.08 / 0.9 = 0.68', '거푸집 1.25/0.9', '철근 1.05 할증', '높이 1.25/1 m', '비중 1.80/0.5 환산', '1.25/12 L/C 적용'):
            self.assertIsNone(v.converted(text), text)

    def test_which_rows(self):
        n = lambda name: len(v.quantity_rows('집계', [(3, {1: name, 2: 100.0, 3: 'L/C 1.5/1 적용'})]))
        self.assertEqual([n(x) for x in ('무근콘크리트깨기', '매립 토사', '콘크리트 타설', '철근 콘크리트')], [1, 1, 0, 0])

    def test_factors(self):
        f = lambda t: [round(x[1], 3) for x in v.factors(block(t))]
        self.assertEqual(f('q = 0.4㎥, f = 0.90/1.24(다짐) = 0.73, K = 0.9'), [0.726])
        self.assertEqual(f('q = 1. f = 1. / 1.25 = 0.8'), [0.8])
        self.assertEqual(f('fs = 1/1.25 = 0.8, cms = 21'), [0.8])
        self.assertEqual(f('f = 0.80/1.25 = 0.64'), [0.64])
        self.assertEqual(f('f = 1.0, Es = 0.9'), [])
        self.assertEqual(f('f = 0.9 E = 0.75'), [])

    def test_factor_used_twice_inside(self):
        two = lambda *t: v.twice_inside(block(*t))
        self.assertEqual(two('q4 = ( Tt / rt ) × Lt × f = ( 24 / 1.8 ) × 1.25 × 0.8', 'Q = ( 60 × q4 × f × E ) / Cm = 3'), [(1, 'q4', 2)])
        for ok in (('q = 0.4㎥, f = 1/1.24 = 0.81, K = 0.9', 'Q = 3600 * q * K * f * E / Cm = 3600'), ('q = 1. f = 1. / 1.5 = 0.67 K = 0.55', 'Q = ((3,600. × q × K × f × E) / (Cm)) = 3'),
                   ('q = T / rt × L × f = 3', 'Q = 60 × q × E = 3'), ('q = T / rt × L = 16.67 ㎥ ☞ f = 1. / 1.25 = 0.8', 'Q = 60 × q × f × E = 3')):
            self.assertEqual(two(*ok), [], ok)


class BookTest(unittest.TestCase):
    def run_it(self, note='L/C 1.25/0.875 적용', f='0.875/1.25 = 0.7', qty=715, name='매립(다짐)', twice=False, through='제 1호표'):
        head = ['산 출 근 거', '합 계', '재료비', '노무비', '경 비']
        cost = [head, ['산근 1 호표 ：가상육상운반 (다짐) ㎥ 당'], [f'q = 1.0㎥, f = {f}, K = 0.9'], ['계', 1000, 400, 300, 300], ['산근 2 호표 ：가상하차 ㎥ 당'], ['계', 500, 200, 200, 100]]
        if twice:
            cost += [['산근 1 호표 ：가상운반2 ㎥ 당'], ['계', 500, 200, 200, 100]]
        one = [['품명', '규격', '수량', '단위', '합계 단가', '합계 금액', '비고'], ['제 1 호표 ：매립 (다짐) ㎥ 당'], ['가상육상운반', None, 1, '㎥', 1000, 1000, '산근 1호표'], ['가상하차', None, 1, '㎥', 500, 500, '산근 2호표'],
               ['제 2 호표 ：매립묶음 ㎥ 당'], ['매립', None, 1, '㎥', 1500, 1500, '제 1호표']]
        est = [['품명', '규격', '수량', '단위', '합계 단가', '합계 금액', '비고'], ['매립(다짐)', '토사', 715, '㎥', 1500, 1072500, through], ['가상난간', '', 715, '㎥', 1, 715, '산근 2호표']]
        q = [['공종', '규격', '단위', '수량', '비고'], [name, '토사', '㎥', qty, note]]
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, 'a.xlsx'), os.path.join(d, 'b.xlsx')
            make_xlsx(a, {'내역서': est, '일위대가': one, '단가산출': cost})
            make_xlsx(b, {'수량집계표': q})
            return v.analyze([{'path': a, 'name': 'a.xlsx'}], [{'path': b, 'name': 'b.xlsx'}])

    def test_found_through_the_unit_price_sheet(self):
        for through in ('제 1호표', '산근 1호표', '제 2호표'):
            md = self.run_it(through=through)
            self.assertIn('🟡 1개 항목', md, through)
            self.assertIn('| 매립(다짐) (토사) 715㎥ (내역서 2행) | 🟡 1.25/0.875 (수량집계표 2행) | 🟡 산근 1', md)
            self.assertIn('-214,500원', md)                 # 715 × 1,000 × (1 - 0.7)
        self.assertIn('어느 쪽을 고칠지는 설계자에게', md)

    def test_not_reported(self):
        for k in ({'f': '1.0'}, {'note': ''}, {'qty': 500}, {'name': '블록쌓기'}):
            self.assertNotIn('어느 쪽을 고칠지는', self.run_it(**k), k)

    def test_quantity_before_conversion_is_right(self):
        md = self.run_it(note='715 × 1.25/0.875 = 1,021.4')      # 내역서가 늘리기 전 715 를 썼으면 단가에서만 환산한 것이다
        self.assertIn('🟡 0개 항목', md)
        self.assertNotIn('견주지 못했습니다', md)
        self.assertIn('🟡 1개 항목', self.run_it(note='500.5 × 1.25/0.875 = 715'))

    def test_unlinked_rows_are_listed(self):
        self.assertIn('그중 1개는 이름과 수량이 같은 내역서 항목(㎥)을 찾지 못해', self.run_it(qty=500))

    def test_money_by_cost_kind(self):
        got = []
        with mock.patch.object(v, 'report', side_effect=lambda b, q, n: got.extend(v.money_changes(v.find_double(b, q))) or ''):
            self.run_it()
        self.assertEqual({k: round(x) for k, x in got[0]['change'].items()}, {'재료비': -85800, '노무비': -64350, '경비': -64350})      # 715 × 400 × 0.3 …, 합 -214,500

    def test_repeated_numbers_are_skipped(self):
        md = self.run_it(twice=True)
        self.assertIn('어느 단가인지 알 수 없어', md)
        self.assertNotIn('어느 쪽을 고칠지는', md)

    def test_nothing_and_errors(self):
        self.assertEqual(v.analyze([], []), '')
        with mock.patch.object(v, 'quantity_rows', side_effect=RuntimeError('비밀')):
            md = self.run_it()
        self.assertIn('건너뛰었습니다(RuntimeError)', md)
        self.assertNotIn('비밀', md)


if __name__ == '__main__':
    unittest.main()
