"""설계도서 검토 전체 흐름(/api/analyze/design_review) 시험. `python test_design_review.py`. 네트워크·키 불필요(Gemini 는 가짜).

확인하는 것: 내역서·물량산출서 엑셀을 프로그램이 대조해 보고서 맨 앞에 붙이는지, AI 가 실패해도 그 결과가 남는지,
진행 단계가 실제 단계로 보고되는지, 업로드한 임시 파일이 모두 지워지는지, 엑셀을 openpyxl 없이 읽는지(운영 서버에는 openpyxl 이 없다).
"""
import io
import json
import os
import tempfile
import time
import unittest
import zipfile

import requests

import app as appmod
import doc_extract
from test_font import KOREAN
import gemini_client as gc
from test_estimate_check import SIMPLE_HEAD, TWO_ROW_HEAD, make_xlsx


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
        # 실제 인터넷에 접속하지 않는다. 조달청·협회가 느린 날 시험이 제한 시간을 넘겨 가짜 경보가 났다(2027-01-01).
        self._request, self.net = requests.Session.request, []

        def no_network(session, method, url, **k):
            self.net.append(url.split('?')[0])
            raise requests.ConnectionError('시험에서는 외부에 접속하지 않는다')
        requests.Session.request = no_network
        self._rates, self._prices = appmod.overhead_rates.analyze, appmod.price_check.analyze
        appmod.overhead_rates.analyze = lambda *a, **k: {'markdown': '가짜 요율 대조', 'ai': ''}
        appmod.price_check.analyze = lambda *a, **k: {'markdown': '가짜 단가 대조', 'ai': ''}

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
        self._kcsc = appmod.kcsc_live.build                                    # 실제 접속을 하지 않는다
        self.kcsc_args = []

        def fake_kcsc(text, project_name=''):
            self.kcsc_args.append(text)
            return {'context': '[KCS 11 70 10 록볼트 (2025년 판)] 시험 원문', 'used': [('KCS117010', '록볼트', '2025')], 'names': None, 'note': ''}
        appmod.kcsc_live.build = fake_kcsc
        self._names = appmod.kcsc_live.known_names
        appmod.kcsc_live.known_names = lambda: {'KDS644520': ('방파제', '2024-12')}
        self.ai_error = None

        def fake_generate(contents, **k):
            self.prompts.append(contents[-1] if isinstance(contents, list) else contents)
            if self.ai_error:
                raise self.ai_error
            return FakeResp(self.ai_text), 'fake-model'
        gc.generate_with_fallback = fake_generate
        self._count, self.tokens = gc.count_tokens, None
        gc.count_tokens = lambda *x, **k: self.tokens

    def tearDown(self):
        gc.count_tokens = self._count
        for k, v in self._orig.items():
            setattr(appmod, k, v)
        gc.generate_with_fallback = self._gen
        appmod.kcsc_live.build = self._kcsc
        appmod.kcsc_live.known_names = self._names
        tempfile.mkstemp = self._mkstemp
        requests.Session.request = self._request
        appmod.overhead_rates.analyze, appmod.price_check.analyze = self._rates, self._prices
        self.assertEqual(self.net, [], '시험이 외부에 접속하려 했다')
        for f in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, f))
        os.rmdir(self.dir)

    def xlsx(self, name, rows):
        p = os.path.join(self.dir, name)
        make_xlsx(p, {'시트': [SIMPLE_HEAD] + rows})
        return p

    def run_review(self, files, notes='', modes='[]'):
        data = {'projectName': '시험 공사', 'projectDomain': 'civil', 'reviewModes': modes, 'additionalNotes': notes}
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
        self.assertTrue(res.startswith('## 📌 먼저 볼 것'))
        self.assertLess(res.index('## 📌 먼저 볼 것'), res.index('## 📂 서류를 어디까지 읽었나'))
        self.assertLess(res.index('## 🧮 프로그램 검산·대조 결과'), res.index('🤖 AI 설계도서 검토 의견'))
        self.assertIn('수량 차이 1개', res)
        self.assertIn('방수', res)                                           # 내역서에만 있는 항목
        self.assertIn('어긋난 줄은 없습니다', res)                           # 되메우기 4 x 100 = 400, 기재 399 는 절사 허용 범위(1.5원)라 오류로 치지 않는다
        self.assertTrue(res.index('프로그램 검산') < res.index('AI 설계도서 검토 의견') < res.index('## AI 의견'))
        self.assertTrue(res.index('AI 설계도서 검토 의견') < res.index('이 아래는 AI가 쓴 의견입니다') < res.index('## AI 의견'))      # 프로그램이 확인하지 않은 AI 표를 프로그램 결과로 오해하지 않게 하는 고정 안내
        prompt = self.prompts[0]
        self.assertIn('프로그램이 직접 계산한 내역서·물량산출서 검산/대조 결과', prompt)
        self.assertIn('터파기', prompt)
        self.assertIn('다시 계산하거나 바꾸지 말고', prompt)
        self.assertIn('원인을 추정하지 마십시오', prompt)                    # 2026-12-08: AI 가 '구간 누락 추정'·'50% 누락' 같은 근거 없는 원인을 쓰지 않게

    def test_ai_failure_still_returns_the_code_check_with_a_clear_reason(self):
        self.ai_error = gc.as_gemini_error(RuntimeError('402 RESOURCE_EXHAUSTED prepayment credits are depleted'))
        d = self.run_review(self.files())
        self.assertEqual(d['status'], 'completed')
        self.assertIn('프로그램 검산', d['result'])
        self.assertIn('수량 차이 1개', d['result'])
        self.assertIn('🔴 [오류]', d['result'])
        self.assertIn('크레딧', d['result'])                                  # 원인(크레딧 소진)이 화면에 나온다

    def test_construction_standards_go_to_the_prompt_and_unseen_ones_are_marked(self):
        self.ai_text = 'KCS 11 70 10과 KCS 14 20 10에 따름'
        res = self.run_review(self.files())['result']
        self.assertIn('시험 원문', self.prompts[0])
        self.assertIn('터파기', self.kcsc_args[0])
        self.assertIn('.xlsx', self.kcsc_args[0])                              # 파일 이름도 공종을 고르는 데 쓴다
        self.assertIn('KCS 11 70 10과 KCS 14 20 10 (⚠️ 원문 미확인)에', res)
        self.assertIn('| KCS 11 70 10 | 록볼트 | 2025년 판 |', res)

    def test_overhead_rates_are_checked_only_when_asked(self):
        orig, calls = appmod.overhead_rates.analyze, []

        def fake(inputs, domain='', law_key='', finds=None):
            calls.append(domain)
            if len(calls) > 1:
                raise RuntimeError('x')
            return {'markdown': '시험 제비율 표', 'ai': '시험 제비율 AI'}
        appmod.overhead_rates.analyze = fake
        try:
            self.assertNotIn('제비율', self.run_review(self.files())['result'])
            self.assertEqual(calls, [])
            res = self.run_review(self.files(), modes='["cost"]')['result']
            self.assertIn('시험 제비율 표', res)
            self.assertIn('시험 제비율 AI', self.prompts[-1])
            self.assertNotIn('2023-49', self.prompts[-1])                      # 코드에 적혀 있던 옛 요율은 더 쓰지 않는다
            d = self.run_review(self.files(), modes='["cost"]')
            self.assertEqual(d['status'], 'completed')
            self.assertIn('제비율 대조 중 오류', d['result'])
        finally:
            appmod.overhead_rates.analyze = orig

    def test_review_date_is_today_not_a_guess(self):
        orig = appmod.report_date.today
        appmod.report_date.today = lambda: '2030년 1월 2일'
        try:
            self.ai_text = '**검토 일자 :** 2026년 4월\n\n## AI 의견'
            res = self.run_review(self.files())['result']
        finally:
            appmod.report_date.today = orig
        self.assertIn('검토 일자(오늘): 2030년 1월 2일', self.prompts[0])
        self.assertIn('**검토 일자 :** 2030년 1월 2일', res)
        self.assertNotIn('2026년 4월', res)

    def test_unit_cost_check_goes_to_report_and_prompt(self):
        orig = appmod.unit_cost_check.analyze
        appmod.unit_cost_check.analyze = lambda inputs, text='', finds=None: {'markdown': '시험 산근 표', 'ai': '시험 산근 AI'}
        try:
            self.assertNotIn('시험 산근', self.run_review(self.files())['result'])
            self.assertIn('시험 산근 표', self.run_review(self.files(), modes='["cost"]')['result'])
            self.assertIn('시험 산근 AI', self.prompts[-1])
            appmod.unit_cost_check.analyze = lambda inputs, text='', finds=None: 1 / 0
            d = self.run_review(self.files(), modes='["cost"]')
            self.assertEqual(d['status'], 'completed')
            self.assertIn('산근) 점검 중 오류', d['result'])
        finally:
            appmod.unit_cost_check.analyze = orig

    def test_volume_check_goes_to_report_and_prompt(self):
        orig = appmod.volume_check.analyze
        appmod.volume_check.analyze = lambda est, qty, changes=None, finds=None: '시험 부피 표'
        try:
            self.assertIn('시험 부피 표', self.run_review(self.files(), modes='["cost"]')['result'])
            self.assertIn('시험 부피 표', self.prompts[-1])
            appmod.volume_check.analyze = lambda est, qty, changes=None, finds=None: 1 / 0
            d = self.run_review(self.files(), modes='["cost"]')
            self.assertEqual(d['status'], 'completed')
            self.assertIn('부피 환산을 두 번 한 곳을 찾는 중 오류', d['result'])
        finally:
            appmod.volume_check.analyze = orig

    def test_cost_sheet_goes_to_report_and_prompt(self):
        orig = appmod.cost_sheet.analyze
        appmod.cost_sheet.analyze = lambda est, compare=None, extra=(), finds=None: '시험 원가 표'
        try:
            self.assertIn('시험 원가 표', self.run_review(self.files(), modes='["cost"]')['result'])
            self.assertIn('시험 원가 표', self.prompts[-1])
            appmod.cost_sheet.analyze = lambda est, compare=None, extra=(), finds=None: 1 / 0
            d = self.run_review(self.files(), modes='["cost"]')
            self.assertEqual(d['status'], 'completed')
            self.assertIn('원가계산서를 다시 계산하는 중 오류', d['result'])
        finally:
            appmod.cost_sheet.analyze = orig

    def test_quantity_difference_stays_in_the_summary_when_cost_sheet_fails(self):
        orig = appmod.cost_sheet.analyze

        def fail(est, compare=None, extra=(), finds=None):
            finds.append({'bad': 1})                                           # 적다가 고장 난 점검의 것은 버린다
            raise RuntimeError('x')
        appmod.cost_sheet.analyze = fail
        try:
            res = self.run_review(self.files(), modes='["cost"]')['result']
        finally:
            appmod.cost_sheet.analyze = orig
        top = res[:res.index('## 📂')]
        self.assertIn('수량: 터파기 10 → 12 m3', top)
        self.assertIn('건너뛴 점검이 있습니다: 💰', top)

    def test_hangul_report_is_given_to_the_end(self):
        body = ''.join(f'{i}. 가상 사면 정비 계획을 검토하였다.\n' for i in range(3000)) + '마지막 줄 표시 7.77'
        name = os.path.join(self.dir, 'x.hwpx')
        with zipfile.ZipFile(name, 'w') as z:
            z.writestr('Contents/section0.xml', '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">' + ''.join(f'<hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p>' for t in body.split('\n')) + '</hs:sec>')
        orig = appmod.doc_consistency.analyze
        appmod.doc_consistency.analyze = lambda *a, **k: {'markdown': ''}
        try:
            send = lambda: self.run_review([('file_report', name, '보고서.hwpx')])['result']
            res = send()
            self.assertIn('마지막 줄 표시 7.77', self.prompts[-1])
            self.assertIn('끝까지 전달(그림과 사진은 보지 못함)', res)
            self.tokens = 2_000_000                                          # 한도를 넘으면 줄여서 부른다
            n = len(self.prompts)
            self.assertIn('끝까지 전달', send())
            self.assertEqual(len(self.prompts), n + 1)
            self.tokens, self.ai_error = None, gc.GeminiError('bad_request', '거절')
            n = len(self.prompts)
            self.assertIn('AI 검토를 하지 못함', send())
            self.assertEqual(len(self.prompts), n + 3)                       # 거절되면 줄여서 두 번 더
            self.ai_error = gc.GeminiError('too_long', '분량 한도를 넘었습니다')
            n = len(self.prompts)
            res = send()
            self.assertEqual(len(self.prompts), n + 3)                       # 한도를 넘어도 줄여서 다시 부른다
            self.assertLess(res.index('**실패한 까닭:** 분량 한도를 넘었습니다'), res.index('## 📂 서류마다 읽은 범위'))
            self.ai_error = gc.GeminiError('credits', '잔액 없음')
            n = len(self.prompts)
            self.assertIn('잔액 없음', send())
            self.assertEqual(len(self.prompts), n + 1)
        finally:
            appmod.doc_consistency.analyze = orig

    def test_report_says_what_was_not_read(self):
        res = self.run_review(self.files())['result']
        self.assertLess(res.index('## 📂 서류를 어디까지 읽었나'), res.index('## 🧮'))
        self.assertLess(res.index('AI 의견'), res.index('## 📂 서류마다 읽은 범위'))
        bad = os.path.join(self.dir, 'm.txt')
        with open(bad, 'w') as f:
            f.write('가상 수량 메모')
        d = self.run_review([('file_quantity', bad, '메모.txt'), ('file_quantity', bad, '메모.txt')])
        self.assertIn('"메모.txt": 엑셀(.xlsx)이 아니라 **프로그램이 금액·수량을 검산하지 않았습니다.**', d['result'])
        self.assertIn('"메모 (2번째).txt"', d['result'])
        orig = appmod.read_scope.collect
        appmod.read_scope.collect = lambda *a: 1 / 0
        try:
            d = self.run_review(self.files())
        finally:
            appmod.read_scope.collect = orig
        self.assertEqual(d['status'], 'completed')
        self.assertIn('읽은 범위를 정리하는 중 오류', d['result'])

    def test_failed_earthwork_check_is_announced(self):
        import pymupdf
        p = os.path.join(self.dir, 'q.pdf')
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), 'plain text only here')
            doc.save(p)
        self.assertIn('토공량계산서로 읽히지 않아 **프로그램이 검산하지 않음**', self.run_review([('file_quantity', p, 'q.pdf')])['result'])
        orig = appmod._earthwork_report
        appmod._earthwork_report = lambda *a: 1 / 0
        try:
            res = self.run_review([('file_quantity', p, 'q.pdf')])['result']
        finally:
            appmod._earthwork_report = orig
        self.assertIn('검산하는 중 오류가 나', res)
        self.assertIn('토공량계산서 검산을 하지 못함', res)

    def test_formats_the_ai_refuses_are_not_uploaded(self):
        for n in ('a.hwp', 'a.HWPX', 'a.xlsm'):
            with self.assertRaises(ValueError):
                self._orig['upload_file_for_gemini'](n)

    def test_review_continues_when_standards_crash(self):
        def boom(*a, **k):
            raise RuntimeError('x')
        appmod.kcsc_live.build = boom
        d = self.run_review(self.files())
        self.assertEqual(d['status'], 'completed')
        self.assertIn('원문을 받는 중 오류', d['result'])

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
        self.assertEqual(d['result'].split('\n\n### 📚')[0].split('원본 도면·엑셀로 확인하세요.\n\n')[1], self.ai_text)              # 맨 뒤에는 쓴 국가건설기준 목록이 붙는다
        self.assertNotIn('프로그램이 직접 계산', self.prompts[0])

    def test_evidence_of_the_ai_is_checked_against_the_documents(self):
        txt = os.path.join(self.dir, 'ev.txt')
        with open(txt, 'w', encoding='utf-8') as f:
            f.write('가상 비탈면 면적은 12.5 m × 8.0 m = 110.0 ㎡ 이다.')
        items = [{'번호': 1, '지적': '면적', '원문': ['비탈면 면적은 12.5 m × 8.0 m = 110.0 ㎡'], '계산': [{'식': '12.5*8', '적힌값': '110.0'}]},
                 {'번호': 2, '지적': '지어낸 것', '원문': ['터널 길이는 300 m 이다'], '계산': []}]
        self.ai_text = '## 의견\n- 🔴 면적 [근거 1]\n- 🟡 터널 [근거 2]\n```json\n' + json.dumps(items, ensure_ascii=False) + '\n```'
        res = self.run_review([('file_report', txt, '보고서.txt')])['result']
        self.assertIn('지적의 근거', self.prompts[0])
        self.assertIn('면적 [근거 1: ✅ 원문 확인, 계산도 다름 확인]', res)
        self.assertIn('터널 [근거 2: ⚠️ 원문에서 찾지 못함]', res)
        self.assertNotIn('```json', res)
        self.ai_text = '## 의견\n- 🔴 면적'
        self.assertIn('근거 목록을 내지 않아', self.run_review([('file_report', txt, '보고서.txt')])['result'])

    def test_opinions_are_searched_in_the_other_documents(self):
        from unittest import mock
        rep, dxf = os.path.join(self.dir, 'op.txt'), os.path.join(self.dir, 'd.dxf')
        with open(rep, 'w', encoding='utf-8') as f:
            f.write('심의 의견 조치계획서 가상 공사')
        with open(dxf, 'w') as f:
            f.write('0\nEOF\n')
        got = {}

        def fake(docs, others, **k):
            got.update(docs=[d['name'] for d in docs], others={o['name']: o['text'] for o in others}, there=all(os.path.exists(d['path']) for d in docs), paths=[d['path'] for d in docs])
            return {'markdown': '| 의견 | 가짜 표 |'}
        with mock.patch.object(appmod.review_actions, 'analyze', fake), mock.patch.object(appmod.dxf_tables, 'take_lines', lambda p: ['경관등 2개소']):
            plan = self.xlsx('plan.xlsx', [['심의의견', None, '조치계획', 1, 1, 1]])
            d = self.run_review([('file_report', rep, '보고서.txt'), ('file_report', plan, '조치계획.xlsx'), ('file_drawing', dxf, '평면도.dxf')] + self.files())
        self.assertEqual(got['docs'], ['보고서.txt', '조치계획.xlsx'])
        self.assertEqual(got['others']['평면도.dxf'], '경관등 2개소')
        self.assertIn('터파기', got['others']['내역서.xlsx'])
        self.assertTrue(got['there'])
        self.assertFalse(any(os.path.exists(p) for p in got['paths']))                    # 올린 서류를 남기지 않는다
        self.assertIn('## 🗂️ VE·심의·자문 의견이 반영됐는지', d['result'])
        self.assertIn('가짜 표', self.prompts[0])

    def test_standard_check_runs_with_report_only(self):
        txt = os.path.join(self.dir, 's.txt')
        with open(txt, 'w', encoding='utf-8') as f:
            f.write('가상 방파제 설계\n콘크리트와 사석 0.55\n자료: KDS 64 45 20:2017\n방파제 소파블록 방파제 피복석')
        d = self.run_review([('file_report', txt, '보고서.txt')])
        self.assertIn('## 📏 기준값 ↔ 설계값', d['result'])
        self.assertIn('0.55 — 보고서.txt', d['result'])
        self.assertIn('2017년 판', d['result'])
        orig, appmod.standard_check.analyze = appmod.standard_check.analyze, None                   # 고장 나도 검토는 계속한다
        try:
            with open(txt, 'w', encoding='utf-8') as f:
                f.write('방파제')
            d = self.run_review([('file_report', txt, '보고서.txt')])
        finally:
            appmod.standard_check.analyze = orig
        self.assertEqual(d['status'], 'completed')
        self.assertIn('맞춰 보는 중 오류', d['result'])

    def test_ai_gets_the_table_and_contradiction_is_warned(self):
        txt = os.path.join(self.dir, 'w.txt')
        with open(txt, 'w', encoding='utf-8') as f:
            f.write('가상 방파제 설계\n콘크리트와 사석 0.55\n방파제 소파블록 방파제 피복석')
        d = self.run_review([('file_report', txt, '보고서.txt')])
        self.assertIn('기준값 ↔ 설계값 대조 결과', self.prompts[0])
        self.assertIn('0.55 — 보고서.txt', self.prompts[0])
        self.assertNotIn('대조표와 다릅니다', d['result'])
        self.ai_text = '### 🟢 [적정 및 우수 반영 사항]\n- 마찰계수 0.55를 적정하게 적용함'
        d = self.run_review([('file_report', txt, '보고서.txt')])
        self.assertIn('대조표와 다릅니다: 마찰계수(콘크리트와 사석)', d['result'])

    def test_old_xls_is_explained_not_ignored(self):
        old = os.path.join(self.dir, 'o.xls')
        with open(old, 'wb') as f:
            f.write(b'xx')
        d = self.run_review([('file_estimate', old, '옛내역서.xls')])
        self.assertIn('.xls', d['result'])
        self.assertIn('xlsx', d['result'])


class DrawingFlowTests(FlowBase):
    """도면 PDF + 물량산출서 + 내역서를 함께 올리는 전체 흐름(AI 는 가짜). 실제 도면 대조 로직은 test_drawing_pipeline.py 에서 시험한다."""

    def setUp(self):
        super().setUp()
        try:
            import pymupdf
        except Exception:
            self.skipTest('pymupdf 를 쓸 수 없음')
        import drawing_pipeline as dp
        from test_drawing_pipeline import page_data
        self.dp, self.page_data = dp, page_data
        self._read = dp._default_read_page
        self.reads = []

        def fake_read(path, idx):
            self.reads.append(idx)
            d = self.page_data(callouts=[{'mark': '1', 'dia': 'H13', 'length': '4,600', 'count': '9'}])
            return d, d, None
        dp._default_read_page = fake_read

    def tearDown(self):
        self.dp._default_read_page = self._read
        super().tearDown()

    def files(self, with_pdf=True):
        import pymupdf
        from test_quantity_summary import location_rows, summary_rows
        out = []
        if with_pdf:
            doc = pymupdf.open()
            doc.new_page(width=420, height=297)
            p = os.path.join(self.dir, 'd.pdf')
            doc.save(p)
            doc.close()
            out.append(('file_drawing', p, '집수정상세도.pdf'))
        q = os.path.join(self.dir, 'q.xlsx')
        make_xlsx(q, {'집수정집계': summary_rows(), '집수정조서': location_rows()})
        b = os.path.join(self.dir, 'b.xlsx')
        make_xlsx(b, {'내역서': TWO_ROW_HEAD + [['5.집 수 정 설 치', None, 0, None, 0, 500, 0, 100, 0, 200, 0, 200],
                                                  ['레미콘타설(펌프카)', '철 근', 11, '㎥', 100, 1100, 100, 1100, 0, 0, 0, 0],
                                                  ['레미콘타설(펌프카)', '무 근', 1, '㎥', 100, 100, 100, 100, 0, 0, 0, 0]]})
        return out + [('file_quantity', q, '배수공.xlsx'), ('file_estimate', b, '내역서.xlsx')]

    def test_drawing_comparison_section_is_attached_after_the_spreadsheet_check(self):
        d = self.run_review(self.files())
        self.assertEqual(d['status'], 'completed', d)
        res = d['result']
        self.assertIn('## 🧮 프로그램 검산·대조 결과', res)
        self.assertIn('## 📐 도면 ↔ 물량산출서 ↔ 내역서 대조', res)
        self.assertTrue(res.index('## 🧮') < res.index('## 📐') < res.index('AI 설계도서 검토 의견') < res.index('## AI 의견'))
        self.assertIn('본수 표기 9 / 표 21', res)                                              # 도면 안 불일치(두 번 읽어 확정)
        self.assertEqual(self.reads, [0])
        prompt = self.prompts[0]
        self.assertIn('프로그램이 직접 계산한 도면 대조 결과', prompt)
        self.assertIn('도면 이미지를 직접 보고 개략 물량을 산출하는 표는 만들지 마십시오', prompt)      # AI 눈대중 물량 표 대신 프로그램 결과 사용
        self.assertIn('첨부된 도면·PDF·이미지에서 직접 읽은 수량', prompt)                       # "도면 수량" 칸에는 프로그램 결과의 값만(2026-12-07 사항지구 보고서에서 AI 가 읽은 수량이 프로그램 계산처럼 보였다)
        self.assertIn('프로그램 미확인', prompt)
        self.assertIn('엑셀 수식 오류 칸', prompt)

    def test_stage_reports_drawing_pages_and_temp_files_are_removed(self):
        self.run_review(self.files())
        time.sleep(0.2)
        self.assertTrue(any('도면 1/1쪽' in s for s in self.stages), self.stages)
        self.assertEqual([p for p in self.temp_paths if os.path.exists(p)], [])

    def test_spreadsheets_without_drawings_still_get_summary_and_bill_checks(self):
        d = self.run_review(self.files(with_pdf=False))
        res = d['result']
        self.assertIn('## 📐 도면 ↔ 물량산출서 ↔ 내역서 대조', res)
        self.assertIn('④ 물량산출서 집계 시트 점검', res)
        self.assertIn('⑤ 물량산출서 집계 합계 ↔ 내역서', res)
        self.assertEqual(self.reads, [])

    def test_a_crash_in_the_drawing_step_does_not_stop_the_review(self):
        orig = self.dp.analyze_project
        self.dp.analyze_project = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            d = self.run_review(self.files())
        finally:
            self.dp.analyze_project = orig
        self.assertEqual(d['status'], 'completed')
        self.assertIn('도면 대조 중 오류가 나 건너뛰었습니다', d['result'])
        self.assertIn('## AI 의견', d['result'])
        time.sleep(0.2)
        self.assertEqual([p for p in self.temp_paths if os.path.exists(p)], [])

    def test_cad_drawings_are_explained(self):
        dwg = os.path.join(self.dir, 'a.dwg')
        with open(dwg, 'wb') as f:
            f.write(b'AC1015')
        d = self.run_review([('file_drawing', dwg, '도면.dwg')])
        self.assertIn('DXF(ASCII) 로 저장', d['result'])
        self.assertEqual(self.reads, [])

    def test_a_dxf_drawing_is_read_by_code_and_never_sent_to_the_ai(self):
        import test_dxf_tables as td
        self.dp._default_read_page = self._read                                     # 이 시험은 가짜 읽기를 쓰지 않고 진짜 DXF 읽기를 거친다
        uploads = []
        appmod.upload_file_for_gemini = lambda path, display_name=None, **k: uploads.append(display_name) or (_ for _ in ()).throw(RuntimeError('x'))
        body = td.SheetTests.sheet(self, 0, '9-1', '1.0 X 1.0 X 0.8', '0.050')
        p = os.path.join(self.dir, 'd.dxf')
        with open(p, 'w', encoding='utf-8') as f:
            f.write(td.dxf(body))
        d = self.run_review([('file_drawing', p, '집수정.dxf')])
        self.assertEqual(d['status'], 'completed')
        self.assertIn('재료표 철근량 != 철근표', d['result'])
        self.assertEqual(uploads, [])                                              # CAD 파일은 Gemini 로 올리지 않는다

    def test_without_any_comparable_input_the_report_is_just_the_ai_text(self):
        txt = os.path.join(self.dir, 'r.txt')
        with open(txt, 'w', encoding='utf-8') as f:
            f.write('설계보고서')
        d = self.run_review([('file_report', txt, '보고서.txt')])
        self.assertEqual(d['result'].split('\n\n### 📚')[0].split('원본 도면·엑셀로 확인하세요.\n\n')[1], self.ai_text)              # 맨 뒤에는 쓴 국가건설기준 목록이 붙는다
        self.assertNotIn('도면 대조 결과', self.prompts[0])


class EarthworkFlowTests(FlowBase):
    """물량산출서 칸에 토공량계산서 PDF 를 올리면 프로그램이 검산해 보고서 앞쪽에 붙인다. 계산 자체는 test_earthwork_check.py 에서 시험한다."""

    FONT = KOREAN

    def setUp(self):
        super().setUp()
        if not os.path.exists(self.FONT):
            self.skipTest('한글 글꼴 없음')

    def pdf(self, name, pages):
        import pymupdf
        doc = pymupdf.open()
        for t in pages:
            pg = doc.new_page(width=1400, height=900)
            pg.insert_font(fontname='kr', fontfile=self.FONT)
            y = 30
            for ln in t.split('\n'):
                pg.insert_text((20, y), ln, fontname='kr', fontsize=6)
                y += 9
        doc.subset_fonts()
        p = os.path.join(self.dir, name)
        doc.save(p)
        doc.close()
        return p

    def test_earthwork_pdf_in_quantity_slot_is_checked_and_removed(self):
        from test_earthwork_check import make_pages
        pages, _ = make_pages(mutate=('0+05.8000', 0, 3.0))
        q = self.xlsx('q.xlsx', [['터파기', None, 'm3', 12, None, None]])
        d = self.run_review([('file_quantity', self.pdf('t.pdf', pages), '토공량계산서.pdf'), ('file_quantity', q, '물량산출서.xlsx')])
        self.assertEqual(d['status'], 'completed', d)
        res = d['result']
        self.assertIn('## 🏗️ 토공량·토량운반 계산서 검산', res)
        self.assertIn('0+05.8000', res)                                       # 틀린 줄이 사실(숫자 차이)로 나온다
        self.assertTrue(res.index('## 🧮') < res.index('## 🏗️') < res.index('AI 설계도서 검토 의견'))
        self.assertTrue(any('토공량계산서를 프로그램으로 검산' in s for s in self.stages), self.stages)
        time.sleep(0.2)
        self.assertEqual([p for p in self.temp_paths if os.path.exists(p)], [])

    def test_unreadable_spreadsheet_is_announced_in_the_report(self):
        from test_earthwork_check import make_pages
        pages, _ = make_pages()
        bad = os.path.join(self.dir, 'bad.xlsx')
        with open(bad, 'wb') as f:
            f.write(b'not a zip')
        d = self.run_review([('file_quantity', self.pdf('t.pdf', pages), '토공량계산서.pdf'), ('file_quantity', bad, '깨진.xlsx')])
        self.assertEqual(d['status'], 'completed', d)
        self.assertIn('엑셀 "깨진.xlsx"는 읽지 못했거나', d['result'])

    def xsection_pdf(self, name, n=1):
        import pymupdf
        doc = pymupdf.open()
        pg = doc.new_page(width=842, height=1191)
        for i in range(n):
            x = 50 + 130 * i
            pg.draw_rect(pymupdf.Rect(x, 100, x + 116.9, 100 + 191.3), width=0.84)
        p = os.path.join(self.dir, name)
        doc.save(p)
        doc.close()
        return p

    def test_cross_section_pdf_is_compared_with_the_earthwork_sheet(self):
        import json
        import xsection_check
        from test_earthwork_check import make_pages
        pages, _ = make_pages()
        calls = []

        def fake(png, prompt, level):
            calls.append(level)
            vals = {k: '' for k in xsection_check.KEYS}
            vals['흙깎기·토사'] = '5.43'                                         # 계산서(합성)의 0+01.5000 토사는 6.0
            return json.dumps({'upright': True, 'station': '0+1.50', 'values': vals}, ensure_ascii=False)
        orig = xsection_check._generate_default
        xsection_check._generate_default = fake
        orig_min = xsection_check.FOREIGN_MIN_CELLS
        xsection_check.FOREIGN_MIN_CELLS = 100                                   # 같은 표 두 개뿐이라 "파일 전체 불일치" 요약이 끼어들지 않게
        try:
            d = self.run_review([('file_quantity', self.pdf('t.pdf', pages), '토공량계산서.pdf'),
                                 ('file_drawing', self.xsection_pdf('x.pdf', 2), '횡단면도.pdf')])
        finally:
            xsection_check._generate_default = orig
            xsection_check.FOREIGN_MIN_CELLS = orig_min
        self.assertEqual(d['status'], 'completed', d)
        res = d['result']
        self.assertIn('## 📐 횡단면도 수량 표 ↔ 토공량계산서 단면적 대조', res)
        self.assertIn('5.43', res)
        self.assertTrue(res.index('🏗️') < res.index('📐 횡단면도') < res.index('AI 설계도서 검토 의견'))
        self.assertEqual(calls.count('low'), 2)                              # 표마다 두 번(해상도·설정을 바꿔)
        self.assertTrue(any('횡단면도 표 1/2' in s for s in self.stages), self.stages)
        time.sleep(0.2)
        self.assertEqual([p for p in self.temp_paths if os.path.exists(p)], [])

    def test_cross_section_without_earthwork_sheet_makes_no_ai_call(self):
        import xsection_check
        calls = []
        orig = xsection_check._generate_default
        xsection_check._generate_default = lambda *a, **k: calls.append(1)
        try:
            d = self.run_review([('file_drawing', self.xsection_pdf('x.pdf', 2), '횡단면도.pdf')])
        finally:
            xsection_check._generate_default = orig
        self.assertEqual(d['status'], 'completed', d)
        self.assertEqual(calls, [])
        self.assertIn('토공량계산서(글자 PDF)를 물량산출서 칸에 같이 올리지 않아', d['result'])

    def test_other_pdf_in_quantity_slot_is_ignored(self):
        p = self.pdf('x.pdf', ['공사 개요\n일반 문서입니다'])
        d = self.run_review([('file_quantity', p, '설명.pdf')])
        self.assertEqual(d['status'], 'completed', d)
        self.assertNotIn('계산서 검산', d['result'])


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

    def test_upload_page_does_not_offer_old_xls(self):
        html = appmod.app.test_client().get('/design_review').get_data(as_text=True)
        self.assertNotRegex(html, r'accept="[^"]*\.xls[,"]')
        self.assertIn('.xlsx로 저장해 올려 주세요', html)

    def test_old_xls_gets_a_clear_message(self):
        p = os.path.join(self.dir, 'o.xls')
        with open(p, 'wb') as f:
            f.write(b'x')
        self.assertIn('.xlsx', doc_extract.extract_text_from_file(p))


if __name__ == '__main__':
    unittest.main(verbosity=2)
