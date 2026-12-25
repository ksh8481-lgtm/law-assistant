"""dxf_tables(DXF 에서 표 복원) 시험. 네트워크·AI 불필요. 합성 DXF 를 만들어 쓴다(실제 파일은 저장소에 넣지 않는다).
실측 근거: 금천지구 집수정 상세도(9장이 한 파일), 저류조 상세도 - 둘 다 변환 프로그램이 첫 줄에 999 주석을 붙였고, 표는 LINE+TEXT, 위첨자(M 3), 소계 줄은 칸 선이 없었다."""
import json
import os
import tempfile
import unittest

import drawing_tables as dt
import dxf_tables as dx


def _g(*pairs):
    return ''.join(f'{c:>3}\n{v}\n' for c, v in pairs)


def line(x1, y1, x2, y2):
    return _g((0, 'LINE'), (8, '0'), (10, x1), (20, y1), (11, x2), (21, y2))


def text(x, y, s, h=0.09, extra=()):
    return _g((0, 'TEXT'), (8, '0'), (10, x), (20, y), (40, h), (1, s), *extra)


def grid(x0, ytop, widths, row_h, rows, dividers=None, skip_vertical_rows=()):
    """칸 선과 글자. rows[r][c] 문자열. dividers: 가로선을 그릴 줄 경계 번호 집합(None 이면 전부). skip_vertical_rows: 세로 칸 선을 그리지 않을 줄 번호."""
    out = []
    xs = [x0]
    for w in widths:
        xs.append(xs[-1] + w)
    n = len(rows)
    for k in range(n + 1):
        if dividers is None or k in dividers:
            out.append(line(xs[0], ytop - k * row_h, xs[-1], ytop - k * row_h))
    for c in range(len(xs)):
        for r in range(n):
            if r in skip_vertical_rows and 0 < c < len(xs) - 1:
                continue
            out.append(line(xs[c], ytop - r * row_h, xs[c], ytop - (r + 1) * row_h))
    for r, row in enumerate(rows):
        for c, s in enumerate(row):
            if s:
                out.append(text(xs[c] + 0.1, ytop - (r + 1) * row_h + 0.1, s))
    return ''.join(out)


def dxf(entities, comment=True, blocks=''):
    head = _g((999, 'CoolUtils DWG Project')) if comment else ''
    return (head + _g((0, 'SECTION'), (2, 'HEADER'), (9, '$ACADVER'), (1, 'AC1018'), (0, 'ENDSEC'))
            + (_g((0, 'SECTION'), (2, 'BLOCKS')) + blocks + _g((0, 'ENDSEC')) if blocks else '')
            + _g((0, 'SECTION'), (2, 'ENTITIES')) + entities + _g((0, 'ENDSEC'), (0, 'EOF')))


MATERIAL = [['공종', '규격', '단위', '수량', '비고'],
            ['레미콘', '25-21-120', 'M', '4.60', ''],
            ['', '25-16-080', 'M', '0.22', ''],
            ['거푸집', '유로폼', 'M', '47.01', ''],
            ['철근', 'H16', 'TON', '0.163', '']]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, body, name='a.dxf', raw=None):
        p = os.path.join(self.dir, name)
        with open(p, 'wb') as f:
            f.write(raw if raw is not None else body.encode('utf-8'))
        return p

    def material_entities(self, x0=0.0, ytop=0.0):
        rows = [r[:] for r in MATERIAL]
        # 단위: 'M' 과 위첨자 '3' 을 따로 놓는다(실측 방식). 줄 1~2 는 m3, 줄 3 은 m2
        ents = grid(x0, ytop, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, [[c if (i != 2 or ri == 0) else '' for i, c in enumerate(r)] for ri, r in enumerate(rows)],
                    dividers=None)
        for r, sup in ((1, '3'), (2, '3'), (3, '2')):
            y = ytop - (r + 1) * 0.3 + 0.1
            ents += text(x0 + 2.6 + 0.1, y, 'M') + text(x0 + 2.6 + 0.25, y + 0.07, sup)
        ents += text(x0 + 2.6 + 0.1, ytop - 5 * 0.3 + 0.1, 'TON')
        ents += text(x0 + 1.5, ytop + 0.55, '재  료  표', 0.18) + text(x0 + 3.6, ytop + 0.3, '(개소당)')
        return ents


class TableTests(Base):
    def test_material_table_is_rebuilt_with_units_caption_and_basis(self):
        p = self.write(dxf(self.material_entities() + text(2, 3, '집수정상세도(9-2)', 0.2) + text(2, 2.7, '( 1.0 X 1.0 X 0.9)', 0.14)))
        pages = dx.read_sheets(p)
        self.assertEqual(len(pages), 1)
        t = pages[0]['tables'][0]
        self.assertEqual(t['name'], '재료표')
        self.assertEqual(t['basis'], '(개소당)')
        self.assertEqual(t['columns'], ['공종', '규격', '단위', '수량', '비고'])
        self.assertEqual(t['rows'][0][:4], ['레미콘', '25-21-120', 'm3', '4.60'])
        self.assertEqual(t['rows'][3][:4], ['철근', 'H16', 'ton', '0.163'])
        self.assertEqual(pages[0]['title'], '집수정상세도(9-2)')
        self.assertEqual(pages[0]['structure'], '1.0 X 1.0 X 0.9')

    def test_vertically_merged_cell_keeps_text_in_the_first_row_only(self):
        # 레미콘 칸 아래의 가로선을 지우면(줄 2 와 3 사이) 위 칸에 병합된다
        rows = [['공종', '규격', '단위', '수량', '비고'], ['레미콘', '25-21-120', 'm3', '4.60', ''], ['', '25-16-080', 'm3', '0.22', '']]
        body = grid(0, 0, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, rows, dividers={0, 1, 3})
        body += line(1.2, -0.6, 5.2, -0.6)                                       # 줄 경계 2 는 첫 열(공종)만 선이 없다
        t = dx.read_sheets(self.write(dxf(body)))[0]['tables'][0]
        self.assertEqual(t['rows'][0][0], '레미콘')
        self.assertEqual(t['rows'][1][0], '')
        self.assertEqual(t['rows'][1][1], '25-16-080')

    def test_row_without_column_dividers_is_split_by_text_position(self):
        # 실측: 철근표 소계 줄은 칸 구분선이 없다. 글자 위치로 열을 정해야 '소계'와 총길이가 한 칸에 합쳐지지 않는다.
        rows = [['번호', '직경', '길이', '본수', '총길이', '단위중량', '총중량'], ['1', 'H13', '4,600', '21', '96,600', '', ''], ['소계', '', '', '', '96,600', '0.995', '0.096']]
        body = grid(0, 0, [0.8, 0.8, 1.0, 0.8, 1.0, 1.0, 1.0], 0.3, rows, skip_vertical_rows={2})
        t = dx.read_sheets(self.write(dxf(body)))[0]['tables'][0]
        self.assertEqual(t['rows'][1], ['소계', '', '', '', '96,600', '0.995', '0.096'])

    def test_999_comment_and_plain_ascii_both_work_and_binary_is_refused(self):
        body = self.material_entities()
        self.assertTrue(dx.read_sheets(self.write(dxf(body, comment=True), 'c.dxf'))[0]['tables'])
        self.assertTrue(dx.read_sheets(self.write(dxf(body, comment=False), 'd.dxf'))[0]['tables'])
        with self.assertRaises(dx.DxfError):
            dx.read_sheets(self.write('', 'b.dxf', raw=b'AutoCAD Binary DXF\r\n\x1a\x00' + b'0' * 50))
        with self.assertRaises(dx.DxfError):
            dx.read_sheets(self.write('hello world\nthis is not dxf\n', 'g.dxf'))

    def test_drawing_without_tables_gives_no_sheets_not_a_crash(self):
        self.assertEqual(dx.read_sheets(self.write(dxf(text(0, 0, '글자만 있음')))), [])
        self.assertEqual(dx.read_dxf(self.write(dxf(text(0, 0, '글자만 있음')), 'z.dxf'), '제목')['tables'], [])

    def test_block_insert_is_moved_scaled_and_read(self):
        inner = grid(0, 0, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, MATERIAL)
        blk = _g((0, 'BLOCK'), (8, '0'), (2, 'TBL'), (10, 0), (20, 0)) + inner + _g((0, 'ENDBLK'))
        ins = _g((0, 'INSERT'), (8, '0'), (2, 'TBL'), (10, 1000), (20, 2000), (41, 1), (42, 1), (50, 0))
        t = dx.read_sheets(self.write(dxf(ins, blocks=blk)))[0]['tables'][0]
        self.assertEqual(t['rows'][0][1], '25-21-120')

    def test_a_block_that_calls_itself_does_not_loop(self):
        blk = _g((0, 'BLOCK'), (8, '0'), (2, 'A'), (10, 0), (20, 0)) + _g((0, 'INSERT'), (8, '0'), (2, 'A'), (10, 0), (20, 0)) + _g((0, 'ENDBLK'))
        ins = _g((0, 'INSERT'), (8, '0'), (2, 'A'), (10, 0), (20, 0))
        self.assertEqual(dx.read_sheets(self.write(dxf(ins, blocks=blk))), [])


class SheetTests(Base):
    def sheet(self, x0, no, dims, qty):
        mat = [r[:] for r in MATERIAL]
        mat[4][3] = qty
        ents = grid(x0, 0, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, mat)
        reb = [['번호', '직경', '길이', '본수', '총길이', '단위중량', '총중량'], ['1', 'H16', '5,000', '5', '25,000', '1.560', '0.039'], ['합계', '', '', '', '', '', '0.039']]
        ents += grid(x0 + 6, 0, [0.8, 0.8, 1.0, 0.8, 1.0, 1.0, 1.0], 0.3, reb)
        ents += text(x0 + 1, 3, f'집수정상세도({no})', 0.3) + text(x0 + 1, 2.6, f'( {dims} )', 0.2) + text(x0 + 1, 2.2, 'S=1:20', 0.2)
        return ents

    def test_two_sheets_in_one_file_are_split_by_nearest_title(self):
        body = self.sheet(0, '9-1', '1.0 X 1.0 X 0.8', '0.039') + self.sheet(30, '9-2', '1.2 X 1.2 X 1.5', '0.050')
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual([p['title'] for p in pages], ['집수정상세도(9-1)', '집수정상세도(9-2)'])
        self.assertEqual([p['structure'] for p in pages], ['1.0 X 1.0 X 0.8', '1.2 X 1.2 X 1.5'])
        self.assertEqual([len(p['tables']) for p in pages], [2, 2])
        self.assertEqual(pages[0]['scale'], 'S=1:20')

    def test_sheets_are_ordered_naturally_9_2_before_9_10(self):
        body = self.sheet(0, '9-10', '1.0 X 1.0 X 0.8', '0.039') + self.sheet(30, '9-2', '1.2 X 1.2 X 1.5', '0.039')
        self.assertEqual([p['title'] for p in dx.read_sheets(self.write(dxf(body)))], ['집수정상세도(9-2)', '집수정상세도(9-10)'])

    def test_rebar_vs_material_difference_is_found_through_the_existing_checks(self):
        body = self.sheet(0, '9-1', '1.0 X 1.0 X 0.8', '0.050')            # 재료표 H16 0.050 / 철근표 0.039
        page = dx.read_sheets(self.write(dxf(body)))[0]
        a = dt.analyze_page(page)
        kinds = [f['kind'] for f in a['findings']]
        self.assertEqual(kinds, ['재료표 철근량 != 철근표'])
        ok = dt.analyze_page(dx.read_sheets(self.write(dxf(self.sheet(0, '9-1', '1.0 X 1.0 X 0.8', '0.039')), 'ok.dxf'))[0])
        self.assertEqual(ok['findings'], [])


class PipelineTests(Base):
    def test_dxf_goes_through_the_pipeline_without_any_ai_call(self):
        import drawing_pipeline as dp
        body = SheetTests.sheet(self, 0, '9-1', '1.0 X 1.0 X 0.8', '0.050')
        p = self.write(dxf(body), 'x.dxf')
        r = dp.analyze_project([{'path': p, 'name': '집수정.dxf'}], [], [])        # read_page 를 주지 않는다 = 기본 읽기(DXF 는 네트워크 불필요)
        self.assertEqual(r['pages_read'], 1)
        self.assertIn('① 도면 안의 불일치', r['markdown'])
        self.assertIn('재료표 철근량 != 철근표', r['markdown'])
        self.assertIn('CAD 파일에 적힌 글자를 프로그램이 그대로 읽은 값', r['markdown'])
        self.assertNotIn('AI가 이미지에서 옮겨 적은', r['markdown'])
        self.assertEqual(r['pages'][0]['source'], 'dxf')
        self.assertTrue(any('철근 상세도 표기는 직경·길이·본수가 한 줄에' in n for n in r['notes']))
        self.assertEqual(dx._CACHE, {})                                                 # 읽은 도면 내용을 메모리에 남기지 않는다

    def test_dwg_is_only_a_message_and_a_broken_dxf_is_noted_and_skipped(self):
        import drawing_pipeline as dp
        bad = self.write('garbage', 'bad.dxf')
        notes = []
        tasks = dp.collect_pages([{'path': 'x.dwg', 'name': '도면.dwg'}, {'path': bad, 'name': 'bad.dxf'}], notes)
        self.assertEqual(tasks, [])
        self.assertTrue(any('DWG' in n and 'DXF' in n for n in notes))
        self.assertTrue(any('bad.dxf' in n and '손상' in n for n in notes))

    def test_dxf_without_any_table_says_so(self):
        import drawing_pipeline as dp
        p = self.write(dxf(text(0, 0, '글자만')), 'e.dxf')
        notes = []
        dp.collect_pages([{'path': p, 'name': 'e.dxf'}], notes)
        self.assertTrue(any('표(재료표·철근표)를 찾지 못했습니다' in n for n in notes))


class LimitTests(Base):
    """Codex 검토(2026-12-06) 지적을 재현한 시험: 악성·거대 입력이 서버 메모리·시간을 쓰지 못하게 한다. 상한을 작게 낮춰 확인한다."""
    def setUp(self):
        super().setUp()
        self._saved = (dx.MAX_ENTITIES, dx.MAX_STORED_PAIRS, dx.MAX_AXIS_LINES, dx.MAX_LINK_CHECKS, dx.MAX_SECONDS)

    def tearDown(self):
        dx.MAX_ENTITIES, dx.MAX_STORED_PAIRS, dx.MAX_AXIS_LINES, dx.MAX_LINK_CHECKS, dx.MAX_SECONDS = self._saved

    def test_empty_objects_are_refused_while_parsing_not_after(self):
        # 실측: 비어 있는 LINE 200만 개(22MB)는 파싱만으로 735MB 를 썼다(개선 후 207MB, 25만 개에서 중단)
        dx.MAX_ENTITIES = 100
        with self.assertRaises(dx.DxfError) as cm:
            dx.read_sheets(self.write(dxf(_g(*[(0, 'LINE')] * 500))))
        self.assertIn('객체가 너무 많아', str(cm.exception))

    def test_too_many_stored_groups_are_refused(self):
        dx.MAX_STORED_PAIRS = 200
        with self.assertRaises(dx.DxfError):
            dx.read_sheets(self.write(dxf(''.join(line(i, 0, i, 1) for i in range(100)))))

    def test_too_many_lines_are_refused_before_the_quadratic_link_step(self):
        # 실측: 가로·세로 선 24만 개(14MB)는 100초가 넘어도 끝나지 않았다
        dx.MAX_AXIS_LINES = 50
        body = ''.join(line(0, i * 0.01, 10, i * 0.01) for i in range(40)) + ''.join(line(i * 0.01, 0, i * 0.01, 5) for i in range(40))
        with self.assertRaises(dx.DxfError) as cm:
            dx.read_sheets(self.write(dxf(body)))
        self.assertIn('선이 너무 많아', str(cm.exception))

    def test_dense_crossing_lines_stop_at_the_link_check_budget(self):
        dx.MAX_LINK_CHECKS = 500
        body = ''.join(line(0, i * 0.01, 10, i * 0.01) for i in range(60)) + ''.join(line(i * 0.01, 0, i * 0.01, 5) for i in range(60))
        with self.assertRaises(dx.DxfError) as cm:
            dx.read_sheets(self.write(dxf(body)))
        self.assertIn('얽힌 정도', str(cm.exception))

    def test_time_budget_stops_a_slow_read(self):
        dx.MAX_SECONDS = -1.0
        dx.MAX_AXIS_LINES = 10 ** 9
        body = ''.join(line(0, i * 0.01, 10, i * 0.01) for i in range(2000)) + ''.join(line(i * 0.01, 0, i * 0.01, 5) for i in range(2000))
        with self.assertRaises(dx.DxfError) as cm:
            dx.read_sheets(self.write(dxf(body)))
        self.assertIn('초가 넘게 걸려', str(cm.exception))

    def test_a_normal_table_is_unaffected_by_the_limits(self):
        self.assertTrue(dx.read_sheets(self.write(dxf(self.material_entities())))[0]['tables'])


class AmbiguityTests(Base):
    def test_text_in_two_rows_of_a_merged_cell_is_not_joined_into_one_cell(self):
        # 윗칸·아랫칸 사이 선이 첫 열만 빠졌는데 두 칸에 각각 다른 공종이 적혀 있다 -> 병합으로 믿고 합치면 '거푸집 철근' 한 칸이 되어 공종이 틀어진다
        rows = [['공종', '규격', '단위', '수량', '비고'], ['거푸집', '유로폼', 'm2', '47.01', ''], ['철근', 'H16', 'ton', '0.163', '']]
        body = grid(0, 0, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, rows, dividers={0, 1, 3}) + line(1.2, -0.6, 5.2, -0.6)
        pages = dx.read_sheets(self.write(dxf(body)))
        t = pages[0]['tables'][0]
        self.assertEqual([r[0] for r in t['rows']], ['거푸집', '철근'])
        self.assertEqual([r[1] for r in t['rows']], ['유로폼', 'H16'])
        self.assertTrue(any('칸마다 따로 읽었습니다' in w for w in pages[0]['warnings']))

    def test_the_ambiguity_warning_reaches_the_report_notes(self):
        import drawing_pipeline as dp
        rows = [['공종', '규격', '단위', '수량', '비고'], ['거푸집', '유로폼', 'm2', '47.01', ''], ['철근', 'H16', 'ton', '0.163', '']]
        body = grid(0, 0, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, rows, dividers={0, 1, 3}) + line(1.2, -0.6, 5.2, -0.6)
        r = dp.analyze_project([{'path': self.write(dxf(body)), 'name': 'a.dxf'}], [], [])
        self.assertTrue(any('칸마다 따로 읽었습니다' in n for n in r['notes']))

    def test_a_real_merge_with_one_text_line_still_merges(self):
        rows = [['공종', '규격', '단위', '수량', '비고'], ['레미콘', '25-21-120', 'm3', '4.60', ''], ['', '25-16-080', 'm3', '0.22', '']]
        body = grid(0, 0, [1.2, 1.4, 0.8, 1.0, 0.8], 0.3, rows, dividers={0, 1, 3}) + line(1.2, -0.6, 5.2, -0.6)
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual([r[0] for r in pages[0]['tables'][0]['rows']], ['레미콘', ''])
        self.assertEqual(pages[0]['warnings'], [])

    def test_two_sheets_with_the_same_title_are_kept_apart(self):
        body = SheetTests.sheet(self, 0, '9-1', '1.0 X 1.0 X 0.8', '0.039').replace('(9-1)', '').replace('( 1.0 X 1.0 X 0.8 )', '')
        body += SheetTests.sheet(self, 30, '9-1', '1.2 X 1.2 X 1.5', '0.050').replace('(9-1)', '').replace('( 1.2 X 1.2 X 1.5 )', '')
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual([p['title'] for p in pages], ['집수정상세도', '집수정상세도'])
        self.assertEqual([len(p['tables']) for p in pages], [2, 2])

    def test_a_small_repeat_of_the_title_in_the_same_sheet_does_not_split_it(self):
        body = SheetTests.sheet(self, 0, '9-5', '1.0 X 1.0 X 0.8', '0.039') + text(8, 0.4, '집수정상세도(9-5)', 0.12)
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual(len(pages), 1)


class LabelTests(Base):
    def test_a_bare_type_label_gets_the_group_title_written_above_it(self):
        # 실측(08 배수구조물): 'TYPE - A' 위에 'J 형 측 구 상 세' 가 따로 적혀 PDF 쪽 이름('J형측구 상세 TYPE - A')과 달랐다
        body = self.material_entities() + text(1.8, 0.9, 'TYPE - A', 0.2) + text(1.8, 1.5, 'J 형 측 구 상 세', 0.35)
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0]['tables'][0]['structure'], 'J 형 측 구 상 세 TYPE - A')

    def test_a_type_label_without_a_group_title_is_kept_as_is(self):
        body = self.material_entities() + text(0.2, 0.9, 'TYPE - B', 0.2)
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual(pages[0]['tables'][0]['structure'], 'TYPE - B')

    def test_an_unnumbered_figure_title_is_not_a_sheet_when_numbered_titles_exist(self):
        # 실측: '관매설상세도' 는 한 장 안의 그림 제목이라 장으로 쪼개면 안 된다
        body = SheetTests.sheet(self, 0, '9-1', '1.0 X 1.0 X 0.8', '0.039') + text(8, 1.2, '관매설상세도', 0.3)
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual([p['title'] for p in pages], ['집수정상세도(9-1)'])
        self.assertEqual(len(pages[0]['tables']), 2)


class CalloutTests(Base):
    def sheet_with(self, x0, no, callouts):
        body = SheetTests.sheet(self, x0, no, '1.0 X 1.0 X 0.8', '0.039')               # 철근표: 1 / H16 / 5,000 / 5
        for i, c in enumerate(callouts):
            body += text(x0 + 2 + i * 0.01, 3.5 - i * 0.1, c, 0.06)
        return body

    def test_callouts_are_read_per_sheet_and_partial_ones_are_skipped(self):
        body = self.sheet_with(0, '9-1', ['H16 L=5,000 N= 5', 'H13 L=200', 'H13 N=13', 'L=150']) + self.sheet_with(30, '9-2', ['H13 L=1,600 N=5EA'])
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual([[(c['dia'], c['length'], c['count']) for c in p['rebar_callouts']] for p in pages],
                         [[('H16', '5,000', '5')], [('H13', '1,600', '5')]])

    def test_a_callout_that_differs_from_the_rebar_table_is_found_end_to_end(self):
        import drawing_pipeline as dp
        body = self.sheet_with(0, '9-1', ['H16 L=5,000 N= 4'])                       # 표는 본수 5
        r = dp.analyze_project([{'path': self.write(dxf(body), 'c.dxf'), 'name': 'c.dxf'}], [], [])
        self.assertIn('본수 표기 4 / 표 5', r['markdown'])
        ok = dp.analyze_project([{'path': self.write(dxf(self.sheet_with(0, '9-1', ['H16 L=5,000 N= 5'])), 'ok.dxf'), 'name': 'ok.dxf'}], [], [])
        self.assertNotIn('철근 상세도 표기 != 철근표', ok['markdown'])

    def test_an_unpairable_callout_is_reported_as_unconfirmed_not_as_a_finding(self):
        import drawing_pipeline as dp
        body = self.sheet_with(0, '9-1', ['H25 L=9,000 N= 3'])
        r = dp.analyze_project([{'path': self.write(dxf(body), 'u.dxf'), 'name': 'u.dxf'}], [], [])
        self.assertNotIn('철근 상세도 표기 != 철근표', r['markdown'])
        self.assertTrue(any('확인 불가' in n and '1개' in n for n in r['notes']))

    def test_a_callout_between_two_sheet_titles_is_not_assigned_to_either(self):
        body = SheetTests.sheet(self, 0, '9-1', '1.0 X 1.0 X 0.8', '0.039') + SheetTests.sheet(self, 30, '9-2', '1.0 X 1.0 X 0.8', '0.039')
        body += text(16, 3, 'H16 L=5,000 N= 4', 0.06)                                  # 두 제목(x=1, x=31)의 한가운데
        pages = dx.read_sheets(self.write(dxf(body)))
        self.assertEqual([p['rebar_callouts'] for p in pages], [[], []])
        self.assertEqual([p['callouts_unplaced'] for p in pages], [1, 1])

    def test_callouts_over_the_cap_are_counted_and_announced_not_silently_dropped(self):
        old = dx.MAX_CALLOUTS
        dx.MAX_CALLOUTS = 2
        try:
            body = self.sheet_with(0, '9-1', ['H16 L=5,000 N= 5', 'H16 L=5,000 N= 4', 'H16 L=5,000 N= 3', 'H16 L=5,000 N= 2'])
            page = dx.read_sheets(self.write(dxf(body)))[0]
        finally:
            dx.MAX_CALLOUTS = old
        self.assertEqual(len(page['rebar_callouts']), 2)
        self.assertTrue(any('2개는 비교하지 않았습니다' in w for w in page['warnings']))



class MixedEncodingTests(unittest.TestCase):
    def test_a_few_bad_bytes_do_not_garble_the_whole_utf8_drawing(self):
        text = '0\nTEXT\n1\n표준횡단면도 수량집계표 낙석방지책\n' * 20
        raw = text.encode('utf-8') + b'1\n\xc8\x91^M\xc8\x91\xed\xb7\x9d\xc8\n'
        self.assertIn('수량집계표 낙석방지책', dxf_tables_decode(raw))
        self.assertIn('수량집계표 낙석방지책', dxf_tables_decode(text.encode('cp949')))                 # 옛 도면(cp949)은 그대로 읽는다
        self.assertIn('수량집계표 낙석방지책', dxf_tables_decode(text.encode('cp949') + b'1\n\xff\xff\n'))


def dxf_tables_decode(raw):
    import dxf_tables
    return dxf_tables._decode(raw)


if __name__ == '__main__':
    unittest.main()
