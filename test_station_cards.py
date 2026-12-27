"""횡단면도 측점마다 적힌 수량표 대조(station_cards.py) 시험. 숫자는 모두 지어낸 값."""
import os
import tempfile
import unittest

import drawing_pipeline as dp
import station_cards as sc
from test_dxf_tables import dxf, text
from test_estimate_check import make_xlsx

KEYS = [(0, 0), (0, 10), (1, 0), (1, 10), (2, 0), (2, 10)]
VALS = [(3.1, 1.2), (4.2, 0), (5.3, 1.6), (6.4, 1.8), (7.5, 2.1), (8.6, 2.4)]      # (깎기, 쌓기)


def card(key, vals, x0, y0=0.0, h=1.0):
    t = [{'text': f'{key[0]}+{key[1]:.2f}', 'x': x0, 'y': y0, 'h': h, 'w': 4.0}]
    for i, v in enumerate((vals[0], 0.7, vals[1])):                                  # 가운데 0.7 은 산출서에 없는 값
        t.append({'text': f'{v:.2f}' if v else '-', 'x': x0 + 1, 'y': y0 - 2.0 * (i + 2), 'h': h, 'w': 2.0})
    return t


def draw(vals=VALS, keys=KEYS):
    return [t for i, (k, v) in enumerate(zip(keys, vals)) for t in card(k, v, 60.0 * i)]


def sheet(vals=VALS):
    out = [['측 점', None, None, '거 리', '흙깎기', None, '흙쌓기', None], [None, None, None, None, '면적', '체적', '면적', '체적']]
    prev = None
    for (no, off), v in zip(KEYS, vals):
        d = 10 if prev else 0
        q = [(a + b) / 2 * d for a, b in zip(v, prev or v)]
        out.append([no, '+' if off else None, off or None, d, v[0], q[0], v[1], q[1]])
        prev = v
    return out


class CardTests(unittest.TestCase):
    def run_(self, texts, rows):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'q.xlsx')
            make_xlsx(p, {'토적': rows})
            r = sc.compare([{'file': 'x.dxf', 'cards': sc.read(texts)}], [{'path': p, 'name': 'q.xlsx'}])
        return r, sc.markdown(r)

    def test_equal(self):
        r, md = self.run_(draw(), sheet())
        self.assertEqual((r['tables'][0]['rows'], len(r['tables'][0]['cols']), r['tables'][0]['diff']), (6, 2, []))
        self.assertIn('모두 같음', md)

    def test_missing_value_in_the_sheet_is_reported_with_volume(self):
        v = [list(x) for x in VALS]
        v[3][1] = 0
        r, md = self.run_(draw(), sheet(v))
        (d,) = r['tables'][0]['diff']
        self.assertEqual((d['key'][:2], d['drawing'], d['sheet']), ((1, 10.0), 1.8, 0.0))
        self.assertAlmostEqual(d['volume'], 1.8 / 2 * 20)
        self.assertIn('확인 필요', md)
        self.assertIn('흙쌓기', md)

    def test_unrelated_values_are_not_paired(self):
        r, md = self.run_(draw([(a + 50, b + 90) for a, b in VALS]), sheet())
        self.assertIsNone(r)
        self.assertEqual(md, '')

    def test_constant_column_is_not_enough_to_pair(self):
        """값이 전부 같은 칸은 우연히 맞을 수 있어 짝으로 보지 않는다."""
        r, _ = self.run_(draw([(2.0, 2.0)] * 6), sheet([(2.0, 2.0)] * 6))
        self.assertIsNone(r)

    def test_two_cards_with_the_same_station(self):
        side = [t for i, k in enumerate(KEYS[:4]) for t in card(k, (90 + i, 80 + i), 60.0 * i, y0=-200.0)]
        r, _ = self.run_(draw() + side, sheet())
        self.assertEqual(r['tables'][0]['diff'], [])

    def test_dash_centred_in_its_cell(self):
        """'-' 는 숫자보다 폭이 좁아 가운데가 어긋난다. 그래도 같은 칸의 0 으로 읽어야 한다."""
        for shift in (-0.6, 0.0, 1.4):
            t = [dict(a, w=0.3, x=a['x'] + shift) if a['text'] == '-' else a for a in draw()]
            v = [list(x) for x in VALS]
            v[3][1] = 0
            r, _ = self.run_(t, sheet(v))
            self.assertEqual((len(r['tables'][0]['cols']), r['tables'][0]['cells'], len(r['tables'][0]['diff'])), (2, 12, 1), shift)

    def test_dash_between_two_columns_is_not_assigned(self):
        self.assertIsNone(sc._nearest([[0, 0], [3, 3]], 1.5))
        self.assertEqual([sc._nearest([[0, 0], [3, 3]], v) for v in (0.5, 2.5, 9)], [0, 1, None])

    def test_too_few_cards(self):
        self.assertEqual(sc.read(draw()[:12]), [])
        self.assertEqual(sc.read([]), [])

    def test_whole_pipeline(self):
        v = [list(x) for x in VALS]
        v[2][0] = 5.9
        with tempfile.TemporaryDirectory() as d:
            p, q = os.path.join(d, 'x.dxf'), os.path.join(d, 'q.xlsx')
            with open(p, 'wb') as f:
                f.write(dxf(''.join(text(t['x'], t['y'], t['text'], h=t['h']) for t in draw())).encode('utf-8'))
            make_xlsx(q, {'토적': sheet(v)})
            r = dp.analyze_project([{'path': p, 'name': 'x.dxf'}], [{'path': q, 'name': 'q.xlsx'}], [])
        self.assertIn('⑪ 횡단면도', r['markdown'])
        self.assertIn('다름 1칸', r['markdown'])


if __name__ == '__main__':
    unittest.main()
