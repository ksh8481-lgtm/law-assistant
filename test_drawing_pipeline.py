"""도면 대조 전체 흐름(drawing_pipeline.py) 시험. `python test_drawing_pipeline.py`. 네트워크·키 불필요(AI 는 가짜, PDF·엑셀은 시험 안에서 만든다). 값은 모두 합성이다."""
import json
import os
import tempfile
import unittest

import drawing_pipeline as dp
import drawing_tables as dt
from test_drawing_tables import rebar_table
from test_estimate_check import TWO_ROW_HEAD, make_xlsx
from test_quantity_summary import location_rows, row, summary_rows

try:
    import pymupdf
except Exception:                                                    # pragma: no cover
    pymupdf = None


def page_data(structure='1.0 X 0.8 X 4.2', concrete='4.60', steel='0.096', callouts=None):
    """집계 시트(summary_rows)의 유형 1.0 x 0.8 x 4.2 와 모두 맞는 합성 도면 한 쪽. 철근표는 H13 4,600mm x 21본 = 96.6m -> 0.096톤."""
    mat = {'name': '재료표', 'columns': ['공종', '규격', '단위', '수량', '비고'], 'rows': [
        ['레미콘', '25-21-120', 'M3', concrete, ''], ['', '25-18-080', 'M3', '0.22', ''], ['철근', 'H13', 'TON', steel, ''], ['스틸그레이팅', '1100X1100X50', '조', '1.00', '']]}
    rebar = rebar_table([['1', 'H13', '4,600', '21', '96,600', '', '', ''], ['소계', '', '', '', '96,600', '0.995', '0.096', ''],
                         ['합계', '', '', '', '', '', '0.096', ''], ['TOTAL :', '', '', '', '', '', '0.096 Ton', '']])
    return {'upright': True, 'title': '집수정 상세도', 'structure': structure, 'tables': [mat, rebar], 'rebar_callouts': callouts or [], 'rotation_used': 270}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        for f in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, f))
        os.rmdir(self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)

    def pdf(self, name, pages=1):
        if pymupdf is None:
            self.skipTest('pymupdf 를 쓸 수 없음')
        doc = pymupdf.open()
        for _ in range(pages):
            doc.new_page(width=420, height=297)
        p = self.path(name)
        doc.save(p)
        doc.close()
        return {'path': p, 'name': name}

    def quantity(self, extra_sheets=None):
        p = self.path('q.xlsx')
        sheets = {'집수정집계': summary_rows(), '집수정조서': location_rows()}
        sheets.update(extra_sheets or {})
        make_xlsx(p, sheets)
        return {'path': p, 'name': '배수공.xlsx'}

    def bill(self):
        p = self.path('b.xlsx')
        make_xlsx(p, {'내역서': TWO_ROW_HEAD + [
            ['5.집 수 정 설 치', None, 0, None, 0, 500, 0, 100, 0, 200, 0, 200],
            ['레미콘타설(펌프카)', '철 근', 11, '㎥', 100, 1100, 100, 1100, 0, 0, 0, 0],
            ['레미콘타설(펌프카)', '무 근', 1, '㎥', 100, 100, 100, 100, 0, 0, 0, 0],
            ['스틸그레이팅 설치', '1100x1100x50', 3, '조', 100, 300, 100, 300, 0, 0, 0, 0],
            ['6.원형맨홀', None, 0, None, 0, 100, 0, 100, 0, 0, 0, 0],
            ['조립식PC맨홀', 'D1500', 7, 'EA', 100, 700, 100, 700, 0, 0, 0, 0]]})
        return {'path': p, 'name': '내역서.xlsx'}


class CollectTests(Base):
    def test_cad_files_big_files_and_page_limits_are_noted(self):
        notes = []
        pdf = self.pdf('a.pdf', pages=3)
        big = self.path('big.pdf')
        with open(big, 'wb') as f:
            f.write(b'%PDF-1.4\n' + b'0' * 10)
        old = dp.MAX_PDF_BYTES
        dp.MAX_PDF_BYTES = 5
        try:
            tasks = dp.collect_pages([pdf, {'path': big, 'name': 'big.pdf'}, {'path': 'x.dwg', 'name': '도면.dwg'}, {'path': 'y', 'name': 'memo.txt'}], notes)
        finally:
            dp.MAX_PDF_BYTES = old
        self.assertEqual(tasks, [])                                  # a.pdf 도 5바이트보다 커서 건너뜀
        self.assertTrue(any('.DWG' in n and 'PDF' in n for n in notes))
        self.assertEqual(len([n for n in notes if '너무 커서' in n]), 2)

    def test_pages_are_listed_and_capped(self):
        pdf = self.pdf('c.pdf', pages=4)
        notes = []
        old = dp.MAX_PAGES_PER_FILE
        dp.MAX_PAGES_PER_FILE = 2
        try:
            tasks = dp.collect_pages([pdf], notes)
        finally:
            dp.MAX_PAGES_PER_FILE = old
        self.assertEqual([t[2] for t in tasks], [0, 1])
        self.assertTrue(any('앞의 2쪽만' in n for n in notes))


class FlowTests(Base):
    def fake(self, a=None, b=None, why=None):
        def read(path, idx):
            return (a or page_data(), b if b is not None else (a or page_data()), why)
        return read

    def run_flow(self, read, extra=None, pdf_pages=1, with_bill=True, progress=None):
        d = [self.pdf('상세도.pdf', pages=pdf_pages)]
        q = [self.quantity(extra)]
        b = [self.bill()] if with_bill else []
        return dp.analyze_project(d, q, b, progress=progress, read_page=self.fake() if read is None else read)

    def test_full_report_has_all_sections_with_facts(self):
        stages = []
        r = self.run_flow(None, progress=stages.append)
        md = r['markdown']
        for needle in ('① 도면 안의 불일치(두 번 읽어 확정)', '③ 도면 재료표 ↔ 물량산출서 집계', '④ 물량산출서 집계 시트 점검', '⑤ 물량산출서 집계 합계 ↔ 내역서'):
            self.assertIn(needle, md, needle)
        self.assertIn('두 번 읽어', md)
        self.assertIn('프로그램이 계산', md)
        self.assertTrue(any('도면 1/1쪽' in s for s in stages))                                # 진행 단계가 실제로 보고된다
        self.assertIn('물량산출서 집계 시트를 찾아', stages[-1])
        self.assertIn('확정된 불일치는 없습니다', md)                                           # 일관된 합성 도면이라 도면 안 불일치 없음
        self.assertIn('일치 4개 항목, 어긋난 항목 0개', md)                                    # 재료표 4개 항목이 집계와 모두 일치
        self.assertIn('정수 처리 2개 포함', md)                                                # 집계 합계 10.2 -> 내역서 11, 0.7 -> 1 (올림)
        self.assertEqual(r['pages_read'], 1)

    def test_difference_between_drawing_and_summary_is_reported(self):
        r = self.run_flow(self.fake(page_data(concrete='5.20')))
        md = r['markdown']
        self.assertIn('레미콘 25-21-120', md)
        self.assertIn('| 5.2 | 4.6 | 차이 |', md)

    def test_second_read_disagreement_is_uncertain_not_a_hard_difference(self):
        a, b = page_data(concrete='5.20'), page_data(concrete='4.60')                          # 한 번은 5.20 으로 한 번은 4.60 으로 읽음
        r = self.run_flow(self.fake(a, b))
        md = r['markdown']
        self.assertIn('② 판독이 불확실해', md)
        self.assertIn('판독 불확실', md)
        self.assertIn('1차 5.2 / 2차 4.6', md)
        self.assertNotIn('| 차이 |', md)                                                       # 단정적인 '차이'로 나오지 않는다

    def test_finding_only_in_one_read_is_listed_as_uncertain(self):
        a = page_data(callouts=[{'mark': '1', 'dia': 'H13', 'length': '4,600', 'count': '9'}])     # 한 번만 표기 불일치로 읽음
        b = page_data()
        r = self.run_flow(self.fake(a, b))
        self.assertIn('② 판독이 불확실해', r['markdown'])
        self.assertIn('두 번째 읽기에서는 나오지 않음', r['markdown'])
        self.assertNotIn('철근 상세도 표기 != 철근표 | 번호 1', r['markdown'].split('② 판독이 불확실해')[0])      # ①(확정)에는 없다

    def test_confirmed_drawing_finding_in_both_reads(self):
        a = page_data(callouts=[{'mark': '1', 'dia': 'H13', 'length': '4,600', 'count': '9'}])
        r = self.run_flow(self.fake(a, a))
        self.assertIn('① 도면 안의 불일치(두 번 읽어 확정)** (1건)', r['markdown'])
        self.assertIn('본수 표기 9 / 표 21', r['markdown'])

    def test_second_read_failure_is_noted_and_findings_are_unconfirmed(self):
        a = page_data(callouts=[{'mark': '1', 'dia': 'H13', 'length': '4,600', 'count': '9'}])
        r = self.run_flow(self.fake(a, None, 'RuntimeError'))
        self.assertTrue(any('두 번째 읽기에 실패' in n for n in r['notes']))
        self.assertIn('확인되지 않음', r['markdown'])

    def test_credits_error_stops_reading_with_the_reason(self):
        class Boom(Exception):
            kind = 'credits'
            user_message = 'AI 크레딧이 소진되었습니다. 충전 후 다시 시도해 주세요.'
        calls = []

        def read(path, idx):
            calls.append(idx)
            raise Boom()
        r = self.run_flow(read, pdf_pages=3)
        self.assertTrue(any('도면 읽기를 중단했습니다' in n and '크레딧' in n for n in r['notes']))
        self.assertLessEqual(len(calls), 3)
        self.assertEqual(r['pages'], [])

    def test_other_errors_skip_only_that_page(self):
        def read(path, idx):
            if idx == 1:
                raise RuntimeError('boom')
            return page_data(), page_data(), None
        r = self.run_flow(read, pdf_pages=3)
        self.assertEqual(len(r['pages']), 2)
        self.assertTrue(any('2쪽: 읽지 못했습니다' in n for n in r['notes']))

    def test_pages_without_tables_are_ignored(self):
        def read(path, idx):
            e = {'upright': True, 'title': '평면도', 'tables': [], 'rotation_used': 270}
            return e, e, None
        r = self.run_flow(read, pdf_pages=2)
        self.assertEqual(r['pages'], [])
        self.assertEqual(r['pages_read'], 2)

    def test_summary_sheets_in_other_layouts_are_listed_as_unread(self):
        r = self.run_flow(None, extra={'맨홀집계': [row(B='아무 표'), row(B='가', C=1)]})
        self.assertTrue(any('맨홀집계' in n and '읽지 못했습니다' in n for n in r['notes']))

    def test_without_bill_or_summary_sections_are_dropped_gracefully(self):
        r = self.run_flow(None, with_bill=False)
        self.assertNotIn('⑤', r['markdown'])
        d = [self.pdf('x.pdf')]
        r2 = dp.analyze_project(d, [], [], read_page=self.fake())
        self.assertIn('① 도면 안의 불일치', r2['markdown'])
        self.assertNotIn('③', r2['markdown'])

    def test_nothing_readable_gives_empty_or_notes_only(self):
        r = dp.analyze_project([], [], [])
        self.assertEqual(r['markdown'], '')
        r = dp.analyze_project([{'path': 'x.dwg', 'name': 'a.dwg'}], [], [])
        self.assertIn('PDF 로 출력', r['markdown'])


class CodexReviewFlowTests(FlowTests):
    """2026-12-05 Codex 검토 지적을 재현하는 시험."""

    def test_disagreement_is_uncertain_even_when_the_first_read_matched(self):
        a, b = page_data(concrete='4.60'), page_data(concrete='9.99')                         # 1차는 집계와 일치, 2차는 전혀 다른 값
        r = self.run_flow(self.fake(a, b))
        md = r['markdown']
        self.assertIn('판독 불확실', md.split('③')[1])
        self.assertIn('1차 4.6 / 2차 9.99', md)
        self.assertNotIn('일치 4개 항목', md)                                                  # 불확실한 항목을 '일치'로 세지 않는다

    def test_a_malformed_page_is_skipped_and_the_other_pages_continue(self):
        def read(path, idx):
            if idx == 1:
                return {'upright': True, 'tables': [{'name': '재료표', 'columns': ['공종', '규격', '단위', '수량'], 'rows': 5}]}, None, None      # 행 형식이 깨진 응답
            return page_data(), page_data(), None
        r = self.run_flow(read, pdf_pages=3)
        self.assertEqual(len(r['pages']), 2)                                                   # 깨진 쪽은 빠지고 나머지는 계속
        self.assertTrue(any('2쪽' in n and '형식이 올바르지 않은 표' in n for n in r['notes']), r['notes'])

    def test_partial_result_after_an_abort_is_labelled_as_partial(self):
        class Boom(Exception):
            kind = 'credits'
            user_message = 'AI 크레딧이 소진되었습니다.'

        def read(path, idx):
            if idx >= 1:
                raise Boom()
            return page_data(), page_data(), None
        r = self.run_flow(read, pdf_pages=3)
        self.assertIn('일부 쪽만', r['markdown'])
        self.assertTrue(r['partial'])


class UnitTests(unittest.TestCase):
    def test_base_name_pairs_summary_and_location_sheets(self):
        self.assertEqual(dp._base_name('집수정집계'), dp._base_name('집수정조서'))
        self.assertEqual(dp._base_name('종배수관 집계표'), '종배수관')


if __name__ == '__main__':
    unittest.main(verbosity=2)
