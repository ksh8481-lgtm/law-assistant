"""내역서·물량산출서 코드 대조(estimate_check.py) 시험. `python test_estimate_check.py`. 네트워크·키·openpyxl 불필요(xlsx 는 시험 안에서 직접 만든다)."""
import os
import tempfile
import unittest
import zipfile
from xml.sax.saxutils import escape

import estimate_check as ec


def col_letter(i):
    s = ''
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def make_xlsx(path, sheets):
    """sheets = {시트이름: [[셀,...], ...]}  문자열은 inlineStr, 숫자는 숫자 칸, None 은 빈 칸."""
    names = list(sheets)
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('[Content_Types].xml', '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr('xl/workbook.xml',
                   '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + ''.join(f'<sheet name="{escape(n)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(names))
                   + '</sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels',
                   '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + ''.join(f'<Relationship Id="rId{i + 1}" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(names)))
                   + '</Relationships>')
        for i, n in enumerate(names):
            rows_xml = []
            for r, row in enumerate(sheets[n], 1):
                cells = []
                for c, v in enumerate(row, 1):
                    if v is None:
                        continue
                    ref = f'{col_letter(c)}{r}'
                    if isinstance(v, str):
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>')
                    else:
                        cells.append(f'<c r="{ref}"><v>{v}</v></c>')
                rows_xml.append(f'<row r="{r}">{"".join(cells)}</row>')
            z.writestr(f'xl/worksheets/sheet{i + 1}.xml',
                       '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                       + ''.join(rows_xml) + '</sheetData></worksheet>')


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        for f in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, f))
        os.rmdir(self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)


SIMPLE_HEAD = ['품명', '규격', '단위', '수량', '단가', '금액']


class ParsingTests(Base):
    def test_single_header_row_table_is_parsed_and_clean_estimate_has_no_findings(self):
        p = self.path('a.xlsx')
        make_xlsx(p, {'내역서': [['공사명: 테스트 수로 공사'], [], SIMPLE_HEAD,
                                ['터파기', '보통토사', 'm3', 120.5, 3200, 385600],
                                ['콘크리트타설', '25-24-120', 'm3', 30, 98000, 2940000],
                                ['합계', None, None, None, None, 3325600]]})
        tabs, skipped = ec.load_tables(p)
        self.assertEqual(len(tabs), 1)
        names = [r['name'] for r in tabs[0]['rows']]
        self.assertEqual(names, ['터파기', '콘크리트타설', '합계'])
        self.assertTrue(tabs[0]['rows'][-1]['is_total'])
        self.assertEqual(ec.check_estimate(tabs), [])

    def test_two_row_header_with_material_labor_expense_groups(self):
        p = self.path('b.xlsx')
        make_xlsx(p, {'내역': [
            ['품명', '규격', '단위', '수량', '재료비', None, '노무비', None, '경비', None, '합계', None],
            [None, None, None, None, '단가', '금액', '단가', '금액', '단가', '금액', '단가', '금액'],
            ['블록쌓기', '찰쌓기', 'm2', 10, 5000, 50000, 3000, 30000, 100, 1000, 8100, 81000],
            ['잡석깔기', 't=20', 'm3', 4, 20000, 80000, 10000, 40000, 0, 0, 30000, 120000],
        ]})
        tabs, _ = ec.load_tables(p)
        self.assertEqual(len(tabs), 1)
        cols = tabs[0]['columns']
        self.assertEqual(set(cols['price']), {'재료비', '노무비', '경비', '합계'})
        self.assertEqual(set(cols['amount']), {'재료비', '노무비', '경비', '합계'})
        self.assertEqual(ec.check_estimate(tabs), [])

    def test_sheet_without_header_is_skipped_with_a_note(self):
        p = self.path('c.xlsx')
        rows = [['메모']] + [[f'줄{i}', i] for i in range(8)]
        make_xlsx(p, {'표지': rows, '내역': [SIMPLE_HEAD, ['A', None, 'EA', 1, 10, 10], ['B', None, 'EA', 2, 10, 20]]})
        tabs, skipped = ec.load_tables(p)
        self.assertEqual([t['sheet'] for t in tabs], ['내역'])
        self.assertTrue(any('표지' in s for s in skipped))

    def test_numbers_with_commas_parentheses_and_dashes(self):
        self.assertEqual(ec.to_number('1,234.5'), 1234.5)
        self.assertEqual(ec.to_number('(500)'), -500.0)
        self.assertIsNone(ec.to_number('-'))
        self.assertIsNone(ec.to_number('abc'))
        self.assertEqual(ec.to_number(7), 7.0)


class EstimateCheckTests(Base):
    def tables(self, rows):
        p = self.path('x.xlsx')
        make_xlsx(p, {'내역서': [SIMPLE_HEAD] + rows})
        return ec.load_tables(p)[0]

    def test_amount_that_does_not_match_quantity_times_price_is_flagged(self):
        f = ec.check_estimate(self.tables([['철근가공', 'D13', 'ton', 2, 1000000, 1900000], ['거푸집', None, 'm2', 5, 10000, 50000]]))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]['kind'], '금액 불일치')
        self.assertEqual(f[0]['row'], 2)
        self.assertIn('2,000,000', f[0]['detail'])
        self.assertIn('1,900,000', f[0]['detail'])

    def test_one_won_rounding_difference_is_not_flagged(self):
        f = ec.check_estimate(self.tables([['A', None, 'EA', 3, 333.33, 999], ['B', None, 'EA', 1, 100, 100]]))      # 3 x 333.33 = 999.99, 절사 999
        self.assertEqual(f, [])

    def test_zero_quantity_with_amount_and_negative_quantity(self):
        f = ec.check_estimate(self.tables([['A', None, 'EA', 0, 1000, 5000], ['B', None, 'EA', -2, 100, -200], ['C', None, 'EA', 1, 10, 10]]))
        kinds = sorted(x['kind'] for x in f)
        self.assertIn('수량 없음', kinds)
        self.assertIn('음수 수량', kinds)

    def test_same_item_with_different_unit_prices_is_flagged(self):
        f = ec.check_estimate(self.tables([['레미콘', '25-24-120', 'm3', 10, 90000, 900000], ['레미콘', '25-24-120', 'm3', 5, 95000, 475000], ['기타', None, 'EA', 1, 1, 1]]))
        self.assertEqual([x['kind'] for x in f], ['같은 품목 단가 다름'])
        self.assertIn('90,000', f[0]['detail'])

    def test_component_sum_mismatch(self):
        p = self.path('y.xlsx')
        make_xlsx(p, {'s': [
            ['품명', '규격', '단위', '수량', '재료비', None, '노무비', None, '합계', None],
            [None, None, None, None, '단가', '금액', '단가', '금액', '단가', '금액'],
            ['가', None, 'EA', 1, 100, 100, 50, 50, 150, 160],
            ['나', None, 'EA', 1, 10, 10, 10, 10, 20, 20]]})
        f = ec.check_estimate(ec.load_tables(p)[0])
        self.assertTrue(any(x['kind'] == '합계 불일치' and x['name'] == '가' for x in f))
        self.assertFalse(any(x['name'] == '나' for x in f))


class CompareTests(Base):
    def tab(self, name, rows):
        p = self.path(name)
        make_xlsx(p, {'s': [SIMPLE_HEAD] + rows})
        return ec.load_tables(p)[0]

    def test_equal_diff_unit_similar_and_only_sides(self):
        est = self.tab('e.xlsx', [
            ['터파기', '보통토사', 'm³', 100, 1000, 100000],          # 산출서와 같음(m³ == ㎥ 표기 정규화)
            ['콘크리트', '25-24-120', 'm3', 50, 1000, 50000],          # 수량 차이
            ['거푸집', '합판', 'm2', 80, 1000, 80000],                 # 단위만 다름
            ['철근가공및조립(이형철근)', 'D13', 'ton', 3, 1000, 3000],   # 이름이 비슷(오타 차이)
            ['방수', None, 'm2', 7, 1000, 7000],                       # 내역서에만
            ['합계', None, None, None, None, 240000],
        ])
        qty = self.tab('q.xlsx', [
            ['터파기', '보통토사', '㎥', 100, None, None],
            ['콘크리트', '25-24-120', 'm3', 48, None, None],
            ['거푸집', '합판', '㎡', 80, None, None],
            ['철근가공및조림(이형철근)', 'D13', 'ton', 3, None, None],       # 오타(조립 -> 조림)
            ['되메우기', None, 'm3', 20, None, None],                 # 산출서에만
        ])
        c = ec.compare_quantities(est, qty)
        self.assertEqual([p['name'] for p in c['equal']], ['터파기', '거푸집'])            # 거푸집은 ㎡ 와 m2 가 같은 단위로 정규화돼 일치
        self.assertEqual([p['name'] for p in c['diff']], ['콘크리트'])
        self.assertAlmostEqual(c['diff'][0]['diff'], 2.0)
        self.assertEqual([p['name'] for p in c['similar']], ['철근가공및조립(이형철근)'])
        self.assertGreaterEqual(c['similar'][0]['similarity'], ec.FUZZY_MIN)
        self.assertEqual([x['name'] for x in c['only_estimate']], ['방수'])
        self.assertEqual([x['name'] for x in c['only_quantity']], ['되메우기'])

    def test_unit_difference_with_same_name_and_spec(self):
        est = self.tab('e2.xlsx', [['블록', 'A', 'm2', 10, 1, 10], ['다른', None, 'EA', 1, 1, 1]])
        qty = self.tab('q2.xlsx', [['블록', 'A', '개', 10, None, None], ['다른', None, 'EA', 1, None, None]])
        c = ec.compare_quantities(est, qty)
        self.assertEqual([p['name'] for p in c['unit_diff']], ['블록'])
        self.assertEqual(len(c['equal']), 1)

    def test_total_rows_are_not_counted_and_multiple_lines_are_summed(self):
        est = self.tab('e3.xlsx', [['터파기', None, 'm3', 30, 1, 30], ['되메우기', None, 'm3', 5, 1, 5]])
        qty = self.tab('q3.xlsx', [['터파기', None, 'm3', 10, None, None], ['터파기', None, 'm3', 20, None, None], ['소계', None, None, 30, None, None],
                                   ['되메우기', None, 'm3', 5, None, None]])
        c = ec.compare_quantities(est, qty)
        self.assertEqual(len(c['equal']), 2)
        self.assertEqual(c['equal'][0]['lines_qty'], 2)
        self.assertEqual(c['only_quantity'], [])

    def test_rounding_tolerance_for_quantities(self):
        est = self.tab('e4.xlsx', [['A', None, 'm3', 10.004, 1, 1], ['B', None, 'm3', 1000, 1, 1]])
        qty = self.tab('q4.xlsx', [['A', None, 'm3', 10.0, None, None], ['B', None, 'm3', 1000.5, None, None]])
        c = ec.compare_quantities(est, qty)
        self.assertEqual(len(c['equal']), 2)

    def test_text_normalization(self):
        self.assertEqual(ec.norm_text('콘크리트 (25-24-120)'), ec.norm_text('콘크리트25-24-120'))
        self.assertEqual(ec.norm_text('㎥'), ec.norm_text('m³'))
        self.assertEqual(ec.norm_text('㎡'), 'm2')


class AnalyzeTests(Base):
    def test_full_report_and_notes(self):
        e, q = self.path('est.xlsx'), self.path('qty.xlsx')
        make_xlsx(e, {'내역서': [SIMPLE_HEAD, ['터파기', None, 'm3', 10, 100, 1000], ['되메우기', None, 'm3', 4, 100, 399]]})
        make_xlsx(q, {'산출': [SIMPLE_HEAD, ['터파기', None, 'm3', 12, None, None], ['되메우기', None, 'm3', 4, None, None]]})
        r = ec.analyze([{'path': e, 'name': 'est.xlsx'}], [{'path': q, 'name': 'qty.xlsx'}])
        md = r['markdown']
        self.assertIn('프로그램이 직접 계산', md)
        self.assertIn('① 내역서 검산', md)
        self.assertIn('② 물량산출서 ↔ 내역서 수량 대조', md)
        self.assertIn('수량 차이 1개', md)
        self.assertIn('-2 (-16.7%)', md)                       # 내역서 10 - 산출서 12 = -2 (큰 쪽 기준 -16.7%)
        self.assertEqual(r['compare']['diff'][0]['name'], '터파기')

    def test_xls_and_broken_files_are_noted_not_fatal(self):
        bad = self.path('bad.xlsx')
        with open(bad, 'wb') as f:
            f.write(b'not a zip')
        r = ec.analyze([{'path': self.path('old.xls'), 'name': 'old.xls'}, {'path': bad, 'name': 'bad.xlsx'}], [])
        self.assertTrue(any('.xls' in n for n in r['notes']))
        self.assertTrue(any('bad.xlsx' in n for n in r['notes']))
        self.assertIn('old.xls', r['markdown'])

    def test_no_tables_gives_a_helpful_note(self):
        p = self.path('empty.xlsx')
        make_xlsx(p, {'s': [['아무 표 아님'], ['가', 1], ['나', 2]]})
        r = ec.analyze([{'path': p, 'name': 'empty.xlsx'}], [])
        self.assertIn('머리글이 있는 표를 찾지 못했습니다', r['markdown'])

    def test_long_lists_are_capped(self):
        e, q = self.path('e.xlsx'), self.path('q.xlsx')
        rows_e = [[f'품목{i}', None, 'EA', i + 1, 1, i + 1] for i in range(60)]
        rows_q = [[f'품목{i}', None, 'EA', i + 100, None, None] for i in range(60)]
        make_xlsx(e, {'s': [SIMPLE_HEAD] + rows_e})
        make_xlsx(q, {'s': [SIMPLE_HEAD] + rows_q})
        md = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q, 'name': 'q.xlsx'}])['markdown']
        self.assertIn('수량 차이 60개', md)
        self.assertIn('앞의 40개만 표시', md)
        self.assertLess(len(md), 20000)                       # 프롬프트에 넣어도 부담이 크지 않다

    def test_pipe_characters_in_names_do_not_break_the_table(self):
        e, q = self.path('e5.xlsx'), self.path('q5.xlsx')
        make_xlsx(e, {'s': [SIMPLE_HEAD, ['A|B', None, 'EA', 1, 1, 1], ['C', None, 'EA', 1, 1, 1]]})
        make_xlsx(q, {'s': [SIMPLE_HEAD, ['A|B', None, 'EA', 5, None, None], ['C', None, 'EA', 1, None, None]]})
        md = ec.analyze([{'path': e, 'name': 'e5.xlsx'}], [{'path': q, 'name': 'q5.xlsx'}])['markdown']
        self.assertIn('A/B', md)


class CodexReviewFixesTests(Base):
    """2026-12-02 Codex 검토 지적 중 코드로 재현해 확인한 항목(비정상 숫자, 압축 폭탄, 거짓 안심, 1줄 표, 분리 머리글, 단위 다른 유사 짝, 표시 이름, 줄 수 제한)."""

    def test_nan_and_inf_are_not_numbers_and_never_crash_the_check(self):
        self.assertIsNone(ec.to_number('nan'))
        self.assertIsNone(ec.to_number('inf'))
        self.assertIsNone(ec.to_number(float('nan')))
        self.assertEqual(ec.fmt(float('nan')), '-')
        self.assertEqual(ec.fmt(float('inf')), '-')
        p = self.path('n.xlsx')
        make_xlsx(p, {'s': [SIMPLE_HEAD, ['A', None, 'EA', 'nan', 1, 1], ['B', None, 'EA', 2, 'inf', 5], ['C', None, 'EA', 1, 10, 10]]})
        r = ec.analyze([{'path': p, 'name': 'n.xlsx'}], [])           # 예외 없이 끝나야 한다
        self.assertIn('내역서 검산', r['markdown'])

    def test_analyze_survives_an_unexpected_error_inside_a_step(self):
        p = self.path('x.xlsx')
        make_xlsx(p, {'s': [SIMPLE_HEAD, ['A', None, 'EA', 1, 1, 1], ['B', None, 'EA', 1, 1, 1]]})
        orig = ec.estimate_coverage
        ec.estimate_coverage = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            r = ec.analyze([{'path': p, 'name': 'x.xlsx'}], [])
        finally:
            ec.estimate_coverage = orig
        self.assertTrue(any('계산 중 오류' in n for n in r['notes']))
        self.assertTrue(r['markdown'])

    def test_decompression_bomb_is_refused(self):
        p = self.path('bomb.xlsx')
        make_xlsx(p, {'s': [SIMPLE_HEAD, ['A', None, 'EA', 1, 1, 1]]})
        with zipfile.ZipFile(p) as z0:
            members = {n: z0.read(n) for n in z0.namelist()}
        with zipfile.ZipFile(p, 'w', zipfile.ZIP_DEFLATED) as z:
            for n, b in members.items():
                if n == 'xl/worksheets/sheet1.xml':
                    b = b.replace(b'</sheetData>', b'<row r="9"><c r="A9" t="inlineStr"><is><t>' + b'x' * (3 * 1024 * 1024) + b'</t></is></c></row></sheetData>')
                z.writestr(n, b)
        self.assertLess(os.path.getsize(p), 100 * 1024)               # 작은 파일이 크게 풀린다
        old = ec.pd.MAX_XML_BYTES
        ec.pd.MAX_XML_BYTES = 1 * 1024 * 1024                         # 시험에서는 한도를 낮춰 빠르게
        try:
            r = ec.analyze([{'path': p, 'name': 'bomb.xlsx'}], [])
            self.assertTrue(any('너무 커서' in n for n in r['notes']), r['notes'])
            import doc_extract
            self.assertEqual(doc_extract.extract_text_from_file(p).strip(), '')     # 서류 읽기 경로도 같은 한도(조용히 빈 글, 서버는 죽지 않는다)
        finally:
            ec.pd.MAX_XML_BYTES = old

    def test_unrecognized_price_columns_are_not_reported_as_all_clear(self):
        p = self.path('h.xlsx')
        make_xlsx(p, {'s': [['품명', '규격', '단위', '수량', '합산', '총액'], ['A', None, 'EA', 2, 1000, 5000], ['B', None, 'EA', 1, 10, 10]]})
        md = ec.analyze([{'path': p, 'name': 'h.xlsx'}], [])['markdown']
        self.assertIn('금액 검산을 하지 못했습니다', md)
        self.assertNotIn('어긋난 줄은 없습니다', md)

    def test_coverage_is_shown_when_checks_ran(self):
        p = self.path('ok.xlsx')
        make_xlsx(p, {'s': [SIMPLE_HEAD, ['A', None, 'EA', 2, 10, 20], ['B', None, 'EA', 1, 10, 10], ['C', None, 'EA', 1, None, None]]})
        md = ec.analyze([{'path': p, 'name': 'ok.xlsx'}], [])['markdown']
        self.assertIn('금액(수량×단가) 검산 2줄', md)
        self.assertIn('전체 3줄', md)
        self.assertIn('어긋난 줄은 없습니다', md)

    def test_single_data_row_table_is_still_checked(self):
        p = self.path('one.xlsx')
        make_xlsx(p, {'s': [SIMPLE_HEAD, ['철근', None, 'ton', 2, 1000000, 1900000]]})
        tabs, _ = ec.load_tables(p)
        self.assertEqual(len(tabs), 1)
        self.assertEqual([x['kind'] for x in ec.check_estimate(tabs)], ['금액 불일치'])

    def test_header_split_over_two_rows_is_found(self):
        p = self.path('split.xlsx')
        make_xlsx(p, {'s': [['품명', '규격', '단위', None, '단가', '금액'], [None, None, None, '수량', None, None],
                            ['A', None, 'EA', 2, 10, 20], ['B', None, 'EA', 3, 10, 35]]})
        tabs, _ = ec.load_tables(p)
        self.assertEqual(len(tabs), 1)
        self.assertEqual([r['name'] for r in tabs[0]['rows']], ['A', 'B'])
        self.assertEqual(tabs[0]['rows'][1]['qty'], 3.0)
        self.assertEqual([x['name'] for x in ec.check_estimate(tabs)], ['B'])        # 3 x 10 = 30, 기재 35

    def test_similar_names_with_different_units_are_not_paired(self):
        e, q = self.path('e.xlsx'), self.path('q.xlsx')
        make_xlsx(e, {'s': [SIMPLE_HEAD, ['철근가공및조립(이형철근)', 'D13', 'm', 3, 1, 3], ['X', None, 'EA', 1, 1, 1]]})
        make_xlsx(q, {'s': [SIMPLE_HEAD, ['철근가공및조림(이형철근)', 'D13', 'm2', 3, None, None], ['X', None, 'EA', 1, None, None]]})
        c = ec.compare_quantities(ec.load_tables(e)[0], ec.load_tables(q)[0])
        self.assertEqual(c['similar'], [])
        self.assertEqual(len(c['only_estimate']), 1)                                  # 단위 차이는 숨기지 않고 양쪽 단독으로 보인다
        self.assertEqual(len(c['only_quantity']), 1)

    def test_similar_pairing_does_not_depend_on_row_order(self):
        def run(order):
            e, q = self.path(f'e{order}.xlsx'), self.path(f'q{order}.xlsx')
            names_e = ['콘크리트타설작업(레미콘)', '콘크리트타설작업(레미콘A)']
            names_q = ['콘크리트타설작업(레미콘)오', '콘크리트타설작업(레미콘A)오']
            if order:
                names_e.reverse()
            make_xlsx(e, {'s': [SIMPLE_HEAD] + [[n, None, 'm3', 1, 1, 1] for n in names_e]})
            make_xlsx(q, {'s': [SIMPLE_HEAD] + [[n, None, 'm3', 1, None, None] for n in names_q]})
            c = ec.compare_quantities(ec.load_tables(e)[0], ec.load_tables(q)[0])
            return sorted((p['name'], p['name_qty']) for p in c['similar'])
        self.assertEqual(run(0), run(1))
        self.assertEqual(len(run(0)), 2)

    def test_similar_table_shows_both_names(self):
        e, q = self.path('e2.xlsx'), self.path('q2.xlsx')
        make_xlsx(e, {'s': [SIMPLE_HEAD, ['철근가공및조립(이형철근)', 'D13', 'ton', 3, 1, 3], ['X', None, 'EA', 1, 1, 1]]})
        make_xlsx(q, {'s': [SIMPLE_HEAD, ['철근가공및조림(이형철근)', 'D13', 'ton', 3, None, None], ['X', None, 'EA', 1, None, None]]})
        md = ec.analyze([{'path': e, 'name': 'e2.xlsx'}], [{'path': q, 'name': 'q2.xlsx'}])['markdown']
        self.assertIn('철근가공및조립(이형철근)', md)
        self.assertIn('철근가공및조림(이형철근)', md)                                  # 산출서 쪽 실제 이름도 보인다
        self.assertNotIn('(유사 항목)', md)

    def test_too_many_unmatched_items_skip_fuzzy_matching_and_say_so(self):
        e, q = self.path('e3.xlsx'), self.path('q3.xlsx')
        make_xlsx(e, {'s': [SIMPLE_HEAD] + [[f'항목E{i}', None, 'EA', 1, 1, 1] for i in range(30)]})
        make_xlsx(q, {'s': [SIMPLE_HEAD] + [[f'항목Q{i}', None, 'EA', 1, None, None] for i in range(30)]})
        old = ec.FUZZY_MAX_PAIRS
        ec.FUZZY_MAX_PAIRS = 100
        try:
            r = ec.analyze([{'path': e, 'name': 'e3.xlsx'}], [{'path': q, 'name': 'q3.xlsx'}])
        finally:
            ec.FUZZY_MAX_PAIRS = old
        self.assertTrue(r['compare']['fuzzy_skipped'])
        self.assertIn('건너뛰었습니다', r['markdown'])

    def test_row_limit_truncation_is_reported(self):
        p = self.path('long.xlsx')
        make_xlsx(p, {'s': [SIMPLE_HEAD] + [[f'품목{i}', None, 'EA', 1, 1, 1] for i in range(10)]})
        old = ec.MAX_ROWS_PER_SHEET
        ec.MAX_ROWS_PER_SHEET = 5
        try:
            r = ec.analyze([{'path': p, 'name': 'long.xlsx'}], [])
        finally:
            ec.MAX_ROWS_PER_SHEET = old
        self.assertIn('앞부분만 읽었습니다', r['markdown'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
