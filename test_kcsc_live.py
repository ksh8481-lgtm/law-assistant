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
        self.assertIn('| KCS 11 70 10 | 록볼트 | 2025 |', t)

    def test_korean_particle_and_no_catalog(self):
        t = k.annotate('본 공사는KDS112030은', {'used': [], 'names': None, 'note': '이유'})
        self.assertIn('KDS112030 (⚠️ 원문 미확인)은', t)
        self.assertIn('- ⚠️ 이유.', t)
        self.assertIn('KCS **14 20 00 (⚠️ 원문 미확인)**', k.annotate('KCS **14 20 00**', self.R))
        self.assertNotIn('⚠️', k.annotate('**KCS** 11 70 10', self.R))
        self.assertIn('KCS 14 20 (⚠️ 원문 미확인) 계열', k.annotate('KCS 14 20 계열', self.R))


if __name__ == '__main__':
    unittest.main()
