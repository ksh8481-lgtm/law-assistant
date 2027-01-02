"""xsection_check 시험 - 횡단면도 수량 표(그림)를 AI 가 옮겨 적고 프로그램이 토공량계산서와 대조하는 흐름.
AI 는 가짜(미리 정한 JSON 을 돌려줌). `python test_xsection_check.py`
"""
import json
import os
import tempfile
import unittest

import xsection_check as xs

KEYS = xs.KEYS


def table_json(station, **vals):
    values = {k: '' for k in KEYS}
    for k, v in vals.items():
        values[k.replace('__', '·')] = v
    return json.dumps({'upright': True, 'station': station, 'values': values}, ensure_ascii=False)


def make_pdf(path, frames, extra=()):
    """벡터 사각형으로 표 틀을 그린 한 쪽짜리 PDF. frames: [(x, y)] 117x191 틀, extra: 표가 아닌 다른 크기 사각형."""
    import pymupdf
    doc = pymupdf.open()
    pg = doc.new_page(width=842, height=1191)
    for x, y in frames:
        pg.draw_rect(pymupdf.Rect(x, y, x + 116.9, y + 191.3), width=0.84)
        pg.insert_text((x + 10, y + 20), 'NO', fontsize=8)
    for x, y, w, h in extra:
        pg.draw_rect(pymupdf.Rect(x, y, x + w, y + h), width=0.5)
    doc.save(path)
    doc.close()


def earth(rows, dup=None):
    """토공량계산서 결과 흉내. rows: [(측점, 토사, 리핑암, 벌개제근길이)]"""
    pairs = [{'kind': ('면적', '체적'), 'key': ('흙깎기', '토사')}, {'kind': ('면적', '체적'), 'key': ('흙깎기', '리핑암')},
             {'kind': ('길이', '면적'), 'key': ('벌개제근',)}]
    rr = [{'page': 2, 'station': st, 'dist': 1.0, 'vals': [a, 0.0, b, 0.0, c, 0.0]} for st, a, b, c in rows]
    return {'kind': 'earth', 'name': 'e.pdf', '_sections': [{'pairs': pairs, 'rows': rr, 'subtotals': [], 'total': None}]}


class Script:
    """호출 순서대로 미리 정한 답을 돌려주는 가짜 AI(작업자 1개로 돌려 순서를 고정한다)."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def __call__(self, png, prompt, level):
        self.calls += 1
        if not self.answers:
            raise AssertionError('가짜 AI 답이 모자랍니다')
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


class FrameTests(unittest.TestCase):
    def test_only_real_table_frames_are_found(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.pdf')
            make_pdf(p, [(50, 100), (300, 100)], extra=[(500, 100, 124, 178), (600, 100, 130, 190)])
            fr = xs.find_frames(p)
            self.assertEqual(len(fr), 2)
            self.assertTrue(xs.looks_like_cross_section(p))
            q = os.path.join(d, 'y.pdf')
            make_pdf(q, [], extra=[(500, 100, 124, 178)])
            self.assertFalse(xs.looks_like_cross_section(q))
            self.assertFalse(xs.looks_like_cross_section(os.path.join(d, 'none.pdf')))
            one = os.path.join(d, 'one.pdf')                                       # 우연히 같은 크기 사각형 하나뿐인 일반 도면은 횡단면도로 보지 않는다
            make_pdf(one, [(50, 100)])
            self.assertFalse(xs.looks_like_cross_section(one))

    def test_render_crop_is_a_png(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.pdf')
            make_pdf(p, [(50, 100)])
            (pg, rect), = xs.find_frames(p)
            png = xs.render_crop(p, pg, rect, 100, 270)
            self.assertEqual(png[:4], b'\x89PNG')


class StationTests(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(xs.norm_station('0+1.50'), ('0+1.50', ''))
        self.assertEqual(xs.norm_station('3+10.98(전)'), ('3+10.98', '전'))
        self.assertEqual(xs.norm_station('3+10.98[후]'), ('3+10.98', '후'))
        self.assertEqual(xs.norm_station('.3+10.98(후)'), ('3+10.98', '후'))
        self.assertEqual(xs.norm_station('0 + 3.47'), ('0+3.47', ''))
        self.assertIsNone(xs.norm_station('가나다'))
        self.assertIsNone(xs.norm_station(''))

    def test_values(self):
        self.assertEqual(xs.parse_value(''), ('blank', 0.0))
        self.assertEqual(xs.parse_value('5.43'), ('num', 5.43))
        self.assertEqual(xs.parse_value('1,234.50'), ('num', 1234.5))
        self.assertEqual(xs.parse_value('abc')[0], 'bad')

    def test_confirm_needs_two_equal_reads(self):
        a = json.loads(table_json('0+1.50', 흙깎기__토사='5.43', 벌개제근='5.99'))
        b = json.loads(table_json('0+1.50', 흙깎기__토사='5.43', 벌개제근='5.99'))
        c = xs.confirm(a, b)
        self.assertEqual(c['unsure'], [])
        self.assertEqual(c['values']['흙깎기·토사'], 5.43)
        b2 = json.loads(table_json('0+1.50', 흙깎기__토사='5.48', 벌개제근='5.99'))
        c2 = xs.confirm(a, b2)
        self.assertIn('흙깎기·토사', c2['unsure'])
        self.assertNotIn('흙깎기·토사', c2['values'])
        self.assertEqual(c2['values']['벌개제근'], 5.99)
        b3 = json.loads(table_json('0+1.60'))
        self.assertEqual(xs.confirm(a, b3)['values'], {})
        self.assertEqual(xs.confirm(a, None)['values'], {})
        # 한쪽은 비어 있고 한쪽은 값이 있으면 다른 읽기로 본다
        b4 = json.loads(table_json('0+1.50', 흙깎기__토사='', 벌개제근='5.99'))
        self.assertIn('흙깎기·토사', xs.confirm(a, b4)['unsure'])


class CompareTests(unittest.TestCase):
    def run_xs(self, rows, answers_a, answers_b=None, frames=None, **kw):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, '횡단면도.pdf')
            make_pdf(p, frames or [(50 + 130 * i, 100) for i in range(len(answers_a))])
            ga, gb = Script(answers_a), Script(answers_b if answers_b is not None else answers_a)
            return xs.analyze([{'path': p, 'name': '횡단면도.pdf'}], [earth(rows)], generate=ga, generate_b=gb, workers=1, **kw)

    def test_equal_values_pass(self):
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [table_json('0+1.50', 흙깎기__토사='6.03', 벌개제근='5.99')])
        self.assertEqual(r['stats']['diff'], 0)
        self.assertEqual(r['stats']['confirmed'], 1)
        self.assertGreaterEqual(r['stats']['same'], 3)                           # 토사·벌개제근 + 빈 칸(0=0)
        self.assertIn('✅', r['markdown'])

    def test_difference_is_reported_as_numbers_only(self):
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [table_json('0+1.50', 흙깎기__토사='5.43', 벌개제근='5.99')])
        self.assertEqual(r['stats']['diff'], 1)
        d = r['differences'][0]
        self.assertEqual((d['item'], d['drawing'], d['sheet']), ('흙깎기·토사', 5.43, [6.0]))
        self.assertIn('5.43', r['markdown'])
        self.assertIn('-0.57', r['markdown'])
        self.assertNotIn('✅', r['markdown'])
        self.assertNotIn('설계 변경', r['markdown'])                             # 원인은 추측하지 않는다

    def test_blank_cell_against_nonzero_sheet_is_a_difference(self):
        r = self.run_xs([('1+00.0000', 10.3, 0.0, 19.1)], [table_json('1+0.00', 흙깎기__토사='10.29')])
        self.assertEqual({d['item'] for d in r['differences']}, {'벌개제근'})   # 벌개제근 칸이 비어 있는데 계산서는 19.1

    def test_before_after_tags_pick_the_first_or_second_row(self):
        rows = [('5+13.4800', 22.3, 0.0, 30.1), ('5+13.4801', 17.3, 5.4, 18.8)]
        before = self.run_xs(rows, [table_json('5+13.48(전)', 흙깎기__토사='22.27', 벌개제근='30.11')])
        after = self.run_xs(rows, [table_json('5+13.48(후)', 흙깎기__토사='17.3', 흙깎기__리핑암='5.4', 벌개제근='18.8')])
        wrong = self.run_xs(rows, [table_json('5+13.48(전)', 흙깎기__토사='17.3', 벌개제근='30.11')])
        self.assertEqual(before['stats']['diff'], 0, before['differences'])
        self.assertEqual(after['stats']['diff'], 0, after['differences'])
        self.assertEqual(wrong['stats']['diff'], 1)                               # 앞 줄(22.3)과 비교해 17.3 은 다르다

    def test_without_tag_either_row_is_accepted(self):
        rows = [('5+13.4800', 22.3, 0.0, 30.1), ('5+13.4801', 17.3, 5.4, 18.8)]
        # 칸마다 앞 줄 또는 뒤 줄 중 하나와 같으면 같다(토사 17.3=뒤 줄, 리핑암 5.4=뒤 줄, 벌개제근 30.1=앞 줄)
        r = self.run_xs(rows, [table_json('5+13.48', 흙깎기__토사='17.3', 흙깎기__리핑암='5.4', 벌개제근='30.1')])
        self.assertEqual(r['stats']['diff'], 0, r['differences'])
        r2 = self.run_xs(rows, [table_json('5+13.48', 흙깎기__토사='9.9', 흙깎기__리핑암='5.4', 벌개제근='30.1')])
        self.assertEqual([d['item'] for d in r2['differences']], ['흙깎기·토사'])

    def test_unsure_cells_are_not_compared(self):
        a = table_json('0+1.50', 흙깎기__토사='5.43', 벌개제근='5.99')
        b = table_json('0+1.50', 흙깎기__토사='5.48', 벌개제근='5.99')
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [a], [b])
        self.assertEqual(r['unsure_cells'], 1)
        self.assertEqual(r['stats']['diff'], 0)
        self.assertIn('두 번 읽은 값이 달라 대조에서 뺀 칸이 1개', r['markdown'])

    def test_table_with_different_station_reads_is_unconfirmed(self):
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [table_json('0+1.50')], [table_json('0+1.60')])
        self.assertEqual(r['stats']['confirmed'], 0)
        self.assertEqual(len(r['unconfirmed_tables']), 1)
        self.assertIn('확정하지 못한 표 1개', r['markdown'])

    def test_station_not_in_the_sheet_is_listed(self):
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [table_json('9+9.99', 흙깎기__토사='1.0')])
        self.assertEqual(len(r['missing']), 1)
        self.assertIn('계산서에 없는 측점의 표 1개', r['markdown'])

    def test_a_whole_file_that_does_not_match_is_summarised(self):
        rows = [(f'{i}+00.0000', 10.0 + i, 5.0, 20.0 + i) for i in range(1, 6)]
        answers = [table_json(f'{i}+0.00', 흙깎기__토사='0.00', 흙깎기__리핑암='0.00', 벌개제근='0.00') for i in range(1, 6)]
        r = self.run_xs(rows, answers)
        pf = r['per_file']['횡단면도.pdf']
        self.assertTrue(pf['foreign'])
        self.assertEqual(r['differences'], [])                                    # 칸별로 나열하지 않는다
        self.assertIn('파일 전체가 계산서와 맞지 않는 도면', r['markdown'])
        self.assertIn('원인은 확인하지 못했습니다', r['markdown'])

    def test_non_table_frame_is_skipped_quietly(self):
        # 모든 각도(4번)에서 측점을 못 읽으면 표가 아닌 것
        junk = json.dumps({'upright': False, 'station': '', 'values': {}})
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [junk] * 4, [junk] * 4, frames=[(50, 100)])
        self.assertEqual(r['stats']['read'], 0)
        self.assertTrue([n for n in r['notes'] if '표가 아닌 것으로' in n], r['notes'])

    def test_credits_error_stops_and_is_reported(self):
        class Boom(Exception):
            kind = 'credits'
            user_message = 'AI 사용 크레딧이 소진되었습니다'
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [Boom()], [Boom()], frames=[(50, 100)])
        self.assertTrue([n for n in r['notes'] if '크레딧' in n and '일부 표만 대조' in n], r['notes'])

    def test_second_read_failure_means_unconfirmed(self):
        class Flaky(Exception):
            user_message = '일시 오류'
        r = self.run_xs([('0+01.5000', 6.0, 0.0, 6.0)], [table_json('0+1.50', 흙깎기__토사='6.0')], [Flaky()], frames=[(50, 100)])
        self.assertEqual(r['stats']['confirmed'], 0)
        self.assertIn('두 번째 읽기 실패', r['markdown'])


class SkipTests(unittest.TestCase):
    def test_no_earthwork_sheet_means_no_ai_call(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.pdf')
            make_pdf(p, [(50, 100)])
            g = Script([])
            r = xs.analyze([{'path': p, 'name': 'x.pdf'}], [], generate=g)
            self.assertTrue(r['skipped'])
            self.assertEqual(g.calls, 0)
            self.assertIn('토공량계산서', r['markdown'])

    def test_two_earthwork_sheets_are_ambiguous(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.pdf')
            make_pdf(p, [(50, 100)])
            e = earth([('0+01.5000', 6.0, 0.0, 6.0)])
            r = xs.analyze([{'path': p, 'name': 'x.pdf'}], [e, e], generate=Script([]))
            self.assertTrue(r['skipped'])
            self.assertIn('여러 개', r['markdown'])


class NothingComparedTest(unittest.TestCase):
    def test_zero_compared_cells_is_not_reported_as_fine(self):
        import xsection_check
        r = {'stats': {'frames': 2, 'read': 2, 'confirmed': 2, 'same': 0, 'diff': 0}, 'unsure_cells': 0, 'unconfirmed_tables': [], 'per_file': {}, 'differences': [], 'missing': [], 'unread': [], 'notes': []}
        md = xsection_check.markdown(r)
        self.assertIn('견준 칸이 하나도 없습니다', md)
        self.assertNotIn('✅', md)
        r['stats']['same'] = 3
        self.assertIn('✅', xsection_check.markdown(r))
        r['per_file'] = {'가.pdf': {'tables': 1, 'found': 1, 'cells': 3, 'foreign': False}, '나.pdf': {'tables': 1, 'found': 1, 'cells': 0, 'foreign': False}}
        self.assertIn('한 칸도 견주지 못한 도면**: 나.pdf', xsection_check.markdown(r))


if __name__ == '__main__':
    unittest.main()
