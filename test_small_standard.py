"""소규모 추가 금액(small_standard.py) 시험. 금액과 수량은 모두 지어낸 값이다."""
import unittest

import small_standard as s


def cost(supply, owner=0, rest=0, total=None, sheet='원가계산서'):
    vat = supply // 10
    rows = [['20. 공 급 가 액', '[2..19]', supply], ['21. 부 가 가 치 세', '[20] x 10%', vat], ['23. 관 급 자 재 대', owner], ['24. 폐기물처리 용역비', rest], ['25. 총 공 사 비', supply + vat + owner + rest if total is None else total]]
    return s.read_totals(sheet, [(i + 1, {c + 1: v for c, v in enumerate(r)}) for i, r in enumerate(rows)])


def row(a, b, cost=1000, group=None, members=1, sure=True):
    return {'qty': a, 'daily': b, 'cost': cost, 'days': a / b, 'group': a / b if group is None else group, 'members': members, 'sure': sure, 'most': b, 'unit': 'm2', 'block': 'x'}


class ScopeTest(unittest.TestCase):
    def state(self, *totals):
        return s.scope(list(totals))['state']

    def test_limit_is_inclusive_and_leaves_out_vat_and_owner_supplied_material(self):
        self.assertEqual(self.state(cost(200_000_000, 900_000_000)), 'yes')
        self.assertEqual(self.state(cost(200_100_000)), 'no')

    def test_other_costs_that_cross_the_limit_are_not_decided(self):
        self.assertEqual(self.state(cost(100_000_000, 0, 50_000_000)), 'yes')
        r = s.scope([cost(180_000_000, 90_000_000, 50_000_000)])
        self.assertEqual(r['state'], 'unknown')
        self.assertIn('230,000,000원', r['text'])
        self.assertIn('180,000,000원', r['text'])

    def test_missing_or_conflicting_totals(self):
        self.assertEqual(self.state(), 'unknown')
        self.assertEqual(self.state(cost(100_000_000), cost(120_000_000)), 'unknown')
        self.assertEqual(self.state(cost(100_000_000), cost(100_000_000, sheet='집계표')), 'yes')
        self.assertEqual(self.state(cost(100_000_000, total=90_000_000)), 'unknown')
        self.assertIsNone(s.read_totals('내역서', [(1, {1: '총 공 사 비', 2: 5_000_000})]))

    def test_owner_supplied_material_in_two_lines(self):
        rows = [['공급가액', 100_000_000], ['부가세', 10_000_000], ['가. 도급자설치 관급자재대', 3_000_000], ['나. 관급자설치 관급자재대', 2_000_000], ['총공사비', 115_000_000]]
        for two in (('가. 도급자설치 관급자재대', '나. 관급자설치 관급자재대'), ('관급자재대(도급자설치)', '관급자재대(관급자설치)')):
            rows[2][0], rows[3][0] = two
            self.assertEqual(s.read_totals('x', [(i, {1: a, 2: b}) for i, (a, b) in enumerate(rows)])['owner'], 5_000_000)

    def test_region(self):
        self.assertEqual([s.region(x) for x in ('경 상 남 도 가상군', '전라남도 가상군', '가상공사', None)], ['yes', 'no', 'unknown', 'unknown'])


class AmountTest(unittest.TestCase):
    def test_two_standards(self):
        for a, local, national in ((20, 1000, 1000), (50, 1000, 1000), (80, 250, 0)):      # 하루 100
            got = s.extras(row(a, 100))
            self.assertAlmostEqual(got[0], local)
            self.assertAlmostEqual(got[1], national)

    def test_several_sizes_add_up_their_days(self):
        self.assertAlmostEqual(s.extras(row(20, 100, group=0.9, members=2))[1], 100)      # 품셈 예시 1: 0.9일이면 +10%
        self.assertEqual(s.extras(row(20, 100, group=1.2, members=2))[1], 0)
        self.assertAlmostEqual(s.extras(row(20, 100, group=1.2, members=2))[0], 1000)

    def test_unsure_daily_output_has_no_amount(self):
        self.assertEqual(s.extras(row(20, 100, sure=False)), (None, None))

    def test_lines(self):
        rows = [row(20, 100), row(80, 100), row(10, 100, sure=False)]
        md = '\n'.join(s.lines(rows, [cost(100_000_000)], '경상남도', str, str, 2))
        for x in ('적용 대상으로 보입니다', '경남 기준 약 1,250원', '표준품셈 약 1,000원', '이 밖에 1개', '1개는 금액을 계산하지 않아'):
            self.assertIn(x, md)
        md = '\n'.join(s.lines(rows, [cost(300_000_000)], '경상남도', str, str, 30))
        self.assertNotIn('경남 기준 약', md)
        self.assertNotIn('경남 기준 추가', md)
        self.assertIn('금액은 뺐습니다', md)
        self.assertNotIn('금액은 뺐습니다', '\n'.join(s.lines(rows, [], '', str, str, 30)))


if __name__ == '__main__':
    unittest.main()
