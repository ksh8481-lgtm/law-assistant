"""VE·심의 의견이 반영됐는지 찾는 시험. AI 는 가짜이고 글은 모두 지어냈다."""
import os
import tempfile
import unittest
from unittest import mock

import dxf_tables
import review_actions as ra

VE = '5. 설계경제성 검토(설계 VE)\n제안명\n⦁경관등 3개소를 2개소로 수량을 변경한다.\n⦁가설창고 30㎡는 삭제한다.\n⦁부유막 31Span에서 23Span으로 수량을 변경한다.\n번호 | 심의의견 | 조치계획\n1 | 난간 높이를 1.0m에서 1.2m로 높일 것 | 반영함\n'
EST = '[엑셀 시트: 내역서]\n경관등 설치 | LED | 2 | 개소 | 500000\n부유막 설치 | 2*20 | 31 | span | 900000\n안전난간 | H=1.0m | 77 | m | 60000\n[엑셀 시트: 단가산출]\n5. 해상운반(가상)[㎥]\n대기장소 | L1 | = | 0.3 | km\n6. 육상운반(가상)[㎥]\n대기장소 | L1 | = | 4. | km'


def item(q='', **k):
    return {**{'q': q, 'act': '', 'said': ra.SAID[3], 'src': '심의', 'kind': '변경', 'old': '', 'new': '', 'key': [], 'sec': {'file': 'r', 'no': 1, 'loc': '1쪽', 'text': q}}, **k}


class FindTest(unittest.TestCase):
    def test_passages(self):
        s = lambda no, t, f='r.pdf': {'file': f, 'no': no, 'loc': f'{no}쪽', 'text': t}
        secs = [s(1, '공사 개요'), s(2, VE), s(3, '이어지는 표'), s(4, '또 이어지는 표'), s(5, '공사 개요'), s(6, '설계VE ········ 10\n심의 의결사항 ········ 11\n' + '가 ······· 1\n' * 5)]
        self.assertEqual([x['no'] for x in ra.passages(secs)[0]], [2, 3, 4])
        self.assertEqual(ra.passages([s(1, '수급인은 검토의견을 제출하여야 한다.')])[0], [])        # 시방서의 일반 규정
        self.assertEqual(len(ra.passages([s(1, '가 | 나', '심의 조치계획서.xlsx')])[0]), 1)

    def test_long_table_is_followed(self):
        s = lambda no, t: {'file': '설계보고서.pdf', 'no': no, 'loc': '', 'text': t}
        secs = [s(80, '심의 의견 조치계획서\n반영여부')] + [s(k, '가 | 반영함\n나 | 미반영') for k in range(81, 90)] + [s(k, '보통 글') for k in range(90, 99)]
        self.assertEqual([x['no'] for x in ra.passages(secs)[0]], list(range(80, 90)))

    def test_similar_sentence_is_not_the_original(self):
        sec = {'file': 'r', 'no': 1, 'loc': '', 'text': '가상배수관 부설 규격 간격 300 검토 바람 요청'}
        self.assertEqual(ra.clean([{'p': 1, 'q': '가상배수관 부설 규격 간격 300 변경 바람 요청'}], [sec]), ([], 1))

    def test_lines_know_their_title(self):
        L = ra.Lines()
        L.add('내역서.xlsx', '내역서', '', EST)
        rows, n = L.find(item(key=['해상운반'], old='4.0km', new='0.3km'))
        self.assertIn('0.3', rows[0]['text'] + rows[1]['text'])
        self.assertTrue(all('해상' in r['head'] + r['text'] for r in rows))
        it = item(key=['난간 높이'])                                                   # 묶인 말은 나눠서 찾는다
        self.assertEqual(L.find(it)[0][0]['text'][:4], '안전난간')
        self.assertEqual(it['used'], ['난간'])
        self.assertEqual(L.find(item(key=['가설창고']))[0], [])

    def test_clean_drops_invented_opinions(self):
        sec = {'file': 'r', 'no': 2, 'loc': '2쪽', 'text': VE}
        got, bad = ra.clean([{'p': 9, 'q': '경관등 3개소를 2개소로 수량을 변경한다.', 'act': '반영하였음을 확인', 'said': '반영', 'kind': '변경', 'old': '3개소', 'new': '5개소', 'key': ['경관등']},
                             {'p': 2, 'q': '터널을 300 m 로 늘릴 것'}, '글', {'p': 2, 'q': '난간 높이를 1.0m에서 1.2m로 높일 것', 'act': '반영함', 'said': '반영'}], [sec])
        self.assertEqual((len(got), bad), (2, 2))
        self.assertEqual((got[0]['act'], got[0]['said'], got[0]['old'], got[0]['new']), ('', ra.LOST, '3개소', ''))      # 지어낸 조치와 값은 지운다
        self.assertEqual(got[1]['said'], '반영')


class SettleTest(unittest.TestCase):
    def row(self, t):
        return {'file': 'e', 'kind': '내역서', 'loc': '', 'text': t, 'norm': ra.ev._norm(t), 'head': '', 'up': ''}

    def go(self, it, s, text, n=(1,)):
        return ra.settle(it, {'s': s, 'n': list(n), 'why': ''}, [self.row(text)])[0]

    def test_the_program_checks_the_value(self):
        it = item(key=['경관등'], old='3개소', new='2개소')
        self.assertEqual(self.go(it, '반영', '경관등 | 2 | 개소'), '반영')
        self.assertEqual(self.go(it, '반영', '경관등 | 3 | 개소'), '모름')
        self.assertEqual(self.go(it, '남음', '경관등 | 3 | 개소'), '남음')
        self.assertEqual(self.go(it, '남음', '경관등 | 2 | 개소'), '모름')
        self.assertEqual(self.go(it, '반영', '경관등 | 2 | 개소', (7,)), '모름')             # 없는 줄 번호
        self.assertEqual(self.go(item(key=['마루'], old='12.178m', new='12.345m'), '반영', '마루폭 12,345 mm'), '반영')
        self.assertEqual(self.go(item(key=['매트'], old='식생매트', new='식생블록'), '반영', '식생매트 설치'), '모름')
        self.assertEqual(self.go(item(key=['창고'], kind='삭제'), '남음', '가설창고 | 1 | 식'), '남음')
        self.assertEqual(self.go(item(key=['창고'], kind='삭제'), '남음', '사무실 | 1 | 식'), '모름')
        self.assertEqual(ra.settle(it, None, [])[0], '없음')
        pipe = item(key=['배수관'], old='100mm', new='150mm')
        self.assertEqual(self.go(pipe, '반영', '배수관 100mm, 받침재 150mm'), '모름')         # 바뀐 수가 다른 품목의 것일 수 있다
        self.assertEqual(self.go(item(key=['난간'], old='1.0m', new='1.2m'), '반영', '난간 H=1200'), '반영')
        two = [self.row('배수관 | 150mm'), self.row('배수관 | 100mm')]
        self.assertEqual(ra.settle(pipe, {'s': '섞임', 'n': [1, 2]}, two)[0], '섞임')
        self.assertEqual(ra.settle(pipe, {'s': '섞임', 'n': [1]}, two)[0], '모름')
        self.assertIn('함께 있음', ra.label({**pipe, 'state': '섞임'})[1])

    def test_absence_means_deleted_only_when_everything_was_read(self):
        it = item(key=['집수정'], kind='삭제', state='없음')
        self.assertIn('확정할 수 없음', ra.label({**it, 'full': False})[1])
        self.assertIn('✅', ra.label({**it, 'full': True})[1])

    def test_units(self):
        it = item(key=['옹벽'], old='100m', new='125m')
        self.assertEqual(self.go(it, '반영', '옹벽 | 90 | m | 125,000'), '모름')               # 단가는 길이가 아니다
        self.assertEqual(self.go(it, '반영', '옹벽 | 125 | ㎡'), '모름')
        self.assertEqual(self.go(it, '반영', '옹벽 | 125 | m | 30,000'), '반영')
        t = item(key=['포장'], old='100mm', new='150mm')
        for s in ('포장 T=0.15m', '포장 T=15cm', '포장 T=150', '포장 150 mm'):
            self.assertEqual(self.go(t, '반영', s), '반영', s)
        self.assertEqual(self.go(t, '남음', '포장 T=0.1m'), '남음')
        both = item(key=['가설도로'], new='폭 4m, 연장 80m')
        self.assertEqual(self.go(both, '반영', '가설도로 폭 4m'), '모름')                      # 둘 중 하나만 맞다
        self.assertEqual(self.go(both, '반영', '가설도로 폭 4m, 연장 80m'), '반영')

    def test_a_line_the_ai_did_not_pick(self):
        it = item(key=['배수관'], old='300mm', new='450mm')
        rows = [self.row('배수관 | 450mm'), self.row('배수관 | 300mm')]
        self.assertEqual(ra.settle(it, {'s': '반영', 'n': [1]}, rows)[0], '섞임')
        self.assertEqual(ra.settle(it, {'s': '남음', 'n': [2]}, rows)[0], '섞임')

    def test_words_deletion_and_labels(self):
        w = item(key=['포장'], old='아스콘', new='투수콘크리트')
        self.assertEqual(self.go(w, '반영', '아스콘을 투수콘크리트로 변경 검토'), '모름')
        d = item(key=['오탁방지막 설치'], used=['오탁방지막'], kind='삭제')
        self.assertEqual(self.go(d, '남음', '오탁방지막(부유식)'), '남음')
        self.assertIn('✅', ra.label({**d, 'said': '반영', 'state': '없음', 'full': True})[1])      # 삭제했다고 적혔고 정말 없다
        self.assertIn('보고서에만', ra.label({**w, 'state': '반영', 'proof': [{'kind': '보고서'}]})[1])
        self.assertIn('나머지를 확인', ra.label({**w, 'said': '일부 반영', 'state': '반영', 'proof': [{'kind': '내역서'}]})[1])

    def test_bad_line_numbers(self):
        it = item(key=['경관등'], old='3개소', new='2개소')
        for v in (None, '글', {'s': '반영', 'n': 'x'}, {'s': '반영', 'n': [None, '1a', '①', 0, -1]}):
            self.assertEqual(ra.settle(it, v, [self.row('경관등 2')])[0], '모름')


class FlowTest(unittest.TestCase):
    def run_it(self, answers, text=VE, others=EST):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'r.txt')
            with open(p, 'w', encoding='utf-8') as f:
                f.write('가상 공사 설명이다.\n' * 200 + text + '가상 공사 설명이다.\n' * 400)
            seen = []

            def ask(self_, prompt, label, level):
                seen.append(prompt)
                return answers[0] if '옮겨 적기' in label else answers[1]
            with mock.patch.object(ra.dc._Asker, 'ask', ask):
                return ra.analyze([{'path': p, 'name': 'r.txt'}], [{'name': '내역서.xlsx', 'kind': '내역서', 'text': others}]), seen

    def test_report(self):
        e = {'items': [{'p': 1, 'q': '경관등 3개소를 2개소로 수량을 변경한다.', 'src': '설계VE', 'kind': '변경', 'old': '3개소', 'new': '2개소', 'key': ['경관등']},
                       {'p': 1, 'q': '가설창고 30㎡는 삭제한다.', 'src': '설계VE', 'kind': '삭제', 'key': ['가설창고']},
                       {'p': 1, 'q': '부유막 31Span에서 23Span으로 수량을 변경한다.', 'src': '설계VE', 'kind': '변경', 'old': '31Span', 'new': '23Span', 'key': ['부유막']},
                       {'p': 1, 'q': '난간 높이를 1.0m에서 1.2m로 높일 것', 'src': '심의', 'act': '반영함', 'said': '반영', 'kind': '변경', 'old': '1.0m', 'new': '1.2m', 'key': ['난간']}]}
        res, seen = self.run_it([e, {'r': [{'id': 1, 's': '반영', 'n': [1]}, {'id': 2, 's': '남음', 'n': [1]}, {'id': 3, 's': '남음', 'n': [1]}]}])
        md = res['markdown']
        self.assertEqual([i['state'] for i in res['items']], ['반영', '없음', '남음', '남음'])
        self.assertIn('"반영"이라고 적혔지만 옛 내용이 남아 있음', md)
        self.assertIn('채택 여부가 적혀 있지 않은 의견이 3건', md)
        self.assertIn('찾아본 낱말: 가설창고', md)
        self.assertLess(md.index('난간 높이를'), md.index('경관등 3개소'))                 # 확인할 것부터
        self.assertNotIn('반영함 |', seen[1].split('관련 줄:')[1].split('\n\n')[0])         # 의견이 적힌 자리는 근거가 아니다

    def test_second_round_findings(self):
        q = '난간 높이를 1.0m에서 1.2m로 높일 것'
        text = VE + '요약\n- ' + q + '\n'
        e = {'items': [{'p': 1, 'q': q, 'key': ['난간']}, {'p': 1, 'q': q, 'act': '반영함', 'said': '반영', 'key': ['난간']}]}
        items = self.run_it([e, None], text=text)[0]['items']
        self.assertEqual([(i['act'], i['said']) for i in items], [('반영함', '반영')])          # 조치가 적힌 쪽을 남긴다
        row = SettleTest().row
        rows = [row(f'막 연장 120m ({n})') for n in range(3)] + [row('막 연장 100m')]
        self.assertEqual(ra.settle(item(key=['막'], old='100m', new='120m'), {'s': '섞임', 'n': [1, 2, 3, 4]}, rows)[0], '섞임')
        L = ra.Lines()
        L.add('e', '내역서', '', '[엑셀 시트: 가]\n1. 가상 포장(표층)[㎡]\nt = 0.2\n오탁방지막(부유식)\n가시설 공법')
        it = item(key=['오탁방지막 설치', '가시설'])
        self.assertIn('오탁방지막(부유식)', [r['text'] for r in L.find(it)[0]])
        self.assertIn('t = 0.2', [r['text'] for r in L.find(item(key=['표층']))[0]])

    def test_ai_failure_and_nothing_to_read(self):
        res, _ = self.run_it([None, None])
        self.assertIn('읽지 못한 곳이 있습니다', res['markdown'])
        self.assertIn('구체적인 의견을 찾지 못했습니다', self.run_it([{'items': []}, None])[0]['markdown'])
        res, seen = self.run_it([{'items': []}, None], text='보통 글\n')
        self.assertEqual((res['markdown'], seen), ('', []))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.xlsx')
            with open(p, 'w') as f:
                f.write('깨진 파일')
            self.assertIn('조치계획.xlsx', ra.analyze([{'path': p, 'name': '조치계획.xlsx'}], [])['markdown'])


class DrawingTextTest(unittest.TestCase):
    def test_lines(self):
        t = lambda s, x, y: {'text': s, 'x': x, 'y': y, 'h': 2.5, 'w': 2.5 * len(s)}
        self.assertEqual(dxf_tables.text_lines([t('마루폭', 0, 10), t('12.0', 10, 10.2), t('멀리', 200, 10), t('아래', 0, 0), t('아래', 300, -50)]), ['마루폭 12.0', '멀리', '아래'])


if __name__ == '__main__':
    unittest.main()
