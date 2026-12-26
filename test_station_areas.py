"""횡단면도 측점별 면적표 대조 시험(숫자는 모두 지어낸 값)."""
import os
import tempfile
import unittest

import drawing_pipeline as dp
import station_areas as sa
from test_dxf_tables import dxf, text
from test_estimate_check import make_xlsx

HEAD = [['측 점', None, None, None, '거 리', '1. 시험돌', None, '2. 시험고르기', None],
        [None, None, None, None, None, 'A (㎡)', 'V (㎥)', 'L (m)', 'A (㎡)']]
ST = [('NO. 0', (0, None, None), 0), ('NO. 0+5.00', (0, '+', 5), 5), ('NO. 1', (1, None, None), 15), ('NO. 2', (2, None, None), 20), ('NO. 3', (3, None, None), 20)]
A = [(10, 4), (12, 5), (12.5, 5.2), (13, 5), (14, 6)]


def sheet(areas=A, stations=ST, total=True, volume=None):
    out, prev, sums = [list(r) for r in HEAD], None, [0, 0]
    for (_, (no, sign, off), dist), a in zip(stations, areas):
        v = [(x + y) / 2 * dist if prev else 0 for x, y in zip(a, prev or a)]
        sums = [s + x for s, x in zip(sums, v)]
        out.append([no, sign, off, None, dist, a[0], v[0], a[1], v[1]])
        prev = a
    for (r, c), x in (volume or {}).items():
        out[r][c] = x
    return out + ([['합계', None, None, None, None, None, sums[0], None, sums[1]]] if total else [])


def draw(areas=A, names=None, x0=0.0):
    t = []
    for i, a in enumerate(areas):
        cells = [(names or [s[0] for s in ST])[i]] + [f'{v:.2f}' if v else '-' for v in a]
        t += [{'text': c, 'x': x0 + 20.0 * k, 'y': -10.0 * i, 'h': 2.0, 'w': 5.0} for k, c in enumerate(cells)]
    return t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_(self, texts, sheets):
        p = os.path.join(self.tmp.name, 'q.xlsx')
        make_xlsx(p, sheets if isinstance(sheets, dict) else {'입적표': sheets})
        r = sa.compare([{'file': 'x.dxf', 'rows': sa.extract(texts)}], [{'path': p, 'name': 'q.xlsx'}])
        return r, sa.markdown(r)


class ExtractTests(unittest.TestCase):
    def test_rows_side_by_side_and_dashes(self):
        r = sa.extract(draw([(1, 0), (2, 3), (4, 5)]) + draw([(6, 7), (8, 9), (1, 2)], x0=200))
        self.assertEqual(sorted(x['values'] for x in r), [[1, 0], [1, 2], [2, 3], [4, 5], [6, 7], [8, 9]])

    def test_label_forms(self):
        k = lambda s: sa._key(sa._LABEL.match(s))
        self.assertEqual(k('NO. 0 + 6.25'), (0, 6.25, '', False))
        self.assertEqual(k('NO.1(전)'), (1, 0.0, '전', False))
        self.assertEqual(k("NO. 7'-2.25"), (7, -2.25, '', True))
        self.assertIsNone(sa._LABEL.match('NO.'))

    def test_text_drawn_twice_and_ordinary_drawings(self):
        t = draw()
        self.assertEqual(sa.extract(t + t), sa.extract(t))
        self.assertEqual(sa.extract([{'text': s, 'x': i, 'y': 0, 'h': 1, 'w': 1} for i, s in enumerate(['NO.1', '3', '4', '평면도'])]), [])


class CompareTests(Base):
    def test_all_same(self):
        r, md = self.run_(draw(), sheet())
        self.assertEqual((r['tables'][0]['paired']['rows'], r['tables'][0]['paired']['diff'], r['unmatched']), (5, [], {}))
        self.assertIn('모두 같음', md)
        self.assertIn('다른 곳을 찾지 못했습니다', md)
        self.assertNotIn('| 위치 |', md)

    def test_one_cell_differs(self):
        a = list(A)
        a[2] = (12.5, 9.9)
        r, md = self.run_(draw(a), sheet())
        self.assertEqual([(d['drawing'], d['sheet']) for d in r['tables'][0]['paired']['diff']], [(9.9, 5.2)])
        self.assertIn('| NO.1 | 2. 시험고르기 | 9.90 | 5.20 |', md)

    def test_same_station_in_two_sections(self):
        b = [(x + 30, y + 9) for x, y in A]
        r, _ = self.run_(draw() + draw(b, x0=300), {'구간': sheet() + [['2) B구간']] + sheet(b)})
        self.assertEqual([t['paired']['diff'] for t in r['tables']], [[], []])

    def test_unrelated_table_is_not_compared(self):
        r, md = self.run_(draw([(x + 50, y + 70) for x, y in A]), sheet())
        self.assertIsNone(r['tables'][0]['paired'])
        self.assertIn('검산만 한 표 1개', md)

    def test_nothing_to_say_without_drawing_rows(self):
        self.assertIsNone(sa.compare([{'file': 'x.dxf', 'rows': []}], []))
        self.assertEqual(sa.markdown(None), '')


class RecheckTests(Base):
    def test_volume_total_and_distance(self):
        rows = sheet(volume={(3, 6): 99})
        rows[5][4] = 18                                                                  # NO.1 -> NO.2 는 20m 이어야 한다
        rows[5][6], rows[5][8] = (12.5 + 13) / 2 * 18, (5.2 + 5) / 2 * 18
        t = self.run_(draw(), rows)[0]['tables'][0]
        self.assertEqual([(v['row'], v['shown'], v['calc']) for v in t['volume']], [(4, 99.0, 55.0)])
        self.assertEqual(len(t['total']), 2)

    def test_distance_uses_the_usual_interval(self):
        st = [(f'NO. {i}', (i, None, None), 20 if i else 0) for i in range(6)]
        st[4] = ('NO. 4', (4, None, None), 25)
        a = [(10 + i, 5) for i in range(6)]
        t = self.run_(draw(a, [s[0] for s in st]), sheet(a, st))[0]['tables'][0]
        self.assertEqual([(d['shown'], d['calc']) for d in t['distance']], [(25.0, 20.0)])

    def test_station_forms_in_sheets(self):
        f = lambda *v: sa._station({i + 1: x for i, x in enumerate(v)}, 6, 7)
        self.assertEqual(f(1.0, '+', None, None, '(전)'), (1, 0.0, '전', False))
        self.assertEqual(f(1.0, None, 7.5), (1, 7.5, '', False))
        self.assertEqual(f(0.0, '-', 6.4), (0, -6.4, '', False))
        self.assertEqual(f('NO.3+12.5'), (3, 12.5, '', False))
        self.assertIsNone(f('비고'))

    def test_unreadable_station_stops_dependent_checks(self):
        rows = sheet()
        rows[4][0] = '가칭'
        t = self.run_(draw(), rows)[0]['tables'][0]
        self.assertEqual((t['skipped'], t['volume'], t['total'], t['distance']), ([5], [], [], []))

    def test_unreadable_first_station_is_reported(self):
        rows = sheet()
        rows[2][0] = '가칭'
        r, md = self.run_(draw(), rows)
        self.assertEqual((r['tables'][0]['skipped'], r['tables'][0]['total']), ([3], []))
        self.assertIn('측점을 읽지 못한 줄 1개(3행)', md)

    def test_cut_sheet_is_announced(self):
        import estimate_check as ec
        real = ec.iter_grid
        ec.iter_grid = lambda path: ((s, rows, True) for s, rows, _ in real(path))
        try:
            self.assertIn('앞부분만 읽었습니다', self.run_(draw(), sheet())[1])
        finally:
            ec.iter_grid = real


class SuspectTests(Base):
    ST5 = [(f'NO. {i}', (i, None, None), 20 if i else 0) for i in range(5)]

    def suspects(self, areas):
        return self.run_(draw(areas, [s[0] for s in self.ST5]), sheet(areas, self.ST5))[0]['tables'][0]['suspects']

    def test_single_digit_slip(self):
        s, = self.suspects([(41.02, 7), (41.10, 7.02), (51.12, 7.02), (41.3, 7.1), (41.4, 7.1)])
        self.assertEqual((s['value'], s['guess'], round(s['volume'], 1)), (51.12, 41.12, 200.0))

    def test_real_change_of_section_is_not_flagged(self):
        self.assertEqual(self.suspects([(41.02, 7), (41.10, 7.02), (51.12, 9.5), (41.3, 7.1), (41.4, 7.1)]), [])
        self.assertEqual(self.suspects([(41, 7), (43, 7), (45, 7), (47, 7), (49, 7)]), [])


class PipelineTests(Base):
    def test_report_has_the_section(self):
        body = ''.join(text(t['x'], t['y'], t['text'], h=2.0) for t in draw())
        d, q = os.path.join(self.tmp.name, 'x.dxf'), os.path.join(self.tmp.name, 'q.xlsx')
        with open(d, 'wb') as f:
            f.write(dxf(body).encode('utf-8'))
        make_xlsx(q, {'입적표': sheet()})
        r = dp.analyze_project([{'path': d, 'name': '횡단면도.dxf'}], [{'path': q, 'name': 'q.xlsx'}], [])
        self.assertIn('⑩ 횡단면도', r['markdown'])
        self.assertIn('측점 5곳·10칸 비교, 모두 같음', r['markdown'])
        self.assertNotIn('표를 찾지 못했습니다', r['markdown'])


if __name__ == '__main__':
    unittest.main()
