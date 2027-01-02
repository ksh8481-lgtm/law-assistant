"""짝을 못 찾은 항목 다시 맞추기 시험. 이름·수량·금액은 모두 지어낸 값이다."""
import os
import tempfile
import time
import unittest
from unittest import mock

import estimate_check as ec
import estimate_pairing as ep
from test_estimate_check import make_xlsx


def it(name, qty, unit='㎥', spec='', amount=None, where='내역서 1행'):
    return {'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'lines': 1, 'where': where, 'amount': amount}


def run(est, qty, matched=()):
    return ep.pair_rest([it(*x) if isinstance(x, tuple) else x for x in est],
                        [dict(it(*x), where=f'집계 {i}행') if isinstance(x, tuple) else x for i, x in enumerate(qty)], matched)


def names(r, kind):
    return [([l.it['name'] for l in e], [l.it['name'] for l in q]) for e, q in r[kind]]


class PairTest(unittest.TestCase):
    def one(self, e, q):
        """한 줄씩일 때 어디로 분류되는가."""
        r = run([e], [q])
        return next((k for k in ('same', 'spec', 'sums', 'unit', 'diff', 'groups') if r[k]), None)

    def test_same_work_written_in_another_way(self):
        for e, q in ((('이 형 철 근', 2.5, 'Ton', 'SD400,H13mm'), ('철 근', 2.5, 'TON', 'HD13mm(SD400)')), (('필터매트부설(수중)', 21, '㎡', '5t/m'), ('3. 필터매트 (해상수중)', 21, 'm2', '50 kN/m')),
                     (('프라임코팅', 0.33, 'a'), ('프라임코팅', 33.2, '㎡')), (('강관동바리', 56, '공/㎥'), ('동바리', 55.98, '㎥')), (('면고르기', 372, '㎡', '풍화암'), ('면고르기', 372.1, '㎡', '리핑암')),
                     (('레미콘타설', 2, '㎥', '무근'), ('레미콘 타설', 1.544, '㎥', '무 근')), (('콘크리트구멍뚫기', 18, '개소'), ('천공', 18, 'ea')), (('용접철망', 31, '㎡', '#6, 150×150'), ('와이어매쉬', 31, '㎡', '(150x150)'))):
            self.assertEqual(self.one(e, q), 'same', e)

    def test_different_work_is_not_paired(self):
        for e, q in ((('레미콘타설', 30, '㎥', '무근'), ('레미콘타설', 30, '㎥', '철근')), (('아스콘', 30, 'Ton'), ('폐아스콘', 30, 'Ton')), (('가상부표 설치', 20, '기'), ('가상부표 이설', 20, '기')),
                     (('가상부표 제작(신규)', 20, '기'), ('가상부표(예비용품)', 20, '기')), (('흄관', 3, '본', 'D400mm'), ('흄관', 3, '본', 'D800mm')), (('터파기', 30, '㎥', '수중'), ('터파기', 30, '㎥', '수상')), (('모래', 30), ('자갈', 30))):
            self.assertIsNone(self.one(e, q), e)

    def test_quantity_and_unit_differences(self):
        self.assertEqual(self.one(('필터매트부설(수중)', 200, '㎡', '5t/m'), ('필터매트 (해상수중)', 230, '㎡', '5 tonf/m')), 'diff')
        self.assertEqual(self.one(('가상주입액', 54, 'ml'), ('가상주입액', 540, 'ml')), 'diff')      # 10배 오류도 보인다
        self.assertEqual(self.one(('보조기층', 205, '㎥'), ('보조기층', 205, '㎡', 'T=0.3')), 'unit')

    def test_same_quantity_with_another_size_is_shown(self):
        self.assertEqual(self.one(('흄관', 30, '본', 'D400mm'), ('흄관', 30, '본', 'D800mm')), 'spec')
        self.assertIsNone(self.one(('보조기층', 30), ('보조토사', 30)))      # 앞 두 글자만 같은 다른 항목

    def test_sums(self):
        r = run([('협력금', 12000, '㎡', '가'), ('협력금', 10800, '㎡', '나')], [('생태계 협력금', 22800, '㎡')])
        self.assertEqual(len(r['sums']), 1)
        r = run([('블록제거 및 거치', 62, 'EA'), ('폐블록제거 및 운반', 16, 'EA')], [('블록 제거', 78, 'EA')])
        self.assertEqual(names(r, 'sums'), [(['블록제거 및 거치', '폐블록제거 및 운반'], ['블록 제거'])])
        r = run([('전석및석축 소할', 1308)], [('전석 소할', 680.34), ('석축 소할', 628.11)])
        self.assertEqual(len(r['sums']), 1)
        self.assertEqual((r['only_estimate'], r['only_quantity']), ([], []))

    def test_new_and_existing_are_not_added_up(self):
        """새로 2기 = 새로 1기 + 보유 1기 로 '맞음' 처리하면 가장 큰 오류를 숨긴다."""
        for n in (1, 10):
            r = run([('가상부표 제작(신규)', 2 * n, '기', 'K-1', 100.0)], [('공사용가상부표(신규제작)', n, 'EA', 'K-1'), ('공사용가상부표(가상군 보유)', n, 'EA', 'K-1')])
            self.assertEqual((len(r['sums']), len(r['diff']), [x['name'] for x in r['only_quantity']]), (0, 1, ['공사용가상부표(가상군 보유)']))
            self.assertEqual(ep.money(*r['diff'][0]), -50.0)

    def test_repeated_blank_and_total_rows(self):
        m = [dict(it('차막이', 40, '개소'), where='상위 3행')]
        r = run([], [('차막이', 40, '개소'), ('터파기', 0), ('철근', 9, 'ton', '소 계'), ('연장', 5, '')], m)
        self.assertEqual(([x['name'] for x in r['repeated']], len(r['blank']), r['only_quantity']), (['차막이'], 3, []))
        r = run([('철근가공조립', 9, 'ton')], [('철근', 9, 'ton', '소 계')])      # 소계와 맞는 항목은 맞춘다
        self.assertEqual(len(r['same']), 1)

    def test_total_row_is_not_used_in_a_sum_of_two(self):
        r = run([('철근가공조립', 42, 'ton')], [('철근', 10.5, 'ton', 'H25'), ('철근', 31.5, 'ton', '소 계')])
        self.assertEqual(r['sums'], [])

    def test_ambiguous_is_left_alone(self):
        r = run([('가상블록', 50, 'EA', '회색'), ('가상블록', 70, 'EA', '회색')], [('가상블록', 900, 'EA')])
        self.assertEqual((r['diff'], r['groups']), ([], []))
        self.assertEqual([(x['qty'], x['lines']) for x in r['only_estimate']], [(120, 2)])

    def test_status_table(self):
        est = [it('가상부표 제작(신규)', 2, '기'), it('가상부표 이설', 2, '기'), it('가상부표 예비품', 1, '기')]
        qty = [it('가상부표(신규제작)', 1, 'EA'), it('가상부표(가상군 보유)', 1, 'EA'), it('가상부표(이설)', 2, 'EA')]
        rows = {k: (a, b) for k, a, b, *_ in ep.status_table(est, qty)[0]['rows']}
        self.assertEqual(rows, {'예비': (1, None), '새로 만듦': (2, 1), '이미 있는 것을 씀': (None, 1), '이설': (2, 2)})
        self.assertEqual(ep.status_table(est, [dict(qty[0], qty=2)] + qty[1:]), [])

    def test_speed(self):
        names_ = ['가나다라마바사아자차'[i % 10] + '나무돌흙물'[i % 5] + '블록' + 'abcdefghij'[i // 10 % 10] * (i // 100 + 1) for i in range(450)]
        t = time.time()
        run([(n, i + 11, 'EA') for i, n in enumerate(names_)], [(n, i + 400, 'EA') for i, n in enumerate(names_)])
        self.assertLess(time.time() - t, 20)


class ReportTest(unittest.TestCase):
    def analyze(self):
        head = ['품명', '규격', '단위', '수량', '합계 단가', '합계 금액']
        est = [head, ['터파기', '토사', '㎥', 100, 1000, 100000], ['가상부표 제작(신규)', 'K-1', '기', 2, 5000000, 10000000], ['가상부표 이설', 'K-1', '기', 2, 1000, 2000],
               ['필터매트부설', '5t/m', '㎡', 300, 1000, 300000], ['가설사무소', '30개월', '㎡', 50, 1000, 50000], ['가상난간', 'H=1', 'm', 77, 10000, 770000],
               ['쇄석깔기', 'Φ40mm', '㎥', 17, 1000, 17000], ['잡석깔기', 'D50mm', '㎥', 23, 1000, 23000]]
        qty = [['품명', '규격', '단위', '수량'], ['터파기', '토사', '㎥', 100], ['공사용가상부표(신규제작)', 'K-1', 'EA', 1], ['공사용가상부표(가상군 보유)', 'K-1', 'EA', 1], ['공사용가상부표(이설)', 'K-1', 'EA', 2],
               ['필터매트', '5 tonf/m', '㎡', 330], ['가상배수판', '', '㎡', 41], ['쇄석', 'Ø100mm', '㎥', 17], ['잡석', 'Ø50mm', '㎥', 23]]
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, 'a.xlsx'), os.path.join(d, 'b.xlsx')
            make_xlsx(a, {'내역서': est})
            make_xlsx(b, {'수량집계표': qty})
            return ec.analyze([a], [b])['markdown']

    def test_report(self):
        md = self.analyze()
        self.assertIn('| 새로 만듦 | 2 | 🟡 1 |', md)
        self.assertIn('| 2 / 🟡 1 기 | -5,000,000원 |', md)
        self.assertIn('| 300 / 🟡 330 ㎡ | +30,000원 |', md)
        self.assertIn('| 가상난간 (H=1) | 77 m | 770,000 |', md)
        self.assertLess(md.index('가상난간'), md.index('가설사무소'))
        self.assertIn('- 가상배수판 - 41 ㎡', md)
        self.assertIn('**규격의 숫자가 다른 것**(1개', md)
        self.assertIn('| 쇄석깔기 (Φ40mm) 17 ㎥ | 쇄석 (Ø100mm) 17 ㎥ |', md)
        self.assertNotIn('내역서 내역서', md.split('새로 만드는')[1].split('이름은 다르지만')[0])

    def test_failure_keeps_the_first_result(self):
        with mock.patch.object(ep, 'pair_rest', side_effect=RuntimeError('비밀')):
            md = self.analyze()
        self.assertIn('다시 맞춰 보는 중 오류가 나 건너뛰었습니다(RuntimeError)', md)
        self.assertIn('내역서에만 있고 물량산출서에서 찾지 못한 항목', md)
        self.assertNotIn('비밀', md)


if __name__ == '__main__':
    unittest.main()
