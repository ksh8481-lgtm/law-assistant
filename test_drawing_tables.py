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


if __name__ == '__main__':
    unittest.main(verbosity=2)
