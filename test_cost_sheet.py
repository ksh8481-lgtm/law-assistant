"""원가계산서 다시 계산하기 시험. 이름·금액·비율은 모두 지어낸 값이다."""
import os
import tempfile
import unittest

import cost_sheet as cs
import estimate_check as ec
import estimate_pairing
import volume_check
from test_estimate_check import make_xlsx

HEAD = ['구 분', '산 출 근 거', '금 액', '비 고']


def sheet_a(**change):
    """'[3+5] x 3.56%' 꼴. 재료비 1,000만·노무비 2,000만·경비 500만."""
    rows = [['원 가 계 산 서'], HEAD, ['1. 순 공 사 비', None, 35000000], ['2. 재 료 비', None, 10000000], ['3. 직 접 노 무 비', None, 20000000], ['4. 경 비', None, 5000000],
            ['5. 간 접 노 무 비', '[3] x 10.00%', 2000000], ['6. 산 재 보 험 료', '[3+5] x 3.50%', 770000], ['7. 산업안전보건관리비', '([2+3]+1100000/1.1) x 2.00%', 620000],
            ['8. 안 전 관 리 비', None, 300000], ['9. 일 반 관 리 비', '[1+5+6+7+8] x 6.00%', 2321400], ['10. 이 윤', '[3+4+5+6+7+8+9] x 10.0000%', 3101140],
            ['11. 공 급 가 액', '[2+3+4+5+6+7+8+9+10]', 44112540], ['12. 부 가 가 치 세', '[11] x 10.00%', 4411254], ['13. 도 급 예 정 액', '[11+12]', 48523794],
            ['14. 관 급 자 재 대', None, 1100000], ['15. 총 공 사 비', '[13+14]', 49623794]]
    for k, v in change.items():
        n, col = k[1:].split('_')
        row = next(r for r in rows if str(r[0]).startswith(n + '.'))
        row[{'f': 1, 'm': 2}[col]] = v
    return rows


def sheet_b():
    """번호 칸이 따로 있는 꼴: B × 0.035, (4:6)"""
    return [['원가계산서'], ['비 목', None, '구분', '금 액', '요율', '산 출 근 거'],
            ['재', '직 접 재 료 비', '1', '1,000,000'], [None, '소 계', 'A', 1000000, None, '(1)'], ['노', '직 접 노 무 비', '2', '2,000,000'], ['무', '간 접 노 무 비', '3', 200000, '10%', '2 × 0.1'], [None, '소 계', 'B', 2200000, None, '( 2 + 3 )'],
            ['경', '산 출 경 비', '4', '500,000'], [None, '산 재 보 험 료', '5', 77000, '3.5%', 'B × 0.035'], [None, '환 경 보 전 비', '6', 35000, '1%', '(A + 2 + 4) ×0.01'], [None, '소 계', 'C', 612000, None, '(4:6)'],
            [None, '순 공 사 원 가', 'D', 3812000, None, '(A + B + C)'], [None, '일 반 관 리 비', 'E', 190600, '5%', 'D × 0.05'], [None, '이 윤', 'F', 300260, '10%', '(B + C + E) ×0.1'], [None, '총 원 가', 'G', 4302860, None, '(D + E + F)'],
            [None, '부 가 가 치 세', 'H', 430286, '10%', 'G × 0.1'], [None, '도 급 액', 'I', 4733146, None, '(G + H)'], [None, '총 공 사 비', 'J', 4733146, None, '(I)']]


def read(rows):
    return cs.read_sheet('원가계산서', [(i + 1, {c + 1: float(v) if isinstance(v, int) else v for c, v in enumerate(r) if v is not None}) for i, r in enumerate(rows)])


class FormulaTest(unittest.TestCase):
    def test_values(self):
        ids = {k: None for k in ['1', '2', '3', '4', '5', 'A', 'B', 'N']}
        vals = {'1': 100, '2': 200, '3': 300, '4': 400, '5': 500, 'A': 1000, 'B': 2000, 'N': 110}
        for text, want in (('[3+5] x 3.56%', 28.48), ('([2+3] x 3.15%) x 1.2', 18.9), ('([2+3]+55/1.1) x 2%', 11), ('(([2+3] x 2%)+30) x 1.2', 48), ('[1..3]', 600), ('B × 0.0356', 71.2), ('4 × 0.5', 200),
                           ('((A + 4) + N/1.1) × 0.02', 30), ('(2:4)', 900), ('(A + 4 + 5) ×0.1', 190), ('3 × 2', 600), ('[3]x14.5%', 43.5), ('[2] x 10% = 20', 20), ('[3-1]', 200)):
            self.assertAlmostEqual(cs.value(cs.parse_formula(text, ids), vals.get), want, places=6, msg=text)

    def test_unreadable(self):
        ids = {'1': None, '2': None}
        for text in ('노무비 × 3%', '[1+9] x 3%', '(1+2', '[1] x', '3.5%', '__import__("os")', '[2..1]', '[1] x 3% 적용', ')', '1:'):
            with self.assertRaises(cs.FormulaError, msg=text):
                cs.parse_formula(text, ids)


class SheetTest(unittest.TestCase):
    def test_right_sheets(self):
        for rows, n in ((sheet_a(), 10), (sheet_b(), 13)):
            s = read(rows)
            c = cs.check(s)
            self.assertEqual((c['ok'], c['wrong'], c['cut'], c['unread']), (n, [], [], []))
            self.assertEqual(cs.coverage(s), {'missing': [], 'twice': [], 'out': []})
            self.assertTrue(cs.can_recalculate(s))

    def test_wrong_amount(self):
        c = cs.check(read(sheet_a(_6_m=700000)))
        self.assertEqual([i for i, _ in c['wrong']], ['6', '9', '10', '11'])
        self.assertAlmostEqual(c['wrong'][0][1], 770000)

    def test_every_planted_error_is_found(self):
        for n in ('5', '6', '7', '9', '11', '12', '13', '15'):
            row = next(r for r in sheet_a() if str(r[0]).startswith(n + '.'))
            for more in (-500, 500):
                c = cs.check(read(sheet_a(**{f'_{n}_m': row[2] + more})))
                self.assertIn(n, [i for i, _ in c['wrong']], (n, more))

    def test_profit_cut_to_round_the_contract(self):
        rows = sheet_a(_10_m=3101140 - 21631, _11_m=44090909, _12_m=4409091, _13_m=48500000, _15_m=49600000)
        c = cs.check(read(rows))
        self.assertEqual((c['wrong'], [i for i, _ in c['cut']]), ([], ['10']))
        self.assertEqual([i for i, _ in cs.check(read(sheet_a(_10_m=3000000)))['cut']], [])

    def test_left_out_and_twice(self):
        v = cs.coverage(read(sheet_a(_11_f='[2+3+4+5+6+7+9+10]', _12_f='[2+3+4+5+6+7+9+10] x 10%')))
        self.assertEqual(v['missing'], ['8'])
        v = cs.coverage(read(sheet_a(_11_f='[2+3+4+5+6+7+8+8+9+10]', _9_f='[1+5+6+7] x 6.00%')))
        self.assertEqual((v['twice'], v['out']), (['8'], [('9', ['8'])]))
        v = cs.coverage(read(sheet_a(_13_f='[11+12+14]', _15_f='[13]')))
        self.assertEqual(v['out'], [('12', ['14'])])

    def test_not_a_cost_sheet(self):
        self.assertIsNone(read([['품명', '규격', '금액'], ['1. 가', 'x', 3]]))
        self.assertIsNone(read(sheet_a() + [['5. 또 간접노무비', '[3] x 1%', 1]]))      # 번호가 겹침

    def test_other_sheet(self):
        s = read(sheet_a())
        grid = [(i + 1, {1: r[0], 3: 1.0, 6: float(r[2])}) for i, r in enumerate(sheet_a(_6_m=771000)[2:])]
        looked, bad = cs.other_sheets(s, [('총공사비집계표', grid), ('원가계산서', grid)])
        self.assertEqual((looked, bad), ([('총공사비집계표', 15)], [('6', '총공사비집계표', 6, 771000.0)]))


class ChangeTest(unittest.TestCase):
    def test_matches_a_full_recalculation(self):
        s = read(sheet_a())
        d = cs.total_change(s, {'노무비': 1000000})
        l, i, acc, safe = 1000000, 100000, 1100000 * 0.035, 1000000 * 0.02
        admin = (l + i + acc + safe) * 0.06
        profit = (l + i + acc + safe + admin) * 0.1
        self.assertAlmostEqual(d, (l + i + acc + safe + admin + profit) * 1.1, places=3)
        self.assertEqual(cs.total_change(s, {}), 0)

    def test_old_cut_stays(self):
        s = read(sheet_a(_10_m=3000000))
        self.assertAlmostEqual(cs.total_change(s, {'경비': 1e6}), cs.total_change(read(sheet_a()), {'경비': 1e6}), places=3)

    def test_formulas_that_point_to_each_other(self):
        self.assertFalse(cs.can_recalculate(read(sheet_a(_5_f='[6] x 10%'))))

    def run_it(self, qty=80, sheet=None, twice=None):
        head = ['품명', '규격', '단위', '수량', '합계 단가', '합계 금액', '재료비 단가', '재료비 금액', '노무비 단가', '노무비 금액', '경비 단가', '경비 금액']
        est = [head, ['가상블록쌓기', 'A형', '㎡', 100, 10000, 1000000, 2000, 200000, 7000, 700000, 1000, 100000], ['가상난간', 'H=1', 'm', 50, 2000, 100000, 2000, 100000, 0, 0, 0, 0]]
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, 'a.xlsx'), os.path.join(d, 'b.xlsx')
            make_xlsx(a, {'원가계산서': sheet or sheet_a(), '내역서': est, **({'원가계산서2': twice} if twice else {})})
            make_xlsx(b, {'수량집계표': [head[:4], ['가상블록쌓기', 'A형', '㎡', qty], ['가상난간', 'H=1', 'm', 50]]})
            E, Q = [{'path': a, 'name': 'a.xlsx'}], [{'path': b, 'name': 'b.xlsx'}]
            return cs.analyze(E, ec.analyze(E, Q)['compare'])

    def test_report(self):
        md = self.run_it()
        self.assertIn('계산식 10개를 다시 계산해 0개가', md)
        want = cs.total_change(read(sheet_a()), {'재료비': -40000, '노무비': -140000, '경비': -20000})
        self.assertIn(f'| 수량: 가상블록쌓기 (A형) 100 → 80 ㎡ | -200,000원 | 🟡 {want:+,.0f}원 | 내역서 2행 |', md)
        self.assertNotIn('모두 고치면', md)
        self.assertIn('나오지 않았습니다', self.run_it(qty=100))

    def test_far_quantity_is_marked(self):
        md = self.run_it(qty=10)
        self.assertIn('100 → 10 ㎡ ⚠️ |', md)
        self.assertIn('1개는 수량이 3배 넘게 다릅니다', md)

    def test_two_sheets_or_broken_chain(self):
        self.assertIn('서로 다른 원가계산서가 2장', self.run_it(twice=sheet_a(_14_m=2200000, _15_m=50723794)))
        self.assertIn('이어지지 않아', self.run_it(sheet=sheet_a(_15_f='관급 포함')))

    def test_sum_of_all(self):
        s = read(sheet_a())
        s['grids'] = ([], [])
        two = [{'label': 'ㄱ', 'where': '1행', 'change': {'재료비': 1e6}}, {'label': 'ㄴ', 'where': '2행', 'change': {'경비': -2e6}}]
        text = '\n'.join(cs.impact_report([s], None, two))
        self.assertIn(f"2개를 모두 고치면 총공사비는 {cs.total_change(s, {'재료비': 1e6, '경비': -2e6}):+,.0f}원", text)
        two[1]['where'] = '1행'
        self.assertIn('겹쳐', '\n'.join(cs.impact_report([s], None, two)))

    def test_nothing(self):
        self.assertEqual(cs.analyze([]), '')


if __name__ == '__main__':
    unittest.main()
