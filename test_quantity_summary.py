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
        self.assertTrue('4.6' in s['findings'][0]['detail'] and 'x 2 =' in s['findings'][0]['detail'])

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


class GenericLayoutTests(Base):
    """집계 시트는 구조물마다 서식이 조금씩 다르다(실제 도수로·플륨관·U형수로·저류조·산마루 집계). 일반화한 파서가 읽는 것과 읽지 않는 것."""

    def test_length_based_sheet_with_non_dimension_headers(self):
        rows = [row(B='플 륨 관 수 량 집 계'), [], row(B='번호', C='공 종', D='규 격', E='단위', F='플 륨 관 ( 400C )', H='플 륨 관 ( 600C )', L='계', M='비 고'),
                row(F=177.4, H=3.0),                                                     # 수량 기준 = 연장(m)
                row(B=1, C='플 륨 관 설 치', D='400C', E='M', F=1.0, G=177.4, L=177.4),
                row(D='600C', E='M', H=1.0, I=3.0, L=3.0),
                row(B=2, C='몰 탈', D='1 : 3', E='M3', F=0.001, G=0.177, H=0.001, I=0.003, L=0.18)]
        s, why = qs.parse_summary_sheet(self.grid(rows))
        self.assertIsNone(why)
        self.assertEqual([(t['name'], t['count'], t['key']) for t in s['types']], [('플 륨 관 ( 400C )', 177.4, None), ('플 륨 관 ( 600C )', 3.0, None)])
        self.assertEqual(s['findings'], [])

    def test_single_type_sheet_with_dimension_header(self):
        rows = [row(B='저 류 조 수 량 집 계'), [], row(B='번호', C='공 종', D='규 격', E='단위', F='3.0X2.0X1.5', L='합 계', M='비 고'), row(F=1.0),
                row(B=1, C='터파기', D='토사', E='M3', F=32.43, G=32.43, L=32.43)]
        s, why = qs.parse_summary_sheet(self.grid(rows))
        self.assertIsNone(why)
        self.assertEqual(s['types'][0]['key'], (3.0, 2.0, 1.5))
        self.assertTrue(s['has_sum_col'])

    def test_type_name_prefers_the_dimension_row_over_a_line_label(self):
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows()))
        self.assertEqual(s['types'][0]['name'], '1.0 x 1.0 x 0.8')                       # 머리줄의 '1라인'이 이름과 치수에 섞이지 않는다
        self.assertEqual(s['types'][0]['key'], (1.0, 1.0, 0.8))

    def test_sheet_with_two_numeric_rows_is_refused(self):
        rows = [row(B='조 립 식 맨 홀'), row(B='번호', C='공 종', D='구 분', E='단위', F='원형맨홀(D1500)', L='계'), row(F=1.621), row(F=7.0),
                row(B=1, C='터 파 기', D='토사', E='M3', F=16.38, G=114.66, L=114.66)]
        s, why = qs.parse_summary_sheet(self.grid(rows))
        self.assertIsNone(s)
        self.assertIn('여러 개', why)

    def test_misunderstood_layout_is_refused_instead_of_reporting_false_errors(self):
        """실제 도수로집계처럼 가정과 다르게 읽히면 자체 산술이 대부분 틀린다 -> 오탐을 내지 않고 읽지 않는다."""
        rows = [row(B='시험'), row(B='번호', C='공 종', D='규 격', E='단위', F='A', H='B', J='C', L='계'), row(F=2.0, H=3.0, J=4.0)]
        for i in range(6):                                                               # 단위당 x 수량 != 계 가 되도록(서식 가정이 틀린 데이터)
            rows.append(row(B=i + 1, C=f'공종{i}', D='x', E='M3', F=1.0, G=9.0, H=1.0, I=9.0, J=1.0, K=9.0, L=99.0))
        s, why = qs.parse_summary_sheet(self.grid(rows))
        self.assertIsNone(s)
        self.assertIn('맞지 않아', why)

    def test_duplicate_type_names_are_made_unique(self):
        rows = [row(B='x'), row(B='번호', C='공 종', D='규 격', E='단위', F='A', H='A', L='계'), row(F=1.0, H=2.0), row(B=1, C='터파기', D='토사', E='M3', F=1.0, G=1.0, H=1.0, I=2.0, L=3.0)]
        s, _ = qs.parse_summary_sheet(self.grid(rows))
        self.assertEqual(len({t['name'] for t in s['types']}), 2)

    def test_drawing_item_with_a_misread_kind_name_still_matches_by_spec(self):
        s = qs.parse_summary_sheet(self.grid(summary_rows()))[0]
        page = {'structure': '1.0 X 0.8 X 4.2', 'material': [{'공종': '레 미 콘', '규격': '25-21-120', '단위': 'M3', '수량': 4.6, '원문수량': '4.6'},
                                                              {'공종': '스틸 그레이팅', '규격': '1100X1100X50', '단위': '조', '수량': 1.0, '원문수량': '1'}]}
        c = qs.compare_drawing_to_summary(page, s)
        self.assertEqual([r['판정'] for r in c['rows']], ['일치', '일치'])
        page['material'][1]['공종'] = '스틸그레이탱'                                              # 글자 하나가 다르게 읽혀도(실제: 거푸집 -> 거부집) 규격이 같으면 짝짓는다
        c = qs.compare_drawing_to_summary(page, s)
        self.assertEqual(c['rows'][1]['판정'], '일치')
        self.assertIn('글자 판독 차이', c['rows'][1]['공종메모'])
        page['material'][1]['공종'] = '전혀다른'                                                  # 이름도 규격도 다르면 짝짓지 않는다
        page['material'][1]['규격'] = '999X999'
        self.assertEqual(qs.compare_drawing_to_summary(page, s)['rows'][1]['판정'], '집계에 없음')


class CountVersusLengthBasisTests(Base):
    """개소 수(정수)는 곱셈 누락이 분명한 오류, 연장(m)은 일부 구간 적용일 수 있어 참고로만 낮춘다(실제 J형측구집계의 스틸그레이팅 18.5m 사례)."""

    def length_rows(self):
        return [row(B='J 형 측 구'), row(B='번호', C='공 종', D='규 격', E='단위', F='TYPE-A', J='합 계'), row(F=66.5),
                row(B=1, C='콘크리트', D='25-21-120', E='M3', F=1.06, G=70.49, J=70.49),
                row(B=2, C='스틸그레이팅', D='1000x1000x75', E='M', F=1.0, G=18.5, J=18.5)]               # 66.5m 중 18.5m 에만 설치

    def test_length_based_mismatch_is_only_a_reference_note(self):
        s, why = qs.parse_summary_sheet(self.grid(self.length_rows()))
        self.assertIsNone(why)
        self.assertEqual([f['kind'] for f in s['findings']], ['집계 산술 차이(참고)'])
        self.assertIn('일부 구간', s['findings'][0]['detail'])

    def test_count_based_mismatch_stays_a_strong_finding(self):
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows(bad_total=True)))
        self.assertEqual([f['kind'] for f in s['findings']], ['집계 산술 불일치'])

    def test_length_sheets_are_not_multiplied_again_in_implied_totals(self):
        s, _ = qs.parse_summary_sheet(self.grid(self.length_rows()))
        self.assertEqual(qs.implied_totals(s), [])
        self.assertFalse(qs.is_count_basis(66.5))
        self.assertTrue(qs.is_count_basis(2.0))


class LocationTests(Base):
    def test_location_totals_and_matching_summary(self):
        loc, why = qs.parse_location_totals(self.grid(location_rows(), '집수정조서'))
        self.assertIsNone(why)
        self.assertEqual({v[0]: v[1] for v in loc.values()}, {'1.0x1.0x0.8': 1.0, '1.0x0.8x4.2': 2.0})
        s, _ = qs.parse_summary_sheet(self.grid(summary_rows()))
        self.assertEqual(qs.check_types_vs_locations(s, loc), [])

    def test_header_row_with_the_most_types_is_used(self):
        """실제 위치조서는 위쪽에 유형 이름 2개짜리 곁줄(1.2x1.2x2.0, 1.2x1.2x2.5)이 있고 진짜 머리줄은 그 아래 8개짜리다."""
        rows = [row(B='집 수 정 위 치 조 서'), [], row(B='라인', K='1.2x1.2x2.0', L='1.2x1.2x2.5', N='집 수 정'),
                row(N='1.0x1.0x0.8', O='1.0x0.8x4.2', P='1.5x1.5x0.7'), row(B='1라인', C=1, N=1, V=1), row(B='소 계', N=1, O=2, P=1, V=4)]
        loc, why = qs.parse_location_totals(self.grid(rows, '집수정조서'))
        self.assertIsNone(why)
        self.assertEqual(sorted(v[0] for v in loc.values()), ['1.0x0.8x4.2', '1.0x1.0x0.8', '1.5x1.5x0.7'])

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


class CodexReviewTests(Base):
    """2026-12-05 Codex 검토 지적을 재현하는 시험."""

    def summary(self):
        return qs.parse_summary_sheet(self.grid(summary_rows()))[0]

    def test_unit_mismatch_between_drawing_and_summary_is_not_compared_numerically(self):
        page = {'structure': '1.0 X 0.8 X 4.2', 'material': [{'공종': '철근', '규격': 'H13', '단위': 'KG', '수량': 0.096, '원문수량': '0.096'}]}
        c = qs.compare_drawing_to_summary(page, self.summary())
        self.assertEqual(c['rows'][0]['판정'], '단위 다름')                                   # 0.096 KG 와 0.096 TON 을 일치로 보면 안 된다

    def test_equivalent_unit_spellings_still_match(self):
        page = {'structure': '1.0 X 0.8 X 4.2', 'material': [{'공종': '레미콘', '규격': '25-21-120', '단위': 'M³', '수량': 4.6, '원문수량': '4.6'},
                                                              {'공종': '철근', '규격': 'H13', '단위': '톤', '수량': 0.096, '원문수량': '0.096'}]}
        self.assertEqual([r['판정'] for r in qs.compare_drawing_to_summary(page, self.summary())['rows']], ['일치', '일치'])

    def test_items_without_a_spec_are_matched_only_when_unique(self):
        rows = summary_rows()
        rows.insert(-1, row(B=5, C='뒷채움잡석', D=None, E='M3', F=0.5, G=0.5, H=0.7, I=1.4, J=1.9))
        rows.insert(-1, row(B=6, C='뒷채움잡석', D=None, E='M3', F=0.9, G=0.9, H=1.0, I=2.0, J=2.9))      # 같은 공종·규격 없음 줄이 둘
        s = qs.parse_summary_sheet(self.grid(rows))[0]
        page = {'structure': '1.0 X 0.8 X 4.2', 'material': [{'공종': '뒷채움잡석', '규격': '', '단위': 'M3', '수량': 0.7, '원문수량': '0.7'}]}
        r = qs.compare_drawing_to_summary(page, s)['rows'][0]
        self.assertEqual(r['판정'], '짝짓기 모호(규격 없음)')

    def test_bill_matching_prefers_the_most_constrained_item_first(self):
        """A(콘크리트, 합계 10.2)는 내역서 두 줄(R1 철근콘크리트 10.2 정확, R2 레미콘 11 올림)과 맞고, B(철근 규격, 합계 10.2)는 R1 에만 맞는다.
        단순 탐욕 배정은 먼저 나온 A 에게 R1 을 주어 B 가 짝을 잃는다."""
        s = {'items': [{'공종': '콘크리트', '규격': 'A', '단위': 'M3', 'sum': 10.2, 'per_type': {}}, {'공종': '철근', '규격': 'B', '단위': 'M3', 'sum': 10.2, 'per_type': {}}]}
        bill = [{'row': 1, 'name': '철근콘크리트타설', 'spec': '', 'unit': '㎥', 'qty': 10.2, 'is_total': False},
                {'row': 2, 'name': '레미콘타설', 'spec': '', 'unit': '㎥', 'qty': 11.0, 'is_total': False}]
        out = {r['공종']: r for r in qs.compare_summary_to_bill(s, bill)}
        self.assertEqual(out['철근']['내역서줄'][:2], '1행')
        self.assertEqual(out['콘크리트']['내역서줄'][:2], '2행')
        self.assertEqual(out['콘크리트']['판정'], '일치(올림 처리)')

    def test_type_key_reads_only_a_dimension_pattern(self):
        self.assertEqual(qs.type_key('1번 유형 (1.2x1.2x1.5)'), (1.2, 1.2, 1.5))
        self.assertIsNone(qs.type_key('H=2.5m,B=2.0m'))                                  # 치수 형식(a x b)이 아니면 키를 만들지 않는다
        self.assertEqual(qs.type_key('TYPE 2  1.0 X 0.8 X 3.2'), (1.0, 0.8, 3.2))


if __name__ == '__main__':
    unittest.main(verbosity=2)
