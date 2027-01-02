"""earthwork_check 시험 - 토공량계산서 글자(합성 데이터)로 줄 체적·소계·집계표·누가토량 검산을 확인한다.
python test_earthwork_check.py
"""
import os
import tempfile
import unittest

from test_font import KOREAN
import unicodedata

import earthwork_check as ew


# ------------------------------------------------------------------ 계산서 모양 글자를 만드는 도우미
def _w(ch):
    return 2 if unicodedata.east_asian_width(ch) in 'WF' else 1


def put(cells, col, text):
    """칸 격자(화면 칸 단위)에 글자를 둔다. 한글은 두 칸."""
    c = col
    for ch in text:
        while len(cells) <= c + 1:
            cells.append(' ')
        cells[c] = ch
        if _w(ch) == 2:
            cells[c + 1] = ''
        c += _w(ch)


def line_of(cells):
    return ''.join(cells).rstrip() + ' '


def number_line(label, dist, vals, fmts):
    cells = []
    put(cells, 3, label)
    x = 14
    nums = ([dist] if dist is not None else []) + vals
    f = ['{:.4f}'] + fmts if dist is not None else fmts
    for v, fm in zip(nums, f):
        s = fm.format(v)
        x += 10
        put(cells, x - len(s), s)
    return line_of(cells)


def build_page(group_titles, names, kinds, rows, sub=True, mutate=None, total_mutate=None):
    """group_titles: [(제목, 쌍 수)], names: 쌍마다 이름. kinds: 쌍마다 ('면적','체적') 또는 ('길이','면적').
    rows: [(측점, 거리, [첫째값...])] - 둘째 값(체적)은 평균단면적법으로 계산해 넣는다."""
    K = len(names)
    pair_x = [24 + 22 * k for k in range(K)]
    l0, l1, l2, hd = [], [], [], []
    k = 0
    for title, n in group_titles:                      # 실제 계산서처럼 별표가 그룹의 모든 열 폭을 덮는다
        width = 22 * n - 4
        pad = (width - 2 * len(title) - 2) // 2
        put(l0, pair_x[k], '*' * pad + ' ' + title + ' ' + '*' * pad)
        k += n
    for k in range(K):
        put(l1, pair_x[k], '--- ' + names[k] + ' ---')
    put(hd, 4, '측  점')
    put(hd, 16, '거리')
    for k in range(K):
        put(hd, pair_x[k], kinds[k][0])
        put(hd, pair_x[k] + 10, kinds[k][1])
    lines = [line_of(l0), line_of(l1), line_of(l2), line_of(hd), '  ' + '-' * 120]
    prev = [0.0] * K
    sums1, sums2 = [0.0] * K, [0.0] * K
    for st, d, firsts in rows:
        vals = []
        for k in range(K):
            a = round(firsts[k], 1)
            b = round((prev[k] + a) / 2 * d, 2)
            if mutate and mutate[0] == st and mutate[1] == k:
                b = round(b + mutate[2], 2)
            vals += [a, b]
            sums1[k] += a
            sums2[k] += b
            prev[k] = a
        cells = []
        put(cells, 3, st)
        x = 14
        for v, fm in zip([d] + vals, ['{:.4f}'] + ['{:.1f}', '{:.2f}'] * K):
            s = fm.format(v)
            x += 10
            put(cells, x - len(s) + 0, s)
        lines.append(line_of(cells))
    tv = []
    for k in range(K):
        tv += [round(sums1[k], 1), round(sums2[k], 2)]
    if total_mutate:
        tv[total_mutate[0]] = round(tv[total_mutate[0]] + total_mutate[1], 2)
    for word in (['소    계', '총    계'] if sub else ['총    계']):
        cells = []
        put(cells, 10, word)
        x = 24
        for v, fm in zip(tv, ['{:.1f}', '{:.2f}'] * K):
            s = fm.format(v)
            x += 10
            put(cells, x - len(s), s)
        lines.append(line_of(cells))
    return '\n'.join(lines), [tv[2 * k + 1] for k in range(K)]


def summary_page(items):
    out = ['                         ************  토  공  량  집  계  표  ************', '']
    for tag, indent, name, val, unit in items:
        out.append(' ' * (19 + indent) + f'{tag}  {name}'.ljust(30) + '-----------' + f'{val:>12} {unit} ')
    return '\n'.join(out)


ROWS = [('0+00.0000', 0.0, [0.0, 0.0]), ('0+01.5000', 1.5, [6.0, 1.0]), ('0+03.4700', 1.97, [10.1, 2.2]),
        ('0+05.8000', 2.33, [12.4, 0.0]), ('1+00.0000', 14.2, [10.3, 3.0])]
GROUPS = [('흙깎기', 2), ('흙쌓기', 1)]
NAMES = ['토사', '리핑암', '노체']
KINDS = [('면적', '체적')] * 3
ROWS3 = [(s, d, f + [0.5]) for s, d, f in ROWS]


def make_pages(**kw):
    page, totals = build_page(GROUPS, NAMES, KINDS, ROWS3, **kw)
    summ = summary_page([('1.', 0, '흙깎기', f'{totals[0] + totals[1]:.2f}', 'M3'),
                         ('1)', 5, '토    사', f'{totals[0]:.2f}', 'M3'),
                         ('2)', 5, '리 핑 암', f'{totals[1]:.2f}', 'M3'),
                         ('2.', 0, '흙쌓기', f'{totals[2]:.2f}', 'M3'),
                         ('1)', 5, '노    체', f'{totals[2]:.2f}', 'M3')])
    return ['      토 공 량 계 산 서\n', page, summ], totals


class ParseTests(unittest.TestCase):
    def test_labels_follow_columns(self):
        pages, _ = make_pages()
        secs, unread = ew.parse_tables(pages)
        self.assertEqual(unread, [])
        self.assertEqual(len(secs), 1)
        self.assertEqual([p['key'] for p in secs[0]['pairs']], [('흙깎기', '토사'), ('흙깎기', '리핑암'), ('흙쌓기', '노체')])
        self.assertEqual(len(secs[0]['rows']), 5)
        self.assertEqual(len(secs[0]['subtotals']), 1)
        self.assertIsNotNone(secs[0]['total'])

    def test_summary_tree(self):
        pages, _ = make_pages()
        s = ew.parse_summary(pages)
        self.assertEqual([x['path'] for x in s], [('흙깎기',), ('흙깎기', '토사'), ('흙깎기', '리핑암'), ('흙쌓기',), ('흙쌓기', '노체')])


class CheckTests(unittest.TestCase):
    def test_clean_report_has_no_findings(self):
        pages, _ = make_pages()
        r = ew.analyze_pages(pages, 't.pdf')
        self.assertTrue(r['recognized'])
        self.assertEqual(r['findings'], [], r['findings'])
        self.assertGreaterEqual(r['stats']['tab_matched'], 3)
        self.assertEqual(r['stats']['rows'], 5)

    def test_wrong_row_volume_is_found(self):
        pages, _ = make_pages(mutate=('0+05.8000', 0, 3.0))
        r = ew.analyze_pages(pages, 't.pdf')
        kinds = {f['kind'] for f in r['findings']}
        self.assertIn('row', kinds)
        self.assertTrue(any('0+05.8000' in f['text'] and '흙깎기·토사' in f['text'] for f in r['findings']))

    def test_rounding_noise_is_not_reported(self):
        # 면적이 소수 첫째 자리로 찍히는 데서 오는 차이(거리×0.05 이내)는 오류가 아니다
        pages, _ = make_pages(mutate=('1+00.0000', 0, 0.3))
        r = ew.analyze_pages(pages, 't.pdf')
        self.assertFalse([f for f in r['findings'] if f['kind'] == 'row'])

    def test_total_not_equal_to_row_sum(self):
        pages, _ = make_pages(total_mutate=(1, 5.0))
        r = ew.analyze_pages(pages, 't.pdf')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'sum'])

    def test_summary_differs_from_total(self):
        pages, totals = make_pages()
        pages[2] = pages[2].replace(f'{totals[2]:.2f}', f'{totals[2] + 1:.2f}')
        r = ew.analyze_pages(pages, 't.pdf')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'tab' and '흙쌓기·노체' in f['text']])

    def test_parent_not_sum_of_children(self):
        pages, totals = make_pages()
        pages[2] = pages[2].replace(f'{totals[0] + totals[1]:.2f}', f'{totals[0] + totals[1] + 10:.2f}')
        r = ew.analyze_pages(pages, 't.pdf')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'sumtab'])

    def test_not_an_earthwork_file(self):
        r = ew.analyze_pages(['공사 개요 일반 문서', '아무 표'], 'x.pdf')
        self.assertFalse(r['recognized'])


class ScopeNoteTests(unittest.TestCase):
    """읽지 못한 부분을 '문제 없음'으로 보이게 하지 않는다(코덱스 검토 반영)."""

    def test_unreadable_tables_are_not_reported_as_clean(self):
        r = ew.analyze_pages(['토 공 량 계 산 서', '표 모양이 다른 쪽\n측점 거리'], 't.pdf')
        self.assertTrue(r['recognized'])
        md = ew.markdown([r])
        self.assertNotIn('✅', md)
        self.assertIn('검산할 표를 읽지 못해 확인하지 못했습니다', md)

    def test_clean_report_states_the_scope(self):
        pages, _ = make_pages()
        md = ew.markdown([ew.analyze_pages(pages, 't.pdf')])
        self.assertIn('읽은 범위에서는 틀린 곳을 찾지 못했습니다', md)
        self.assertIn('누가토량 표를 읽지 못해', md)               # 합성 계산서에는 누가토량 표가 없다

    def test_page_limit_is_reported(self):
        pages, _ = make_pages()
        r = ew.analyze_pages(pages, 't.pdf', total_pages=120)
        self.assertTrue([n for n in r['notes'] if '120쪽' in n and '앞 3쪽만' in n], r['notes'])

    def test_section_without_total_is_not_compared_to_the_summary(self):
        page, totals = build_page(GROUPS, NAMES, KINDS, ROWS3)
        lines = [ln for ln in page.split('\n') if not ln.strip().startswith('총')]
        summ = summary_page([('1.', 0, '흙쌓기', f'{totals[2] + 50:.2f}', 'M3'), ('1)', 5, '노    체', f'{totals[2] + 50:.2f}', 'M3')])
        r = ew.analyze_pages(['토 공 량 계 산 서', '\n'.join(lines), summ], 't.pdf')
        self.assertFalse([f for f in r['findings'] if f['kind'] == 'tab'])       # 마지막 소계를 총계처럼 비교하지 않는다
        self.assertTrue([n for n in r['notes'] if '총계 줄이 없는 표' in n], r['notes'])


class CumulativeTests(unittest.TestCase):
    def _page(self, bad=False):
        names = ['(토 사)', '(리핑암)', '(발파암)', '(합  계)', '(노 상)', '(노 체)', '(합  계)', '(차인토량)', '(횡방향토)', '(누가토량)']
        head = '    측  점      거리     ' + '     '.join(names)
        rows, cum = [], 0.0
        for st, cut, fill in (('0+00.0000', 0, 0), ('0+01.5000', 5.6, 0), ('0+03.4700', 17.91, 0.4)):
            vals = [cut, 0.0, 0.0, cut, 0.0, fill, fill, round(cut - fill, 2), fill, 0.0]
            cum = round(cum + vals[7], 2)
            vals[9] = cum + (1.0 if bad and st == '0+03.4700' else 0)
            rows.append(f'   {st}    1.5000   ' + '   '.join(f'{v:.2f}' for v in vals))
        return '누 가 토 량\n' + head + '\n  ------\n' + '\n'.join(rows)

    def test_flow_ok(self):
        t = ew.parse_cumulative(['x', self._page()])
        self.assertEqual(len(t), 1)
        f, n = ew.check_cumulative(t)
        self.assertEqual((f, n), ([], 3))

    def test_flow_broken(self):
        f, _ = ew.check_cumulative(ew.parse_cumulative(['x', self._page(bad=True)]))
        self.assertTrue([x for x in f if '누가토량' in x['text']])


class ExcelTests(unittest.TestCase):
    def test_values_found_and_missing(self):
        pages, totals = make_pages()
        grid = [('토공계획', [(3, {1: '흙깎기', 2: totals[0]}), (4, {1: '리핑암', 2: 999.0})], False)]
        r = ew.analyze_pages(pages, 't.pdf', [('1.토공.xlsx', grid)])
        by = {x['path']: x for x in r['excel']}
        self.assertEqual(by['흙깎기·토사']['verdict'], '같은 값 있음')
        self.assertEqual(by['흙깎기·리핑암']['verdict'], '같은 값 없음')
        self.assertNotIn('흙깎기', by)                      # 상위 항목은 엑셀 대조에서 뺀다
        md = ew.markdown([r])
        self.assertIn('같은 숫자를 찾지 못함', md)


class PdfTests(unittest.TestCase):
    def test_real_pdf_roundtrip(self):
        font = KOREAN
        if not os.path.exists(font):
            self.skipTest('한글 글꼴 없음')
        import pymupdf
        pages, _ = make_pages()
        doc = pymupdf.open()
        for t in pages:
            pg = doc.new_page(width=1400, height=900)
            pg.insert_font(fontname='kr', fontfile=font)
            y = 30
            for ln in t.split('\n'):
                pg.insert_text((20, y), ln, fontname='kr', fontsize=6)
                y += 9
        doc.subset_fonts()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 't.pdf')
            doc.save(p)
            doc.close()
            r = ew.analyze_pdf(p, 't.pdf')
        self.assertTrue(r['recognized'])
        self.assertEqual(r['findings'], [], r['findings'])
        self.assertEqual(r['stats']['rows'], 5)
        want = ew.analyze_pages(pages, 't.pdf')
        self.assertEqual([p['key'] for s in r['_sections'] for p in s['pairs']], [p['key'] for s in want['_sections'] for p in s['pairs']])   # 글꼴이 줄표를 다른 글자로 바꿔도 묶음 이름을 읽는다

    def test_lookalike_characters_are_read_as_space_and_hyphen(self):
        from unittest import mock
        page = mock.Mock()
        page.get_text.return_value = '\u2011\u2011 토사 \u2010\xad\xa0\u22121.5'
        doc = mock.MagicMock()
        doc.__enter__.return_value = doc
        doc.__len__.return_value = 1
        doc.__iter__.return_value = iter([page])
        with mock.patch('pymupdf.open', return_value=doc):
            self.assertEqual(ew.read_pdf_pages('x.pdf'), (['-- 토사 -- -1.5'], 1))


if __name__ == '__main__':
    unittest.main()
