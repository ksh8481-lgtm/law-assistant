"""설계도서 검토 전체 흐름(/api/analyze/design_review) 시험. `python test_design_review.py`. 네트워크·키 불필요(Gemini 는 가짜).

확인하는 것: 내역서·물량산출서 엑셀을 프로그램이 대조해 보고서 맨 앞에 붙이는지, AI 가 실패해도 그 결과가 남는지,
진행 단계가 실제 단계로 보고되는지, 업로드한 임시 파일이 모두 지워지는지, 엑셀을 openpyxl 없이 읽는지(운영 서버에는 openpyxl 이 없다).
"""
import io
import os
import tempfile
import time
import unittest

import app as appmod
import doc_extract
import gemini_client as gc
from test_estimate_check import SIMPLE_HEAD, make_xlsx


class FakeResp:
    def __init__(self, text):
        self.text = text


class FlowBase(unittest.TestCase):
    def setUp(self):
        self.http = appmod.app.test_client()
        self.dir = tempfile.mkdtemp()
        self.prompts, self.stages, self.temp_paths = [], [], []
        self._orig = {k: getattr(appmod, k) for k in ('upload_file_for_gemini', 'verify_law_citations_via_search', '_dr_stage')}
        self._gen = gc.generate_with_fallback
        self._mkstemp = tempfile.mkstemp

        def fake_upload(path, display_name=None, **k):
            raise RuntimeError('no upload in test')
        appmod.upload_file_for_gemini = fake_upload
        appmod.verify_law_citations_via_search = lambda t, *a, **k: t
        real_stage = appmod._dr_stage

        def spy_stage(job_id, text):
            self.stages.append(text)
            real_stage(job_id, text)
        appmod._dr_stage = spy_stage

        def spy_mkstemp(*a, **k):
            fd, path = self._mkstemp(*a, **k)
            self.temp_paths.append(path)
            return fd, path
        tempfile.mkstemp = spy_mkstemp
        self.ai_text = '## AI 의견\n- 🟢 적정'
        self.ai_error = None

        def fake_generate(contents, **k):
            self.prompts.append(contents[-1] if isinstance(contents, list) else contents)
            if self.ai_error:
                raise self.ai_error
            return FakeResp(self.ai_text), 'fake-model'
        gc.generate_with_fallback = fake_generate

    def tearDown(self):
        for k, v in self._orig.items():
            setattr(appmod, k, v)
        gc.generate_with_fallback = self._gen
        tempfile.mkstemp = self._mkstemp
        for f in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, f))
        os.rmdir(self.dir)

    def xlsx(self, name, rows):
        p = os.path.join(self.dir, name)
        make_xlsx(p, {'시트': [SIMPLE_HEAD] + rows})
        return p

    def run_review(self, files, notes=''):
        data = {'projectName': '시험 공사', 'projectDomain': 'civil', 'reviewModes': '[]', 'additionalNotes': notes}
        for key, path, name in files:
            with open(path, 'rb') as f:
                data.setdefault(key, []).append((io.BytesIO(f.read()), name))
        r = self.http.post('/api/analyze/design_review', data=data, content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        jid = r.get_json()['jobId']
        for _ in range(200):
            d = self.http.get(f'/api/analyze/status/{jid}').get_json()
            if d.get('status') != 'processing':
                return d
            time.sleep(0.05)
        self.fail('시간 초과')


class DesignReviewFlowTests(FlowBase):
    def files(self):
        est = self.xlsx('e.xlsx', [['터파기', None, 'm3', 10, 100, 1000], ['되메우기', None, 'm3', 4, 100, 399], ['방수', None, 'm2', 7, 10, 70]])
        qty = self.xlsx('q.xlsx', [['터파기', None, 'm3', 12, None, None], ['되메우기', None, 'm3', 4, None, None]])
        return [('file_estimate', est, '내역서.xlsx'), ('file_quantity', qty, '물량산출서.xlsx')]

    def test_code_check_is_prepended_untouched_and_given_to_the_ai_as_fact(self):
        d = self.run_review(self.files())
        self.assertEqual(d['status'], 'completed', d)
        res = d['result']
        self.assertTrue(res.startswith('## 🧮 프로그램 검산·대조 결과'))
        self.assertIn('수량 차이 1개', res)
        self.assertIn('방수', res)                                           # 내역서에만 있는 항목
        self.assertIn('어긋난 줄은 없습니다', res)                           # 되메우기 4 x 100 = 400, 기재 399 는 절사 허용 범위(1.5원)라 오류로 치지 않는다
        self.assertTrue(res.index('프로그램 검산') < res.index('AI 설계도서 검토 의견') < res.index('## AI 의견'))
        prompt = self.prompts[0]
        self.assertIn('프로그램이 직접 계산한 내역서·물량산출서 검산/대조 결과', prompt)
        self.assertIn('터파기', prompt)
        self.assertIn('다시 계산하거나 바꾸지 말고', prompt)

    def test_ai_failure_still_returns_the_code_check_with_a_clear_reason(self):
        self.ai_error = gc.as_gemini_error(RuntimeError('402 RESOURCE_EXHAUSTED prepayment credits are depleted'))
        d = self.run_review(self.files())
        self.assertEqual(d['status'], 'completed')
        self.assertIn('프로그램 검산', d['result'])
        self.assertIn('수량 차이 1개', d['result'])
        self.assertIn('🔴 [오류]', d['result'])
        self.assertIn('크레딧', d['result'])                                  # 원인(크레딧 소진)이 화면에 나온다

    def test_stages_are_reported_in_order(self):
        self.run_review(self.files())
        joined = ' | '.join(self.stages)
        for needle in ('문서를 읽는 중', '프로그램으로 검산', '국가건설기준', 'AI가 검토 보고서', '법 조항 인용'):
            self.assertIn(needle, joined, needle)
        order = [next(i for i, s in enumerate(self.stages) if n in s) for n in ('문서를 읽는 중', '프로그램으로 검산', '국가건설기준', 'AI가 검토 보고서', '법 조항 인용')]
        self.assertEqual(order, sorted(order))

    def test_all_uploaded_temp_files_are_removed(self):
        self.run_review(self.files())
        time.sleep(0.2)
        leftover = [p for p in self.temp_paths if os.path.exists(p)]
        self.assertEqual(leftover, [])
        self.assertGreaterEqual(len(self.temp_paths), 2)

    def test_temp_files_are_removed_even_when_the_review_crashes(self):
        orig = appmod.estimate_check.analyze
        appmod.estimate_check.analyze = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            d = self.run_review(self.files())
        finally:
            appmod.estimate_check.analyze = orig
        self.assertEqual(d['status'], 'completed')                           # 코드 대조가 죽어도 AI 검토는 계속된다
        self.assertIn('코드 대조 중 오류', d['result'])
        time.sleep(0.2)
        self.assertEqual([p for p in self.temp_paths if os.path.exists(p)], [])

    def test_without_spreadsheets_the_report_is_just_the_ai_text(self):
        txt = os.path.join(self.dir, 'r.txt')
        with open(txt, 'w', encoding='utf-8') as f:
            f.write('설계보고서 본문')
        d = self.run_review([('file_report', txt, '보고서.txt')])
        self.assertEqual(d['result'], self.ai_text)
        self.assertNotIn('프로그램이 직접 계산', self.prompts[0])

    def test_old_xls_is_explained_not_ignored(self):
        old = os.path.join(self.dir, 'o.xls')
        with open(old, 'wb') as f:
            f.write(b'xx')
        d = self.run_review([('file_estimate', old, '옛내역서.xls')])
        self.assertIn('.xls', d['result'])
        self.assertIn('xlsx', d['result'])


class SpreadsheetReadingTests(FlowBase):
    def test_xlsx_text_is_read_without_openpyxl(self):
        import builtins
        real_import = builtins.__import__

        def no_openpyxl(name, *a, **k):
            if name.split('.')[0] == 'openpyxl':
                raise ImportError('openpyxl 없음(운영 서버와 같은 조건)')
            return real_import(name, *a, **k)
        p = self.xlsx('t.xlsx', [['터파기', '보통토사', 'm3', 120.5, 3200, 385600]])
        builtins.__import__ = no_openpyxl
        try:
            text = doc_extract.extract_text_from_file(p)
        finally:
            builtins.__import__ = real_import
        self.assertIn('터파기', text)
        self.assertIn('385600', text)
        self.assertIn('120.5', text)

    def test_old_xls_gets_a_clear_message(self):
        p = os.path.join(self.dir, 'o.xls')
        with open(p, 'wb') as f:
            f.write(b'x')
        self.assertIn('.xlsx', doc_extract.extract_text_from_file(p))


if __name__ == '__main__':
    unittest.main(verbosity=2)
