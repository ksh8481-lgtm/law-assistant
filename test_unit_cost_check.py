"""단가산출서(산근) 점검 시험. 공사 이름·수량·단가는 모두 지어낸 값이다."""
import os
import tempfile
import unittest
from unittest import mock

import unit_cost_check as u
from test_estimate_check import make_xlsx

HEAD = ['산 출 근 거', '합 계', '재료비', '노무비', '경 비']
BOQ_HEAD = ['공 종', '규 격', '수 량', '단위', '합 계', None, '재 료 비', None, '노 무 비', None, '경 비', None, '비 고']


def sheet(no, title, *lines):
    return [[f'산근 {no} 호표 ：{title}', None, None, None, None]] + [list(x) + [None] * (5 - len(x)) if isinstance(x, (list, tuple)) else [x, None, None, None, None] for x in lines]


def block(*lines, title='가상공종 ㎡ 당', no=1):
    return u.read_blocks([(i + 1, {c + 1: v for c, v in enumerate(r) if v is not None}) for i, r in enumerate([HEAD] + sheet(no, title, *lines))])[0]


def boq(name, qty, unit, m, l, e, no):
    return [name, None, qty, unit, m + l + e, None, m, None, l, None, e, None, f'산근 {no}호표']


class LinesTest(unittest.TestCase):
    def test_formulas_with_variables_and_units(self):
        b = block('Q = 400 ㎡/일 / 8 hr = 50 ㎡/hr', ('재료비 : 20,000 / Q = 400.0', 400, 400), ('보통인부 : 100,000 * 2인 / 400 = 500.0', 500, None, 500),
                  ('경 비 : 10,000 / Q = 260.0', 260, None, None, 260), 'R(3개월손율)=6%', ('재료비 : 1,000 * 20m * R = 1,200.0', 1200, 1200))
        ok, bad, rates, unread = u.check_lines(b)
        self.assertEqual((ok, rates, unread), (3, [], 0))
        self.assertEqual([(round(c), s) for _, _, c, s in bad], [(200, 260)])

    def test_unknown_or_stale_variables_are_not_guessed(self):
        b = block(('재료비 : 20,000 / Q = 400.0', 400, 400), 'Q = 50 ㎡/hr', 'Q = 현장 여건에 따름', ('재료비 : 20,000 / Q = 999.0', 999, 999), 'V = 4 W = 2', ('재료비 : 100 * V = 900', 900, 900))
        self.assertEqual(u.check_lines(b), (0, [], [], 3))

    def test_zero_amount_beside_a_formula(self):
        b = block(('가상공종 이름', 0), ('보통인부 : 100,000 * 2인 = 200,000', 0, None, 0))
        self.assertEqual([(c, s) for _, _, c, s in u.check_lines(b)[1]], [(200000, 0)])

    def test_unit_that_looks_like_a_variable(self):
        b = block('t = 5', ('1,000 * 3,000 ℓ / 100 m / 1,000 ℓ/t = 30.0', 30, 30))
        self.assertEqual(u.check_lines(b)[1], [])

    def test_rounded_variable_leaves_room(self):
        b = block('N = 60 * 0.9 / 999 = 0.05 회/hr', ('재료비 : 1,000 / N = 18,500.0', 18500, 18500))      # 실제 N 은 0.054
        self.assertEqual(u.check_lines(b)[1], [])

    def test_stated_rate_differs_from_the_formula(self):
        b = block('2. 공구손료(인력품의 3%)', ('10,000 * 0.05 = 500.0', 500, None, None, 500), '3. 설치비 : 재료비의 5%', ('2,000 * 4 EA * 0.05 = 400.0', 400, 400))
        self.assertEqual([x[2:] for x in u.check_lines(b)[2]], [(3.0, 5.0)])

    def test_calculator_refuses_anything_but_arithmetic(self):
        self.assertAlmostEqual(u._value('1,000 * (2 + 3) ^ 2 / 4'), 6250)
        for x in ('__import__("os")', '1/0', '9**9**9**9', '1 2', '', '(' * 150 + '1', '2**99999999', 'a+1', '1,2 + 3'):
            self.assertIsNone(u._value(x), x)


class TotalTest(unittest.TestCase):
    def test_total(self):
        good = block(('가 : 1 * 100.4', 100.4, 100.4), ('나 : 1 * 200.7', 200.7, None, 200.7), ('소 계', 301.1, 100.4, 200.7), ('계', 300, 100, 200, 0))
        self.assertEqual(u.check_total(good), {})
        lumped = block(('가 : 1 * 100', 100, 100), ('나 : 1 * 200', 200, None, 200), ('계', 300, None, None, 300))      # 한 비목으로 모아 적은 것은 틀린 게 아니다
        self.assertEqual(u.check_total(lumped), {})
        wrong = block(('가 : 1 * 100', 100, 100), ('나 : 1 * 200', 200, None, 200), ('계', 400, 100, 300, 0))
        self.assertEqual(set(u.check_total(wrong)), {'합계', '노무비'})
        self.assertIsNone(u.check_total(block(('가', 100, 100), ('/ 10', 10, 10), ('계', 10, 10))))


class SmallTest(unittest.TestCase):
    def refs(self, *rows):
        out = {}
        for no, qty, unit in rows:
            out.setdefault(no, []).append({'no': no, 'name': 'x', 'qty': qty, 'unit': unit, 'price': {'노무비': 100, '경비': 50}, 'where': '', 'list': False})
        return out

    def test_days_are_added_over_the_same_section(self):
        a = block("(표준품셈 '25년 공통 3-2-3)", 'Q = 100 ㎥/일 / 8 hr = 12.5 ㎥/hr', no=1)
        b = block("(표준품셈 '25년 공통 3-2-3)", 'Qd = 50 ㎥/일', no=2)
        c = block("(표준품셈 '25년 공통 3-2-4)", 'Qd = 50 ㎥/일', no=3)
        got = u.small_works([a, b, c], self.refs((1, 30, 'm3'), (1, 30, 'm3'), (2, 25, 'm3'), (3, 10, 'm3')))
        self.assertEqual([(r['block']['no'], round(r['days'], 2), round(r['group'], 2)) for r in got], [(1, 0.6, 1.1), (2, 0.5, 1.1), (3, 0.2, 0.2)])
        self.assertEqual(got[0]['cost'], 9000)
        self.assertEqual([(r['members'], r['sure']) for r in got], [(2, True), (2, True), (1, True)])
        two = block('Qd = 50 ㎥/일', 'Qd = 80 ㎥/일')
        self.assertEqual([(r['daily'], r['sure']) for r in u.small_works([two], self.refs((1, 10, 'm3')))], [(50, False)])
        self.assertEqual([r['most'] for r in u.small_works([two], self.refs((1, 60, 'm3')))], [80])      # 50이면 1.2일, 80이면 0.75일: 빼지 않는다
        self.assertEqual(u.small_works([two], self.refs((1, 90, 'm3'))), [])

    def test_exactly_one_day_or_other_unit_is_not_small(self):
        a = block('Q = 100 ㎥/일 / 8 hr = 12.5 ㎥/hr')
        self.assertEqual(u.small_works([a], self.refs((1, 100, 'm3'))), [])
        self.assertEqual(u.small_works([a], self.refs((1, 10, 'm2'))), [])
        self.assertEqual(u.small_works([a], {}), [])


class CitationTest(unittest.TestCase):
    def test_reads_both_styles(self):
        self.assertEqual(u.citations(block("(표준품셈 '25년 공통 3-2-3)")), {'sections': [('공통', '3-2-3')], 'years': [2025]})
        self.assertEqual(u.citations(block('2025 건설표준품셈 유지관리2-1-15, p900')), {'sections': [('유지관리', '2-1-15')], 'years': [2025]})
        self.assertEqual(u.citations(block('공통 3-2-3 참고'))['sections'], [])

    def test_wrong_part_missing_number_and_old_year(self):
        blocks = [block("(표준품셈 '25년 공통 4-1-5)", title='거적덮기 ㎡ 당', no=1), block("(표준품셈 '25년 공통 4-1-4)", title='거 적 덮 기 ㎡ 당', no=2),
                  block("(표준품셈 '25년 토목 2-1-99)", title='차선도색 ㎡ 당', no=3), block("(표준품셈 '21년 토목 6-5-2)", title='P E 관 부설 m 당', no=4), block('견적', no=5)]
        c = u.check_citations(blocks)
        self.assertEqual([(b['no'], s) for b, _, s, _ in c['missing']], [(3, '2-1-99')])
        self.assertEqual([b['no'] for b, *_ in c['unrelated']], [2])                       # 관 종류는 윗절 제목에 있다
        self.assertIn(('공통', '4-1-5', '거적덮기'), c['unrelated'][0][4])
        self.assertEqual((c['none'], c['cited'], c['years'][2021]), (1, 4, [4]))

    def test_years_split_evenly_have_no_majority(self):
        blocks = [block(f"(표준품셈 '{y}년 공통 4-1-5)", title='거적덮기 ㎡ 당', no=n) for n, y in ((1, 24), (2, 25))]
        md = '\n'.join(u.report(blocks, {}))
        self.assertIn('연도가 섞여', md)
        self.assertNotIn('대부분', md)
        self.assertNotIn('다른 산근은', md)

    def test_index(self):
        e = u.index()['editions']
        self.assertEqual([x['name'] for x in e], ['2025년 하반기', '2026년'])
        for x in e:
            self.assertIn('소규모', x['sections']['공통']['1-2-9'])


class FileTest(unittest.TestCase):
    def book(self, d, **more):
        p = os.path.join(d, 'a.xlsx')
        make_xlsx(p, {'단가산출': [HEAD] + sheet(1, '거적덮기 ㎡ 당', "(표준품셈 '25년 공통 4-1-5)", 'Qd = 1,000 ㎡/일', ('보통인부 : 100,000 * 2인 / 1,000 = 200.0', 200, None, 200), ('계', 200, 0, 200, 0)),
                      '내역서': [BOQ_HEAD, boq('거적덮기', 300, '㎡', 0, 250, 0, 1)], **more})
        return p

    def test_report(self):
        with tempfile.TemporaryDirectory() as d:
            r = u.analyze([{'path': self.book(d), 'name': '가상.xlsx'}])
        for x in ('산근 1개를 읽었습니다', '1곳이 다릅니다', '| 노무비 | 200 | 🟡 250 | 내역서 2행 |', '| 300 m2 | 1,000 | 0.30 | 0.30 | 75,000 | 75,000 | 75,000 |', '복합 공종이면 이 할증을 적용하지 않습니다', '적용 대상인지 확인이 필요합니다', '2025년 1개'):
            self.assertIn(x, r['markdown'])
        self.assertIn('추가 금액을 새로 계산하지 마십시오', r['ai'])

    def test_total_cost_in_another_file_decides_the_scope(self):
        with tempfile.TemporaryDirectory() as d:
            files = [{'path': self.book(d), 'name': '가상.xlsx'}]
            for supply, want in ((100_000_000, '적용 대상으로 보입니다'), (300_000_000, '적용 대상이 아닌 것으로 보여')):
                p = os.path.join(d, 'cost.xlsx')
                make_xlsx(p, {'원가계산서': [['1. 공 급 가 액', supply], ['2. 부 가 가 치 세', supply * 0.1], ['3. 관급자재대', 5_000_000], ['4. 총 공 사 비', supply * 1.1 + 5_000_000]]})
                md = u.analyze(files + [{'path': p, 'name': '원가.xlsx'}], '경상남도 가상공사')['markdown']
                self.assertIn(want, md)
                self.assertEqual('경남 기준 추가' in md, supply < 200_000_000)

    def test_repeated_numbers_are_not_paired(self):
        with tempfile.TemporaryDirectory() as d:
            r = u.analyze([{'path': self.book(d, 단가산출2=[HEAD] + sheet(1, '다른공종 ㎡ 당', ('계', 5, 5))), 'name': '가상.xlsx'}])
        self.assertIn('같은 산근 번호가 여러 번', r['markdown'])
        self.assertIn('0곳 견주어', r['markdown'])

    def test_no_unit_cost_sheet_or_broken_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'b.xlsx')
            make_xlsx(p, {'내역서': [BOQ_HEAD, boq('거적덮기', 300, '㎡', 0, 250, 0, 1)]})
            self.assertEqual(u.analyze([{'path': p, 'name': 'b.xlsx'}]), {'markdown': '', 'ai': ''})
        self.assertEqual(u.analyze([{'path': 'x.pdf', 'name': 'x.pdf'}])['markdown'], '')
        with mock.patch('estimate_check.iter_grid', side_effect=RuntimeError('비밀')), mock.patch('builtins.print'):
            r = u.analyze([{'path': 'x.xlsx', 'name': 'x.xlsx'}])
        self.assertIn('⚠️', r['markdown'])
        self.assertNotIn('비밀', r['markdown'])


if __name__ == '__main__':
    unittest.main()
