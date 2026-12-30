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
                    if isinstance(v, tuple):                                       # ('e', '#REF!') = 엑셀 수식 오류 칸
                        cells.append(f'<c r="{ref}" t="e"><v>{escape(v[1])}</v></c>')
                    elif isinstance(v, str):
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


TWO_ROW_HEAD = [
    ['품명', '규격', '수량', '단위', '합계', None, '재료비', None, '노무비', None, '경비', None],
    [None, None, None, None, '단가', '금액', '단가', '금액', '단가', '금액', '단가', '금액'],
]


class RealBillStructureTests(Base):
    """실제 내역서(2026-12-05 금천지구 조정내역서)에서 확인한 구조: 공종 제목 줄, % 요율 줄, 식 단위 줄, 단가 없는 집계 줄, 목록 시트.
    처음 버전은 이 구조 때문에 실제 파일에서 339건을 지적했고 대부분 오탐이었다. 같은 구조를 합성 파일로 고정한다."""

    def bill(self, rows, sheet='내역서'):
        p = self.path('bill.xlsx')
        make_xlsx(p, {sheet: TWO_ROW_HEAD + rows})
        return p

    def test_heading_and_subtotal_rows_are_not_items(self):
        p = self.bill([
            ['*. 순 공 사 비', None, 0, None, 0, 917944, 0, 310414, 0, 467851, 0, 139679],       # 공종 제목: 단위·수량 없음, 합계 금액만
            ['가.토 공', None, 0, None, 0, 235440, 0, 68942, 0, 111706, 0, 54791],
            ['토 사 깍 기', '소규모,굴삭기 1.0M3', 100, '㎥', 1000, 100000, 400, 40000, 500, 50000, 100, 10000],
            ['흙 쌓 기', '노반다짐', 30, '㎥', 2000, 60000, 800, 24000, 1000, 30000, 200, 6000],
        ])
        tabs, _ = ec.load_tables(p)
        heads = [r['name'] for r in tabs[0]['rows'] if r.get('is_heading')]
        self.assertEqual(heads, ['*. 순 공 사 비', '가.토 공'])
        self.assertEqual(ec.check_estimate(tabs), [])                           # 예전에는 제목 줄마다 5건씩 지적
        self.assertEqual(ec.estimate_coverage(tabs)['rows'], 2)                 # 제목 줄은 품목 수에 세지 않는다

    def test_heading_rows_do_not_enter_the_quantity_comparison(self):
        e = self.bill([['가.토 공', None, 0, None, 0, 500, 0, 100, 0, 200, 0, 200], ['토 사 깍 기', 'A', 100, '㎥', 10, 1000, 4, 400, 4, 400, 2, 200],
                       ['흙 쌓 기', 'B', 5, '㎥', 10, 50, 4, 20, 4, 20, 2, 10]])
        q = self.path('q.xlsx')
        make_xlsx(q, {'산출': [SIMPLE_HEAD, ['토 사 깍 기', 'A', '㎥', 100, None, None], ['흙 쌓 기', 'B', '㎥', 5, None, None]]})
        c = ec.compare_quantities(ec.load_tables(e)[0], ec.load_tables(q)[0])
        self.assertEqual(len(c['equal']), 2)
        self.assertEqual(c['only_estimate'], [])                                # '가.토 공' 이 "내역서에만 있는 항목"으로 나오지 않는다

    def test_rate_rows_use_percent_not_multiplication(self):
        p = self.bill([
            ['부가가치세', '재료비의', 10, '%', 64500000, 6450000, 0, 0, 0, 0, 64500000, 6450000],      # 10% x 64,500,000 = 6,450,000
            ['조달수수료', '재료비의', 0.54, '%', 550844686, 2974561, 550844686, 2974561, 0, 0, 0, 0],   # 0.54% x 550,844,686 = 2,974,561.2
            ['콘크리트', '25-24-120', 10, '㎥', 100, 1000, 100, 1000, 0, 0, 0, 0],
        ])
        self.assertEqual(ec.check_estimate(ec.load_tables(p)[0]), [])
        wrong = self.bill([['부가가치세', '재료비의', 10, '%', 64500000, 7000000, 0, 0, 0, 0, 64500000, 7000000], ['콘크리트', None, 10, '㎥', 100, 1000, 100, 1000, 0, 0, 0, 0]])
        f = ec.check_estimate(ec.load_tables(wrong)[0])
        self.assertTrue(f and all(x['kind'] == '금액 불일치' for x in f))        # 요율 줄도 진짜 틀리면 잡는다
        self.assertIn('요율', f[0]['detail'])

    def test_lump_sum_and_rate_rows_with_the_same_name_may_have_different_amounts(self):
        p = self.bill([['다. 조 정 액', None, 1, '식', 753, 753, 753, 753, 0, 0, 0, 0], ['다. 조 정 액', None, 1, '식', 8739, 8739, 8739, 8739, 0, 0, 0, 0],
                       ['유 로 폼', '간 단', 10, '㎡', 36130, 361300, 20000, 200000, 16130, 161300, 0, 0]])
        self.assertEqual([x['kind'] for x in ec.check_estimate(ec.load_tables(p)[0])], [])

    def test_same_item_price_difference_is_still_reported_with_spacing_differences(self):
        p = self.bill([['유 로 폼', '간 단', 1, '㎡', 36130, 36130, 20000, 20000, 16130, 16130, 0, 0], ['유 로 폼', '간단', 66, '㎡', 46473, 3067218, 30000, 1980000, 16473, 1087218, 0, 0]])
        f = ec.check_estimate(ec.load_tables(p)[0])
        self.assertEqual([x['kind'] for x in f], ['같은 품목 단가 다름'])          # '간 단' 과 '간단' 은 같은 규격으로 본다

    def test_summary_rows_without_unit_prices_are_not_checked(self):
        p = self.bill([['7. 간 접 노 무 비', None, 1, '식', 0, 90295257, 0, 0, 0, 0, 0, 0], ['8. 산 재 보 험 료', None, 1, '식', 0, 19870009, 0, 0, 0, 0, 0, 0],
                       ['콘크리트', None, 10, '㎥', 100, 1000, 100, 1000, 0, 0, 0, 0]], sheet='총공사비집계표')
        r = ec.analyze([{'path': p, 'name': 'bill.xlsx'}], [])
        self.assertEqual(r['estimate_findings'], [])                             # 예전에는 이런 줄마다 2건씩(48건) 지적
        self.assertIn('검산 1줄', r['markdown'])                                  # 검산한 줄 수를 알린다
        self.assertIn('단가 칸이 비어 있', r['markdown'])

    def test_index_sheets_named_list_are_ignored(self):
        p = self.bill([['오거', None, None, '대', 0, 22653, 0, 0, 0, 22653, 0, 0], ['굴삭기', None, None, '대', 0, 1000, 0, 0, 0, 1000, 0, 0]], sheet='건설기계 목록')
        self.assertEqual(ec.load_tables(p)[0], [])



class SahangFormatTests(Base):
    """2026-12-07 사항지구 실제 파일에서 나온 서식 차이(제목 줄이 머리글에 섞임, 내역서 항목 번호)."""

    def test_a_title_row_above_the_header_does_not_hide_the_name_column(self):
        p = self.path('q.xlsx')
        make_xlsx(p, {'내역서 적용수량': [['수량집계표'], ['공 종', '규 격', '단 위', '수 량', '비 고'],
                                      ['무근콘크리트깨기', 't=30cm이상', 'm³', 6.66, None]]})
        tabs, skipped = ec.load_tables(p)
        self.assertEqual(skipped, [])
        self.assertEqual([r['name'] for r in tabs[0]['rows']], ['무근콘크리트깨기'])
        self.assertEqual(tabs[0]['rows'][0]['qty'], 6.66)

    def test_a_title_row_with_several_text_cells_is_still_a_title(self):
        p = self.path('t2.xlsx')
        make_xlsx(p, {'s': [['수량집계표', None, None, None, '(단위: 원)'], ['공 종', '규 격', '단 위', '수 량', '비 고'],
                            ['철근', 'D13', 'ton', 2, None]]})
        tabs, skipped = ec.load_tables(p)
        self.assertEqual(skipped, [])
        self.assertEqual(tabs[0]['rows'][0]['name'], '철근')
        self.assertTrue(ec._is_title_row({1: '합계수량표'}))                       # '합계'로 시작하는 제목도 묶음 머리글이 아니다
        self.assertFalse(ec._is_title_row({5: '재 료 비'}))                       # 띄어 쓴 묶음 머리글은 제목이 아니다
        self.assertFalse(ec._is_title_row({1: '품 명', 2: '규 격'}))

    def test_a_group_header_row_above_the_header_is_still_merged(self):
        p = self.path('g.xlsx')
        make_xlsx(p, {'s': [[None, None, None, None, '재료비', None], ['품명', '규격', '단위', '수량', '단가', '금액'],
                            ['철근', 'D13', 'ton', 2, 100, 200]]})
        tabs, _ = ec.load_tables(p)
        self.assertEqual(tabs[0]['columns']['price'].get('재료비'), 5)           # 위 줄의 '재료비'가 아래 '단가'와 합쳐졌다
        self.assertEqual(tabs[0]['columns']['amount'].get('재료비'), 6)

    def test_leading_item_numbers_are_ignored_when_pairing(self):
        self.assertEqual(ec.strip_numbering('a. 낙석방지책철거'), '낙석방지책철거')
        self.assertEqual(ec.strip_numbering('c-2 임목폐기물 적재 및 운반'), '임목폐기물 적재 및 운반')
        self.assertEqual(ec.strip_numbering('1) 산재보험료'), '산재보험료')
        self.assertEqual(ec.strip_numbering('1.5m 보호망'), '1.5m 보호망')        # 소수로 시작하는 이름은 번호가 아니다
        self.assertEqual(ec.strip_numbering('H형강'), 'H형강')
        for keep in ('P.C관', 'P.V.C관', 'A-1 옹벽', 'L-2 측구', 'H-100 형강', 'D-13 철근', 'H-1.5m 울타리', 'a.토사', '좌) 측구', '신)관로'):
            self.assertEqual(ec.strip_numbering(keep), keep)                      # 대문자 코드·공백 없는 글자는 이름의 일부(agy 검토)
        self.assertEqual(ec.strip_numbering('a.'), 'a.')                          # 번호만 있으면 그대로 둔다
        est = [{'sheet': 's', 'rows': [{'row': 1, 'name': 'b. 낙석방지책철거', 'spec': '', 'unit': 'm', 'qty': 36.0, 'price': {}, 'amount': {}, 'is_total': False}]}]
        qty = [{'sheet': 'q', 'rows': [{'row': 1, 'name': '낙석방지책철거', 'spec': '', 'unit': 'm', 'qty': 72.12, 'price': {}, 'amount': {}, 'is_total': False}]}]
        r = ec.compare_quantities(est, qty)
        self.assertEqual(len(r['diff']), 1)
        self.assertEqual(r['only_estimate'], [])

    def test_numbers_do_not_merge_same_named_lines_and_ambiguous_pairs_stay_unpaired(self):
        def row(n, name, qty):
            return {'row': n, 'name': name, 'spec': '', 'unit': 'm3', 'qty': qty, 'price': {}, 'amount': {}, 'is_total': False}
        est = [{'sheet': 's', 'rows': [row(1, 'a. 토사', 10.0), row(2, 'b. 토사', 20.0)]}]
        qty = [{'sheet': 'q', 'rows': [row(1, '토사', 30.0)]}]
        r = ec.compare_quantities(est, qty)
        self.assertEqual(r['equal'] + r['diff'], [])                              # 번호만 다른 두 줄을 합쳐 30으로 '일치'시키지 않는다
        self.assertEqual(len(r['only_estimate']), 2)
        self.assertEqual(len(r['only_quantity']), 1)
        # 번호 없는 같은 이름이 있으면 그것이 먼저 짝지어진다
        est2 = [{'sheet': 's', 'rows': [row(1, '토사', 30.0)]}]
        r2 = ec.compare_quantities(est2, qty)
        self.assertEqual(len(r2['equal']), 1)


class DuplicateAndAppliedSheetTests(Base):
    """2026-12-08 사항지구: 같은 파일의 .xlsx/.xlsm 두 벌과 '내역서 적용수량' 총괄 시트 때문에 수량이 2~4배로 합산돼 가짜 차이가 나왔다."""

    def _est(self):
        e = self.path('e.xlsx')
        make_xlsx(e, {'내역서': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 85, 100, 8500], ['벤치플륨관', None, '본', 39, 10, 390]]})
        return e

    def test_same_content_copies_are_read_once_and_announced(self):
        e = self._est()
        a, b = self.path('03.xlsm'), self.path('03.xlsx')
        data = {'집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 85, None, None], ['벤치플륨관', None, '본', 39, None, None]]}
        make_xlsx(a, data)
        make_xlsx(b, data)
        r = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': a, 'name': '03.xlsm'}, {'path': b, 'name': '03.xlsx'}])
        self.assertEqual(len(r['compare']['equal']), 2)                    # 85 + 85 = 170 으로 합산돼 '차이'가 되지 않는다
        self.assertEqual(r['compare']['diff'], [])
        self.assertEqual(r['quantity_tables'], 1)
        self.assertTrue(any('03.xlsx' in n and '내용이 완전히 같아 한 번만' in n for n in r['notes']))

    def test_copies_with_different_values_are_both_kept(self):
        e = self._est()
        a, b = self.path('a.xlsx'), self.path('b.xlsx')
        make_xlsx(a, {'집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 40, None, None]]})
        make_xlsx(b, {'집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 45, None, None]]})
        r = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': a, 'name': 'a.xlsx'}, {'path': b, 'name': 'b.xlsx'}])
        self.assertEqual(r['quantity_tables'], 2)
        self.assertFalse(any('내용이 완전히 같아' in n for n in r['notes']))
        self.assertEqual(r['compare']['equal'][0]['qty_qty'], 85.0)        # 서로 다른 두 파일은 합산한다(40 + 45)

    def test_same_name_sheets_with_one_changed_cell_are_not_duplicates(self):
        a, b = self.path('a2.xlsx'), self.path('b2.xlsx')
        make_xlsx(a, {'집계': [SIMPLE_HEAD, ['토낭', None, 'ea', 85, None, None]]})
        make_xlsx(b, {'집계': [SIMPLE_HEAD, ['토낭', None, 'ea', 86, None, None]]})
        notes = []
        kept = ec.drop_duplicate_files('물량산출서', [a, b], notes)
        self.assertEqual(kept, [a, b])
        self.assertEqual(notes, [])

    def test_duplicate_files_do_not_double_the_error_cells(self):
        a, b = self.path('x.xlsx'), self.path('x.xlsm')
        data = {'집계': [SIMPLE_HEAD, ['콘크리트', None, 'm3', ('e', '#REF!'), None, None]]}
        make_xlsx(a, data)
        make_xlsx(b, data)
        r = ec.analyze([], [{'path': a, 'name': 'x.xlsx'}, {'path': b, 'name': 'x.xlsm'}])
        self.assertEqual(len(r['errors']), 1)                              # #REF! 칸이 파일마다 두 번 나오지 않는다

    def test_applied_quantity_sheet_is_used_alone_for_the_items_it_contains(self):
        e = self._est()
        q1, q2 = self.path('00.xlsx'), self.path('03.xlsx')
        make_xlsx(q1, {'내역서 적용수량': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 85, None, None], ['벤치플륨관', None, '본', 39, None, None]]})
        make_xlsx(q2, {'수량집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 85, None, None], ['방수', None, 'm2', 7, None, None]]})
        r = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q1, 'name': '00.xlsx'}, {'path': q2, 'name': '03.xlsx'}])
        c = r['compare']
        self.assertEqual(len(c['equal']), 2)                               # 85 + 85 = 170 이 아니라 적용수량 시트의 85
        self.assertEqual(c['diff'], [])
        self.assertEqual(c['applied']['items'], 2)
        self.assertEqual(c['applied']['replaced'], 1)
        self.assertEqual([x['name'] for x in c['only_quantity']], ['방수'])  # 적용수량 시트에 없는 품목은 다른 시트 값으로 남는다
        self.assertIn('내역서 적용수량" 시트', r['markdown'])

    def test_applied_sheet_value_is_not_overridden_by_a_different_source_value(self):
        e = self._est()
        q1, q2 = self.path('00b.xlsx'), self.path('03b.xlsx')
        make_xlsx(q1, {'내역서 적용수량': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 80, None, None]]})
        make_xlsx(q2, {'수량집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 85, None, None]]})
        c = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q1, 'name': '00b.xlsx'}, {'path': q2, 'name': '03b.xlsx'}])['compare']
        self.assertEqual(c['diff'][0]['qty_qty'], 80.0)                    # 적용수량 시트 값이 기준(원본과 다르면 내역서와 그 값의 차이로 보인다)

    def test_duplicate_estimate_files_are_dropped_too(self):
        a, b = self.path('est1.xlsx'), self.path('est1.xlsm')
        data = {'내역서': [SIMPLE_HEAD, ['토낭', None, 'ea', 5, 100, 500]]}
        make_xlsx(a, data)
        make_xlsx(b, data)
        r = ec.analyze([{'path': a, 'name': 'est1.xlsx'}, {'path': b, 'name': 'est1.xlsm'}], [])
        self.assertEqual(r['estimate_tables'], 1)
        self.assertTrue(any('내역서 "est1.xlsm"' in n and '내용이 완전히 같아' in n for n in r['notes']))

    def test_same_name_but_different_content_is_read_twice_with_a_warning(self):
        a, b = self.path('z.xlsx'), self.path('z.xlsm')
        make_xlsx(a, {'집계': [SIMPLE_HEAD, ['토낭', None, 'ea', 5, None, None]]})
        make_xlsx(b, {'집계': [SIMPLE_HEAD, ['토낭', None, 'ea', 6, None, None]]})
        notes = []
        self.assertEqual(len(ec.drop_duplicate_files('물량산출서', [a, b], notes)), 2)
        self.assertTrue(any('이름이 같고 확장자만 다른데 내용이 달라' in n for n in notes), notes)

    def test_files_with_truncated_sheets_are_never_called_duplicates(self):
        a, b = self.path('t1.xlsx'), self.path('t2.xlsx')
        rows = [SIMPLE_HEAD] + [[f'품목{i}', None, 'EA', i, None, None] for i in range(6)]
        make_xlsx(a, {'집계': rows})
        make_xlsx(b, {'집계': rows[:-1] + [['다른', None, 'EA', 999, None, None]]})
        old = ec.MAX_ROWS_PER_SHEET
        ec.MAX_ROWS_PER_SHEET = 3                                           # 앞 3줄만 읽는다 = 뒤쪽 차이를 비교하지 못한다
        try:
            notes = []
            self.assertEqual(ec.drop_duplicate_files('물량산출서', [a, b], notes), [a, b])
        finally:
            ec.MAX_ROWS_PER_SHEET = old

    def test_different_files_with_the_same_sheet_names_stop_at_the_first_differing_sheet(self):
        a, b = self.path('big1.xlsx'), self.path('big2.xlsx')
        first = [SIMPLE_HEAD, ['토낭', None, 'ea', 1, None, None]]
        make_xlsx(a, {'1공구': first, '2공구': first, '3공구': first})
        make_xlsx(b, {'1공구': [SIMPLE_HEAD, ['토낭', None, 'ea', 2, None, None]], '2공구': first, '3공구': first})
        seen = []
        orig = ec.iter_grid

        def spy(path):
            for sheet in orig(path):
                seen.append(sheet[0])
                yield sheet
        ec.iter_grid = spy
        try:
            self.assertFalse(ec._same_content(a, b))
        finally:
            ec.iter_grid = orig
        self.assertEqual(seen, ['1공구', '1공구'])                          # 파일마다 첫 시트만 읽고 멈췄다(전체를 두 번 읽지 않는다)

    def test_applied_sheet_name_must_match_exactly(self):
        e = self._est()
        q1, q2 = self.path('p1.xlsx'), self.path('p2.xlsx')
        make_xlsx(q1, {'구내역서 적용수량 확인': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 80, None, None]]})
        make_xlsx(q2, {'수량집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 5, None, None]]})
        c = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q1, 'name': 'p1.xlsx'}, {'path': q2, 'name': 'p2.xlsx'}])['compare']
        self.assertIsNone(c['applied'])                                    # 이름이 '내역서 적용수량'과 정확히 같지 않으면 특별 취급하지 않는다(85 = 80 + 5 합산)
        self.assertEqual(len(c['equal']), 1)

    def test_without_an_applied_sheet_nothing_changes(self):
        e = self._est()
        q = self.path('q.xlsx')
        make_xlsx(q, {'수량집계': [SIMPLE_HEAD, ['토낭 흙채움', None, 'ea', 85, None, None]]})
        c = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q, 'name': 'q.xlsx'}])['compare']
        self.assertIsNone(c['applied'])
        self.assertEqual(len(c['equal']), 1)


class AccuracyTests(Base):
    """2026-12-25: 소수점 규격 섞임, 반올림 거짓 경보, 규격 표기만 다른 항목."""
    def cmp(self, est, qty):
        def tab(name, rows):
            p = self.path(name)
            make_xlsx(p, {'s': [SIMPLE_HEAD] + rows})
            return ec.load_tables(p)[0]
        return ec.compare_quantities(tab('e.xlsx', [[n, s, u, q, 1, q] for n, s, u, q in est]), tab('q.xlsx', [[n, s, u, q, None, None] for n, s, u, q in qty]))

    def test_decimal_point_in_spec_is_not_dropped(self):
        c = self.cmp([('강판', 't=1.5', 'm2', 100), ('강판', 't=15', 'm2', 20)], [('강판', 't=1.5', 'm2', 90), ('강판', 't=15', 'm2', 30)])
        self.assertEqual(c['equal'], [])                                   # 예전에는 120 = 120 '일치'로 상쇄됐다
        self.assertEqual(len(c['diff']), 2)
        self.assertEqual(ec.norm_text('A.B 1,200'), 'ab1200')
        self.assertEqual(ec.norm_text('300×300'), ec.norm_text('300 * 300'))
        self.assertNotEqual(ec.norm_text('30*0'), ec.norm_text('300'))

    def test_rounding_is_separated_from_real_differences(self):
        rounded = [(36, 36.06), (32, 32.15), (19, 18.79), (11, 10.6), (10.5, 10.45), (2, 1.9)]
        real = [(1.72, 1.81), (0, 14.3), (1, 1.4), (36, 36.6), (100, 98), (0.5, 0.45)]
        rows = rounded + real
        c = self.cmp([(f'항목{chr(65 + i)}', None, 'm', e) for i, (e, _q) in enumerate(rows)], [(f'항목{chr(65 + i)}', None, 'm', q) for i, (_e, q) in enumerate(rows)])
        self.assertEqual([(p['qty_est'], p['qty_qty']) for p in c['rounding']], rounded)
        self.assertEqual([(p['qty_est'], p['qty_qty']) for p in c['diff']], real)

    def test_spec_only_difference_is_an_estimate_and_needs_a_unique_name(self):
        c = self.cmp([('a. 필터콘크리트', 't=30cm이상', 'm3', 10)], [('필터콘크리트', '30Cm이상', 'm3', 12)])
        self.assertEqual([(p['qty_est'], p['qty_qty']) for p in c['spec_diff']], [(10, 12)])
        self.assertEqual((c['equal'], c['diff'], c['only_estimate'], c['only_quantity']), ([], [], [], []))
        # D300 이 짝지어진 뒤 남은 D400 과 D500 은 짝짓지 않는다
        c = self.cmp([('관', 'D300', 'm', 5), ('관', 'D400', 'm', 7)], [('관', 'D300', 'm', 5), ('관', 'D500', 'm', 7)])
        self.assertEqual(c['spec_diff'], [])
        self.assertEqual((len(c['only_estimate']), len(c['only_quantity'])), (1, 1))
        # 단위가 다르면 짝짓지 않는다
        self.assertEqual(self.cmp([('관', 'A', 'm', 5)], [('관', 'B', '본', 5)])['spec_diff'], [])

    def test_report_shows_the_new_groups(self):
        e, q = self.path('e.xlsx'), self.path('q.xlsx')
        make_xlsx(e, {'s': [SIMPLE_HEAD, ['철거', None, 'm', 36, 1, 36], ['필터', 't=30', 'm3', 10, 1, 10]]})
        make_xlsx(q, {'s': [SIMPLE_HEAD, ['철거', None, 'm', 36.06, None, None], ['필터', '30', 'm3', 12, None, None]]})
        md = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q, 'name': 'q.xlsx'}])['markdown']
        self.assertIn('수량 차이 0개 · 반올림 차이로 보임 1개', md)
        self.assertIn('| 필터 | t=30 / 30 | 표기만 다름 | 10 / 12 (m3) | 다름 |', md)

    def test_different_specs_are_never_called_similar(self):
        pairs = [('철근콘크리트관 부설 및 접합', 'D300', 'D800'), ('철근가공조립 이형철근 현장', 'SD400 D13', 'SD400 D16'), ('합판거푸집 설치 및 해체', '3회', '4회'),
                 ('맨홀 설치 원형 조립식 콘크리트', 'TYPE-A', 'TYPE-B'), ('맨홀 설치 원형 조립식 콘크리트', 'A형', 'B형'), ('아스콘 포장 표층 기계시공', 't=5cm', 't=7cm')]
        for name, a, b in pairs:
            c = self.cmp([(name, a, 'm', 10), (name, '기타', 'm', 1)], [(name, b, 'm', 20), (name, '기타', 'm', 1)])     # 같은 이름이 둘이라 '유일한 이름' 규칙은 쓰이지 않는다
            self.assertEqual((c['similar'], c['spec_diff']), ([], []), (name, a, b))
            self.assertEqual((len(c['only_estimate']), len(c['only_quantity'])), (1, 1))
        for a, b in [('1공구 터파기 및 되메우기 기계시공', '2공구 터파기 및 되메우기 기계시공'), ('옹벽 콘크리트 타설 (좌측) 무근구조물', '옹벽 콘크리트 타설 (우측) 무근구조물'),
                     ('가설방음벽 및 안전시설물 설치', '가설방음벽 및 안전시설물 철거')]:
            self.assertEqual(self.cmp([(a, None, 'm', 10)], [(b, None, 'm', 20)])['similar'], [], (a, b))

    def test_a_typo_with_the_same_numbers_is_still_similar(self):
        c = self.cmp([('철근콘크리트관 부설 및 접합', 'D300', 'm', 10)], [('철근콘크리트관 부설 및 접함', 'D300', 'm', 10)])
        self.assertEqual(len(c['similar']), 1)

    def test_unique_name_with_a_different_spec_is_labelled(self):
        rel = lambda a, b: ec._spec_relation({'spec': a, 'spec_qty': b})
        self.assertEqual(rel('t=30cm이상', '30Cm이상'), '표기만 다름')
        self.assertEqual(rel('D300', 'D400'), '**규격이 다름**')
        self.assertEqual(rel('TYPE-A', 'TYPE-B'), '**규격이 다름**')
        self.assertEqual(rel('', 'D400'), '한쪽이 빈 칸')
        self.assertEqual(rel('도장', '아연도금'), '**규격이 다를 수 있음**')
        self.assertEqual(rel('장비사용, 무근구조물(25-21-8)', '25-21-8'), '표기만 다름')

    def test_same_numbers_in_the_spec_pair_even_when_the_name_repeats(self):
        c = self.cmp([('a. 무근콘크리트 타설', '장비사용, 무근구조물(25-21-8)', 'm3', 8), ('b. 무근콘크리트 타설', '장비사용, 무근구조물(25-18-8)', 'm3', 50)],
                     [('무근콘크리트 타설', '25-21-08', 'm3', 8.3), ('무근콘크리트 타설', '25-18-8', 'm3', 0)])
        self.assertEqual([(p['qty_est'], p['qty_qty']) for p in c['spec_diff']], [(8, 8.3), (50, 0)])
        # 같은 숫자의 규격이 한쪽에 둘이면 어느 것인지 몰라 짝짓지 않는다
        c = self.cmp([('유로폼', '보통6회', 'm2', 8), ('유로폼', '간단6회', 'm2', 5)], [('유로폼', '6회', 'm2', 8)])
        self.assertEqual(c['spec_diff'], [])

    def test_unit_cost_sheets_and_lump_sums_do_not_fill_the_list(self):
        def tabs(sheets, name):
            p = self.path(name)
            make_xlsx(p, {k: [SIMPLE_HEAD] + v for k, v in sheets.items()})
            return ec.load_tables(p)[0]
        est = tabs({'내역서': [['터파기', None, 'm3', 10, 1, 10], ['방수', None, 'm2', 3, 1, 3], ['이윤', None, '식', 1, 1, 1]],
                    '일위대가_호표': [['터파기', None, 'm3', 1, 1, 1], ['보통인부', None, '인', 0.2, 1, 1]]}, 'e.xlsx')
        qty = tabs({'집계': [['터파기', None, 'm3', 10, None, None], ['되메우기', None, 'm3', 1, None, None]]}, 'q.xlsx')
        c = ec.compare_quantities(est, qty)
        self.assertEqual(len(c['equal']), 1)                               # 일위대가의 1 이 더해져 11 이 되지 않는다
        self.assertEqual([x['name'] for x in c['only_estimate']], ['방수'])
        self.assertEqual([x['name'] for x in c['lump']], ['이윤'])
        self.assertEqual(c['skipped_sheets'], ['일위대가_호표'])
        self.assertFalse(ec._is_unit_cost_sheet('내역서(단가포함)'))


class SameQuantityPairingTests(Base):
    cmp = AccuracyTests.cmp

    def pairs(self, est, qty):
        return [(p['name'], p['name_qty']) for p in self.cmp(est, qty)['same_qty']]

    def test_different_names_with_the_same_quantity_are_an_estimate(self):
        est = [('b. ROCK BOLT 제작 및 설치', 'L=3.0m', '공', 145), ('톤마대 쌓기 및 헐기', '1.0x1.0x1.0', 'ea', 84), ('유로폼', '보통6회', '㎡', 47), ('덤프운반(토사)', '25ton', 'm3', 73)]
        qty = [('Rock Bolt', 'D29, L=3.0m', '공', 145), ('톤마대', '1.0x1.0x1.0', 'EA', 84), ('거푸집', '유로폼(보통)', 'm2', 46.72), ('덤프운반(토사), 순성토', '25.0ton', 'm³', 73.28)]
        c = self.cmp(est, qty)
        self.assertEqual([(p['name'], p['name_qty']) for p in c['same_qty']], [(e[0], q[0]) for e, q in zip(est, qty)])
        self.assertEqual((c['only_estimate'], c['only_quantity']), ([], []))

    def test_bought_and_installed_lines_share_one_takeoff_line(self):
        self.assertEqual(len(self.pairs([('공사중 PE 드럼 구입', None, '개소', 40), ('공사중 PE 드럼 설치 및 철거', None, '개소', 40)], [('PE드럼', None, 'EA', 40)])), 2)

    def test_things_that_must_not_be_paired(self):
        cases = [
            ([('흙운반', '토사', 'm3', 50)], [('흙운반 소계', '발파암', 'm3', 50)]),              # 토질이 다름
            ([('펌프카 타설', '25-21-8', 'm3', 50)], [('콘크리트 펌프카', '25-18-8', 'm3', 50)]),  # 배합이 다름
            ([('이형철근', 'H13', 'ton', 5.5)], [('철근', 'D16', 'ton', 5.5)]),                    # 지름이 다름
            ([('폐콘크리트 상차', None, 'ton', 44)], [('폐콘크리트 운반비', None, 'ton', 44)]),    # 작업이 다름
            ([('안전난간대 설치', None, 'm', 50)], [('개나리 설치', None, 'm', 50)]),              # 겹치는 말이 '설치'뿐
            ([('안전난간대 설치', None, 'm', 50)], [('안전난간대', None, 'm', 55)]),               # 수량이 다름
            ([('안전난간대 설치', None, 'm', 50)], [('안전난간대', None, 'm2', 50)]),              # 단위가 다름
            ([('점검로 단부', None, '개소', 1)], [('점검로 끝', None, '개소', 1)]),                # 1개소는 근거가 되지 않음
            ([('배수관 부설', '300x300', 'm', 20)], [('배수관', '400×400', 'm', 20)]),             # 치수가 다름
            ([('기초 콘크리트', None, 'm3', 20)], [('옹벽 콘크리트', None, 'm3', 20)]),            # 구조물이 다름
            ([('좌안 호안블록 쌓기', None, 'm2', 20)], [('우안 호안블록', None, 'm2', 20)]),
            ([('상류 가물막이 설치', None, 'm', 20)], [('하류 가물막이', None, 'm', 20)]),
            ([('벌개제근 작업', None, 'm2', 90)], [('벌개제근', '나무', 'm2', 90), ('벌개제근', '뿌리', 'm2', 90)]),   # 후보가 둘
        ]
        for est, qty in cases:
            self.assertEqual(self.pairs(est, qty), [], est)


class FalseAlarmTests(Base):
    """2026-12-26 실제 서류: 운반비·처리비를 같은 품목으로 본 것, 집계 시트에 옮겨 적은 수량을 두 번 더한 것."""

    @staticmethod
    def bill(*rows):
        head = ['품명', '규격', '단위', '수량', '합계 단가', '합계 금액']
        p = {'name': 1}
        return [{'sheet': '내역서', 'columns': p, 'rows': [
            {'row': i, 'name': n, 'spec': '', 'unit': u, 'qty': q, 'price': {'합계': pr}, 'amount': {'합계': q * pr if u else am},
             'is_total': not u, **({} if u else {'is_heading': True})} for i, (n, u, q, pr, am) in enumerate(rows, len(head))]}]

    def kinds(self, *rows):
        return [f['kind'] for f in ec.check_estimate(self.bill(*rows))]

    def test_haul_and_disposal_prices_are_not_compared(self):
        a, b = ('a.폐콘크리트', 'ton', 10, 100, 0), ('a.폐콘크리트', 'ton', 10, 200, 0)
        self.assertEqual(self.kinds(('1. 폐기물 운반비', '', 0, None, 1000), a, ('2.폐기물 처리비', '', 0, None, 2000), b), [])
        for h1, h2 in (('1. 옹벽공', '2. 배수공'), ('1. 폐기물 운반비', '2. 기타'), ('1. 폐기물 운반비', '2. 토사 운반'), ('1. 운반비', '2. 운반 및 처리')):
            self.assertEqual(self.kinds((h1, '', 0, None, 1000), a, (h2, '', 0, None, 2000), b), ['같은 품목 단가 다름'], (h1, h2))

    def test_difference_under_the_same_heading_is_still_reported(self):
        a, b, c = (('폐콘크리트', 'ton', 10, x, 0) for x in (100, 200, 300))
        f = ec.check_estimate(self.bill(('운반비', '', 0, None, 1), a, b, ('처리비', '', 0, None, 1), c))
        self.assertEqual(len(f), 1)
        self.assertNotIn('300', f[0]['detail'])

    def qty(self, sheets, files=None):
        t = [{'sheet': s, 'file': (files or {}).get(s, 'a.xlsx'), 'rows': [{'row': 1, 'name': '고재대', 'spec': '', 'unit': 'ton', 'qty': q, 'is_total': False}]} for s, q in sheets]
        return next(iter(ec.aggregate(t, skip_copies=True).values()))['qty']

    def test_value_copied_to_the_summary_is_counted_once(self):
        self.assertEqual(self.qty([('처리공 수량집계', 0.9), ('가드레일철거', 0.0), ('방지책철거', 0.9)]), 0.9)
        self.assertAlmostEqual(self.qty([('처리공 수량집계', 5.0), ('철거 A', 2.0), ('철거 B', 3.0)]), 5.0)
        self.assertEqual(self.qty([('보강공 수량집계', 53), ('보강공 자재집계', 53)]), 53)

    def test_different_quantities_are_still_added(self):
        self.assertEqual(self.qty([('1구간 집계', 40), ('2구간 집계', 40)]), 80)
        self.assertEqual(self.qty([('1구간 집계', 40), ('2구간', 40)]), 80)
        self.assertEqual(self.qty([('좌측 집계', 40), ('우측 옹벽', 40)]), 80)
        self.assertAlmostEqual(self.qty([('사다리집계', 0.2), ('방지책집계', 8.2)]), 8.4)
        self.assertEqual(self.qty([('철거 A', 2), ('철거 B', 2)]), 4)
        self.assertEqual(self.qty([('집계', 5), ('철거', 5)], {'집계': 'a.xlsx', '철거': 'b.xlsx'}), 10)

    def test_report_says_what_was_left_out(self):
        e, q = self.path('fe.xlsx'), self.path('fq.xlsx')
        make_xlsx(e, {'내역서': [SIMPLE_HEAD, ['고재대', None, 'ton', 7, 100, 700], ['철망', None, 'm2', 3, 10, 30]]})
        make_xlsx(q, {'철거공 수량집계': [SIMPLE_HEAD, ['고재대', None, 'ton', 7, None, None]], '방지책철거': [SIMPLE_HEAD, ['고재대', None, 'ton', 7, None, None]]})
        r = ec.analyze([{'path': e, 'name': 'e.xlsx'}], [{'path': q, 'name': 'q.xlsx'}])
        self.assertEqual(r['compare']['diff'], [])
        self.assertIn('**한 번만 센** 항목: 고재대 7ton', ec.to_markdown(r))


class SideBySideAndSupplyTests(Base):
    """옆으로 두 벌인 적용수량 표, 설치비·자재비로 나눠 적은 품목(값은 지어낸 것)."""
    HEAD = ['번호', '공종', '규격', '단위', '수량', '비고']
    COST = [['품명', '규격', '단위', '수량', '재료비', None, '노무비', None, '합계', None], [None, None, None, None, '단가', '금액', '단가', '금액', '단가', '금액']]

    def test_two_tables_side_by_side_are_both_read(self):
        p = self.path('q.xlsx')
        make_xlsx(p, {'적용수량': [self.HEAD + self.HEAD, [1, '터파기', '토사', 'm3', 11.5, None, 7, '되메우기', '다짐', 'm3', 7.25, None],
                                  [2, '거푸집', '합판', 'm2', 3.0, None, None, None, None, None, None, None]]})
        got = {(r['name'], r['spec'], r['qty']) for t in ec.load_tables(p)[0] for r in t['rows']}
        self.assertEqual(got, {('터파기', '토사', 11.5), ('되메우기', '다짐', 7.25), ('거푸집', '합판', 3.0)})

    def test_title_above_a_header_that_starts_with_a_number_column(self):
        p = self.path('q.xlsx')
        make_xlsx(p, {'적용수량': [['수량집계표'], self.HEAD, [1, '터파기', '토사', 'm3', 71.5, None]],
                      '두 줄 머리글': [['품명', '규격', '단위', None], [None, None, None, '수량'], ['거푸집', '합판', 'm2', 3.5]]})
        self.assertEqual([r['qty'] for t in ec.load_tables(p)[0] for r in t['rows']], [71.5, 3.5])

    def test_priced_table_with_repeated_name_header_is_not_split(self):
        labels = {1: '공종', 2: '단위', 3: '수량', 4: '단가', 5: '공종', 6: '단위', 7: '수량'}
        self.assertEqual(ec._side_by_side(labels), [labels])

    def bill(self, *rows):
        p = self.path('b.xlsx')
        make_xlsx(p, {'내역서': self.COST + [list(r) for r in rows]})
        return ec.load_tables(p)[0]

    def test_supply_and_installation_prices_are_not_compared(self):
        t = self.bill(('수문', 'D9', 'EA', 2, 0, 0, 70, 140, 70, 140), ('수문', 'D9', 'EA', 2, 300, 600, 0, 0, 300, 600))
        self.assertEqual(ec.check_estimate(t), [])

    def test_two_different_supply_prices_are_still_reported(self):
        t = self.bill(('수문', 'D9', 'EA', 2, 200, 400, 0, 0, 200, 400), ('수문', 'D9', 'EA', 2, 300, 600, 0, 0, 300, 600),
                      ('수문', 'D9', 'EA', 2, 0, 0, 70, 140, 70, 140))
        self.assertEqual([f['kind'] for f in ec.check_estimate(t)], ['같은 품목 단가 다름'])

    def test_split_item_quantity_is_counted_once(self):
        a = ec.aggregate(self.bill(('수문', 'D9', 'EA', 2, 0, 0, 70, 140, 70, 140), ('수문', 'D9', 'EA', 2, 300, 600, 0, 0, 300, 600)))
        self.assertEqual(ec._count_supply_once(a), ['수문'])
        self.assertEqual(next(iter(a.values()))['qty'], 2)
        b = ec.aggregate(self.bill(('수문', 'D9', 'EA', 2, 300, 600, 0, 0, 300, 600), ('수문', 'D9', 'EA', 2, 300, 600, 0, 0, 300, 600)))
        self.assertEqual(ec._count_supply_once(b), [])
        self.assertEqual(next(iter(b.values()))['qty'], 4)

    def test_roman_numerals(self):
        self.assertEqual(ec.norm_text('TYPE-Ⅱ'), ec.norm_text('TYPE-2'))
        self.assertNotEqual(ec.norm_text('TYPE-Ⅱ'), ec.norm_text('TYPE-3'))


class SwappedAndIncludedTests(Base):
    PRICED = ['품명', '규격', '단위', '수량', '단가', '금액']

    def run_pair(self, est, qty):
        a, b = self.path('e.xlsx'), self.path('q.xlsx')
        make_xlsx(a, {'내역서': [self.PRICED] + est})
        make_xlsx(b, {'집계': [['품명', '규격', '단위', '수량']] + qty})
        return ec.analyze([{'path': a, 'name': 'e.xlsx'}], [{'path': b, 'name': 'q.xlsx'}])['markdown']

    def test_swapped_quantities(self):
        est = [['가상도색', '가형', 'm2', 12.3, 100, 1230], ['가상도색', '나형', 'm2', 45.6, 200, 9120], ['가상배수', '', 'm', 7, 10, 70]]
        self.assertIn('서로 바뀐', self.run_pair(est, [['가상도색', '가형', 'm2', 45.6], ['가상도색', '나형', 'm2', 12.31], ['가상배수', '', 'm', 7]]))      # 반올림 차이는 같은 수량
        self.assertNotIn('서로 바뀐', self.run_pair(est, [['가상도색', '가형', 'm2', 45.6], ['가상도색', '나형', 'm2', 20], ['가상배수', '', 'm', 7]]))
        self.assertNotIn('서로 바뀐', self.run_pair(est, [['가상도색', '가형', 'm2', 12.3], ['가상도색', '나형', 'm2', 45.6], ['가상배수', '', 'm', 7]]))

    def included(self, *names):
        a = self.path('i.xlsx')
        make_xlsx(a, {'내역서': [self.PRICED] + [[n, s, 'EA', 5, 100, 500] for n, s in names]})
        return [(x['row'], x['work'], x['other']['row']) for x in ec.find_included(ec.load_tables(a)[0])]

    def test_included_work_listed_again(self):
        self.assertEqual(self.included(('가상포대 만들기', ''), ('가상포대쌓기 및 헐기', '0.7㎥(만들기 포함)')), [(3, '만들기', 2)])
        self.assertEqual(self.included(('가상관 부설', '터파기, 운반 포함'), ('가상관 운반', '')), [(2, '운반', 3)])
        for other in (('다른포대 만들기', ''), ('만들기', ''), ('가상포대 만들기', '운반포함')):
            self.assertEqual(self.included(('가상포대쌓기', '(만들기 포함)'), other), [], other)
        self.assertEqual(self.included(('가상포대쌓기', '(만들기 미포함)'), ('가상포대 만들기', '')), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)

