"""haul_check 시험 - 토량운반계산서 글자(합성 데이터)로 줄 계·소계·총계·구간 이음·토공량계산서 대조를 확인한다.
python test_haul_check.py
"""
import os
import tempfile
import unittest

from test_font import KOREAN

import earthwork_check as ew
import haul_check as hc


def vertical(items):
    """실제 PDF 처럼 글자가 한 줄에 하나씩 세로로 나오는 모양."""
    return '\n'.join(str(x) for x in items) + '\n'


def n2(x):
    return f'{x:.2f}'


HAUL_ROWS = [(1, '0+000.00', '0+003.47', '0+002.18', 23.51, 0.0, 0.0),
             (2, '0+003.47', '2+000.00', '1+000.03', 6548.77, 902.80, 6.40)]
WIDE = [('00000.0000', 0.0), ('00001.5000', 0.0), ('10000.0000', 0.71), ('10008.0000', 0.40), ('20000.0000', 0.0)]


def haul_page(rows=HAUL_ROWS, bad_row=None, bad_total=None, gap=False):
    items = ['토 량 운 반 계 산 서'.split()[0], '번호', '시', '점']
    items = ['사', '토', '번호', '시  점', '종  점', '중간점', '토  사', '리핑암', '발파암', '계']
    cols = [0.0, 0.0, 0.0]
    for no, s, e, m, a, b, c in rows:
        tot = a + b + c
        if bad_row == no:
            tot += 5
        if gap and no == 2:
            s = '0+003.50'
        items += [no, s, e, m, n2(a), n2(b), n2(c), n2(tot)]
        cols = [cols[0] + a, cols[1] + b, cols[2] + c]
    allsum = sum(cols)
    t = [n2(cols[0]), n2(cols[1]), n2(cols[2]), n2(allsum)]
    if bad_total:
        t[3] = n2(allsum + bad_total)
    items += ['소    계'] + t + ['총    계'] + t
    return vertical(items), allsum


def wide_pages(rows=WIDE, bad_total=None, bad_station=None):
    items = ['횡       무       대', '측점(NO.)', '토  사', '리핑암', '발파암', '계']
    tot = 0.0
    for st, v in rows:
        if bad_station == st:
            v += 1
        items += [st, n2(v), '0.00', '0.00', n2(v)]
        tot += v
    last = [n2(tot), '0.00', '0.00', n2(tot + (bad_total or 0))]
    items += ['소    계'] + last + ['총    계'] + last
    return vertical(items), tot


def cover():
    return '토 량 운 반 계 산 서\n공사명 : 시험\n'


def ew_result(haul_total, fill_total, wide_rows=WIDE, nugaton=None):
    """토공량계산서 분석 결과 흉내(집계표 누가토량·누가토량 표)."""
    names = ['토사', '리핑암', '발파암', '합계', '노상', '노체', '합계', '차인토량', '횡방향토', '누가토량']
    rows = []
    for st, v in wide_rows:
        n, m = divmod(float(st), 10000)
        rows.append({'station': f'{int(n)}+{m:07.4f}', 'dist': 1.0, 'vals': [0.0] * 8 + [v, 0.0]})
    rows[0]['vals'][9] = 0.0
    rows[-1]['vals'][9] = nugaton if nugaton is not None else haul_total
    summ = [{'path': ('누가토량',), 'value': haul_total, 'unit': 'M3', 'page': 9, 'text': ''},
            {'path': ('누가토량', '흙쌓기'), 'value': fill_total, 'unit': 'M3', 'page': 9, 'text': ''}]
    return {'recognized': True, 'kind': 'earth', 'name': 'e.pdf', 'findings': [], 'notes': [], 'excel': [],
            'stats': {}, '_summary': summ, '_cumulative': [{'page': 8, 'names': names, 'rows': rows}]}


def pages_ok(**kw):
    h, total = haul_page(**{k: v for k, v in kw.items() if k in ('rows', 'bad_row', 'bad_total', 'gap')})
    w, wt = wide_pages(**{k: v for k, v in kw.items() if k in ('bad_station',)}) if 'bad_station' in kw else wide_pages()
    return [cover(), h, w], total, wt


class ParseTests(unittest.TestCase):
    def test_vertical_text_is_parsed(self):
        pages, _, _ = pages_ok()
        haul, wide, unread = hc.parse_pages(pages)
        self.assertEqual(len(haul['rows']), 2)
        self.assertEqual(len(wide['rows']), 5)
        self.assertEqual(unread, [])
        self.assertEqual(len(haul['sub']), 1)
        self.assertEqual(len(haul['tot']), 1)

    def test_detects_haul_and_leaves_earthwork_alone(self):
        pages, _, _ = pages_ok()
        self.assertTrue(hc.is_haul(pages))
        self.assertFalse(hc.is_haul(['토 공 량 계 산 서']))

    def test_station_formats(self):
        self.assertEqual(hc.station_key('14+015.90'), (14, 15.9))
        self.assertEqual(hc.station_key('10008.0000'), (1, 8.0))
        self.assertEqual(hc.station_key('00001.5000'), (0, 1.5))
        self.assertEqual(hc.station_key('0+01.5000'), (0, 1.5))


class CheckTests(unittest.TestCase):
    def test_clean(self):
        pages, _, _ = pages_ok()
        r = ew.analyze_pages(pages, 'h.pdf')
        self.assertEqual(r['kind'], 'haul')
        self.assertEqual(r['findings'], [], r['findings'])
        self.assertEqual((r['stats']['haul_rows'], r['stats']['wide_rows']), (2, 5))

    def test_row_total_wrong(self):
        pages, _, _ = pages_ok(bad_row=2)
        r = ew.analyze_pages(pages, 'h.pdf')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'row' and '번호 2' in f['text']], r['findings'])

    def test_grand_total_wrong(self):
        pages, _, _ = pages_ok(bad_total=10.0)
        r = ew.analyze_pages(pages, 'h.pdf')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'sum' and '총계 계' in f['text']], r['findings'])
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'sum' and '소계 계' in f['text']])

    def test_gap_between_sections(self):
        pages, _, _ = pages_ok(gap=True)
        r = ew.analyze_pages(pages, 'h.pdf')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'seq' and '끊기거나 겹칩니다' in f['text']], r['findings'])

    def test_unreadable_is_not_clean(self):
        r = ew.analyze_pages(['토 량 운 반 계 산 서', '표 없음'], 'h.pdf')
        md = ew.markdown([r])
        self.assertNotIn('✅', md)
        self.assertIn('검산할 표를 읽지 못해', md)


class RobustnessTests(unittest.TestCase):
    """코덱스 검토 반영: 줄이 빠지거나 표 종류가 섞여도 조용히 넘어가지 않는다."""

    def test_a_dropped_middle_row_is_visible(self):
        pages, _, _ = pages_ok()
        txt = pages[1].replace('\n2+000.00\n', '\nX\n')                      # 두 번째 줄의 종점을 못 읽는 모양으로 깨뜨린다
        self.assertNotEqual(txt, pages[1])
        r = ew.analyze_pages([pages[0], txt, pages[2]], 'h.pdf')
        self.assertEqual(r['stats']['haul_rows'], 1)
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'sum'], r['findings'])   # 총계가 줄 합과 어긋난다고 사실로 나온다

    def test_subtotal_after_other_table_header_goes_to_that_table(self):
        toks = ['번호', '1', '0+000.00', '0+001.00', '0+000.50', '1.00', '0.00', '0.00', '1.00',
                '소계', '1.00', '0.00', '0.00', '1.00',
                '측점(NO.)', '소계', '0.00', '0.00', '0.00', '0.00']                 # 횡무대 줄 없이 소계만 있다
        haul, wide, _ = hc.parse_pages(['\n'.join(toks)])
        self.assertEqual(len(haul['sub']), 1)
        self.assertEqual(len(wide['sub']), 1)

    def test_missing_cumulative_table_is_announced(self):
        pages, total, wt = pages_ok()
        h = ew.analyze_pages(pages, 'h.pdf')
        e = ew_result(total, wt)
        e['_cumulative'] = []
        ew.cross_check_all([e, h])
        self.assertTrue([n for n in h['notes'] if '누가토량 표(횡방향토 열)를 찾지 못해' in n], h['notes'])

    def test_other_kinds_are_not_taken_for_earthwork(self):
        pages, _, _ = pages_ok()
        h = ew.analyze_pages(pages, 'h.pdf')
        ew.cross_check_all([{'recognized': True, 'kind': 'other', 'name': 'x', 'notes': [], 'findings': []}, h])
        self.assertTrue([n for n in h['notes'] if '토공량계산서를 같이 올리지 않아' in n], h['notes'])


class CrossTests(unittest.TestCase):
    def test_matching_earthwork_has_no_findings(self):
        pages, total, wt = pages_ok()
        h = ew.analyze_pages(pages, 'h.pdf')
        res = ew.cross_check_all([ew_result(total, wt), h])
        self.assertEqual(h['findings'], [], h['findings'])
        self.assertGreaterEqual(h['stats']['cross'], 7)

    def test_total_haul_differs_from_nugaton(self):
        pages, total, wt = pages_ok()
        h = ew.analyze_pages(pages, 'h.pdf')
        ew.cross_check_all([ew_result(total + 3, wt), h])
        self.assertTrue([f for f in h['findings'] if f['kind'] == 'cross' and '총 운반량' in f['text']], h['findings'])

    def test_wide_total_differs_from_fill(self):
        pages, total, wt = pages_ok()
        h = ew.analyze_pages(pages, 'h.pdf')
        ew.cross_check_all([ew_result(total, wt + 2), h])
        self.assertTrue([f for f in h['findings'] if '횡무대 합계' in f['text']], h['findings'])

    def test_station_value_differs_from_cumulative_table(self):
        pages, total, wt = pages_ok(bad_station='10008.0000')
        h = ew.analyze_pages(pages, 'h.pdf')
        ew.cross_check_all([ew_result(total, wt - 0, nugaton=total), h])
        self.assertTrue([f for f in h['findings'] if '횡무대 측점 10008.0000' in f['text']], h['findings'])

    def test_without_earthwork_it_says_so(self):
        pages, _, _ = pages_ok()
        h = ew.analyze_pages(pages, 'h.pdf')
        ew.cross_check_all([h])
        self.assertTrue([n for n in h['notes'] if '토공량계산서를 같이 올리지 않아' in n], h['notes'])
        self.assertIn('토량운반계산서', ew.markdown([h]))


class PdfTests(unittest.TestCase):
    def test_real_pdf_roundtrip(self):
        font = KOREAN
        if not os.path.exists(font):
            self.skipTest('한글 글꼴 없음')
        import pymupdf
        pages, _, _ = pages_ok(bad_row=1)
        doc = pymupdf.open()
        for t in pages:
            pg = doc.new_page(width=600, height=1600)
            pg.insert_font(fontname='kr', fontfile=font)
            y = 20
            for ln in t.split('\n'):
                pg.insert_text((20, y), ln, fontname='kr', fontsize=8)
                y += 10
        doc.subset_fonts()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'h.pdf')
            doc.save(p)
            doc.close()
            r = ew.analyze_pdf(p, 'h.pdf')
        self.assertTrue(r['recognized'])
        self.assertEqual(r['kind'], 'haul')
        self.assertTrue([f for f in r['findings'] if f['kind'] == 'row'], r['findings'])


if __name__ == '__main__':
    unittest.main()
