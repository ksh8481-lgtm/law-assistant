"""항만 공사에서 흔한 내역서·산출서 서식(품명 칸이 따로 있음, NET/ADD, 공종 글자 없는 머리글, 공구별 반복)을 읽는 시험. 숫자는 모두 지어낸 값이다."""
import os
import tempfile
import unittest

import anchor_check
import estimate_check as ec
import overhead_rates as oh
from test_estimate_check import make_xlsx as book


EST_HEAD = [['내역서'], [],
            [None, '공종', '품 명', '규 격', '수 량', '단위', '합 계', None, '노 무 비', None, '재 료 비', None, '경 비', None, '비 고'],
            [None, None, None, None, None, None, '단 가', '금 액', '단 가', '금 액', '단 가', '금 액', '단 가', '금 액']]


def est(name, spec, qty, unit):
    return [None, None, name, spec, qty, unit, 10, qty * 10, 5, qty * 5, 3, qty * 3, 2, qty * 2]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def load(self, sheets, name='a.xlsx'):
        p = os.path.join(self.dir.name, name)
        book(p, sheets)
        return ec.load_tables(p)[0], p

    def compare(self, e, q):
        te, _ = self.load({'내역서': EST_HEAD + e}, 'e.xlsx')
        tq, _ = self.load(q, 'q.xlsx')
        for t in tq:
            t['file'] = 'q.xlsx'
        return ec.compare_quantities(te, tq)


class HeaderTests(Base):
    def test_item_name_column_wins_over_work_number_column(self):
        t, _ = self.load({'내역서': EST_HEAD + [[None, '1.1', '제거공', None, None, None, 0, 900], est('사석제거', '소형', 31, '㎥')]})
        rows = [r for r in t[0]['rows'] if not r['is_total']]
        self.assertEqual([(r['name'], r['spec'], r['qty'], r['unit']) for r in rows], [('사석제거', '소형', 31.0, '㎥')])

    def test_design_quantity_after_allowance_and_place_column(self):
        t, _ = self.load({'집계표': [['가. 집계표'], ['공 종', None, '규 격', '단위', '수량(NET)', '할증', '합계(ADD)', '비 고'],
                                  ['1. 피복석', '(해상수중)', '1.0㎥/EA', '㎥', 100, 15, 115], [None, '(해상수상)', '1.0㎥/EA', '㎥', 40, 15, 46]]})
        self.assertEqual([(r['name'], r['qty']) for r in t[0]['rows']], [('1. 피복석 (해상수중)', 115.0), ('1. 피복석 (해상수상)', 46.0)])

    def test_two_line_net_add_header_and_group_column(self):
        t, _ = self.load({'집계표': [['공 종', None, '규 격', '단위', '할증', '수량'], [None, None, None, None, None, 'NET', 'ADD'],
                                  ['등부표', '등부표(신규)', 'A형', 'EA', None, 3, 4], [None, '등부표(이설)', 'A형', 'EA', None, 5, 6]]})
        self.assertEqual([(r['name'], r['qty']) for r in t[0]['rows']], [('등부표(신규)', 4.0), ('등부표(이설)', 6.0)])

    def test_other_words_beside_the_name_do_not_replace_it(self):
        t, _ = self.load({'집계표': [['공 종', None, '규 격', '단위', '수량'], ['사석', '임시', 'A', '㎥', 5], ['5. 배수구멍', 'pvc', 'D100', 'm', 6]]})
        self.assertEqual([(r['name'], r['spec']) for r in t[0]['rows']], [('사석', '임시 A'), ('5. 배수구멍', 'pvc D100')])

    def test_header_without_name_word_uses_total_column(self):
        t, _ = self.load({'2.3 호안': [['규 격', None, None, '단위', '설계수량(ADD)', None, None, '비 고'], [None, None, None, None, '기초공', '상부공', '합계'],
                                    ['1. 기초사석', '(해상수중)', '소형', '㎥', 17, 5, 22]]})
        r = t[0]['rows'][0]
        self.assertEqual((r['name'], r['spec'], r['unit'], r['qty']), ('1. 기초사석 (해상수중)', '소형', '㎥', 22.0))

    def test_header_split_over_two_rows_still_reads(self):
        t, _ = self.load({'집계': [['품명', '규격', '단위', None], [None, None, None, '수량'], ['모래', 'A', '㎥', 7]]})
        self.assertEqual([(r['name'], r['qty']) for r in t[0]['rows']], [('모래', 7.0)])

    def test_unit_cost_title_rows_are_not_missing_quantity(self):
        rows = [[None, '제1호표', '깨기', 'T30', None, '㎥', None, 100, None, 50, None, 30, None, 20], est('장비', 'A', 1, '㎥')]
        t, _ = self.load({'일위대가': EST_HEAD + rows})
        self.assertEqual([f for f in ec.check_estimate(t) if f['kind'] == '수량 없음'], [])
        t2, _ = self.load({'내역서': EST_HEAD + rows}, 'b.xlsx')                      # 내역서에서는 그대로 지적한다
        self.assertEqual(len([f for f in ec.check_estimate(t2) if f['kind'] == '수량 없음']), 1)


class CompareTests(Base):
    HEAD = [['공 종', None, '규 격', '단위', '수량(NET)', '할증', '합계(ADD)']]

    def test_same_stone_written_three_ways_is_summed_only_when_totals_agree(self):
        q = {'1.2 기초공': self.HEAD + [['1. 기초사석', '(해상수중)', '0.5㎥/EA', '㎥', 1, None, 30]],
             '2.2 기초공': self.HEAD + [['3. 기초사석', '해상수중', '0.5㎥급', 'm3', 1, None, 12]]}
        r = self.compare([est('기초사석(해상수중)', '0.5㎥급이하', 42, '㎥')], q)
        self.assertEqual([(p['qty_est'], p['qty_qty']) for p in r['equal']], [(42.0, 42.0)])
        r = self.compare([est('기초사석(해상수중)', '0.5㎥급이하', 50, '㎥')], q)
        self.assertEqual(r['equal'], [])
        self.assertEqual(len(r['only_estimate']), 1)

    def test_different_stone_sizes_stay_different(self):
        self.assertNotEqual(ec._plain_spec('0.5㎥/EA'), ec._plain_spec('1.0㎥/EA'))
        self.assertNotEqual(ec._plain_spec('16톤급'), ec._plain_spec('12.5톤급'))
        self.assertNotEqual(ec._plain_spec('10톤'), ec._plain_spec('1톤'))
        self.assertEqual(ec._plain_spec('16.0Ton급'), ec._plain_spec('16톤급'))
        self.assertEqual(ec._plain_spec('1.0㎥급'), ec._plain_spec('1.0㎥/EA'))

    def test_chapter_summary_and_its_parts_are_counted_once(self):
        q = {'2.3 호안': self.HEAD + [['1. 모래', None, 'A', '㎥', 1, None, 30]], '2.3.2 기초공': self.HEAD + [['1. 모래', None, 'A', '㎥', 1, None, 20]],
             '2.3.3 상부공': self.HEAD + [['4. 모래', None, 'A', '㎥', 1, None, 10]]}
        self.assertEqual([p['qty_qty'] for p in self.compare([est('모래', 'A', 30, '㎥')], q)['equal']], [30.0])
        q = {'3.2 수량집계표': q['2.3 호안'], '3.3 기초공': q['2.3.2 기초공'], '3.4 구체공': q['2.3.3 상부공']}
        self.assertEqual([p['qty_qty'] for p in self.compare([est('모래', 'A', 30, '㎥')], q)['equal']], [30.0])

    def test_working_sheets_are_known_by_their_title_not_by_a_column(self):
        q = {'2.2.1': self.HEAD + [['모래', None, 'A', '㎥', 1, None, 30]], '2.2.2': [['2.2.2 산출근거']] + self.HEAD + [['모래', None, 'A', '㎥', 1, None, 99]]}
        self.assertEqual([p['qty_qty'] for p in self.compare([est('모래', 'A', 30, '㎥')], q)['equal']], [30.0])
        q = {'부대공': [['공종', '규격', '단위', '산출근거', '수량'], ['모래', 'A', '㎥', '10x3', 30]], '토공': [['공종', '규격', '단위', '수량'], ['흙', 'B', '㎥', 5]]}
        self.assertEqual(len(self.compare([est('모래', 'A', 30, '㎥')], q)['equal']), 1)

    def test_repeated_work_is_paired_line_by_line_and_wrong_line_stays(self):
        q = {'1.2 기초공': self.HEAD + [['1. 내부사석 고르기', '(해상수상)', 'A', '㎡', 1, None, 43]], '2.2 기초공': self.HEAD + [['5. 내부사석 고르기', '(해상수상)', 'B', '㎡', 1, None, 370]]}
        r = self.compare([est('내부사석고르기', '수상', 43, '㎡'), est('내부사석고르기', '수상', 371.9, '㎡')], q)
        self.assertEqual([(p['qty_est'], p['qty_qty']) for p in r['same_qty']], [(43.0, 43.0)])
        self.assertEqual([x['qty'] for x in r['only_estimate']], [371.9])
        self.assertEqual([x['qty'] for x in r['only_quantity']], [370.0])

    def test_underwater_and_above_water_are_never_paired(self):
        q = {'1.2 기초공': self.HEAD + [['1. 피복석 고르기', '(해상수중)', 'A', '㎡', 1, None, 77]]}
        self.assertEqual(self.compare([est('피복석고르기(해상수상)', 'B급', 77, '㎡')], q)['same_qty'], [])


class AmountNoteTests(Base):
    def test_fee_rounded_to_make_total_even_is_explained_and_minus_rate_is_normal(self):
        rows = [[None, None, '조달수수료', None, 0.5, '%', 995000, 5000, 0, 0, 0, 0, 995000, 5000], [None, None, '잔존율', None, -10, '%', 100, -10, 0, 0, 100, -10, 0, 0]]
        t, _ = self.load({'내역서': EST_HEAD + rows})
        f = ec.check_estimate(t)
        self.assertTrue(f and all('조정한 금액일 수 있음' in x['detail'] for x in f), f)
        self.assertNotIn('음수 수량', [x['kind'] for x in f])


class AnchorTests(unittest.TestCase):
    def grid(self, depth_text, length):
        return [('q.xlsx', [('산출', [(1, {1: '천공', 3: depth_text}), (2, {1: '케미칼 주입재'}), (3, {1: f'[(π/4) x {{25.0^2 - (16)^2}}] x {length} x 100 / 10^3'})], False)])]

    def test_depth_in_cm_is_found(self):
        f = anchor_check.scan(self.grid('(Φ25, L=0.2m)', 20))
        self.assertEqual((f[0]['depth'], f[0]['unit_slip'], round(f[0]['should'] / f[0]['now'])), (200.0, True, 10))
        self.assertIn('cm', '\n'.join(anchor_check.to_lines(f)))

    def test_right_depth_other_hole_and_other_work_are_silent(self):
        self.assertEqual(anchor_check.scan(self.grid('(Φ25, L=0.2m)', 200)), [])
        self.assertEqual(anchor_check.scan(self.grid('Φ25, L=200mm', '200.0')), [])
        self.assertEqual(anchor_check.scan(self.grid('Φ30, L=0.2m', 20)), [])         # 같은 지름의 천공 규격이 없으면 판단하지 않는다
        g = self.grid('(Φ25, L=0.2m)', 20)
        g[0][1][0][1][1] = (2, {1: '강관 부피'})
        self.assertEqual(anchor_check.scan(g), [])


class OverheadNameTests(Base):
    def test_merged_group_letter_before_name_and_copied_amounts(self):
        rate = [[None, '비 목', None, None, '구분', '금 액', '요율'], [None, '순', '무', '간 접 노 무 비', '5', 1500000, '19.7%'], [None, '사', None, '고 용 보 험 료', '8', 90000, '1.03%'],
                [None, None, None, '석 면 부 담 금', '21', 5500, '0.006%'], [None, None, None, '건설기계대여금지급보증서발급액', '13', 54000, '0.4%'], [None, None, None, '이 윤', 'F', 800000, '12%']]
        total = [[None, None, n, None, None, None, a] for n, a in (('간접노무비', 1500000), ('고용보험료', 90000), ('석면부담금', 5500), ('이윤', 700000))]
        p = os.path.join(self.dir.name, 'o.xlsx')
        book(p, {'원가계산서': rate, '총괄표': total})
        found, notes = oh.scan([{'path': p, 'name': 'o.xlsx'}])
        self.assertEqual(notes, [])
        self.assertEqual({k: [h['rate'] for h in v] for k, v in found.items()},
                         {'간접노무비': [19.7], '고용보험료': [1.03], '석면분담금': [0.006], '건설기계대여대금 지급보증': [0.4], '이윤': [12.0, None]})      # 금액이 다른 이윤 줄은 남긴다


if __name__ == '__main__':
    unittest.main(verbosity=1)
