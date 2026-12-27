"""횡단면도 측점별 면적표 대조 시험(숫자는 모두 지어낸 값)."""
import os
import tempfile
import unittest

import drawing_pipeline as dp
import station_areas as sa
from test_dxf_tables import _g, dxf, text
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


def trapezoid(i, area):
    """밑변·윗변이 있는 단면 두 층. 아래층 넓이 area, 위층 넓이는 2 고정. 측점마다 40m 씩 떨어뜨린다."""
    x, y, h = 60.0 * (i % 3), -40.0 * (i // 3), 2.0
    w = area / h
    low = [(x - w / 2 - 1, y + 5), (x + w / 2 + 1, y + 5), (x + w / 2 - 1, y + 5 + h), (x - w / 2 + 1, y + 5 + h)]
    top = [low[3], low[2], (low[2][0], low[2][1] + 2 / (w - 2)), (low[3][0], low[3][1] + 2 / (w - 2))]
    return low, top


class ShapeTests(Base):
    """도면에 그린 사다리꼴의 넓이 <-> 표·산출서에 적힌 값."""
    N = 9
    HEADS = [['측 점', None, None, None, '거 리', '1. 시험돌', None, '2. 시험덮개', None], [None] * 5 + ['A (㎡)', 'V (㎥)', 'A (㎡)', 'V (㎥)']]

    def report(self, drawn, written, gap=0.0, grid=True, label='NO. {}'):
        body = ''
        for i, a in enumerate(drawn):
            low, top = trapezoid(i, a)
            for ps, lay in ((low, '아무층A'), (top, '아무층B')):
                for p, q in zip(ps, ps[1:] + ps[:1]):
                    if lay == '아무층B' and p[1] == q[1] == low[2][1]:
                        continue
                    q = (q[0] - (q[0] - p[0]) * gap, q[1] - (q[1] - p[1]) * gap)
                    body += _g((0, 'LINE'), (8, lay), (10, p[0]), (20, p[1]), (11, q[0]), (21, q[1]))
            x, y = 60.0 * (i % 3), -40.0 * (i // 3)
            if grid:                                                      # 단면을 잘게 쪼개는 모눈 층은 스스로 걸러야 한다
                for k in range(-9, 10):
                    body += _g((0, 'LINE'), (8, '모눈'), (10, x + k * 1.5), (20, y + 3), (11, x + k * 1.5), (21, y + 14))
                for k in range(8):
                    body += _g((0, 'LINE'), (8, '모눈'), (10, x - 14), (20, y + 3 + k * 1.5), (11, x + 14), (21, y + 3 + k * 1.5))
            body += text(x, y, label.format(i), h=1.0)
            for k, s in enumerate([label.format(i), f'{written[i]:.2f}', '2.00']):
                body += text(400 + 15 * k, -5.0 * i, s, h=1.0)
        d, q = os.path.join(self.tmp.name, 'x.dxf'), os.path.join(self.tmp.name, 'q.xlsx')
        with open(d, 'wb') as f:
            f.write(dxf(body).encode('utf-8'))
        rows, prev = [list(r) for r in self.HEADS], None
        for i, a in enumerate(written):
            rows.append([i, None, None, None, 20 if i else 0, a, (a + prev) * 10 if i else 0, 2, 40 if i else 0])
            prev = a
        make_xlsx(q, {'입적표': rows})
        r = dp.analyze_project([{'path': d, 'name': '횡단면도.dxf'}], [{'path': q, 'name': 'q.xlsx'}], [])
        return r['stations']['tables'][0], r['markdown']

    AREAS = [20.0, 21.5, 23.0, 24.2, 22.7, 21.1, 26.0, 27.3, 25.4]

    def test_all_shapes_match_without_knowing_layer_names(self):
        t, md = self.report(self.AREAS, self.AREAS)
        self.assertEqual((t['shapes']['cells'], t['shapes']['same'], t['shapes']['diff']), (18, 18, []))
        self.assertIn('18곳 중 18곳이 산출서와 같음', md)

    def test_same_mistake_in_table_and_takeoff_is_found(self):
        w = list(self.AREAS)
        w[4] = 32.7
        t, md = self.report(self.AREAS, w)
        self.assertEqual(t['paired']['diff'], [])                              # 표와 산출서는 똑같이 틀려 표 대조로는 못 찾는다
        d, = t['shapes']['diff']
        self.assertEqual((d['value'], round(d['measured'], 1), round(d['volume'])), (32.7, 22.7, 200))
        self.assertIn('| NO.4 | 1. 시험돌 | 32.70 | **22.70** | +200.0 |', md)

    def test_small_gaps_are_closed(self):
        t, _ = self.report(self.AREAS, self.AREAS, gap=0.004)
        self.assertEqual(t['shapes']['diff'], [])
        self.assertGreaterEqual(t['shapes']['same'], 9)

    def test_unrelated_drawing_makes_no_claim(self):
        t, md = self.report([a + 7.77 + i for i, a in enumerate(self.AREAS)], self.AREAS)
        self.assertNotIn(0, [k for g in (t['shapes'] or {'groups': []})['groups'] for k in g])
        self.assertNotIn('그림을 잰 값', md)

    def test_open_shape_is_unread_not_wrong(self):
        a = list(self.AREAS)
        a[4] = 60.0                                                            # 옆 측점과 동떨어진 도형: 틀렸다고 하지 않는다
        t, _ = self.report(a, self.AREAS)
        self.assertEqual((t['shapes']['diff'], [u['key'][0] for u in t['shapes']['unread']]), ([], [4]))

    def test_lucky_combinations_are_not_trusted(self):
        import station_shapes as ss
        many = [round(0.5 + 0.37 * i, 3) for i in range(24)]
        self.assertGreater(ss.luck([(many, v) for v in (5.0, 6.1, 7.3, 8.2, 9.4)]), 0.2)
        self.assertEqual(ss.luck([([20.0, 2.0], 20.0), ([31.0, 2.0], 31.0)]), 0)

    def test_time_limit_keeps_the_table_comparison(self):
        import station_shapes as ss
        old, ss.MAX_SECONDS = ss.MAX_SECONDS, -1
        try:
            t, md = self.report(self.AREAS, self.AREAS)
        finally:
            ss.MAX_SECONDS = old
        self.assertIsNone(t['shapes'])
        self.assertEqual(t['paired']['diff'], [])
        self.assertIn('시간 안에 그림의 면적을 재지 못했습니다', md)
        self.assertNotIn('선이 닫혀 있지 않거나', md)


class LayerTests(unittest.TestCase):
    def test_layers_follow_segments(self):
        import dxf_tables as dt
        poly = _g((0, 'POLYLINE'), (8, 'P'), (70, 1)) + ''.join(_g((0, 'VERTEX'), (8, 'V'), (10, x), (20, y)) for x, y in ((0, 0), (1, 0), (1, 1))) + _g((0, 'SEQEND'), (8, 'S'))
        one = lambda lay: _g((0, 'LINE'), (8, lay), (10, 0), (20, 0), (11, 5), (21, 5))
        block = _g((0, 'BLOCK'), (2, 'B'), (10, 0), (20, 0)) + one('0') + one('안') + _g((0, 'ENDBLK'))
        ents = one('가') + poly + _g((0, 'INSERT'), (8, '놓은층'), (2, 'B'), (10, 0), (20, 0)) + one('나')
        layers = []
        segs, _ = dt.flatten(*dt.parse(dxf(ents, blocks=block).encode('utf-8')), layers)
        self.assertEqual((len(segs), layers), (7, ['가', 'P', 'P', 'P', '놓은층', '안', '나']))


if __name__ == '__main__':
    unittest.main()
