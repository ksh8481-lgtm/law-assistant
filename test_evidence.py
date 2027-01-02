"""AI 지적의 근거 확인 시험. 모두 지어낸 글이다."""
import json
import unittest

import evidence as ev

TEXT = '가상 급경사지 정비공사 보고서\n1. 비탈면 면적은 12.5 m × 8.0 m = 110.0 ㎡ 이다.\n2. 콘크리트 피복\n두께는 0 mm로 한다.\n3. 합계는 1,250 ㎡ 이고 높이는 3.0 m 이다.\n' + '배수 시설을 정비한다.\n' * 30
SHEET = '[엑셀 시트: 내역서]\n가상난간 | H=1.2 | m | 77.123456 | 1000 | 77123\n터파기 | 토사 | ㎥ | 715 | 200 | 143000.0'


class FindTest(unittest.TestCase):
    def setUp(self):
        self.a, self.b = ev.Source('보고서.hwp', TEXT), ev.Source('내역서.xlsx', SHEET)

    def test_found(self):
        for q in ('비탈면 면적은 12.5m × 8.0m = 110.0㎡ 이다', '콘크리트 피복두께는 0 mm로 한다.', '합계는 1250 m2 이고 높이는 3 m', '가상 급경사지 … 높이는 3.0 m'):
            self.assertEqual(self.a.find(q)[0], ev.OK, q)
        self.assertEqual(self.b.find('가상난간 H=1.2 m 77.12'), (ev.TABLE, '내역서.xlsx 시트 "내역서"'))
        self.assertEqual(self.b.find('터파기 | 토사 | ㎥ | 715 | 200 | 143,000')[0], ev.OK)

    def test_changed_word_or_moved_number_is_not_confirmed(self):
        s = ev.Source('내역서.xlsx', '가상블록 | 쌓기 | 기초 | 잡석 | 0 | 40000 | 0 | 3 | 40000.12')
        self.assertEqual(s.find('가상블록 쌓기 기초 잡석 40000 3 40000.1')[0], ev.TABLE)
        self.assertEqual(s.find('돌망태 쌓기 기초 잡석 40000 3 40000.1')[0], ev.SIMILAR)
        self.assertIsNone(s.find('가상블록 쌓기 기초 잡석 3 40000 3 40000.1'))
        r = ev.check([{'번호': 1, '지적': 'x', '원문': ['돌망태 쌓기 기초 잡석 40000 3 40000.1']}], [s])
        self.assertEqual(r[0]['state'], 'missing')
        self.assertIn('비슷한 줄만 있음', ev.report(r))

    def test_cells_joined_by_commas(self):
        s = ev.Source('내역서.xlsx', '가상블록쌓기 | A형 | ㎡ | 100 | 10000 | 1000000 | 2000 | 200000\n가상블록쌓기 | A형 | ㎡ | 80 | 100')
        for q in ('가상블록쌓기,A형,㎡,100,10000,1000000,2000,200000', '가상블록쌓기,A형,㎡,80,100', '가상블록쌓기 | A형 | ㎡ | 100 | 10,000 | 1,000,000'):
            self.assertIn((s.find(q) or [None])[0], (ev.OK, ev.TABLE), q)
        self.assertIsNone(s.find('가상블록쌓기,A형,㎡,90,10000,1000000'))

    def test_number_split_over_two_lines_is_not_one_number(self):
        s = ev.Source('a', '총액은 1\n234원으로 확정\n콘크리트 피복\n두께는 5 mm')
        self.assertIsNone(s.find('총액은 1234원으로 확정'))
        self.assertEqual(s.find('콘크리트 피복두께는 5 mm')[0], ev.OK)

    def test_not_found(self):
        for q in ('비탈면 면적은 12.5 m × 8.0 m = 120.0 ㎡ 이다', '콘크리트 피복두께는 50 mm로 한다', '합계는 11,250 ㎡ 이고', '높이는 3.0 m 이다 … 비탈면 면적은'):
            self.assertIsNone(self.a.find(q), q)
        for q in ('가상난간 H=1.2 m 78.12', '터파기 토사 77.12', '터파기 토사 ㎥ 715 200 14', '돌망태 연암 715 200'):
            self.assertIsNone(self.b.find(q), q)


class CalcTest(unittest.TestCase):
    def test_values(self):
        for t, v in (('12.5*8', 100), ('12.5 × 8.0 = 110', 100), ('(1,250 + 50) ÷ 2', 650), ('715*1.25/0.875', 715 * 1.25 / 0.875), ('-3+5', 2)):
            self.assertAlmostEqual(ev.calculate(t)[0], v, msg=t)
        for t in ('', '5', '2**9', '9//2', '1/0', '__import__("os")', '(1+2', 'a*2', '1' * 400, '1e9*2', '*'.join(['999999999'] * 9)):
            with self.assertRaises(ValueError, msg=t[:30]):
                ev.calculate(t)

    def test_check(self):
        q = ['면적은 12.5 m × 8.0 m = 110.0 ㎡']
        c = lambda f, s, quotes=q: ev.check_calc({'식': f, '적힌값': s}, quotes)['state']
        self.assertEqual(c('12.5*8', '110.0'), 'wrong')
        self.assertEqual(c('12.5*8', '100', ['12.5 × 8 = 100']), 'right')
        self.assertEqual(c('3.14*2.5', '7.8', ['3.14 × 2.5 = 7.8']), 'right')           # 버림
        self.assertEqual(c('12.5*9', '110.0'), 'unknown')                                # 원문에 없는 수
        self.assertEqual(c('12.5*8', '120'), 'unknown')
        self.assertEqual(c('12.5*8', '110.0', []), 'unknown')
        self.assertEqual(c('열둘*8', '110'), 'unknown')
        self.assertEqual(c('100*10', '1000', ['총액은 1000원']), 'unknown')               # 식의 수가 하나도 원문에 없다
        self.assertEqual(c('1.49+1.49', '2', ['1.49 + 1.49 = 2']), 'unknown')             # 버림일 수 있다
        self.assertEqual(c('1.49+1.49', '4', ['1.49 + 1.49 = 4']), 'wrong')
        self.assertEqual(c('2/10', '20%', ['2 / 10 = 20%']), 'unknown')
        self.assertEqual(c('2/10', '0.2%', ['2 / 10 = 0.2%']), 'unknown')
        self.assertEqual(c('2/10', '30%', ['2 / 10 = 30%']), 'wrong')
        self.assertEqual(c('2/10*100', '20%', ['2 / 10 = 20%']), 'right')
        self.assertEqual(c('5*3000', '15', ['5 × 3000원 = 15천원']), 'unknown')


class FlowTest(unittest.TestCase):
    ITEMS = [{'번호': 1, '지적': '면적 계산', '원문': ['비탈면 면적은 12.5 m × 8.0 m = 110.0 ㎡ 이다'], '계산': [{'식': '12.5*8', '적힌값': '110.0'}]},
             {'번호': 2, '지적': '지어낸 것', '원문': ['터널 길이는 300 m 이다']}, {'번호': 3, '지적': '빠진 것', '원문': [], '계산': []},
             {'번호': 4, '지적': '반만', '원문': ['두께는 0 mm로 한다', '터널 길이는 300 m']}, {'번호': 5, '지적': '프로그램', '원문': '| 터파기 | 12 | 10 |'}, {'번호': 5, '지적': '겹침'}, '글', {'지적': '번호 없음'}]

    def results(self):
        return ev.check([x for x in self.ITEMS if isinstance(x, dict)], [ev.Source('보고서.hwp', TEXT), ev.Source('프로그램 결과', '| 터파기 | 12 | 10 |', True)])

    def test_split(self):
        body = '# 보고서\n- 🔴 면적 [근거 1]\n'
        text, items = ev.split(body + '```json\n' + json.dumps(self.ITEMS, ensure_ascii=False) + '\n```\n')
        self.assertEqual((text, len(items)), (body.strip(), 7))
        self.assertEqual(ev.split(body), (body, None))
        self.assertEqual(ev.split(body + '```json\n[{"번호": 1, "원문": ["잘린'), (body.strip(), None))
        self.assertEqual(ev.split(body + '```json\n[{"번호": 1,}]\n```'), (body.strip(), None))
        self.assertEqual(ev.split('```json\n[{"다른": 1}]\n```')[1], None)

    def test_states_marks_and_report(self):
        r = self.results()
        self.assertEqual([(x['no'], x['state']) for x in r], [(1, 'ok'), (2, 'missing'), (3, 'none'), (4, 'part'), (5, 'ok')])
        t = ev.mark('가 [근거 1] 나 [근거 2] 다 [근거 3, 근거 4] 라 [근거 9]', r)
        self.assertEqual(t, '가 [근거 1: ✅ 원문 확인, 계산도 다름 확인] 나 [근거 2: ⚠️ 원문에서 찾지 못함] 다 [근거 3: 원문 인용 없음] [근거 4: ⚠️ 원문에서 일부만 찾음] 라 [근거 9: 원문 인용 없음]')
        md = ev.report(r, ['스캔.pdf'])
        self.assertIn('모두 찾음 2개, 일부만 찾음 1개, 찾지 못함 1개, 인용할 원문이 없는 지적(빠진 것 등) 1개', md)
        self.assertIn('12.5*8 = 100 (적힌 값 110.0) 🟡 다름', md)
        self.assertLess(md.index('| 2 |'), md.index('| 1 |'))                            # 믿기 어려운 것부터
        self.assertIn('스캔.pdf', md)
        self.assertIn('프로그램 결과에 있음', md)
        self.assertIn('근거 목록을 내지 않아', ev.report(None))
        self.assertEqual(ev.report([]), '')

    def test_wrong_claim_about_a_sum(self):
        src = [ev.Source('a', '면적은 12 × 8 = 96 ㎡ 이다')]
        r = ev.check([{'번호': '1', '지적': 'x', '원문': ['면적은 12 × 8 = 96 ㎡'], '계산': [{'식': '12*8', '적힌값': '96'}]}], src)
        self.assertIn('적힌 값이 맞음', ev.mark('[근거 1]', r))
        self.assertIn('적힌 값이 맞는 것 1건', ev.report(r))


if __name__ == '__main__':
    unittest.main()
