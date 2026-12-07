"""도면 표 읽기·검산(drawing_tables.py) 시험. `python test_drawing_tables.py`. 네트워크·키 불필요(AI 는 가짜). 값은 모두 합성이다."""
import json
import os
import tempfile
import unittest

import drawing_tables as dt

REBAR_COLUMNS = ['번호', '직경', '길이', '본수', '총길이', '단위중량', '총중량', '비고']


def rebar_table(rows):
    return {'name': '철근표', 'columns': REBAR_COLUMNS, 'rows': rows}


def good_rebar_rows():
    # 1) 3,000mm x 10 = 30,000 -> 0.995 kg/m -> 29.85kg -> 0.030톤 / 2~3) 2,000x5 + 1,500x4 = 16,000 -> 1.56 -> 24.96kg -> 0.025톤
    return [['1', 'H13', '3,000', '10', '30,000', '', '', ''],
            ['소계', '', '', '', '30,000', '0.995', '0.030', ''],
            ['2', 'H16', '2,000', '5', '10,000', '', '', ''],
            ['3', 'H16', '1,500', '4', '6,000', '', '', ''],
            ['소계', '', '', '', '16,000', '1.560', '0.025', ''],
            ['합계', '', '', '', '', '', '0.055', ''],
            ['TOTAL :', '', '', '', '', '', '0.055 Ton', '']]


MATERIAL = {'name': '재료표', 'columns': ['공종', '규격', '단위', '수량', '비고'], 'rows': [
    ['레미콘', '25-21-120', 'M3', '1.00', ''], ['', '25-16-080', 'M3', '0.10', ''],
    ['철근', 'H13', 'TON', '0.030', ''], ['', 'H16', 'TON', '0.025', '']]}


class NumberTests(unittest.TestCase):
    def test_parse_number(self):
        self.assertEqual(dt.parse_number('73,600'), 73600.0)
        self.assertEqual(dt.parse_number('0.218 Ton'), 0.218)
        self.assertEqual(dt.parse_number('1.00'), 1.0)
        self.assertIsNone(dt.parse_number('-'))
        self.assertIsNone(dt.parse_number(None))
        self.assertIsNone(dt.parse_number(float('nan')))

    def test_candidates_cover_comma_period_confusion(self):
        self.assertEqual(sorted(dt.number_candidates('73.600')), [73.6, 73600.0])      # 73,600 을 AI 가 73.600 으로 옮길 수 있다
        self.assertEqual(dt.number_candidates('4,600'), [4600.0])
        self.assertEqual(dt.number_candidates('0.073'), [0.073, 73.0])                 # 0.073 은 73 일 수도(후보로만 둔다)
        self.assertEqual(dt.number_candidates(None), [])

    def test_length_matches_accepts_mm_and_m_notation_and_rejects_wrong_values(self):
        self.assertTrue(dt.length_matches(73.6, '73,600'))                              # mm 표기
        self.assertTrue(dt.length_matches(73.6, '73.600'))                              # AI 가 쉼표를 마침표로 옮긴 경우
        self.assertTrue(dt.length_matches(73.6, '73.6'))                                # m 표기
        self.assertFalse(dt.length_matches(73.6, '73,700'))
        self.assertIsNone(dt.length_matches(73.6, ''))

    def test_plausible_length_prefers_a_rebar_sized_reading(self):
        self.assertAlmostEqual(dt.plausible_length_m('5.800'), 5.8)
        self.assertAlmostEqual(dt.plausible_length_m('4,600'), 4.6)
        self.assertIsNone(dt.plausible_length_m(None))


class RebarTableTests(unittest.TestCase):
    def test_consistent_table_has_no_findings(self):
        r = dt.check_rebar_table(rebar_table(good_rebar_rows()))
        self.assertEqual(r['findings'], [])
        self.assertEqual([g['diameters'] for g in r['groups']], [['H13'], ['H16']])
        self.assertAlmostEqual(r['groups'][1]['length_m'], 16.0)
        self.assertAlmostEqual(r['total'], 0.055)

    def test_period_notation_for_lengths_is_accepted(self):
        rows = good_rebar_rows()
        rows[0][4], rows[1][4], rows[2][4] = '30.000', '30.000', '10.000'                # 쉼표를 마침표로 옮긴 경우
        self.assertEqual(dt.check_rebar_table(rebar_table(rows))['findings'], [])

    def test_multiplication_error_is_found_with_the_row(self):
        rows = good_rebar_rows()
        rows[2][4] = '11,000'                                                            # 2,000 x 5 = 10,000 인데 11,000
        f = dt.check_rebar_table(rebar_table(rows))['findings']
        self.assertEqual([x['kind'] for x in f], ['길이x본수 불일치'])                      # 소계(16,000)는 길이x본수 합과 맞으므로 틀린 줄 하나만 지적된다
        self.assertTrue(any('2,000' in x['detail'] and '11,000' in x['detail'] for x in f))

    def test_wrong_subtotal_length_is_reported_separately(self):
        rows = good_rebar_rows()
        rows[4][4] = '17,000'                                                            # 줄들의 합은 16,000
        f = dt.check_rebar_table(rebar_table(rows))['findings']
        self.assertEqual([x['kind'] for x in f], ['소계 총길이 불일치'])
        self.assertIn('17,000', f[0]['detail'])

    def test_weight_and_total_errors(self):
        rows = good_rebar_rows()
        rows[4][6] = '0.030'                                                             # 16m x 1.56 = 0.025 인데 0.030
        f = dt.check_rebar_table(rebar_table(rows))['findings']
        self.assertIn('소계 중량 불일치', [x['kind'] for x in f])
        self.assertIn('합계 중량 불일치', [x['kind'] for x in f])                          # 0.030 + 0.030 != 0.055

    def test_rounding_differences_in_the_third_decimal_are_not_errors(self):
        rows = [['1', 'H16', '9,260', '10', '92,600', '', '', ''], ['소계', '', '', '', '92,600', '1.560', '0.145', ''],     # 92.6 x 1.56 = 0.1444
                ['합계', '', '', '', '', '', '0.145', ''], ['TOTAL :', '', '', '', '', '', '0.145 Ton', '']]
        self.assertEqual(dt.check_rebar_table(rebar_table(rows))['findings'], [])


class MeterNotationTests(unittest.TestCase):
    """실제 도면 중에는 철근표 길이를 5.800(m)처럼 적은 쪽이 있다. 처음 버전은 이를 5.8mm 로 읽어 중량을 터무니없이 작게 계산하고 오탐 4건을 냈다."""

    def rows(self):
        return [['1', 'H13', '5.800', '4', '23.200', '', '', ''], ['소계', '', '', '', '23.200', '0.995', '0.023', ''],
                ['2', 'H16', '2.800', '14', '39.200', '', '', ''], ['소계', '', '', '', '39.200', '1.560', '0.061', ''],
                ['합계', '', '', '', '', '', '0.084', ''], ['TOTAL : 0.084 Ton', '', '', '', '', '', '', '']]

    def test_meter_notation_table_is_checked_correctly(self):
        r = dt.check_rebar_table(rebar_table(self.rows()))
        self.assertEqual(r['findings'], [])
        self.assertAlmostEqual(r['groups'][0]['length_m'], 23.2)
        self.assertAlmostEqual(r['groups'][1]['computed'], 0.061152, places=5)
        self.assertAlmostEqual(r['total'], 0.084)

    def test_error_is_still_found_in_meter_notation(self):
        rows = self.rows()
        rows[2][4] = '40.200'                                                           # 2.8 x 14 = 39.2 인데 40.2
        f = dt.check_rebar_table(rebar_table(rows))['findings']
        self.assertEqual([x['kind'] for x in f], ['길이x본수 불일치'])


class CalloutTests(unittest.TestCase):
    """철근 상세도의 표기(① H13 L=5,800 N=10)와 철근표(5.800 x 4)가 다른 쪽이 실제 도면에서 확인됐다(철근표가 갱신되지 않은 것으로 보임)."""

    def rebar(self):
        return dt.check_rebar_table(rebar_table(good_rebar_rows()))

    def test_matching_callouts_have_no_findings(self):
        callouts = [{'mark': '1', 'dia': 'H13', 'length': '3,000', 'count': '10'}, {'mark': '2', 'dia': 'H16', 'length': '2,000', 'count': '5'},
                    {'mark': '3', 'dia': 'H16', 'length': '1,500', 'count': '4'}]
        self.assertEqual(dt.check_callouts_vs_table(callouts, self.rebar()), [])

    def test_count_and_length_differences_are_reported_with_both_values(self):
        callouts = [{'mark': '1', 'dia': 'H13', 'length': '3,000', 'count': '12'}, {'mark': '2', 'dia': 'H16', 'length': '2,500', 'count': '5'}]
        f = dt.check_callouts_vs_table(callouts, self.rebar())
        self.assertEqual(len(f), 2)
        self.assertIn('본수 표기 12 / 표 10', f[0]['detail'])
        self.assertIn('길이 표기 2,500', f[1]['detail'])

    def test_period_notation_and_unknown_marks_are_tolerated(self):
        callouts = [{'mark': '1', 'dia': 'H13', 'length': '3.000', 'count': '10'}, {'mark': '9', 'dia': 'H13', 'length': '1', 'count': '1'}]
        self.assertEqual(dt.check_callouts_vs_table(callouts, self.rebar()), [])

    def test_analyze_page_includes_callout_findings(self):
        page = {'title': 't', 'tables': [rebar_table(good_rebar_rows())], 'rebar_callouts': [{'mark': '2', 'dia': 'H16', 'length': '2,000', 'count': '9'}]}
        f = dt.analyze_page(page)['findings']
        self.assertEqual([x['kind'] for x in f], ['철근 상세도 표기 != 철근표'])

    def test_prompt_asks_for_callouts(self):
        self.assertIn('rebar_callouts', dt.PROMPT)


class UnmarkedCalloutTests(unittest.TestCase):
    """DXF 는 번호(①)가 도형 안에 있어 글자로 읽히지 않는다. 직경·길이·본수로 철근표 줄과 짝지어 대조하되, 짝이 하나로 정해질 때만 지적한다."""

    def rebar(self):
        return dt.check_rebar_table(rebar_table(good_rebar_rows()))       # 1: H13 3,000 x10 / 2: H16 2,000 x5 / 3: H16 1,500 x4

    def co(self, dia, length, count, mark=''):
        return {'mark': mark, 'dia': dia, 'length': length, 'count': count}

    def test_all_three_values_equal_is_a_match(self):
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H13', '3,000', '10'), self.co('H16', '2,000', '5'), self.co('H16', '1,500', '4')], self.rebar())
        self.assertEqual((f, n), ([], 0))

    def test_one_differing_value_with_a_single_candidate_row_is_reported(self):
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H13', '3,000', '12')], self.rebar())
        self.assertEqual(n, 0)
        self.assertEqual(len(f), 1)
        self.assertIn('본수 표기 12 / 표 10', f[0]['detail'])
        self.assertIn('번호 1', f[0]['detail'])
        f, _ = dt.check_unmarked_callouts_vs_table([self.co('H13', '2,000', '5')], self.rebar())
        self.assertIn('직경 표기 H13 / 표 H16', f[0]['detail'])

    def test_two_candidate_rows_are_not_guessed(self):
        # H16 L=1,800 N=5: 줄 2 는 길이만 다르고 줄 3 은 길이·본수가 다르다 -> 후보는 줄 2 하나
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H16', '1,800', '5')], self.rebar())
        self.assertEqual(len(f), 1)
        self.assertIn('번호 2', f[0]['detail'])
        rows_two = dt.check_rebar_table(rebar_table(good_rebar_rows()))
        rows_two['rows'].append(dict(rows_two['rows'][1], mark='9'))      # 줄 2 와 똑같은 줄이 하나 더 있으면 어느 줄인지 정할 수 없다
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H16', '2,000', '7')], rows_two)
        self.assertEqual((f, n), ([], 1))

    def test_two_values_differing_is_not_matched_to_any_row(self):
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H13', '3,300', '12')], self.rebar())
        self.assertEqual((f, n), ([], 1))

    def test_two_callouts_competing_for_the_same_row_are_not_guessed(self):
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H13', '3,000', '12'), self.co('H13', '3,000', '8')], self.rebar())
        self.assertEqual((f, n), ([], 2))

    def test_marked_and_partial_callouts_are_left_to_the_other_check(self):
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H13', '3,000', '12', mark='1'), {'mark': '', 'dia': 'H13', 'length': '200', 'count': ''}], self.rebar())
        self.assertEqual((f, n), ([], 0))

    def test_period_notation_and_duplicates_are_tolerated(self):
        f, n = dt.check_unmarked_callouts_vs_table([self.co('H13', '3.000', '10'), self.co('H13', '3.000', '10')], self.rebar())
        self.assertEqual((f, n), ([], 0))

    def test_analyze_page_includes_unmarked_findings_and_the_unresolved_count(self):
        page = {'title': 't', 'source': 'dxf', 'tables': [rebar_table(good_rebar_rows())], 'rebar_callouts': [self.co('H16', '2,000', '9'), self.co('H13', '3,300', '12')]}
        a = dt.analyze_page(page)
        self.assertEqual([x['kind'] for x in a['findings']], ['철근 상세도 표기 != 철근표'])
        self.assertEqual(a['callouts_unresolved'], 1)

    def test_pdf_pages_do_not_get_the_unmarked_check(self):
        page = {'title': 't', 'tables': [rebar_table(good_rebar_rows())], 'rebar_callouts': [self.co('H16', '2,000', '9')]}
        a = dt.analyze_page(page)
        self.assertEqual(a['findings'], [])
        self.assertNotIn('callouts_unresolved', a)

    def test_callouts_without_any_rebar_table_are_counted_as_unconfirmed(self):
        self.assertEqual(dt.check_unmarked_callouts_vs_table([self.co('H16', '2,000', '9')], {'rows': []}), ([], 1))
        mat = {'name': '재료표', 'columns': ['공종', '규격', '단위', '수량'], 'rows': [['철근', 'H16', 'TON', '0.039']]}
        a = dt.analyze_page({'title': 't', 'source': 'dxf', 'tables': [mat], 'rebar_callouts': [self.co('H16', '2,000', '9'), self.co('H13', '1,000', '3')]})
        self.assertEqual(a['callouts_unresolved'], 2)


class MaterialVsRebarTests(unittest.TestCase):
    def analyze(self, rebar_rows, material=MATERIAL):
        return dt.analyze_page({'title': '집수정 시험', 'structure': '1.0 X 1.0', 'scale': 'S=1:30', 'tables': [material, rebar_table(rebar_rows)]})

    def test_matching_tables_have_no_findings(self):
        r = self.analyze(good_rebar_rows())
        self.assertEqual(r['findings'], [])
        self.assertEqual([(m['공종'], m['규격']) for m in r['material']][2:], [('철근', 'H13'), ('철근', 'H16')])       # 병합 칸(공종 빈칸)을 위 줄 공종으로 잇는다

    def test_material_table_disagreeing_with_rebar_table_is_reported(self):
        material = json.loads(json.dumps(MATERIAL))
        material['rows'][3][3] = '0.020'                                                  # H16 재료표 0.020 vs 철근표 0.025
        f = self.analyze(good_rebar_rows(), material)['findings']
        self.assertEqual([x['kind'] for x in f], ['재료표 철근량 != 철근표'])
        self.assertIn('0.020', f[0]['detail'])
        self.assertIn('+0.005', f[0]['detail'])

    def test_page_without_tables_returns_empty_result(self):
        r = dt.analyze_page({'title': '평면도', 'tables': []})
        self.assertEqual((r['material'], r['rebar'], r['findings']), ([], None, []))


class ReadingTests(unittest.TestCase):
    def test_non_json_answer_is_a_clear_error(self):
        with self.assertRaises(dt.DrawingReadError):
            dt.read_tables(b'png', generate=lambda png, prompt: '이건 JSON 이 아님')
        with self.assertRaises(dt.DrawingReadError):
            dt.read_tables(b'png', generate=lambda png, prompt: '[1, 2]')

    def test_prompt_forbids_calculation_and_guessing(self):
        seen = []
        dt.read_tables(b'png', generate=lambda png, prompt: (seen.append(prompt), '{"tables": []}')[1])
        self.assertIn('계산하거나 합계를 새로 만들지', seen[0])
        self.assertIn('null', seen[0])

    def test_rotation_is_retried_when_ai_says_it_is_not_upright(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'x.pdf')
        doc = pymupdf.open()
        doc.new_page(width=420, height=297)
        doc.save(p)
        doc.close()
        calls = []

        def fake(png, prompt):
            calls.append(len(calls))
            if len(calls) < 3:
                return json.dumps({'upright': False, 'tables': []})                     # 처음 두 각도는 옆으로 돌아간 것으로
            return json.dumps({'upright': True, 'title': '확인', 'tables': [{'name': '재료표', 'columns': ['공종', '규격', '단위', '수량'], 'rows': [['레미콘', 'A', 'M3', '1']]}]})
        r = dt.read_pdf_page(p, generate=fake)
        self.assertEqual(len(calls), 3)
        self.assertEqual(r['rotation_used'], dt.ROTATIONS[2])
        os.remove(p)
        os.rmdir(d)

    def test_gives_up_with_the_last_answer_when_never_upright(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'y.pdf')
        doc = pymupdf.open()
        doc.new_page()
        doc.save(p)
        doc.close()
        r = dt.read_pdf_page(p, generate=lambda png, prompt: json.dumps({'upright': False, 'tables': []}))
        self.assertIsNone(r['rotation_used'])
        os.remove(p)
        os.rmdir(d)


class ConsensusTests(unittest.TestCase):
    def page(self, h16='0.025'):
        mat = json.loads(json.dumps(MATERIAL))
        mat['rows'][3][3] = h16
        return {'title': '집수정 시험', 'structure': '1.0 X 1.0', 'tables': [mat, rebar_table(good_rebar_rows())], 'rebar_callouts': []}

    def test_a_finding_seen_in_both_reads_is_confirmed(self):
        c = dt.consensus(self.page('0.020'), self.page('0.020'))
        self.assertEqual([f['kind'] for f in c['confirmed']], ['재료표 철근량 != 철근표'])
        self.assertEqual(c['uncertain'], [])
        self.assertEqual(c['disagreements'], [])

    def test_a_misread_that_appears_once_is_uncertain_not_confirmed(self):
        """실제 사례: 한 번은 0.183 으로(오독) 읽어 철근표와 같아 보였고, 한 번은 0.163 으로 읽었다."""
        c = dt.consensus(self.page('0.025'), self.page('0.020'))
        self.assertEqual(c['confirmed'], [])
        self.assertEqual([f['kind'] for f in c['uncertain']], ['재료표 철근량 != 철근표'])
        self.assertIn('두 번째 읽기에서만', c['uncertain'][0]['why'])
        self.assertEqual([(d['규격'], d['1차'], d['2차']) for d in c['disagreements']], [('H16', 0.025, 0.020)])

    def test_without_a_second_read_nothing_is_confirmed(self):
        c = dt.consensus(self.page('0.020'), None)
        self.assertFalse(c['second_read'])
        self.assertEqual(c['confirmed'], [])
        self.assertIn('두 번째 읽기를 하지 못해', c['uncertain'][0]['why'])

    def test_missing_item_in_second_read_is_a_disagreement(self):
        b = self.page()
        b['tables'][0]['rows'] = b['tables'][0]['rows'][:3]                           # 2차에서는 H16 줄이 빠짐
        c = dt.consensus(self.page(), b)
        self.assertEqual([d['규격'] for d in c['disagreements']], ['H16'])

    def test_same_finding_with_comma_versus_period_notation_is_still_confirmed(self):
        """AI 가 5,200 을 한 번은 5,200 으로, 한 번은 5.200 으로 옮겨도 같은 지적이다(표기만 다름)."""
        def page(text):
            p = {'title': 't', 'tables': [rebar_table(good_rebar_rows())], 'rebar_callouts': [{'mark': '2', 'dia': 'H16', 'length': text, 'count': '5'}]}
            return p
        c = dt.consensus(page('2,500'), page('2.500'))
        self.assertEqual(len(c['confirmed']), 1)
        self.assertEqual(c['uncertain'], [])

    def test_spec_text_that_changes_between_reads_is_reported_but_quantity_agreement_is_visible(self):
        a, b = self.page(), self.page()
        a['tables'][0]['rows'].append(['주철뚜껑', '1300X13000X70', '조', '1.00', ''])
        b['tables'][0]['rows'].append(['주철뚜껑', '1300X1300X70', '조', '1.00', ''])
        c = dt.consensus(a, b)
        self.assertEqual(len(c['disagreements']), 1)
        d = c['disagreements'][0]
        self.assertEqual((d['1차'], d['2차']), (1.0, 1.0))                                  # 수량은 같고
        self.assertEqual(d['spec2'], '1300X1300X70')                                       # 규격 글자만 다르게 읽힘

    def test_second_read_uses_a_different_resolution_and_level(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'x.pdf')
        doc = pymupdf.open()
        doc.new_page(width=420, height=297)
        doc.save(p)
        doc.close()
        sizes = []

        def fake(png, prompt):
            sizes.append(len(png))
            return json.dumps({'upright': True, 'title': 't', 'tables': [{'name': '재료표', 'columns': ['공종', '규격', '단위', '수량'], 'rows': [['레미콘', 'A', 'M3', '1']]}]})
        a, b, why = dt.read_page_twice(p, generate=fake)
        self.assertIsNone(why)
        self.assertEqual(len(sizes), 2)
        self.assertGreater(sizes[1], sizes[0])                                           # 2차는 더 높은 해상도
        self.assertEqual(b['rotation_used'], a['rotation_used'])
        os.remove(p)
        os.rmdir(d)

    def test_failure_of_the_second_read_is_reported_but_first_is_kept(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'y.pdf')
        doc = pymupdf.open()
        doc.new_page(width=420, height=297)
        doc.save(p)
        doc.close()
        calls = []

        def fake(png, prompt):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError('boom')
            return json.dumps({'upright': True, 'tables': [{'name': '재료표', 'columns': ['공종', '규격', '단위', '수량'], 'rows': [['레미콘', 'A', 'M3', '1']]}]})
        a, b, why = dt.read_page_twice(p, generate=fake)
        self.assertIsNone(b)
        self.assertIn('RuntimeError', why)
        self.assertTrue(a['tables'])
        os.remove(p)
        os.rmdir(d)


class CodexReviewTests(unittest.TestCase):
    """2026-12-05 Codex 검토 지적을 재현하는 시험."""

    def test_both_total_rows_are_checked_and_a_disagreement_between_them_is_reported(self):
        rows = good_rebar_rows()
        rows[5][6] = '0.055'                                                    # 합계 줄
        rows[6][6] = '0.057 Ton'                                                # TOTAL 줄이 다름
        f = dt.check_rebar_table(rebar_table(rows))['findings']
        self.assertTrue(any(x['kind'] == '합계 중량 불일치' for x in f), f)

    def test_wrong_sum_row_is_reported_even_when_the_total_row_is_right(self):
        rows = good_rebar_rows()
        rows[5][6] = '0.058'                                                    # 합계 줄이 틀리고 TOTAL 줄(0.055)은 맞음
        f = dt.check_rebar_table(rebar_table(rows))['findings']
        self.assertTrue(any(x['kind'] == '합계 중량 불일치' and '합계는' in x['detail'] for x in f), f)

    def test_large_pages_are_rendered_within_a_pixel_budget(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'big.pdf')
        doc = pymupdf.open()
        doc.new_page(width=2384, height=3370)                                   # A0
        doc.save(p)
        doc.close()
        png = dt.render_page_png(p, 0, dpi=230, rotation=0)
        pix = pymupdf.Pixmap(png)
        self.assertLessEqual(pix.width * pix.height, dt.MAX_RENDER_PIXELS * 1.02)
        os.remove(p)
        os.rmdir(d)

    def test_incompressible_noise_page_png_is_capped_but_a_normal_page_is_untouched(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'noise.pdf')
        doc = pymupdf.open()
        pg = doc.new_page(width=842, height=595)
        pg.insert_image(pymupdf.Rect(0, 0, 842, 595), pixmap=pymupdf.Pixmap(pymupdf.csRGB, 2200, 1500, os.urandom(2200 * 1500 * 3), False))
        doc.save(p, deflate=False)
        doc.close()
        png = dt.render_page_png(p, 0, dpi=230, rotation=0)
        self.assertLessEqual(len(png), dt.MAX_PNG_BYTES * 1.05)                 # 노이즈 쪽은 해상도를 낮춰 크기를 제한(낮추지 않으면 약 12MB)
        self.assertGreater(pymupdf.Pixmap(png).width, 100)                      # 그래도 이미지는 남는다
        q = os.path.join(d, 'plain.pdf')
        doc = pymupdf.open()
        doc.new_page(width=842, height=595).insert_text((40, 60), 'hello', fontsize=20)
        doc.save(q)
        doc.close()
        self.assertAlmostEqual(pymupdf.Pixmap(dt.render_page_png(q, 0, dpi=230, rotation=0)).width, 842 / 72 * 230, delta=2)   # 보통 쪽은 그대로
        os.remove(p)
        os.remove(q)
        os.rmdir(d)

    def test_render_releases_the_mupdf_cache_and_renders_one_page_at_a_time(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'r.pdf')
        doc = pymupdf.open()
        for _ in range(4):
            doc.new_page(width=300, height=200)
        doc.save(p)
        doc.close()
        calls, inside, peak = [], [0], [0]
        real = dt.release_render_cache
        real_inner = dt._render_page_png

        def spy_release():
            calls.append(1)
            real()

        def spy_inner(*a):
            inside[0] += 1
            peak[0] = max(peak[0], inside[0])
            try:
                import time
                time.sleep(0.05)                                                # 겹침이 있으면 반드시 드러나게(잠금을 지우면 peak 가 2 이상)
                return real_inner(*a)
            finally:
                inside[0] -= 1
        dt.release_render_cache, dt._render_page_png = spy_release, spy_inner
        try:
            import threading
            ts = [threading.Thread(target=dt.render_page_png, args=(p, i)) for i in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        finally:
            dt.release_render_cache, dt._render_page_png = real, real_inner
        self.assertEqual(len(calls), 4)                                         # 그릴 때마다 캐시를 비운다
        self.assertEqual(peak[0], 1)                                            # 동시에 그리지 않는다
        with self.assertRaises(Exception):
            dt.render_page_png(p, 99)                                           # 없는 쪽 -> 예외
        self.assertTrue(dt.render_page_png(p, 0))                               # 예외 뒤에도 잠금이 풀려 다음 쪽을 그린다
        os.remove(p)
        os.rmdir(d)

    def test_a_normal_a3_page_keeps_the_requested_resolution(self):
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'a3.pdf')
        doc = pymupdf.open()
        doc.new_page(width=842, height=1191)
        doc.save(p)
        doc.close()
        pix = pymupdf.Pixmap(dt.render_page_png(p, 0, dpi=170, rotation=0))
        self.assertAlmostEqual(pix.width, 842 / 72 * 170, delta=2)              # 보통 크기 쪽은 해상도를 낮추지 않는다(올림으로 1픽셀 차이는 있을 수 있다)
        os.remove(p)
        os.rmdir(d)

    def test_malformed_ai_structure_raises_a_clear_error_instead_of_a_crash_in_analysis(self):
        bad = {'title': 't', 'tables': [{'name': '철근표', 'columns': None, 'rows': None}, 'x', None]}
        r = dt.analyze_page(bad)                                                # 예외 없이 빈 결과
        self.assertEqual(r['findings'], [])


class OtherRebarFormatTests(unittest.TestCase):
    """실제 금천지구 도면에서 만난 철근표 서식(저류조·배수구조물·패널식 옹벽). 값은 합성이다."""

    def test_subtotal_label_split_into_separate_cells_is_still_a_subtotal(self):
        # 저류조 상세도: '소 계', '합 계' 의 글자가 칸마다 나뉘어 읽힌다. 예전에는 소계로 인식하지 못해 소계 검산이 조용히 빠졌다.
        rows = [['1', 'H13', '11.000', '8', '88.000', '', '', ''], ['', '소', '계', '', '88.000', '0.995', '0.088', ''],
                ['2', 'H16', '5.060', '15', '75.900', '', '', ''], ['3', 'H16', '6.060', '10', '60.600', '', '', ''],
                ['', '소', '계', '', '136.500', '1.560', '0.213', ''], ['', '합', '계', '', '', '', '0.301', ''], ['TOTAL :', '0.301 Ton', '', '', '', '', '', '']]
        r = dt.check_rebar_table(rebar_table(rows))
        self.assertEqual(len(r['groups']), 2)
        self.assertEqual(r['findings'], [])
        wrong = [list(x) for x in rows]
        wrong[4][6] = '0.250'                                                    # 소계 중량을 일부러 틀리게
        kinds = [f['kind'] for f in dt.check_rebar_table(rebar_table(wrong))['findings']]
        self.assertIn('소계 중량 불일치', kinds)

    def test_per_row_weight_table_with_different_column_names(self):
        # 배수구조물 상세도: 열 이름이 기호/수량/총무게, 줄마다 단위중량·총무게, 마지막 줄이 '계'
        t = {'name': '철근표', 'columns': ['기호', '직경', '길이', '수량', '총길이', '단위중량', '총무게(t)', '비고'], 'rows': [
            ['W1', 'H16', '1.600', '5', '8.000', '1.560', '0.012', ''], ['W2', 'H13', '1.000', '8', '8.000', '0.995', '0.008', ''], ['계', '', '', '', '', '', '0.020', '']]}
        r = dt.check_rebar_table(t)
        self.assertEqual(r['findings'], [])
        self.assertEqual([g['diameters'] for g in r['groups']], [['H16'], ['H13']])
        self.assertAlmostEqual(r['total'], 0.020)
        t['rows'][1][6] = '0.018'
        self.assertIn('소계 중량 불일치', [f['kind'] for f in dt.check_rebar_table(t)['findings']])
        t['rows'][1][6] = '0.008'
        t['rows'][2][6] = '0.030'
        self.assertIn('합계 중량 불일치', [f['kind'] for f in dt.check_rebar_table(t)['findings']])

    def test_kg_table_with_unverifiable_rows_has_no_false_findings(self):
        # 패널식 옹벽: 총중량이 kg, 길이가 여러 개인 줄('각1개')은 줄별 검산을 못 하지만 합계 비교에는 적힌 값으로 들어가야 한다. TOTAL 줄의 비고 칸('3%할증 ...')을 합계로 읽으면 안 된다.
        t = {'name': '철근재료표', 'columns': ['기호', '직경(mm)', '길이(mm)', '수량(ea)', '단위중량(kg/m)', '총중량(kg)', '형상'], 'rows': [
            ['1', '16', '2400', '2', '1.56', '7.49', ''], ['2', '16', '2345, 2182, 2020', '각1개', '1.56', '10.21', ''], ['3', '13', '817', '3', '0.995', '2.44', ''],
            ['TOTAL', '', '', '', '', '20.14', '3%할증 0.021 TON']]}
        r = dt.check_rebar_table(t)
        self.assertEqual(r['findings'], [])
        self.assertAlmostEqual(r['total'], 0.02014)
        t['rows'][0][5] = '9.49'                                                 # 줄 하나를 틀리게: 4.8m x 1.56 = 7.49kg 이어야 한다
        kinds = [f['kind'] for f in dt.check_rebar_table(t)['findings']]
        self.assertIn('소계 중량 불일치', kinds)
        self.assertIn('합계 중량 불일치', kinds)

    def test_prompt_asks_for_a_structure_and_basis_per_table(self):
        self.assertIn('"structure"', dt.PROMPT)
        self.assertIn('"basis"', dt.PROMPT)


class MultiTablePageTests(unittest.TestCase):
    """한 장에 재료표가 여러 개인 쪽(실측: 배수구조물 상세도 2-1 = J형측구 TYPE-A·TYPE-B·U형수로)."""
    def mat(self, label, rows, basis='(1m당)'):
        return {'name': '재료표', 'structure': label, 'basis': basis, 'columns': ['공종', '규격', '단위', '수량', '비고'], 'rows': rows}

    def page(self, u_h16='0.012'):
        a = self.mat('J형측구 상세 TYPE-A', [['콘크리트', '25-21-120', 'm3', '1.06', ''], ['철근', 'H13', 'ton', '0.002', '']])
        b = self.mat('J형측구 상세 TYPE-B', [['콘크리트', '25-21-120', 'm3', '1.66', ''], ['철근', 'H13', 'ton', '0.003', '']])
        u = self.mat('U형수로(0.5×0.5)', [['콘크리트', '25-21-120', 'm3', '0.27', ''], ['철근', 'H16', 'ton', u_h16, ''], ['', 'H13', 'ton', '0.008', '']])
        rb = {'name': '철근표', 'columns': ['기호', '직경', '길이', '수량', '총길이', '단위중량', '총무게(t)', '비고'], 'rows': [
            ['W1', 'H16', '1.600', '5', '8.000', '1.560', '0.012', ''], ['W2', 'H13', '1.000', '8', '8.000', '0.995', '0.008', ''], ['계', '', '', '', '', '', '0.020', '']]}
        return {'title': '배수구조물상세도 (2-1)', 'structure': 'U형수로(0.5 × 0.5)', 'tables': [a, b, u, rb], 'rebar_callouts': []}

    def test_every_material_table_is_kept_with_its_label_and_basis(self):
        r = dt.analyze_page(self.page())
        self.assertEqual([b['structure'] for b in r['blocks']], ['J형측구 상세 TYPE-A', 'J형측구 상세 TYPE-B', 'U형수로(0.5×0.5)'])
        self.assertEqual(r['blocks'][0]['basis'], '(1m당)')
        self.assertEqual(r['material'], r['blocks'][0]['material'])             # material 은 첫 표(표가 하나인 쪽과 같은 모양)

    def test_rebar_table_is_matched_only_to_the_material_table_with_the_same_bar_sizes(self):
        r = dt.analyze_page(self.page())
        self.assertEqual(r['rebar_block'], 2)
        self.assertEqual(r['findings'], [])                                    # TYPE-A/B 의 H13 0.002 를 U형수로 철근표(H13 0.008)와 비교해 오탐을 내면 안 된다
        kinds = [f['kind'] for f in dt.analyze_page(self.page(u_h16='0.020'))['findings']]
        self.assertEqual(kinds, ['재료표 철근량 != 철근표'])

    def test_rebar_table_is_not_compared_when_the_matching_table_is_ambiguous(self):
        p = self.page()
        p['tables'][0]['rows'][1] = ['철근', 'H16', 'ton', '0.002', '']
        p['tables'][0]['rows'].append(['', 'H13', 'ton', '0.001', ''])        # 첫 표도 H16·H13 구성 -> 짝이 둘이라 대조하지 않는다
        r = dt.analyze_page(p)
        self.assertIsNone(r['rebar_block'])
        self.assertEqual(r['findings'], [])

    def test_consensus_compares_each_table_separately(self):
        a, b = self.page('0.012'), self.page('0.013')
        c = dt.consensus(a, b)
        d = c['disagreements']
        self.assertEqual([(x['block'], x['규격']) for x in d], [(2, 'H16')])
        c2 = dt.consensus(a, {**self.page(), 'tables': self.page()['tables'][:2]})   # 두 번 읽은 표 개수가 다르면 모두 불확실
        self.assertTrue(all(x['2차'] is None for x in c2['disagreements']))
        self.assertGreaterEqual(len(c2['disagreements']), 6)

    def test_a_reordered_second_read_is_matched_by_table_title_not_by_position(self):
        # Codex 검토 지적: 표 순서가 바뀐 두 번째 읽기를 위치로만 비교하면 서로 다른 표끼리 비교해 가짜 '판독 불확실'이 나온다
        a, b = self.page(), self.page()
        b['tables'] = [b['tables'][1], b['tables'][0]] + b['tables'][2:]
        self.assertEqual(dt.consensus(a, b)['disagreements'], [])

    def test_a_single_table_is_paired_even_when_the_two_reads_word_its_title_differently(self):
        # 실측(2026-12-06 최종 실행): 집수정 상세도는 읽을 때마다 표 제목이 '집수정상세도 (9-2)' / '( 1.0 X 1.0 X 0.9)' 로 달랐고, 제목이 다르다고 짝짓지 않았더니 쪽 전체가 '판독 불확실'이 됐다
        def pg(label, qty):
            return {'title': 't', 'tables': [self.mat(label, [['콘크리트', '25-21-120', 'm3', qty, '']])]}
        self.assertEqual(dt.consensus(pg('집수정상세도 (9-2)', '1.00'), pg('( 1.0 X 1.0 X 0.9)', '1.00'))['disagreements'], [])
        d = dt.consensus(pg('집수정상세도 (9-2)', '1.00'), pg('( 1.0 X 1.0 X 0.9)', '1.10'))['disagreements']
        self.assertEqual([(x['규격'], x['1차'], x['2차']) for x in d], [('25-21-120', 1.0, 1.1)])      # 수량이 달라진 것은 여전히 불확실로 잡는다

    def test_multiple_tables_are_paired_by_content_when_the_titles_are_worded_differently(self):
        a, b = self.page(), self.page()
        for blk, new in zip(b['tables'][:3], ('TYPE-A 상세', 'TYPE-B 상세', 'U형수로 0.5x0.5')):
            blk['structure'] = new
        self.assertEqual(dt.consensus(a, b)['disagreements'], [])
        b['tables'][2]['rows'][1][3] = '0.013'                                           # U형수로 H16 만 다르게 읽음
        d = dt.consensus(a, b)['disagreements']
        self.assertEqual([(x['block'], x['규격']) for x in d], [(2, 'H16')])

    def test_a_reordered_second_read_without_any_titles_shows_up_as_uncertain(self):
        # 표 제목이 전부 비어 있으면 위치로 비교할 수밖에 없다. 순서가 바뀌었다면 값이 달라 '판독 불확실'로 보수적으로 표시된다(거짓으로 '확정'되지 않는다).
        a, b = self.page(), self.page()
        for t in a['tables'] + b['tables']:
            t['structure'] = ''
        b['tables'] = [b['tables'][1], b['tables'][0]] + b['tables'][2:]
        self.assertTrue(dt.consensus(a, b)['disagreements'])

    def test_a_reordered_second_read_with_only_some_titles_is_not_compared_table_to_table(self):
        a, b = self.page(), self.page()
        b['tables'][0]['structure'] = ''                                           # 한쪽 읽기에서만 제목이 비어 같은 표인지 알 수 없다
        b['tables'] = [b['tables'][1], b['tables'][0]] + b['tables'][2:]
        d = dt.consensus(a, b)['disagreements']
        self.assertTrue(d)                                                         # 항목 구성이 같은 표(TYPE-A/B)는 내용으로 구별할 수 없어 위치로 짝지으므로, 순서가 바뀌면 수량 차이가 '불확실'로 드러난다(조용히 일치로 처리하지 않는다)

    def test_an_item_only_the_second_read_found_is_reported(self):
        a, b = self.page(), self.page()
        b['tables'][0]['rows'].append(['철근', 'H16', 'ton', '0.009', ''])
        d = dt.consensus(a, b)['disagreements']
        self.assertEqual([(x['규격'], x['1차'], x['2차']) for x in d], [('H16', None, 0.009)])

    def test_total_tolerance_grows_with_the_number_of_rounded_rows(self):
        # Codex 검토 지적: kg 표에서 줄마다 반올림된 값을 더하면 오차가 줄 수만큼 쌓인다. 실제 합이 맞는 TOTAL 을 불일치로 보면 안 된다.
        rows, tot = [], 0.0
        for i in range(14):
            L, N = 1000 + 137 * i, 3
            w = L / 1000 * N * 1.56
            tot += w
            rows.append([str(i + 1), '16', str(L), str(N), '1.56', f'{round(w + 0.0049, 2):.2f}', ''])      # 모든 줄이 같은 방향으로 반올림된 극단 경우
        rows.append(['TOTAL', '', '', '', '', f'{round(tot, 2):.2f}', ''])
        t = {'name': '철근재료표', 'columns': ['기호', '직경(mm)', '길이(mm)', '수량(ea)', '단위중량(kg/m)', '총중량(kg)', '형상'], 'rows': rows}
        self.assertEqual(dt.check_rebar_table(t)['findings'], [])
        rows[-1][5] = f'{round(tot + 5, 2):.2f}'                                 # 5kg 차이는 반올림이 아니다
        self.assertIn('합계 중량 불일치', [f['kind'] for f in dt.check_rebar_table(t)['findings']])

    def test_product_spec_tables_are_not_material_tables(self):
        spec = {'name': '치수표', 'columns': ['호칭', '외경', '두께'], 'rows': [['300', '368', '30']]}
        r = dt.analyze_page({'title': '흄관 상세도', 'tables': [spec]})
        self.assertEqual(r['blocks'], [])
        self.assertEqual(r['other_tables'], ['치수표'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
