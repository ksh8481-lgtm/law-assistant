"""국가건설기준 연결 시험(가짜 응답만 사용, 접속·키 불필요)."""
import contextlib
import io
import os
import unittest
from unittest import mock

import requests

import kcsc_live as k

LIST = [{'codeType': c[:3], 'code': c[3:], 'name': n, 'version': '2025'} for c, n in
        (('KCS117010', '록볼트'), ('KDS117015', '비탈면 보강공법'), ('KCS142010', '일반콘크리트'), ('KCS142000', '콘크리트공사'))]
LIST.append({'codeType': 'LHCS', 'code': '117010', 'name': '기관 시방서', 'version': '2020'})


def doc(code, clauses):
    return [{'code': code, 'name': '이름' + code, 'version': '2025', 'list': [{'title': t, 'contents': c} for t, c in clauses]}]


class Resp:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        if self.data is None:
            raise ValueError('x')
        return self.data


class Base(unittest.TestCase):
    def setUp(self):
        k._catalog.update(at=0.0, data=None)
        k._docs.clear()
        self.calls = []
        self.docs = {'KCS/117010': doc('117010', [('3.1 천공', '<p>3.1 천공</p>'), ('3.1 천공', '<p>(1) 록볼트 구멍 지름은 77 mm &lt; D</p>'), ('1.3 용어의 정의', '<p>록볼트 77 mm</p>')]),
                     'KDS/117015': doc('117015', [('4.1 보강', '<p>내용 없음</p>')])}
        env = mock.patch.dict(os.environ, {'KCSC_API_KEY': 'SECRET-KEY'})
        env.start()
        self.addCleanup(env.stop)
        get = mock.patch.object(k.requests, 'get', self.get)
        get.start()
        self.addCleanup(get.stop)

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        path = url.split('/OpenApi/')[1]
        return Resp(LIST) if path == 'CodeList' else Resp(self.docs.get(path[11:], {}))


class BuildTests(Base):
    def test_fetches_only_the_related_standards(self):
        r = k.build('락볼트 천공, Rock Bolt 설치', '비밀 공사명')
        self.assertEqual([u[0] for u in r['used']], ['KCS117010'])
        self.assertIn('록볼트 구멍 지름은 77 mm < D', r['context'])
        self.assertNotIn('용어의 정의', r['context'])
        self.assertIn('KDS 11 70 15', r['note'])                                  # 본문이 빈 기준은 쓴 것으로 치지 않는다
        self.assertNotIn('비밀', str(self.calls))                                  # 문서 내용·공사명은 보내지 않는다

    def test_cached(self):
        k.build('락볼트 락볼트')
        n = len(self.calls)
        k.build('락볼트 락볼트')
        self.assertEqual(len(self.calls), n + 1)                                   # 실패한 기준만 다시 받는다

    def test_no_key(self):
        with mock.patch.object(k, '_key', lambda: ''):
            r = k.build('락볼트 락볼트')
        self.assertEqual((r['used'], self.calls), ([], []))
        self.assertIn('인증키', r['note'])
        self.assertIn('기억으로 쓰지 마십시오', r['context'])

    def test_failures_never_show_the_key(self):
        def boom(url, params=None, timeout=None):
            raise requests.ConnectionError(f'{url}?key={params["key"]}')
        for fake in (boom, lambda *a, **p: Resp(None), lambda *a, **p: Resp([], 401), lambda *a, **p: Resp({'message': 'SECRET-KEY'})):
            out = io.StringIO()
            with mock.patch.object(k.requests, 'get', fake), contextlib.redirect_stdout(out):
                r = k.build('락볼트 락볼트')
            self.assertEqual(r['used'], [])
            self.assertTrue(r['note'])
            self.assertNotIn('SECRET', str(r) + out.getvalue())

    def test_every_failure_is_reported(self):
        self.docs = {}
        n = k.build('락볼트 락볼트')['note']
        self.assertIn('KCS 11 70 10', n)
        self.assertIn('KDS 11 70 15', n)

    def test_another_document_in_the_answer_is_rejected(self):
        self.docs['KCS/117010'][0]['code'] = '999999'
        self.assertEqual(k.build('락볼트 락볼트')['used'], [])


class ChooseTests(unittest.TestCase):
    def test_subtotals_are_not_scaffolding(self):
        self.assertEqual(list(k.choose('재료비 계 노무비 계 경비 계 ' * 5)), [])
        self.assertIn('KCS216010', k.choose('강관비계 강관비계'))

    def test_blind_drain_is_not_a_culvert(self):
        self.assertNotIn('KCS114005', k.choose('맹암거 ' * 5))

    def test_limit_and_mix(self):
        c = k.choose(' '.join(w[0] + ' ' + w[0] for w, _ in k.TOPICS))
        self.assertEqual(len(c), k.MAX_DOCS)
        self.assertEqual(list(k.choose('락볼트 7 공')), ['KCS117010', 'KDS117015'])             # 짧은 표에는 한 번만 나온다
        self.assertNotIn('KCS115015', k.choose('콘크리트 ' * 100 + '말뚝'))
        self.assertIn('KCS118010', k.choose('', '보강토 정비'))

    def test_main_work_is_not_pushed_out_by_common_words(self):
        c = list(k.choose('콘크리트 ' * 300 + '철근 ' * 300 + '터파기 ' * 100 + '락볼트 ' * 70))
        self.assertEqual(c[0], 'KCS117010')
        self.assertIn('KCS142010', c)

    def test_codes_are_well_formed(self):
        for words, codes in k.TOPICS:
            for c in codes:
                self.assertRegex(c, r'^(KDS|KCS)\d{6}$')

    def test_pick_stays_in_budget_and_order(self):
        cl = [(f'{i}', '록볼트 간격 5 m ' + '가' * 300) for i in range(40)]
        p = k._pick(cl, {'록볼트'})
        self.assertLessEqual(sum(len(a) + len(b) for a, b in p), k.DOC_CHARS)
        self.assertEqual(p, sorted(p, key=lambda x: int(x[0])))
        self.assertEqual(k._pick([('제출물', '서류 3 m 를 낸다')], {'록볼트'}), [])               # 관련 없는 조항은 넣지 않는다


class AnnotateTests(unittest.TestCase):
    R = {'used': [('KCS117010', '록볼트', '2025')], 'names': {'KCS117010': 1, 'KCS142000': 1}, 'note': ''}

    def test_marks(self):
        t = k.annotate('KCS 11 70 10에 따라, KCS 14 20 00 기준, kds 99-99-99', self.R)
        self.assertIn('KCS 11 70 10에 따라', t)
        self.assertIn('KCS 14 20 00 (⚠️ 원문 미확인)', t)
        self.assertIn('kds 99-99-99 (⚠️ 국가건설기준 목록에 없는 번호)', t)
        self.assertIn('| KCS 11 70 10 | 록볼트 | 2025년 판 |', t)

    def test_korean_particle_and_no_catalog(self):
        t = k.annotate('본 공사는KDS112030은', {'used': [], 'names': None, 'note': '이유'})
        self.assertIn('KDS112030 (⚠️ 원문 미확인)은', t)
        self.assertIn('- ⚠️ 이유.', t)
        self.assertIn('KCS **14 20 00 (⚠️ 원문 미확인)**', k.annotate('KCS **14 20 00**', self.R))
        self.assertNotIn('⚠️', k.annotate('**KCS** 11 70 10', self.R))
        self.assertIn('KCS 14 20 (⚠️ 원문 미확인) 계열', k.annotate('KCS 14 20 계열', self.R))


class NumberTests(unittest.TestCase):
    """AI가 원문에 없는 시험 빈도를 '통상'이라며 쓴 일(2026-12-26)."""
    STD = '[KCS 11 70 10]\n- <3.2.1> 설계인발내력의 80%에 달하면 합격, 간격 2m ~ 3m, 단부 60m ~ 100m마다, 온도 10℃～25℃'

    def m(self, t, docs=''):
        return k.mark_numbers(t, self.STD, docs)

    def test_invented_frequency_is_marked(self):
        self.assertIn('50공당 1회 (⚠️ 원문에서 확인 안 됨)', self.m('시험 빈도(통상 50공당 1회)가 충분한지 검토'))
        self.assertIn('200㎡마다 (⚠️', self.m('200㎡마다 시험할 것'))

    def test_frequency_in_the_source_or_documents_is_not_marked(self):
        self.assertNotIn('⚠️', self.m('단부지주는 100 m마다 설치'))
        self.assertNotIn('⚠️', self.m('통상 50공당 1회', '시방: 50공 당 1회 시험'))

    def test_quoted_numbers(self):
        self.assertNotIn('⚠️', self.m('KCS 11 70 10에 따르면 80%, 2m~3m, 25℃ 이하'))
        self.assertIn('90% (⚠️', self.m('KCS 11 70 10에 따르면 90% 이상'))
        self.assertNotIn('⚠️', self.m('KCS 11 70 10 관련 연장 36.06m', '낙석방지책 | m | 36.06'))      # 표에서는 단위가 다른 칸
        self.assertIn('8% (⚠️', self.m('KCS 11 70 10에 따라 8%'))                                      # 80% 의 일부로 맞추지 않는다

    def test_partial_matches_do_not_count(self):
        self.assertIn('1m마다 (⚠️', self.m('통상 1m마다 시험'))
        self.assertIn('2m (⚠️', k.mark_numbers('통상 2m 간격', '두께 2mm'))
        self.assertIn('8% (⚠️', k.mark_numbers('KCS 11 70 10에 따라 8%', '없음', '요율 | 8.5'))

    def test_ordinary_text_and_links_are_untouched(self):
        for t in ('내역서 7 m³ ↔ 산출서 6.66 m³', '1개소당 수량과 1m당 재료', 'KCS 11 70 10 [법](https://a.kr/%EA%B1%84%)', '통상적인 검토'):
            self.assertEqual(self.m(t), t)

    def test_annotate_explains_the_mark(self):
        t = k.annotate('통상 50공당 1회', dict(AnnotateTests.R, parts=[self.STD]))
        self.assertIn('**"원문에서 확인 안 됨"** 은', t)
        self.assertNotIn('확인 안 됨', k.annotate('이상 없음', dict(AnnotateTests.R, parts=[self.STD])))


class PortTests(unittest.TestCase):
    """항만 기준(64번대)은 KCSC 에 없어 앱에 넣어 둔 원문을 쓴다."""
    TEXT = '방파제 소파블록 피복석 상치콘크리트 방파제 방파제 호안 T.T.P'

    def setUp(self):
        self._o = (k._key, k.catalog, k._get)

        def offline(*a, **kw):
            raise k.KcscError('시험 중에는 접속하지 않음')
        k._get = offline

    def tearDown(self):
        k._key, k.catalog, k._get = self._o

    def test_works_without_key(self):
        k._key = lambda: ''
        r = k.build(self.TEXT, '')
        self.assertIn('KDS644520', [c for c, _, _ in r['used']])
        self.assertIn('마찰증대용 매트와 사석', r['context'])
        self.assertIn('구조물이 가장 불안정하게 되는 조위', r['context'])
        self.assertIn('KCSC_API_KEY', r['note'])
        self.assertIsNone(r['names'])                               # 목록을 못 받았으면 '목록에 없는 번호'라고 하지 않는다
        self.assertIn('항만기술기준 정보시스템', k.annotate('KDS 64 45 20', r))

    def test_river_standards_not_used_for_port(self):
        chosen = k.choose(self.TEXT)
        self.assertIn('KDS644540', chosen)
        self.assertFalse([c for c in chosen if c[3:5] == '51'], chosen)

    def test_ordinary_work_is_not_port(self):
        self.assertFalse(k.is_port('하천 호안 정비 사석 부설. 어항 인근', '소하천 정비공사'))
        self.assertFalse([c for c in k.choose('하천 호안 정비 호안 사석', '소하천 정비공사') if c[3:5] == '64'])

    def test_port_numbers_are_known(self):
        k._key, k.catalog = (lambda: 'x'), (lambda: {'KCS142010': ('일반콘크리트', '2024')})
        r = k.build(self.TEXT)
        self.assertNotIn('목록에 없는', k.annotate('KDS 64 45 20', r))
        self.assertIn('KDS641010', k.known_names())


if __name__ == '__main__':
    unittest.main()
