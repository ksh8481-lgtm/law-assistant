"""물량산출서 펼친 집계표 검산(quantity_matrix.py) 시험. `python test_quantity_matrix.py`. 합성 엑셀만 쓴다(실제 사업 파일 내용은 넣지 않는다)."""
import unittest

import estimate_check as ec
import quantity_matrix as qm
from test_estimate_check import Base, make_xlsx

# 토공수량집계 모양: 구분 칸(토공·공사용가도·이기공종 배수공/부대공) + 계
EARTH = [
    ['토 공 수 량 집 계'],
    ['공 종', None, '규 격', '단위', '구 분', None, None, None, None, '계', '비 고'],
    [None, None, None, None, '토 공', '공사용가도', None, '이기공종', None, '계'],
    [None, None, None, None, None, None, None, '배수공', '부대공'],
    ['터파기', None, '토사', 'm3', 5.0, None, None, 110.0, 0.5, 115.5],
    ['터파기', None, '발파암', 'm3', None, None, None, 42.0, None, 42.0],
]
WATER = [['수 량 집 계 표'], ['배수공'], ['공 종', '규 격', None, '단위', '수량', '비 고'],
         [None], ['터파기', '토사', None, 'm3', 110.0, None], [None, '발파암', None, 'm3', 42.0, None]]
SITE = [['수 량 집 계 표'], [None], ['공 종', '규 격', None, '단위', '수량', '비 고'],
        [None], ['터파기', '토사', None, 'm3', 0.5, None]]


class MatrixTests(Base):
    def grids(self, **sheets):
        p = self.path('q.xlsx')
        make_xlsx(p, sheets)
        return [('q.xlsx', ec.read_grid(p))]

    def test_clean_sheets_have_no_findings_and_carryover_is_compared(self):
        r = qm.analyze(self.grids(**{'토공수량집계': EARTH, '배수공 수량집계': WATER, '부대공 수량집계': SITE}))
        self.assertEqual(r['findings'], [])
        self.assertEqual(r['carry_compared'], 3)                                   # 배수공 칸 2개 + 부대공 칸 1개

    def test_row_sum_mismatch_is_flagged_with_both_numbers(self):
        bad = [list(x) for x in EARTH]
        bad[4][9] = 120.0                                                          # 5 + 110 + 0.5 = 115.5 인데 120 으로 적음
        r = qm.analyze(self.grids(**{'토공수량집계': bad}))
        f = [x for x in r['findings'] if x['kind'] == '칸 합계 불일치']
        self.assertEqual(len(f), 1)
        self.assertIn('115.5', f[0]['detail'])
        self.assertIn('120', f[0]['detail'])

    def test_carryover_mismatch_between_sheets_is_flagged(self):
        bad_water = [list(x) for x in WATER]
        bad_water[4][4] = 100.0                                                    # 토공수량집계는 배수공 터파기 토사 110, 배수공 시트는 100
        r = qm.analyze(self.grids(**{'토공수량집계': EARTH, '배수공 수량집계': bad_water, '부대공 수량집계': SITE}))
        f = [x for x in r['findings'] if x['kind'] == '시트 간 수량 불일치']
        self.assertEqual(len(f), 1)
        self.assertIn('배수공', f[0]['detail'])

    def test_missing_counterpart_is_noted_not_reported_as_a_mismatch(self):
        r = qm.analyze(self.grids(**{'토공수량집계': EARTH, '배수공 수량집계': [WATER[0], WATER[1], WATER[2], WATER[3], ['콘크리트', '25-21-8', None, 'm3', 3.0, None]]}))
        self.assertEqual([x for x in r['findings'] if x['kind'] == '시트 간 수량 불일치'], [])
        self.assertTrue(r['missing'])

    def test_surcharge_rows(self):
        head = [['자 재 집 계 표'], ['공 종', '규 격', '단 위', '토공', '배수공', '계', '할증률', '할증량', '합 계', '비 고'],
                ['순성토', '토사', 'm3', 90.0, 2.0, 92.0, 0.06, 5.52, 97.52],         # 정상
                ['철근', 'D13', 'ton', None, 0.5, 0.5, 0.03, 0.015, 0.6],             # 합계 0.515 여야 하는데 0.6
                ['시멘트', '40kg', '포대', 53.0, None, 53.0, 0.1, 5.3, 59.0]]         # 58.3 올림 -> 59 정수는 허용
        r = qm.analyze(self.grids(**{'자재집계표': head}))
        f = r['findings']
        self.assertEqual([x['kind'] for x in f], ['할증 계산 불일치'])
        self.assertEqual(f[0]['name'], '철근')

    def test_surcharge_quantity_column_may_hold_the_increased_amount(self):
        sh = [['자재집계'], ['공 종', '규 격', None, '단위', '수량', '할증', '할증수량', '비 고'],
              ['강재량', 'D29', None, 'ton', 2.525, 0.06, 2.6765], ['강재량', 'D32', None, 'ton', 2.0, 0.06, 5.0]]
        r = qm.analyze(self.grids(**{'비탈면보강공 자재집계': sh}))
        self.assertEqual([x['spec'] for x in r['findings']], ['D32'])

    def test_total_column_named_hapgye_without_a_gye_column(self):
        sh = [['수 량 집 계 표'], [None], ['공 종', '규 격', None, '단위', '사다리', '울타리', '합계', '비 고'],
              ['콘크리트', '25-21-8', None, 'm3', 1.0, 2.0, 4.0]]
        r = qm.analyze(self.grids(**{'부대공 수량집계': sh}))
        self.assertEqual(len(r['findings']), 1)
        self.assertEqual(r['findings'][0]['kind'], '칸 합계 불일치')

    def test_subtotal_rows_are_not_checked(self):
        sh = [['자재집계'], ['공 종', '규 격', '단 위', '토공', '배수공', '계'],
              ['철근', 'D13', 'ton', 1.0, 2.0, 3.0], [None, '소계', 'ton', 1.0, 2.0, 99.0]]
        self.assertEqual(qm.analyze(self.grids(**{'자재집계표': sh}))['findings'], [])

    def test_unreadable_sheet_is_listed_and_title_without_header_is_ignored(self):
        r = qm.analyze(self.grids(**{'토공수량집계': EARTH, '폐기물 집계': [['아무 표'], ['가', 1.0]]}))
        self.assertEqual(len(r['unread']), 1)
        self.assertIsNone(qm.analyze(self.grids(**{'일반': [['가', 1.0]]})))

    def test_analyze_adds_the_section_and_accepts_xlsm(self):
        p = self.path('q.xlsm')                                                    # 매크로 파일(.xlsm)도 같은 zip 서식이다
        bad = [list(x) for x in EARTH]
        bad[4][9] = 120.0
        make_xlsx(p, {'토공수량집계': bad})
        r = ec.analyze([], [{'path': p, 'name': 'q.xlsm'}])
        self.assertIn('③ 물량산출서 펼친 집계표 검산', r['markdown'])
        self.assertIn('칸 합계 불일치', r['markdown'])

    def test_a_crash_inside_the_matrix_step_does_not_break_the_report(self):
        orig = qm.analyze
        qm.analyze = lambda g: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            p = self.path('q.xlsx')
            make_xlsx(p, {'토공수량집계': EARTH})
            r = ec.analyze([], [{'path': p, 'name': 'q.xlsx'}])
            self.assertTrue(any('펼친 집계표 검산 중 오류' in n for n in r['notes']))
        finally:
            qm.analyze = orig

    def test_unknown_numeric_columns_right_of_the_total_are_not_summed(self):
        sh = [['자재집계'], ['공 종', '규 격', '단 위', '토공', '배수공', '계', '잔량'],
              ['철근', 'D13', 'ton', 1.0, 2.0, 3.0, 7.0]]
        self.assertEqual(qm.analyze(self.grids(**{'자재집계표': sh}))['findings'], [])

    def test_same_named_sheets_in_two_files_pair_within_the_same_file(self):
        p1, p2 = self.path('a.xlsx'), self.path('b.xlsx')
        bad_water = [list(x) for x in WATER]
        bad_water[4][4] = 100.0
        make_xlsx(p1, {'토공수량집계': EARTH, '배수공 수량집계': bad_water, '부대공 수량집계': SITE})
        make_xlsx(p2, {'토공수량집계': EARTH, '배수공 수량집계': WATER, '부대공 수량집계': SITE})
        r = qm.analyze([('a.xlsx', ec.read_grid(p1)), ('b.xlsx', ec.read_grid(p2))])
        f = [x for x in r['findings'] if x['kind'] == '시트 간 수량 불일치']
        self.assertEqual(len(f), 1)                                                # a 파일 안에서만 어긋남(b 와 섞이지 않는다)

    def test_rounding_allowance_uses_half_up(self):
        self.assertTrue(qm._ceil_ok(3.0, 2.5))
        self.assertTrue(qm._ceil_ok(59.0, 58.3))
        self.assertFalse(qm._ceil_ok(57.0, 58.3))
        self.assertFalse(qm._ceil_ok(60.0, 58.3))

    def test_header_variants_with_units_in_parentheses(self):
        sh = [['자재집계'], ['공 종', '규 격', '단 위', '토공', '배수공', '계', '할증률(%)', '할증량', '합계'],
              ['철근', 'D13', 'ton', 10.0, 20.0, 30.0, 0.03, 0.9, 30.9], ['철근', 'D16', 'ton', 1.0, 2.0, 3.0, 0.03, 0.09, 3.5]]
        r = qm.analyze(self.grids(**{'자재집계표': sh}))
        self.assertEqual([(x['kind'], x['spec']) for x in r['findings']], [('할증 계산 불일치', 'D16')])      # 할증률 칸을 구분 칸으로 합산하지 않고 할증 검산이 된다

    def test_unit_note_row_under_the_header_does_not_break_labels(self):
        sh = [['자재집계'], ['공 종', '규 격', '단 위', '수량', '할증률', '합계'], [None, None, None, '(A)', '(%)', '(A x B)'],
              ['철근', 'D13', 'ton', 10.0, 0.1, 11.0]]
        self.assertEqual(qm.analyze(self.grids(**{'자재집계표': sh}))['findings'], [])

    def test_same_label_in_two_header_groups_is_not_overwritten(self):
        sh = [['집계'], ['공 종', '규 격', '단 위', '좌안', None, '우안', None, '계'], [None, None, None, '토공', '배수공', '토공', '배수공'],
              ['철근', 'D13', 'ton', 10.0, 5.0, 20.0, 3.0, 38.0]]
        r = qm.analyze(self.grids(**{'자재집계표': sh}))
        self.assertEqual(r['findings'], [])
        bad = [list(x) for x in sh]
        bad[3][7] = 40.0
        self.assertEqual(len(qm.analyze(self.grids(**{'자재집계표': bad}))['findings']), 1)

    def test_a_section_title_row_under_the_header_is_not_part_of_the_header(self):
        sh = [['집계'], ['공 종', '규 격', '단 위', '토공', '배수공', '계'], ['1. 철근공'],
              ['철근', 'D13', 'ton', 1.0, 2.0, 3.0]]
        r = qm.analyze(self.grids(**{'자재집계표': sh}))
        self.assertEqual(r['findings'], [])
        self.assertEqual(r['checked'], 1)

    def test_surcharge_edge_cases(self):
        hdr = [['자재집계'], ['공 종', '규 격', '단 위', '수량', '할증률', '할증량', '합계']]
        rows = [['시멘트', '40kg', '포대', 53.0, 0.1, 6.0, 59.0],              # 할증량을 올림(ROUNDUP)해 적고 합계 = 53 + 6
                ['레미콘', '25-21-8', 'm3', 100.0, 1.0, 1.0, 101.0],           # 할증률 1(= 1%)을 숫자 그대로 적은 서식
                ['A', 'x', 'ea', 100.0, 0.07, 7.0, 107.0],                     # 100 x 1.07 = 107.00000000000001
                ['B', 'x', 'ea', 100.0, 0.07, 7.0, 108.0],                     # 정확한 값보다 1 큰 오기입
                ['철근', 'D13', 'ton', 0.5, 0.03, 0.015, 1.0]]                 # 0.515 를 1.0 으로 적음(ton 은 올림 허용 대상이 아니다)
        r = qm.analyze(self.grids(**{'자재집계표': hdr + rows}))
        self.assertEqual(sorted(x['name'] for x in r['findings']), ['B', '철근'])

    def test_carryover_skips_unit_mismatch_and_repeated_host_rows(self):
        host = [['집계'], ['공 종', '규 격', '단 위', '배수공', '계'],
                ['철근', 'D13', 'ton', 1.5, 1.5], ['터파기', '토사', 'm3', 60.0, 60.0], ['터파기', '토사', 'm3', 50.0, 50.0]]
        guest = [['집계'], ['공 종', '규 격', '단 위', '수량'],
                 ['철근', 'D13', 'kg', 1500.0], ['터파기', '토사', 'm3', 110.0]]
        r = qm.analyze(self.grids(**{'자재집계표': host, '배수공 자재집계': guest}))
        self.assertEqual(r['findings'], [])
        self.assertEqual(r['carry_compared'], 0)

    def test_numeric_spec_and_subtotal_rows(self):
        sh = [['집계'], ['공 종', '규 격', '단 위', '토공', '배수공', '계'],
              ['흄관', 300.0, 'm', 1.0, 2.0, 3.0], [None, 450.0, 'm', 1.0, 2.0, 9.0],        # 숫자 규격 줄: 두 번째 줄만 어긋남
              ['소계', None, 'm', 2.0, 4.0, 12.0], [None, 600.0, 'm', 1.0, 1.0, 5.0]]          # '소계' 다음 줄도 검산된다
        r = qm.analyze(self.grids(**{'자재집계표': sh}))
        self.assertEqual(sorted(x['spec'] for x in r['findings']), ['450', '600'])

    def test_sheet_without_any_relation_says_nothing_was_checked(self):
        sh = [['집계'], ['공 종', '규 격', '단 위', '수량'], ['철근', 'D13', 'ton', 1.0]]
        r = qm.analyze(self.grids(**{'배수공 자재집계': sh}))
        self.assertIn('검산 못 함', qm.markdown(r))

    def test_xlsm_with_a_macro_part_is_read_without_running_it(self):
        import zipfile
        p = self.path('m.xlsm')
        make_xlsx(p, {'토공수량집계': EARTH})
        with zipfile.ZipFile(p, 'a') as z:
            z.writestr('xl/vbaProject.bin', b'\x00fake macro')
        r = ec.analyze([], [{'path': p, 'name': 'm.xlsm'}])
        self.assertIn('③ 물량산출서 펼친 집계표 검산', r['markdown'])

    def test_drawing_pipeline_accepts_xlsm_names(self):
        import drawing_pipeline as dp
        p = self.path('b.xlsm')
        make_xlsx(p, {'s': [['품명', '규격', '단위', '수량'], ['철근', 'D13', 'ton', 1.0]]})
        self.assertEqual(len(dp.find_bill_tables([{'path': p, 'name': 'b.xlsm'}], [])), 1)


class UnitPairTests(Base):
    """유형마다 '1m당 수량 | 수량' 두 칸, 머리글 아래에 연장이 적힌 집계표(값은 지어낸 것)."""
    def sheet(self):
        return [['측구 수량집계'], ['번호', '공종', '규격', '단위', '가형', None, '나형', None, '계'], [None, None, None, None, 20, None, 50],
                [1, '콘크리트', '무근', 'm3', 0.3, 6.0, 0.5, 25.0, 31.0], [2, '거푸집', '합판', 'm2', 1.2, 24.0, 2.0, 100.0, 124.0], [3, '터파기', '토사', 'm3', 0.8, 16.0, 1.1, 55.0, 71.0]]

    def run_(self, rows):
        p = self.path('q.xlsx')
        make_xlsx(p, {'측구집계': rows})
        return qm.analyze([('q.xlsx', ec.read_grid(p))])['findings']

    def test_clean(self):
        self.assertEqual(self.run_(self.sheet()), [])

    def test_wrong_product_and_wrong_total(self):
        rows = self.sheet()
        rows[3][7], rows[3][8] = 35.0, 41.0                                        # 0.5 x 50 = 25
        self.assertEqual([f['kind'] for f in self.run_(rows)], ['단위수량 계산 불일치'])
        rows = self.sheet()
        rows[4][8] = 142.0
        self.assertEqual([f['kind'] for f in self.run_(rows)], ['칸 합계 불일치'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
