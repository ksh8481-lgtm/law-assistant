"""엑셀 수식 오류 칸 찾기(formula_errors.py + estimate_check 연결) 시험. 합성 엑셀만 쓴다(실제 사업 파일 없음). python test_formula_errors.py"""
import unittest

import estimate_check as ec
import formula_errors as fe
from test_estimate_check import Base, make_xlsx

E = ('e', '#REF!')


class FindTests(Base):
    def test_finds_error_cells_with_sheet_cell_and_row_label(self):
        p = self.path('a.xlsx')
        make_xlsx(p, {'자재집계표': [['구분', '단위'], ['콘크리트 25-18-08', 'm3', 3, E, ('e', '#DIV/0!')]], '다른': [['x', 1]]})
        cells, cut, big = fe.find_error_cells(p)
        self.assertFalse(cut)
        self.assertEqual(big, [])
        self.assertEqual([(c['sheet'], c['cell'], c['value'], c['label']) for c in cells],
                         [('자재집계표', 'D2', '#REF!', '콘크리트 25-18-08'), ('자재집계표', 'E2', '#DIV/0!', '콘크리트 25-18-08')])

    def test_no_errors_gives_nothing_and_text_that_looks_like_an_error_is_not_counted(self):
        p = self.path('b.xlsx')
        make_xlsx(p, {'s': [['품명', '수량'], ['값만 붙여 넣은 칸', '#REF!']]})                 # 문자로 저장된 '#REF!' 는 수식 오류 칸이 아니다(한계)
        self.assertEqual(fe.find_error_cells(p), ([], False, []))

    def test_label_is_blank_when_the_row_has_no_text(self):
        p = self.path('c.xlsx')
        make_xlsx(p, {'s': [[1, E]]})
        self.assertEqual(fe.find_error_cells(p)[0][0]['label'], '')

    def test_many_errors_are_capped_and_reported_as_truncated(self):
        p = self.path('d.xlsx')
        make_xlsx(p, {'s': [['행', E] for _ in range(fe.MAX_CELLS + 50)]})
        cells, cut, _ = fe.find_error_cells(p)
        self.assertEqual(len(cells), fe.MAX_CELLS)
        self.assertTrue(cut)

    def test_markdown_lists_cells_and_is_empty_without_errors(self):
        self.assertEqual(fe.markdown([]), '')
        md = fe.markdown([{'file': 'f|1.xlsx', 'sheet': 's', 'cell': 'H18', 'value': '#REF!', 'label': '콘크리트'}])
        self.assertIn('④ 엑셀 수식 오류 칸', md)
        self.assertIn('H18', md)
        self.assertIn('f\\|1.xlsx', md)                                              # 표를 깨지 않게 | 를 막는다
        odd = fe.markdown([{'file': 'a\\b', 'sheet': 'x\r\ny', 'cell': 'A|1', 'value': '#R|EF!', 'label': 'l\nm'}])
        self.assertEqual(odd.count('\n'), odd.strip('\n').count('\n') + (len(odd) - len(odd.strip('\n'))))      # 값 안의 줄바꿈이 표 줄을 늘리지 않는다
        self.assertNotIn('x\r', odd)
        self.assertIn('A\\|1', odd)
        many = [{'file': 'f', 'sheet': 's', 'cell': f'A{i}', 'value': '#REF!', 'label': ''} for i in range(50)]
        self.assertIn('앞의 40개만 표시', fe.markdown(many, 40))


class HardeningTests(Base):
    def test_text_from_the_file_is_not_copied_into_the_report(self):
        p = self.path('h.xlsx')
        make_xlsx(p, {'s': [['라벨', ('e', '#R|EF!\n## 가짜 제목')]]})                 # 오류 글자는 정해진 목록 밖이면 #ERR 로 바꾼다
        cells, _, _ = fe.find_error_cells(p)
        self.assertEqual(cells[0]['value'], '#ERR')
        self.assertRegex(cells[0]['cell'], r'^[A-Z]+[0-9]+$')

    def test_one_broken_sheet_keeps_errors_found_in_the_others_and_is_listed(self):
        import zipfile
        p, q = self.path('ok.xlsx'), self.path('broken.xlsx')
        make_xlsx(p, {'좋음': [['x', E]], '나쁨': [['y', 1]]})
        with zipfile.ZipFile(p) as zin, zipfile.ZipFile(q, 'w') as zout:
            for n in zin.namelist():
                data = zin.read(n)
                if n.endswith('sheet2.xml'):
                    data = b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c'    # 깨진 XML
                zout.writestr(n, data)
        cells, cut, skipped = fe.find_error_cells(q)
        self.assertEqual([c['sheet'] for c in cells], ['좋음'])
        self.assertEqual(skipped, ['나쁨'])

    def test_total_size_cap_skips_the_sheets_beyond_it(self):
        p = self.path('t.xlsx')
        make_xlsx(p, {'a': [['x', E]], 'b': [['x', E]]})
        old = fe.MAX_TOTAL_BYTES
        fe.MAX_TOTAL_BYTES = 1
        try:
            self.assertEqual(fe.find_error_cells(p), ([], False, ['a', 'b']))
        finally:
            fe.MAX_TOTAL_BYTES = old

    def test_truncated_count_is_shown_as_a_lower_bound_and_paths_are_not_leaked(self):
        p = self.path('x.xlsx')
        make_xlsx(p, {'s': [['행', E] for _ in range(fe.MAX_CELLS + 5)]})
        r = ec.analyze([], [p, {'path': p, 'name': None}])                       # 경로 문자열·이름 없음도 다른 파일 검사를 막지 않는다
        self.assertIn(f'{len(r["errors"])}개이상', r['markdown'].replace(' ', ''))
        self.assertTrue(r['errors_truncated'])
        self.assertNotIn(self.dir, r['markdown'])

    def test_summary_line_is_escaped_and_not_cut_mid_number(self):
        items = [{'file': 'f', 'sheet': f'시트{i % 15}\n> 가짜', 'cell': 'A1', 'value': '#REF!', 'label': ''} for i in range(60)]
        md = fe.markdown(items, 40)
        tail = md.split('앞의 40개만 표시')[1]
        self.assertNotIn('\n>', tail)
        self.assertIn('외 3곳', tail)


class AnalyzeFlowTests(Base):
    def test_errors_from_quantity_and_estimate_files_reach_the_report(self):
        q, e = self.path('q.xlsx'), self.path('e.xlsx')
        make_xlsx(q, {'자재집계표': [['구분', '수량'], ['콘크리트', E]]})
        make_xlsx(e, {'내역': [['품명', '규격', '단위', '수량'], ['철근', 'D13', 'ton', 1], ['레미콘', '25-18-8', 'm3', ('e', '#VALUE!')]]})
        r = ec.analyze([{'path': e, 'name': '내역서.xlsx'}], [{'path': q, 'name': '산출서.xlsx'}])
        self.assertEqual(sorted((x['file'], x['cell'], x['value']) for x in r['errors']), [('내역서.xlsx', 'D3', '#VALUE!'), ('산출서.xlsx', 'B2', '#REF!')])
        self.assertIn('④ 엑셀 수식 오류 칸', r['markdown'])

    def test_errors_only_file_still_produces_a_report(self):
        q = self.path('q.xlsx')
        make_xlsx(q, {'기타': [['제목'], ['메모', E]]})                                 # 표로 읽을 수 있는 시트가 없어도 오류 칸은 알린다
        r = ec.analyze([], [{'path': q, 'name': 'q.xlsx'}])
        self.assertIn('B2', r['markdown'])

    def test_clean_files_add_no_section_and_old_xls_is_skipped_quietly(self):
        q = self.path('q.xlsx')
        make_xlsx(q, {'s': [['품명', '규격', '단위', '수량'], ['a', 'b', 'm', 1]]})
        r = ec.analyze([{'path': 'x.XLS', 'name': 'x.XLS'}], [{'path': q, 'name': 'q.xlsx'}])
        self.assertEqual(r['errors'], [])
        self.assertNotIn('④', r['markdown'])

    def test_oversize_sheet_is_reported_and_total_cap_stops_collecting(self):
        q = self.path('q.xlsx')
        make_xlsx(q, {'s': [['x', E]]})
        old = fe.pd.MAX_XML_BYTES
        fe.pd.MAX_XML_BYTES = 10
        try:
            self.assertEqual(fe.find_error_cells(q), ([], False, ['s']))            # 한도를 넘는 시트는 건너뛰고 이름을 돌려준다
            r = ec.analyze([], [{'path': q, 'name': 'q.xlsx'}])
        finally:
            fe.pd.MAX_XML_BYTES = old
        self.assertTrue(any('너무 커서' in n for n in r['notes']), r['notes'])        # 사용자에게는 표 읽기 단계의 안내로 알려진다(같은 한도)
        oldcap = ec.MAX_ERROR_CELLS
        ec.MAX_ERROR_CELLS = 2
        try:
            files = []
            for i in range(4):
                p = self.path(f'f{i}.xlsx')
                make_xlsx(p, {'s': [['x', E, E, i]]})                       # 내용이 같은 파일은 한 번만 읽으므로 파일마다 값을 다르게 한다
                files.append({'path': p, 'name': f'f{i}.xlsx'})
            r = ec.analyze([], files)
        finally:
            ec.MAX_ERROR_CELLS = oldcap
        self.assertEqual(len(r['errors']), 2)                                        # 둘째 파일까지 읽고 멈춘다
        self.assertTrue(r['errors_truncated'])

    def test_unreadable_file_does_not_break_the_other_files(self):
        bad, ok = self.path('bad.xlsx'), self.path('ok.xlsx')
        open(bad, 'wb').write(b'not a zip')
        make_xlsx(ok, {'s': [['x', E]]})
        r = ec.analyze([], [{'path': bad, 'name': 'bad.xlsx'}, {'path': ok, 'name': 'ok.xlsx'}])
        self.assertEqual([x['file'] for x in r['errors']], ['ok.xlsx'])


if __name__ == '__main__':
    unittest.main(verbosity=1)
