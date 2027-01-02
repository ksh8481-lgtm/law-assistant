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

    def test_price_gap_goes_to_the_summary_once(self):
        finds = []
        with tempfile.TemporaryDirectory() as d:
            u.analyze([{'path': self.book(d), 'name': '가상.xlsx'}], finds=finds)
        gap = [x['won'] for x in finds if x['kind'] == '단가산출서와 내역서의 단가가 다름']
        self.assertEqual(gap, [-15000])                                        # (200-250)원 x 300㎡. 합계와 노무비를 더해 두 배로 세지 않는다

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


def spread_rows(q='40.', labor='2,500.', total=3750, head=3750, twice=True, rate='5.'):
    """칸마다 흩어진 서식(지어낸 값): 분수는 세 줄, 금액은 먼 오른쪽 칸. twice 면 왼쪽에도 머리글이 한 벌 더 있다."""
    H = {1: '산 출 근 거', 50: '합 계', 51: '노무비', 52: '재료비', 53: '경 비'}
    if twice:
        H.update({2: '합 계', 3: '노무비', 4: '재료비', 5: '경 비'})
    bar = {c: '─' for c in range(8, 16, 2)}
    return [(1, H), (2, {1: '7.가상운반(가상장비)[㎥]', 50: head, 51: '2,500', 52: '1,000', 53: '250'}),
            (4, {3: 'L', 4: '=', 5: '3.', 6: 'km', 8: 'V1', 9: '=', 10: '5.5', 11: 'km', 12: '/', 13: 'hr', 15: 'E', 16: '=', 17: '0.8'}),
            (6, {9: '60.', 20: '60.'}), (7, {3: 'N', 4: '=', **bar, 17: '=', **{c + 11: '─' for c in range(8, 16, 2)}, 31: '=', 32: '2.', 33: '회', 34: '/', 35: 'hr'}),
            (8, {8: 'L', 9: '×', 10: '5.', 11: '+', 12: 't', 19: '3.', 20: '×', 21: '5.', 22: '+', 23: '15.'}),
            (10, {3: 'Q', 4: '=', 5: 'N', 6: '×', 7: 'q', 8: '=', 9: '2.', 10: '×', 11: '20.', 12: '=', 13: q, 14: '㎥', 15: '/', 16: 'hr'}),
            (12, {3: '노무비', 5: ':', 6: '100,000', 7: '÷', 8: '40.', 9: '=', 10: labor}), (13, {3: '재료비', 5: ':', 6: '38,000', 7: '÷', 8: '40.', 9: '=', 10: '950.'}),
            (14, {3: '경', 4: '비', 5: ':', 6: '10,000', 7: '÷', 8: '40.', 9: '=', 10: '250.'}), (15, {3: '소', 4: '계', 5: ':', 6: '3,700.', 50: 3700.0, 51: '2,500.0', 52: '950.0', 53: '250.0'}),
            (17, {3: '잡재료비', 5: '1,000.', 6: '×', 7: rate, 8: '%', 9: '=', 10: '50.', 50: 50.0, 52: '50.0'}),
            (19, {3: '계', 5: ':', 6: '3,750', 50: total, 51: '2,500', 52: '1,000', 53: '250'})]


class SpreadTest(unittest.TestCase):
    def read(self, **k):
        return u.spread.read_blocks(spread_rows(**k), u.number)[0]

    def test_reads_scattered_cells_and_drawn_fractions(self):
        for twice in (True, False):
            b = self.read(twice=twice)
            self.assertEqual((b['no'], b['title'], b['unit']), (7, '가상운반(가상장비)', '㎥'))
            self.assertIn('((60.) / (3. × 5. + 15.))', ' '.join(t for _, t, _ in b['lines']))
            self.assertEqual(u.check_lines(b), (11, [], [], 0))
            self.assertEqual(u.check_total(b), {})
            self.assertEqual(u.final_price(b)['합계'], 3750)

    def test_finds_planted_errors(self):
        self.assertEqual([(c, s) for _, _, c, s in u.check_lines(self.read(q='45.'))[1]], [(40, 45)])
        self.assertEqual([(c, s) for _, _, c, s in u.check_lines(self.read(labor='2,600.'))[1]], [(2500, 2600), (2600, 2500)])      # 식과 소계 칸 양쪽에서
        self.assertEqual(len(u.check_lines(self.read(rate='6.'))[1]), 1)
        self.assertEqual(set(u.check_total(self.read(total=4750))), {'합계'})

    def test_truncated_last_digit_is_not_an_error(self):
        for shown, wrong in (('16.66', 0), ('16.67', 0), ('16.6', 0), ('16.64', 1)):
            b = {'spread': True, 'lines': [(1, f'N = 50. ÷ 3. = {shown} 회', {k: None for k in u.PARTS})]}
            self.assertEqual(len(u.check_lines(b)[1]), wrong, shown)

    def test_symbols_are_not_guessed(self):
        b = {'spread': True, 'lines': [(1, 'Q = N × 3. = 9. ㎥', {k: None for k in u.PARTS})]}
        self.assertEqual(u.check_lines(b), (0, [], [], 1))

    def test_percent_sign_dropped_in_the_copied_formula(self):
        bad = lambda t: len(u.check_lines({'spread': True, 'lines': [(1, t, {k: None for k in u.PARTS})]})[1])
        self.assertEqual(bad('A × 200. × 10. % = 50. × 200. × 10. = 1,000.'), 0)
        self.assertEqual(bad('50. × 10. % = 5. B = 50. × 200. = 100.'), 1)      # 같은 줄의 다른 식은 봐주지 않는다
        self.assertEqual(bad('2. × 3. = 6. ㎥ + 2. = 8. ㎥'), 0)

    def test_decorative_line_is_not_a_fraction(self):
        rows = spread_rows()
        rows.insert(-1, (18, {c: '─' for c in range(3, 20, 2)}))
        b = u.spread.read_blocks(rows, u.number)[0]
        self.assertEqual((u.check_lines(b)[1], u.check_total(b), u.final_price(b)['합계']), ([], {}, 3750))

    def test_middle_totals(self):
        m = lambda t, x: (1, t, {'합계': x, '노무비': x, '재료비': None, '경비': None})
        lines = [m('소계', 100.0), m('소계', 20.0), m('소계', 30.0), m('계', 50.0), m('계', 150.0)]
        self.assertEqual(u.check_total({'spread': True, 'lines': lines}), {})
        self.assertEqual(set(u.check_total({'spread': True, 'lines': lines[:-1] + [m('계', 190.0)]})), {'합계', '노무비'})
        self.assertIsNone(u.check_total({'spread': True, 'lines': lines[:3] + [m('계', 77.0), m('계', 150.0)]}))      # 중간 계가 무엇을 더한 것인지 모른다

    def test_report_compares_with_the_list_and_unit_price_sheets(self):
        def grid(rows):
            out = []
            for n, row in rows:
                while len(out) < n:
                    out.append([])
                out[n - 1] = [row.get(c) for c in range(1, 54)]
            return out
        listed = [['No', '품 명', '규 격', '단위', '합 계', '노무비', '재료비', '경 비', '비 고'], ['7', '가상운반', '가상장비', '㎥', 3750, '2,500', '1,000', '250', None]]
        unit = [['공 종', '규 격', '수 량', '단위', '합 계', None, '노 무 비', None, '재 료 비', None, '경 비', None, '비 고'],
                ['가상운반', None, 1, '㎥', 3900, 3900, '2,650', 2650, '1,000', 1000, '250', 250, '단산7참조']]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'a.xlsx')
            make_xlsx(path, {'단가산출총괄표': listed, '단가산출': grid(spread_rows()), '일위대가': unit})
            md = u.analyze([{'path': path, 'name': 'a.xlsx'}])['markdown']
        self.assertIn('단산 7 가상운반(가상장비) | 합계 | 3,750 | 🟡 3,900 | 일위대가 2행', md)
        self.assertIn('3곳 견주어 1곳이 다릅니다', md)
        self.assertNotIn('소규모 공사 추가 금액**', md)


def made(no, title, *lines, spread=True):
    """지어낸 산근. 줄은 글만 있고 금액 칸은 비었다."""
    return {'no': no, 'title': title, 'spread': spread, 'row': 1, 'price': {}, 'lines': [(i + 2, t, {k: None for k in u.PARTS}) for i, t in enumerate(lines)]}


class CompareTest(unittest.TestCase):
    c = u.unit_cost_compare

    def odd(self, *lines, title='가상운반', **k):
        return [(x[1], x[2], x[3]) for x in self.c.conditions(made(1, title, *lines, **k))['odd']]

    def sea(self, no, l1='0.2', e='0.8', labor='100,000', job='150,000'):
        return made(no, f'가상운반(규격{no})', '가 .시공조건', f'2. 대기장소에서 현장까지 거리: L1 = {l1} km', '4. 운반속도', f'V1 = 5. km / hr {{적재시}} E = {e} {{해상}}',
                     '나 . 가상예인 ( 예선 (100kW) )', 'Q = 2. × 10. = 20. 개 / hr', f'노무비 : {labor} ÷ 20. = 5,000.', f'보통인부 {job} × 0.01 = 1,500.')

    def test_finds_the_one_that_differs(self):
        r = self.c.compare([self.sea(1), self.sea(2), self.sea(3, l1='5.'), self.sea(4)])
        self.assertEqual([(s[0], s[1], s[2], [(v, [i for i, _ in w]) for v, w in s[4]], s[5]) for s in r['steps']], [('시공조건', 'L1', 'km', [('0.2', [0, 1, 3]), ('5', [2])], True)])
        self.assertEqual((r['costs'], r['odd'], r['keys'], r['shared']), ([], [], 3, 2))

    def test_split_values_are_listed_without_a_mark(self):
        r = self.c.compare([self.sea(1), self.sea(2, e='0.7'), self.sea(3, e='0.7'), self.sea(4)])
        self.assertEqual([(s[1], s[5]) for s in r['steps']], [('E', False)])
        r = self.c.compare([self.sea(1, e='0.6'), self.sea(2, e='0.7'), self.sea(3)])
        self.assertEqual((r['steps'], r['scattered']), ([], ['시공조건 E']))      # 모두 다르면 이름만 알린다

    def test_same_machine_or_worker_with_another_price(self):
        r = self.c.compare([self.sea(1), self.sea(2, labor='110,000'), self.sea(3, job='151,000')])
        self.assertEqual([(c[0], c[1]) for c in r['costs']], [('예선(100kW)', '노무비'), ('보통인부', '노임')])

    def test_same_density_with_another_swell_factor(self):
        r = self.c.compare([made(1, '가', 'q1 = ( Tt / rt ) × Lt × f = ( 20. / 1.5 ) × 1.1 × 0.9 = 13.2 ㎥ / 대'), made(2, '나', 'q = 20. / 1.5 × 1.6 = 21.33 f = 0.9')])
        self.assertEqual([(x[0], [v for v, _ in x[1]]) for x in r['loads']], [('1.5', ['1.1', '1.6'])])

    def test_number_put_in_the_formula(self):
        self.assertEqual(self.odd('L = 0.3 km t = 30. 분', 'N = 60. / ( L × 2. + t ) = 60. / ( 0.3 × 2. + 30. ) = 1.96'), [])
        self.assertEqual(self.odd('L = 0.4 km t = 30. 분', 'N = 60. / ( L × 2. + t ) = 60. / ( 0.3 × 2. + 30. ) = 1.96'), [('L 값', '앞에서 정한 값 0.4', '식에는 0.3')])
        self.assertEqual(self.odd('N = 60. / ( L × 2. + t ) = 60. / ( 0.3 × 3. + 30. ) = 1.94'), [('식에 넣은 숫자', '글자 식에는 2.', '숫자 식에는 3.')])
        self.assertEqual(self.odd('q = 0.7, k = 0.9, f = 1/1.25 = 0.8', 'Q = 3600 * q * k * f', 'Q = 3600 * 0.7 * 0.9 * 0.80 = 1814', spread=False), [])

    def test_several_conditions_on_one_line(self):
        got = lambda *t: [(x['name'], x['value'], x['unit']) for x in self.c.conditions(made(1, '가상', *t))['set']]
        self.assertEqual(got('L = 0.3 km t = 30. 분 E = 0.8'), [('L', '0.3', 'km'), ('t', '30.', '분'), ('E', '0.8', '')])
        self.assertEqual(got('q = 1.0, k = 0.55, cm = 21sec(135˚)'), [('q', '1.0', ''), ('k', '0.55', ''), ('cm', '21', 'sec')])      # 쉼표 앞에서 수를 자르지 않는다
        self.assertEqual(got('B = 1,200. ㎥ f = 1. / 1.25 = 0.8'), [('B', '1,200.', '㎥'), ('f', '0.8', '')])

    def test_divided_by_a_number_that_was_not_computed(self):
        self.assertEqual(self.odd('Q = 2. × 10. = 20. 개 / hr', '노무비 : 100,000 ÷ 20. = 5,000.'), [])
        self.assertEqual(self.odd('Q = 2. × 10. = 20. 개 / hr', '노무비 : 100,000 ÷ 25. = 4,000.'), [('노무비를 나눈 시공량', '앞에서 구한 값 가운데 없음', '식에는 25.')])

    def test_explanation_and_formula(self):
        self.assertEqual(self.odd('인건비 {월20.5일}', '가상기술인 : 200,000 × 1. 인 × 23. 일 × 10. 개월 = 46,000,000.'), [('한 달 일수', '설명에 월 20.5일', '식에는 23일')])
        self.assertEqual(self.odd('잡재료비 ( 노무비의 3 % )', '1,000. × 2. % = 20.'), [('비율', '설명에 3%', '식에는 2%')])
        self.assertEqual(self.odd('잡재료비 ( 노무비의 2 % )', '1,000. × 2. % = 20.'), [])
        self.assertEqual(self.odd('가 . 상차 : 굴삭기(유압식백호) (1.0㎥;암보정)', 'q = 0.7 f = 0.9'), [('버킷 용량', '장비 이름에 1.0㎥', '식에는 q = 0.7')])
        self.assertEqual(self.odd('q4 = 0.5 × 1.6 = 0.8 ㎥', title='해상운반(0.3㎥급)'), [('규격', '제목에 0.3㎥급', '식에는 0.5㎥')])
        self.assertEqual(self.odd('q4 = 0.5 × 1.6 = 0.8 ㎥', title='해상운반(0.3㎥급이하)'), [])

    def test_works_are_not_mixed(self):
        dig = lambda no, t, q: made(no, t, '1) 굴삭기(1.0㎥)', f'Q = {q} ㎥/일', spread=False)
        self.assertEqual(self.c.compare([dig(1, '흙깎기 (토사)', 300), dig(2, '터파기 (토사)', 500)])['keys'], 0)      # 제목이 장비뿐이면 같은 작업이 아니다
        self.assertEqual(len(self.c.compare([dig(1, '터파기 (토사)', 300), dig(2, '터파기 (연암)', 500)])['steps']), 1)

    def test_report(self):
        md = '\n'.join(u.report([self.sea(1), self.sea(2), self.sea(3, l1='5.'), self.sea(4)], {}))
        self.assertIn('| 시공조건 | L1 (대기장소에서 현장까지 거리) | 0.2 km: 단산 1, 2, 4 / 🟡 5 km: 단산 3 (3행) |', md)
        self.assertIn('값이 다르다고 틀린 것은 아닙니다', md)
        with mock.patch.object(self.c, 'compare', side_effect=RuntimeError('비밀')), mock.patch('builtins.print'):
            md = '\n'.join(u.report([self.sea(1)], {}))
        self.assertIn('산근 검산', md)
        self.assertIn('오류가 나 건너뛰었습니다(RuntimeError)', md)
        self.assertNotIn('비밀', md)

    def test_long_line_is_fast(self):
        import time
        t = time.time()
        for x in ('A = ' + '1 × ' * 5000, '가 ' * 5000 + '=', '(' * 5000 + '1', 'L = 1. km ' * 2000, '가 . ' + '가(1' * 3000):
            self.c.conditions(made(1, '가상', x))
        self.assertLess(time.time() - t, 5)


if __name__ == '__main__':
    unittest.main()
