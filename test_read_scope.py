"""서류를 어디까지 읽었는지 적는 글 시험(지어낸 자료)."""
import os
import tempfile
import unittest

import read_scope as rs


def doc(name, cat, **k):
    return {'name': name, 'label': {'file_estimate': '설계내역서', 'file_quantity': '물량산출서', 'file_drawing': '설계도면'}.get(cat, '설계보고서'), 'category': cat, 'text': k.pop('text', ''), 'ai': k.pop('ai', ('', '파일째 전달')), 'by_file': True, **k}


def one(d, code=None, drawing=None, earth=None, cross=None, scope=None, acted=True, ok=True):
    return rs.collect([d], code or {}, drawing or {}, earth or {}, cross, scope, acted, ok)[0]


class ScopeTest(unittest.TestCase):
    def test_spans(self):
        self.assertEqual(rs.spans([3, 1, 2, 7, 9, 10]), '1~3, 7, 9~10')
        self.assertEqual(rs.spans([]), '')

    def test_every_unread_sheet_is_named(self):
        st = [('내역서', 'read'), ('빈칸', 'blank')] + [(f'가{i}', 'none') for i in range(40)] + [('단가목록', 'index'), ('메모', 'short'), ('원가계산서', 'none')]
        r = one(doc('a.xlsx', 'file_estimate', used={'원가계산서': '원가계산서 재계산', '내역서': '제비율 대조'}), {'sheets': {('file_estimate', 'a.xlsx'): st}})
        self.assertIn('시트 45개: 수량·금액 표로 읽음 1개; 원가계산서 재계산에 씀 1개(원가계산서)', r['program'])
        self.assertIn('**40개는', r['bad'][0])
        for i in range(40):
            self.assertIn(f'가{i}', r['bad'][0])
        for s in ('단가목록', '메모', '빈칸', '원가계산서'):                     # 일부러 보지 않은 것과 다른 점검이 읽은 것은 표에만 적는다
            self.assertNotIn(s, r['bad'][0])
        self.assertIn('보지 않음 1개(단가목록)', r['program'])
        self.assertEqual(r['size'], '시트 45개')

    def test_matrix_sheet_counts_as_read_only_for_its_file(self):
        code = {'sheets': {('file_quantity', n): [('토공집계', 'none')] for n in ('a.xlsx', 'b.xlsx')}, 'matrix_sheets': [('file_quantity', 'a.xlsx', '토공집계')]}
        self.assertEqual(one(doc('a.xlsx', 'file_quantity'), code)['bad'], [])
        self.assertTrue(one(doc('b.xlsx', 'file_quantity'), code)['bad'])

    def test_files_the_program_does_not_read(self):
        self.assertIn('검산하지 않았습니다', one(doc('a.pdf', 'file_estimate', pages=(3, [])))['bad'][0])
        self.assertIn('.xlsx 로 저장', one(doc('a.xls', 'file_quantity'))['bad'][0])
        self.assertIn('읽지 못해', one(doc('a.xlsx', 'file_estimate'), {'sheets': {('file_estimate', 'a.xlsx'): None}})['bad'][0])
        self.assertEqual(one(doc('a.xlsx', 'file_estimate'), {'sheets': {('file_estimate', 'a.xlsx'): 'same'}})['bad'], [])
        self.assertEqual(one(doc('a.pdf', 'file_quantity'), earth={'a.pdf': '토공량·토량운반 계산서로 읽어 검산'})['bad'], [])
        self.assertEqual(len(one(doc('a.pdf', 'file_quantity'))['bad']), 1)

    def test_drawings(self):
        dr = {'pages': [{'file': 'a.pdf', 'page': 1}], 'no_quantity_pages': [{'file': 'a.pdf', 'page': 3}], 'spec_files': {'c.dxf'}}
        r = one(doc('a.pdf', 'file_drawing', pages=(5, [])), drawing=dr)
        self.assertIn('5쪽 중 2쪽을 읽음', r['program'])
        self.assertIn('**3쪽을 읽지 못했습니다**(2, 4~5쪽)', r['bad'][0])
        self.assertEqual(one(doc('a.pdf', 'file_drawing', pages=(1, [])), drawing=dr)['bad'], [])
        self.assertEqual(one(doc('c.dxf', 'file_drawing'), drawing=dr)['bad'], [])
        self.assertTrue(one(doc('d.dxf', 'file_drawing'), drawing=dr)['bad'])
        dwg = one(doc('e.dwg', 'file_drawing', ai=('🟡', 'CAD 파일이라 보내지 않음')), drawing=dr)
        self.assertEqual(len(dwg['bad']), 1)
        self.assertIn('AI 와 프로그램 모두', dwg['bad'][0])
        self.assertTrue(one(doc('a.pdf', 'file_drawing', pages=(5, [])), drawing={'markdown': '오류'})['bad'])
        x = doc('x.pdf', 'file_drawing', cross=True)
        self.assertTrue(one(x)['bad'])
        self.assertEqual(one(x, cross={'x.pdf': (6, 0)})['bad'], [])
        self.assertIn('**2개를 읽지 못했습니다', one(x, cross={'x.pdf': (6, 2)})['bad'][0])
        self.assertTrue(one(x, cross={'y.pdf': (6, 0), 'x.pdf': (0, 0)})['bad'])             # 다른 도면만 견준 경우
        for cat in ('file_report', 'file_estimate', 'file_quantity', 'file_drawing'):
            self.assertIn('AI 와 프로그램 모두', one(doc('e.dwg', cat, ai=('🟡', 'CAD')))['bad'][0])
        self.assertIn('설계도면 칸', one(doc('e.dxf', 'file_report', ai=('🟡', 'CAD')))['bad'][0])
        self.assertIn('DXF 도면 1개는 AI 에 보내지 않고', rs.front([one(doc('c.dxf', 'file_drawing', ai=('🟡', 'CAD')), drawing=dr)]))
        self.assertTrue(one(doc('c.dxf', 'file_drawing'), drawing=dict(dr, partial=True))['bad'])

    def test_cut_sheet_and_failed_ai(self):
        r = one(doc('a.xlsx', 'file_estimate'), {'sheets': {('file_estimate', 'a.xlsx'): [('내역', 'cut'), ('내역', 'read')]}})
        self.assertIn('**앞부분만 읽은 시트** 1개(내역)', r['bad'][0])
        self.assertIn('시트 1개:', r['program'])
        f = rs.front([one(doc('a.xlsx', 'file_estimate'), {'sheets': {('file_estimate', 'a.xlsx'): [('내역', 'read')]}}, ok=False)])
        self.assertIn('모든 서류를 AI 가 보지 못했습니다', f)
        self.assertIn('**2쪽은 보지 못함**(2~3쪽)', one(doc('a.pdf', 'file_drawing', pages=(3, [2, 3]), ai=('', '글 9자를 끝까지 전달')) | {'by_file': False}, drawing={'pages': [], 'no_quantity_pages': [{'file': 'a.pdf', 'page': i} for i in (1, 2, 3)]})['bad'][0])
        self.assertTrue(one(doc('a.xlsx', 'file_report', text=''))['bad'])
        self.assertTrue(one(doc('a.xlsx', 'file_report', text='글'), acted=False)['bad'])
        self.assertEqual(one(doc('a.xlsx', 'file_report', text='글'))['bad'], [])

    def test_second_review(self):
        book = lambda st, **k: one(doc('a.xlsx', 'file_estimate', **k), {'sheets': {('file_estimate', 'a.xlsx'): st}})
        self.assertIn('**2개는', book([('자재목록', 'index'), ('총괄', 'short')])['bad'][0])          # 한 시트도 못 읽음
        self.assertTrue(book([])['bad'])
        self.assertTrue(book([('가', 'blank')])['bad'])
        r = book([('기타', 'cut'), ('기타', 'none'), ('내역', 'read')])
        self.assertEqual((r['size'], len(r['bad'])), ('시트 2개', 1))                                # 아예 못 읽은 시트를 '앞부분만 읽음'이라 하지 않는다
        bad = one(doc('b.dxf', 'file_drawing', ai=('🟡', 'CAD')), drawing={'pages': [], 'spec_files': set()})
        self.assertNotIn('프로그램만 읽었습니다', rs.front([bad]))
        self.assertTrue(one(doc('도면.png', 'file_drawing'))['bad'])
        self.assertTrue(one(doc('사진.jpg', 'file_report'))['bad'])
        self.assertIn('(4쪽)', one(doc('q.pdf', 'file_quantity', pages=(5, [4])), earth={'q.pdf': '검산'})['bad'][0])
        self.assertIn('너무 적어', one(doc('a.pdf', 'file_report', pages=(1, [])), scope={'a.pdf': {'parts': 1, 'blank': [], 'pictures': 0, 'missed': [], 'few': True}})['bad'][0])
        self.assertTrue(one(doc('a.xlsx', 'file_report', text='... (이 시트는 줄이 많아 앞의 3000줄만 읽었습니다)'))['bad'])

    def test_reports(self):
        sc = {'a.pdf': {'parts': 10, 'blank': [2, 3], 'pictures': 1, 'missed': ['8쪽~9쪽']}, 'b.hwp': {'parts': 4, 'blank': [], 'pictures': 0, 'missed': []}}
        r = one(doc('a.pdf', 'file_report', pages=(10, [2, 3, 5])), scope=sc)
        self.assertEqual(len(r['bad']), 2)
        self.assertIn('(2~3쪽)', r['bad'][0])
        self.assertIn('글자 없는 3쪽은 그림으로 봄', r['ai'])
        self.assertEqual(one(doc('b.hwp', 'file_report'), scope=sc)['bad'], [])
        self.assertTrue(one(doc('b.hwp', 'file_report'), scope=None)['bad'])

    def test_front_and_table(self):
        good = one(doc('b.hwp', 'file_report', text='가나다'), scope={'b.hwp': {'parts': 1, 'blank': [], 'pictures': 0, 'missed': []}})
        self.assertIn('읽지 못한 부분을 찾지 못했습니다', rs.front([good]))
        poor = one(doc('a|b.doc', 'file_report', ai=('🔴', '글을 뽑지 못해 **AI가 보지 못함**')))
        self.assertIn('2개 중 1개는 정해진 범위를 모두 읽었고, **1개는', rs.front([good, poor]))
        t = rs.table([good, poor])
        self.assertIn('| 설계보고서: a¦b.doc |', t)
        self.assertIn('글 3자', t)
        self.assertEqual((rs.front([]), rs.table([])), ('', ''))
        r = one(doc('b.hwp', 'file_report'), scope={}, ok=False)
        self.assertEqual(r['ai'], '🔴 AI 검토를 하지 못함')

    def test_pages(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'a.pdf')
            with pymupdf.open() as doc_:
                doc_.new_page().insert_text((50, 50), 'some words long enough')
                doc_.new_page()
                doc_.new_page().insert_text((50, 50), 'cover')                 # 표지
                scan = doc_.new_page()
                scan.insert_text((50, 50), '- 4 -')
                scan.insert_image(pymupdf.Rect(0, 90, 50, 140), pixmap=pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 9, 9)))
                doc_.save(p)
            self.assertEqual(rs.pages(p), (4, [2, 4]))
        self.assertEqual(rs.pages('none.pdf'), (0, []))
        self.assertEqual(rs.pages('a.xlsx'), (0, []))


if __name__ == '__main__':
    unittest.main()
