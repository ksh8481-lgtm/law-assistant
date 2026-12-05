"""물량산출서 유형별 집계 시트 읽기·도면 대조(quantity_summary.py) 시험. `python test_quantity_summary.py`. 값은 모두 합성이다(실제 서식 구조만 재현)."""
import os
import tempfile
import unittest

import estimate_check as ec
import quantity_summary as qs
from test_estimate_check import make_xlsx


def col(letter):
    n = 0
    for ch in letter:
        n = n * 26 + ord(ch) - 64
    return n - 1                                    # 0 부터 시작하는 리스트 위치


def row(**cells):
    """row(B='번호', F=1.5) -> 리스트(빈 칸 None)."""
    out = [None] * 30
    for k, v in cells.items():
        out[col(k)] = v
    return out


def summary_rows(bad_total=False):
    # 유형: A(1.0 x 1.0 x 0.8, 1개소) F/G, B(1.0 x 0.8 x 4.2, 2개소) H/I. 계 = J
    return [
        row(B='시험 집계표'),
        [],
        row(B='번호', C='공 종', D='규 격', E='단위', F='1라인', J='계', K='비고'),
        row(F='1.0 x 1.0 x 0.8', H='1.0 x 0.8 x 4.2'),
        row(F=1, H=2),
        row(B=1, C='터 파 기', D='토 사', E='M3', F=7.0, G=7.0, H=10.0, I=20.0, J=27.0),
        row(B=2, C='콘크리트', D='25-21-120', E='M3', F=1.0, G=1.0, H=4.6, I=(4.6 if bad_total else 9.2), J=(5.6 if bad_total else 10.2)),
        row(D='25-18-080', E='M3', F=0.26, G=0.26, H=0.22, I=0.44, J=0.7),
        row(B=3, C='철근', D='H13', E='TON', F=0.02, G=0.02, H=0.096, I=0.192, J=0.212),
        row(D='합계', E='TON', G=0.02, I=0.192, J=0.212),
        row(B=4, C='스틸그레이팅', D='1100x1100x50', E='EA', F=1, G=1, H=1, I=2, J=3),
        row(B='여기까지'),
    ]


def location_rows(a_count=1, b_count=2, extra_type=None):
    head = row(B='라인', C='번호', D='위 치', N='집 수 정', V='합계')
    types = row(N='1.0x1.0x0.8', O='1.0x0.8x4.2', P=extra_type)
    return [row(B='집 수 정 위 치 조 서'), [], head, types, row(B='1라인', C=1, N=1, V=1), row(B='소 계', N=a_count, O=b_count, P=(1 if extra_type else None), V=a_count + b_count)]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        for f in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, f))
        os.rmdir(self.dir)

    def grid(self, rows, sheet='집수정집계'):
        p = os.path.join(self.dir, 'q.xlsx')
        make_xlsx(p, {sheet: rows})
        return dict((n, r) for n, r, _ in ec.read_grid(p))[sheet]


class ParseTests(Base):
    def test_summary_sheet_is_parsed_with_types_counts_and_items(self):
        s, why = qs.parse_summary_sheet(self.grid(summary_rows()))
        self.assertIsNone(why)
        self.assertEqual([(t['name'], t['count']) for t in s['types']], [('1.0 x 1.0 x 0.8', 1.0), ('1.0 x 0.8 x 4.2', 2.0)])
        self.assertEqual([(i['공종'], i['규격']) for i in s['items']], [('터 파 기', '토 사'), ('콘크리트', '25-21-120'), ('콘크리트', '25-18-080'), ('철근', 'H13'), ('철근', '합계'), ('스틸그레이팅', '1100x1100x50')])
        self.assertEqual([i['subtotal'] for i in s['items']], [False, False, False, False, True, False])        # 합계 행은 내역서 대조용으로만 읽는다
        self.assertEqual(s['items'][1]['per_type']['1.0 x 0.8 x 4.2'], {'unit_qty': 4.6, 'total': 9.2})
        self.assertEqual(s['findings'], [])                                           # 개소당 x 개소 = 계, 계의 합 = 합계 모두 맞음

    def test_total_that_ignores_the_count_is_reported(self):
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows(bad_total=True)))
        self.assertEqual([f['kind'] for f in s['findings']], ['집계 산술 불일치'])        # 4.6 x 2 = 9.2 인데 계 4.6 (개소 수를 곱하지 않음). 합계 칸은 그 틀린 계에 맞춰 적혀 있어 따로 지적하지 않는다
        self.assertTrue('4.6' in s['findings'][0]['detail'] and '2개소' in s['findings'][0]['detail'])

    def test_wrong_overall_sum_is_reported_separately(self):
        rows = summary_rows()
        rows[5][col('J')] = 99.0                                                       # 터파기: 7 + 20 = 27 인데 합계 99
        s, _ = qs.parse_summary_sheet(self.grid(rows))
        self.assertEqual([f['kind'] for f in s['findings']], ['집계 합계 불일치'])

    def test_sheets_in_other_layouts_are_refused_with_a_reason(self):
        s, why = qs.parse_summary_sheet(self.grid([row(B='그냥 표'), row(B='가', C=1)]))
        self.assertIsNone(s)
        self.assertIn('머리줄', why)

    def test_type_key_reads_dimensions(self):
        self.assertEqual(qs.type_key('( 1.0 X 0.8 X 3.2 )'), (1.0, 0.8, 3.2))
        self.assertEqual(qs.type_key('1.2x1.2x1.5'), (1.2, 1.2, 1.5))
        self.assertIsNone(qs.type_key('집수정'))


class LocationTests(Base):
    def test_location_totals_and_matching_summary(self):
        loc, why = qs.parse_location_totals(self.grid(location_rows(), '집수정조서'))
        self.assertIsNone(why)
        self.assertEqual({v[0]: v[1] for v in loc.values()}, {'1.0x1.0x0.8': 1.0, '1.0x0.8x4.2': 2.0})
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows()))
        self.assertEqual(qs.check_types_vs_locations(s, loc), [])

    def test_count_mismatch_missing_and_extra_types(self):
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows()))
        loc, _ = qs.parse_location_totals(self.grid(location_rows(b_count=3, extra_type='1.2x1.2x0.7'), '집수정조서'))
        kinds = {f['kind']: f['detail'] for f in qs.check_types_vs_locations(s, loc)}
        self.assertIn('개소 수 불일치', kinds)
        self.assertIn('3', kinds['개소 수 불일치'])
        self.assertIn('집계에 없는 유형', kinds)
        self.assertIn('1.2x1.2x0.7', kinds['집계에 없는 유형'])

    def test_summary_type_that_is_not_in_the_location_sheet(self):
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows()))
        loc = {(1.0, 1.0, 0.8): ('1.0x1.0x0.8', 1.0)}
        f = qs.check_types_vs_locations(s, loc)
        self.assertEqual([x['kind'] for x in f], ['조서에 없는 유형'])


class DrawingComparisonTests(Base):
    def page(self, structure='1.0 X 0.8 X 4.2', concrete=4.6, steel=0.096, spec='25-21-120'):
        return {'structure': structure, 'material': [
            {'공종': '레미콘', '규격': spec, '단위': 'M3', '수량': concrete, '원문수량': str(concrete)},
            {'공종': '레미콘', '규격': '25-18-80', '단위': 'M3', '수량': 0.22, '원문수량': '0.22'},
            {'공종': '철근', '규격': 'H13', '단위': 'TON', '수량': steel, '원문수량': str(steel)},
            {'공종': '스틸그레이팅', '규격': '1100X1100X50', '단위': '조', '수량': 1.0, '원문수량': '1.00'}]}

    def summary(self):
        return qs.parse_summary_sheet(self.grid(summary_rows()))[0]

    def test_matching_page_is_all_equal_even_with_notation_differences(self):
        c = qs.compare_drawing_to_summary(self.page(), self.summary())
        self.assertEqual(c['type'], '1.0 x 0.8 x 4.2')
        self.assertEqual([r['판정'] for r in c['rows']], ['일치'] * 4)                    # 레미콘↔콘크리트, 25-18-80 == 25-18-080, 대소문자·X/x 차이 무시

    def test_quantity_difference_and_spec_typo_are_reported(self):
        c = qs.compare_drawing_to_summary(self.page(steel=0.120, spec='25-16-120'), self.summary())
        by = {(r['공종'], r['규격']): r for r in c['rows']}
        self.assertEqual(by[('철근', 'H13')]['판정'], '차이')
        self.assertAlmostEqual(by[('철근', 'H13')]['차이'], -0.024)
        self.assertEqual(by[('레미콘', '25-16-120')]['판정'], '규격 다름')                    # 숫자가 다른 규격은 같은 것으로 보지 않는다
        self.assertIn('25-21-120', by[('레미콘', '25-16-120')]['메모'])

    def test_missing_item_type_and_unreadable_structure(self):
        p = self.page()
        p['material'].append({'공종': '방수', '규격': 'A', '단위': 'M2', '수량': 3.0, '원문수량': '3'})
        c = qs.compare_drawing_to_summary(p, self.summary())
        self.assertEqual(c['rows'][-1]['판정'], '집계에 없음')
        none = qs.compare_drawing_to_summary(self.page(structure='9.9 X 9.9 X 9.9'), self.summary())
        self.assertIsNone(none['type'])
        self.assertIn('같은 치수 유형', none['notes'][0])
        unread = qs.compare_drawing_to_summary({'structure': None, 'material': []}, self.summary())
        self.assertIn('읽지 못해', unread['notes'][0])

    def test_spec_normalization_ignores_leading_zeros_but_not_real_digit_changes(self):
        self.assertEqual(qs._spec('25-18-080'), qs._spec('25-18-80'))
        self.assertEqual(qs._spec('1100X1100X50'), qs._spec('1100x1100x50'))
        self.assertNotEqual(qs._spec('1100X11000X50'), qs._spec('1100x1100x50'))
        self.assertNotEqual(qs._spec('25-16-080'), qs._spec('25-18-080'))


class BillComparisonTests(Base):
    def bill_rows(self):
        def r(row, name, spec, unit, qty):
            return {'row': row, 'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'is_total': False}
        return [r(10, '레미콘타설(펌프카)', '철 근', '㎥', 11.0), r(11, '레미콘타설(펌프카)', '무 근', '㎥', 1.0), r(12, '철근 현장가공 조립', 'TYPE-1', 'Ton', 0.232),
                r(13, '스틸그레이팅 설치', '1100x1100x50(2)', '조', 3.0)]

    def test_rounding_classes(self):
        self.assertEqual(qs.classify_quantity(10.8, 11.0)[1], '일치(올림 처리)')
        self.assertEqual(qs.classify_quantity(10.2, 10.0)[1], '일치(반올림 처리)')
        self.assertEqual(qs.classify_quantity(10.7, 10.0)[1], '일치(버림 처리)')
        self.assertEqual(qs.classify_quantity(0.232, 0.232)[1], '일치')
        self.assertEqual(qs.classify_quantity(10.8, 13.0)[1], '차이')
        self.assertEqual(qs.classify_quantity(0.232, 0.300)[1], '차이')                     # 소수로 적힌 수량은 정수 처리가 아니므로 정확히 맞아야 한다

    def test_summary_totals_are_paired_with_bill_rows_one_to_one(self):
        s = qs.parse_summary_sheet(self.grid(summary_rows()))[0]
        out = {(r['공종'], r['규격']): r for r in qs.compare_summary_to_bill(s, self.bill_rows())}
        self.assertEqual(out[('콘크리트', '25-21-120')]['판정'], '일치(올림 처리)')            # 합계 10.2 -> 내역서 11
        self.assertEqual(out[('콘크리트', '25-21-120')]['내역서줄'][:3], '10행')
        self.assertEqual(out[('콘크리트', '25-18-080')]['판정'], '일치(올림 처리)')            # 합계 0.7 -> 내역서 1 (무근 줄)
        self.assertEqual(out[('콘크리트', '25-18-080')]['내역서줄'][:3], '11행')
        self.assertEqual(out[('스틸그레이팅', '1100x1100x50')]['판정'], '일치')

    def test_a_wrong_bill_quantity_is_a_difference(self):
        s = qs.parse_summary_sheet(self.grid(summary_rows()))[0]
        rows = self.bill_rows()
        rows[0]['qty'] = 14.0                                                              # 10.2 인데 14
        out = {(r['공종'], r['규격']): r for r in qs.compare_summary_to_bill(s, rows)}
        self.assertEqual(out[('콘크리트', '25-21-120')]['판정'], '차이')
        self.assertAlmostEqual(out[('콘크리트', '25-21-120')]['차이'], 3.8)

    def test_item_without_a_counterpart_is_reported_not_forced(self):
        s = qs.parse_summary_sheet(self.grid(summary_rows()))[0]
        rows = [r for r in self.bill_rows() if '스틸' not in r['name']]
        out = {(r['공종'], r['규격']): r for r in qs.compare_summary_to_bill(s, rows)}
        self.assertEqual(out[('스틸그레이팅', '1100x1100x50')]['판정'], '내역서에서 대응 항목을 찾지 못함')

    def test_section_rows_are_taken_from_the_heading(self):
        table = {'rows': [{'row': 1, 'name': '4.맨홀', 'is_total': True, 'is_heading': True}, {'row': 2, 'name': 'A', 'is_total': False},
                          {'row': 3, 'name': '5.집 수 정 설 치', 'is_total': True, 'is_heading': True}, {'row': 4, 'name': 'B', 'is_total': False}, {'row': 5, 'name': 'C', 'is_total': False},
                          {'row': 6, 'name': '6.원형맨홀', 'is_total': True, 'is_heading': True}, {'row': 7, 'name': 'D', 'is_total': False}]}
        self.assertEqual([r['name'] for r in qs.bill_section_rows(table, '집수정')], ['B', 'C'])
        self.assertIsNone(qs.bill_section_rows(table, '없는공종'))


class ImpliedTotalsTests(Base):
    def test_totals_that_forgot_the_count_are_detected_with_the_difference(self):
        s = qs.parse_summary_sheet(self.grid(summary_rows(bad_total=True)))[0]
        imp = {(r['공종'], r['규격']): r for r in qs.implied_totals(s)}
        c = imp[('콘크리트', '25-21-120')]
        self.assertAlmostEqual(c['implied'], 1.0 + 4.6 * 2)
        self.assertAlmostEqual(c['recorded'], 5.6)
        self.assertTrue(c['mismatch'])
        self.assertAlmostEqual(c['diff'], 4.6)                                              # 2개소 중 1개소분이 빠져 있다
        self.assertFalse(imp[('터 파 기', '토 사')]['mismatch'])

    def test_correct_sheet_has_no_mismatch(self):
        s = qs.parse_summary_sheet(self.grid(summary_rows()))[0]
        self.assertFalse(any(r['mismatch'] for r in qs.implied_totals(s)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
