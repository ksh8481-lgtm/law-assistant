"""도면의 연장·천공 지름 표기 대조 시험(합성 자료만 사용)."""
import os
import tempfile
import unittest

import drawing_pipeline as dp
import drawing_specs as ds
import dxf_tables as dxt
from test_dxf_tables import dxf, text
from test_estimate_check import make_xlsx


def T(s, x=0.0, y=0.0, h=1.0):
    return {'text': s, 'x': x, 'y': y, 'h': h, 'w': len(s) * h * 0.7}


class ParseTests(unittest.TestCase):
    def test_size_units(self):
        self.assertEqual(ds.size_key('0.60X0.50'), (600, 500))
        self.assertEqual(ds.size_key('600 x 500'), (600, 500))
        self.assertIsNone(ds.size_key('1,000x1,200 x1,500'))            # 세 변 치수는 단면 규격이 아니다
        self.assertIsNone(ds.size_key('1000 x 1200 x 1500'))
        self.assertEqual(ds.size_key('1,000x1,200'), (1000, 1200))
        self.assertEqual(ds.size_key('(400x400, L=30.5m)'), (400, 400))
        self.assertIsNone(ds.size_key('L=3.0m'))

    def test_length_takes_nearest_name(self):
        r = ds.extract([T('(400x400, L=30.5m)', 0, 0), T('U형 측구 설치', 0, 1.5), T('집수정 설치', 0, 40)])
        self.assertEqual(r['lengths'], [{'name': 'U형 측구 설치', 'size': (400, 400), 'len': 30.5}])

    def test_far_name_is_not_used(self):
        self.assertEqual(ds.extract([T('(400x400, L=30.5m)'), T('U형 측구 설치', 0, 40)])['lengths'][0]['name'], '')

    def test_spacing_note_is_not_a_length(self):
        self.assertEqual(ds.extract([T('L=3.0m, C.T.C=1.5m')])['lengths'], [])

    def test_drill_diameter(self):
        for s, want in (('천공(Ø75)', [75.0]), ('락볼트 천공 D=50mm', [50.0]), ('천공D50', [50.0]), ('천공 후 철근 D25', []), ('천공심도 3.0m', []), ('천공 D=5', [])):
            self.assertEqual(ds.extract([T(s)])['drill'], want, s)


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def book(self, name, sheet, rows):
        p = os.path.join(self.tmp.name, name)
        make_xlsx(p, {sheet: rows})
        return {'path': p, 'name': name}

    def draw(self, file, *texts):
        return {'file': file, 'specs': ds.extract(list(texts))}

    def test_sum_matches_same_kind(self):
        q = self.book('q.xlsx', '배수', [['벤치플륨관', '400x400', 70.5], ['맨홀', '400x400', 2]])
        d = self.draw('a.dxf', T('(400x400, L=30.5m)'), T('U형 측구 설치', 0, 1.5), T('(400x400, L=40.0m)', 0, 50), T('U형 측구 설치', 0, 51.5))
        r = ds.compare([d], [q], [])
        self.assertEqual([(x['total'], x['verdict']) for x in r['lengths']], [(70.5, '일치')])

    def test_short_name_joins_longer_one(self):
        q = self.book('q.xlsx', '배수', [['도수로 (1:2.0)', '600x500', 17], ['도수로 (1:1.2)', '600x500', 11]])
        d = self.draw('a.dxf', T('0.60X0.50, L=17.0m'), T('도수로 설치', 0, 1.5), T('0.60X0.50, L=11.0m', 0, 50), T('수로 설치', 0, 51.5))
        r = ds.compare([d], [q], [])
        self.assertEqual([(x['total'], x['verdict']) for x in r['lengths']], [(28.0, '일치')])

    def test_different_length_is_flagged_not_judged(self):
        q = self.book('q.xlsx', '배수', [['도수로', '600x500', 20]])
        r = ds.compare([self.draw('a.dxf', T('0.60X0.50, L=17.0m'), T('도수로 설치', 0, 1.5))], [q], [])
        self.assertEqual(r['lengths'][0]['verdict'], '다름(확인 필요)')

    def test_count_units_are_not_lengths(self):
        q = self.book('q.xlsx', '배수', [['도수로', '600x500', '본', 17]])
        r = ds.compare([self.draw('a.dxf', T('0.60X0.50, L=17.0m'), T('도수로 설치', 0, 1.5))], [q], [])
        self.assertEqual(r['lengths'][0]['verdict'], '산출서에서 못 찾음')

    def one(self, name, sheets, length='17.0'):
        p = os.path.join(self.tmp.name, 'q.xlsx')
        make_xlsx(p, sheets)
        r = ds.compare([self.draw('a.dxf', T(f'0.60X0.50, L={length}m'), T(name, 0, 1.5))], [{'path': p, 'name': 'q.xlsx'}], [])
        return r['lengths'][0]['verdict'], ds.markdown(r)

    def test_a_different_thing_with_the_same_size_is_not_a_match(self):
        for a, b in (('배수 설치', '배수관'), ('측구 설치', '측구 철거'), ('측구 설치', '기존 측구'), ('도수로 설치', '도수로 거푸집'), ('배수로 설치', '배수관')):
            self.assertEqual(self.one(a, {'s': [[b, '600x500', 17]]})[0], '산출서에서 못 찾음', (a, b))
        for a, b in (('측구 설치', 'U형 측구'), ('U형 측구 설치', '벤치플륨관3종'), ('도수로 설치', '도수로 (1:2.0)')):
            self.assertEqual(self.one(a, {'s': [[b, '600x500', 17]]})[0], '일치', (a, b))

    def test_zero_quantity_in_the_takeoff_is_reported(self):
        self.assertEqual(self.one('도수로 설치', {'s': [['도수로', '600x500', 0]]})[0], '다름(확인 필요)')
        self.assertEqual(self.one('도수로 설치', {'s': [['도수로', '600x500', 0]]}, '0.0')[0], '일치')

    def test_sheets_that_disagree_are_not_hidden_by_one_match(self):
        v, md = self.one('도수로 설치', {'근거': [['도수로', '600x500', 17]], '집계': [['도수로', '600x500', 25]]})
        self.assertEqual(v, '산출서 시트마다 다름(확인 필요)')
        self.assertIn('다른 시트 25', md)
        self.assertEqual(self.one('도수로 설치', {'근거': [['도수로', '600x500', 17]], '도수로 단위수량': [['도수로', '600x500', 1]]})[0], '일치')

    def test_crowded_drawing_stops_and_says_so(self):
        texts = [T('도수로 설치', i * .01, 1) for i in range(300)] + [T('0.60X0.50, L=1.0m', i * .01, 0) for i in range(20)]
        old, ds.MAX_COMPARISONS = ds.MAX_COMPARISONS, 3000
        try:
            r = ds.extract(texts)
        finally:
            ds.MAX_COMPARISONS = old
        self.assertEqual((len(r['lengths']), r['over']), (10, 10))

    def test_drawings_disagree(self):
        a = self.draw('a.dxf', T('0.60X0.50, L=17.0m'), T('도수로 설치', 0, 1.5))
        b = self.draw('b.dxf', T('0.50X0.45, L=21.0m'), T('도수로', 0, 1.5))
        r = ds.compare([a, b], [], [])
        self.assertEqual(len(r['conflicts']), 1)
        self.assertIn('500x450, 21m', ds.markdown(r))

    def test_drill_conflict_and_agreement(self):
        d = self.draw('a.dxf', T('천공(Ø75)'))
        e = self.book('e.xlsx', '내역서', [['락볼트 천공', 'D=50mm', 100, 'm']])
        self.assertIn('75mm', ds.markdown(ds.compare([d], [], [e])))
        same = self.book('s.xlsx', '내역서', [['락볼트 천공', 'D=75mm', 100, 'm']])
        r = ds.compare([d], [], [same])
        self.assertEqual((r['drill'], r['drill_same']), ([], True))

    def test_nothing_to_compare(self):
        self.assertIsNone(ds.compare([self.draw('a.dxf', T('평면도'))], [], []))
        self.assertEqual(ds.markdown(None), '')

    def test_pipeline_reads_drawing_without_tables(self):
        p = os.path.join(self.tmp.name, 'plan.dxf')
        with open(p, 'wb') as f:
            f.write(dxf(text(0, 0, '0.60X0.50, L=17.0m', 0.2) + text(0, 0.3, '도수로 설치', 0.2)).encode('utf-8'))
        q = self.book('q.xlsx', '배수', [['도수로', '600x500', 17]])
        r = dp.analyze_project([{'path': p, 'name': 'plan.dxf'}], [q], [])
        self.assertIn('⑦', r['markdown'])
        self.assertIn('일치', r['markdown'])
        self.assertIsNone(dxt.take_specs(p))                            # 도면 글자를 메모리에 남기지 않는다


if __name__ == '__main__':
    unittest.main()
