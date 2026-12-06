"""평면도 수량집계표 ↔ 내역서(plan_bill.py) 시험. 네트워크·AI 불필요. 실제 내역서(금천지구 조정내역서)에서 본 서식을 합성했다:
공종 제목 줄('1.아스팔트 포장(TYPE-1)') 밑에 표층·기층·택코팅이 같은 면적으로 이어지고, 차선도색은 ㎡(폭 곱한 면적)로 적힌다."""
import os
import tempfile
import unittest

import drawing_pipeline as dp
import plan_bill as pb
import plan_quantities as pq
from test_estimate_check import TWO_ROW_HEAD, make_xlsx

H6 = ['기호', '공종', '규격', '단위', '수량', '비고']


def row(n, name, spec='', unit='', qty=None, **kw):
    r = {'row': n, 'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'is_total': False}
    r.update(kw)
    return r


def bill(rows, sheet='내역서'):
    return [{'sheet': sheet, 'rows': rows}]


def item(name, qty, unit='m ²', spec='', raw=None):
    return {'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'raw': raw or f'{qty:,.1f}'}


ROWS = [
    row(162, '라.포 장 공', qty=0.0),
    row(163, '1.아스팔트 포장(TYPE-1)', qty=0.0),
    row(164, '표층 포설 및 다짐', 'T = 7 ㎝이하', '㎡', 2422.0),
    row(165, '아스팔트 기층(BB층)', '', '㎡', 2422.0),
    row(166, '택 코 팅', 'RSC-4', '㎡', 2422.0),
    row(168, '보조기층 포설및다짐', '본선', '㎥', 373.0),
    row(169, '2.절삭후 아스콘 덧씌우기', qty=0.0),
    row(170, '절삭후아스팔트덧씌우기', 'B-TYPE', '㎡', 570.0),
    row(171, '3.아스콘덧씌우기 포장', qty=0.0),
    row(172, '표층 포설 및 다짐', '', '㎡', 376.0),
    row(173, '택 코 팅', '', '㎡', 376.0),
    row(174, '4.콘크리트 포장', qty=0.0),
    row(175, '콘크리트 포장', 'T=20cm', '㎥', 75.0),
    row(176, '유 로 폼', '간단', '㎡', 66.0),
    row(192, '2.차 선 도 색', qty=0.0),
    row(193, '차선도색(수용성형,기계식)', '공용, 백색실선', '㎡', 40.0),
    row(194, '차선도색(수용성형,기계식)', '공용, 백색파선', '㎡', 122.0),
    row(340, '1)아스팔트콘크리트', qty=0.0),
    row(341, '아 스 콘', '', 'Ton', 402.0),
]


def match(it, rows=ROWS):
    return pb.match_item(it, pb.bill_lines(bill(rows)))


class NameTests(unittest.TestCase):
    def test_words_are_equal_across_spellings(self):
        self.assertEqual(pb.tokens('ASP절삭후덧씌우기'), pb.tokens('절삭후아스팔트덧씌우기'))
        self.assertEqual(pb.tokens('ASP포장'), pb.tokens('1.아스팔트 포장(TYPE-1)', keep_paren=False))
        self.assertNotEqual(pb.tokens('ASP 덧씌우기'), pb.tokens('2.절삭후 아스콘 덧씌우기', keep_paren=False))      # '절삭후'가 있는 다른 공종

    def test_asphalt_concrete_line_is_not_the_pavement(self):
        self.assertNotEqual(pb.tokens('ASP포장', drop_stop=False), pb.tokens('아 스 콘', drop_stop=False))


class MatchTests(unittest.TestCase):
    def test_line_with_same_name_and_unit_is_compared(self):
        m = match(item('ASP절삭후덧씌우기', 570.0, spec='T=5mm'))
        self.assertEqual(m['verdict'], '일치')
        m = match(item('ASP절삭후덧씌우기', 580.0, spec='T=5mm'))
        self.assertEqual(m['verdict'], '다름')                                              # 내역서 570 / 도면 580

    def test_section_of_equal_quantities_is_used_and_a_different_plan_quantity_is_flagged(self):
        self.assertEqual(match(item('ASP포장', 2422.0, spec='T=5mm'))['verdict'], '일치')
        m = match(item('ASP포장', 2500.0, spec='T=5mm'))
        self.assertEqual(m['verdict'], '다름')
        self.assertGreaterEqual(len(m['lines']), 3)                                       # 근거 줄을 보여 준다
        self.assertEqual(match(item('ASP 덧씌우기', 376.0))['verdict'], '일치')              # 절삭후 구간(570)과 섞이지 않는다

    def test_same_name_line_with_another_unit_is_reference_only(self):
        m = match(item('콘크리트포장', 376.0, spec='T=20mm'))                                  # 도면 면적 376 / 내역서 부피 75㎥ 는 환산하지 않는다
        self.assertEqual(m['verdict'], '')
        self.assertIn('단위가 달라', m['note'])
        self.assertEqual(m['lines'][0]['qty'], 75.0)

    def test_lane_painting_is_only_referenced_because_length_and_area_differ(self):
        m = match(item('차선도색(백색실선)', 539.0, unit='m'))
        self.assertEqual(m['verdict'], '')
        self.assertEqual([l['qty'] for l in m['lines']], [40.0])
        self.assertIn('단위가 달라', m['note'])

    def test_a_single_matching_line_in_the_lane_section_is_compared_when_units_agree(self):
        rows = [row(1, '2.차 선 도 색', qty=0.0), row(2, '차선도색(수용성형,기계식)', '공용, 백색실선', 'M', 539.0), row(3, '차선도색(수용성형,기계식)', '공용, 백색파선', 'M', 29.2)]
        self.assertEqual(match(item('차선도색(백색실선)', 539.0, unit='m'), rows)['verdict'], '일치')
        self.assertEqual(match(item('차선도색(백색실선)', 540.0, unit='m'), rows)['verdict'], '다름')

    def test_nothing_is_guessed_when_names_do_not_match(self):
        self.assertIsNone(match(item('전주이설', 1.0, unit='EA')))
        self.assertIsNone(match(item('교통표지판이설', 1.0, unit='EA')))

    def test_a_section_with_mixed_quantities_gives_no_verdict_even_if_one_matches(self):
        rows = [row(1, '1.아스팔트 포장', qty=0.0), row(2, '표층', '', '㎡', 100.0), row(3, '기층', '', '㎡', 100.0), row(4, '보도', '', '㎡', 40.0), row(5, '배수', '', '㎡', 40.0)]
        for q in (100.0, 40.0, 77.0):                                                       # 우연히 도면 수량과 같은 반복 값이 있어도 구간 수량이 둘이면 단정하지 않는다
            m = match(item('ASP포장', q), rows)
            self.assertEqual(m['verdict'], '')
            self.assertIn('서로 달라', m['note'])

    def test_two_headings_with_same_name_use_only_the_one_with_two_or_more_lines(self):
        rows = [row(1, '아스팔트 포장', qty=0.0, is_heading=True, is_total=True), row(2, '표층', '', '㎡', 10.0),
                row(3, '1.아스팔트 포장', qty=0.0), row(4, '표층', '', '㎡', 50.0), row(5, '택코팅', '', '㎡', 50.0)]
        self.assertEqual(match(item('ASP포장', 50.0), rows)['verdict'], '일치')
        self.assertEqual(match(item('ASP포장', 10.0), rows)['verdict'], '다름')

    def test_two_lane_sections_with_the_same_kind_of_line_are_ambiguous(self):
        rows = [row(1, '2.차 선 도 색', qty=0.0), row(2, '차선도색(수용성형,기계식)', '공용, 백색실선', 'M', 539.0),
                row(3, '5.차 선 도 색', qty=0.0), row(4, '차선도색(수용성형,기계식)', '공용, 백색실선', 'M', 600.0)]
        m = match(item('차선도색(백색실선)', 539.0, unit='m'), rows)
        self.assertEqual(m['verdict'], '')                                                  # 먼저 만난 구간의 한 줄로 일치라고 하지 않는다
        self.assertEqual(len(m['lines']), 2)

    def test_non_numeric_spec_must_be_present_on_the_bill_line(self):
        rows = [row(1, 'J형측구 설치', 'TYPE-B', 'M', 240.0)]
        self.assertIsNone(match(item('J형측구설치', 66.5, unit='m', spec='TYPE-A'), rows))
        self.assertEqual(match(item('J형측구설치', 240.0, unit='m', spec='TYPE-B'), rows)['verdict'], '일치')

    def test_a_plain_zero_quantity_line_does_not_cut_a_section(self):
        rows = [row(1, '1.아스팔트 포장', qty=0.0), row(2, '표층', '', '㎡', 7.0), row(3, '::', qty=0.0), row(4, '참고 설명', qty=0.0), row(5, '기층', '', '㎡', 7.0)]
        self.assertEqual(match(item('ASP포장', 7.0), rows)['verdict'], '일치')

    def test_sheet_names_with_spaces_are_skipped_too(self):
        self.assertEqual(pb.bill_lines(bill([row(1, '절삭후아스팔트덧씌우기', '', '㎡', 1.0)], sheet='일위 대가')), [])
        self.assertNotEqual(pb.bill_lines(bill([row(1, '절삭후아스팔트덧씌우기', '', '㎡', 1.0)], sheet='공사비내역서')), [])

    def test_sheets_of_unit_prices_are_ignored(self):
        lines = pb.bill_lines(bill([row(1, '절삭후아스팔트덧씌우기', '', '㎡', 1.0)], sheet='일위대가'))
        self.assertEqual(lines, [])

    def test_subtotal_rows_do_not_cut_a_section(self):
        rows = [row(1, '1.아스팔트 포장', qty=0.0), row(2, '표층', '', '㎡', 7.0), row(3, '소 계', is_total=True), row(4, '기층', '', '㎡', 7.0)]
        self.assertEqual(match(item('ASP포장', 7.0), rows)['verdict'], '일치')

    def test_duplicate_named_lines_must_add_up(self):
        rows = [row(1, '절삭후아스팔트덧씌우기', '', '㎡', 100.0), row(2, '절삭후아스팔트덧씌우기', '', '㎡', 50.0)]
        self.assertEqual(match(item('ASP절삭후덧씌우기', 150.0), rows)['verdict'], '일치')
        m = match(item('ASP절삭후덧씌우기', 120.0), rows)
        self.assertEqual(m['verdict'], '')                                                  # 합계도 다르면 단정하지 않는다
        self.assertEqual(len(m['lines']), 2)


class AliasTests(unittest.TestCase):
    """이름 대응표(plan_name_aliases.json): 실제 도면·내역서에서 이름이 다르게 적힌 항목을 같은 것으로 보되, 단위가 다르면 수량은 비교하지 않는다."""
    ROWS = [row(138, '2)PC PANEL 설치', qty=0.0), row(140, 'PC PANEL 설치', '2.5M x 2.5M', 'EA', 114.0), row(141, '콘크리트 옹벽패널 소운반', '트럭크레인', 'EA', 114.0),
            row(199, '교통안전표지판 철거 및 재설치', '지주+표지판', '식', 2.0), row(160, '경계석 헐기 및 설치', '', '㎡', 11.0), row(201, '암파쇄방호시설', 'H=3.0m', '경간', 100.0)]

    def test_pc_panel_spellings_and_the_anchor_word_are_equal_and_the_size_unit_is_ignored(self):
        m = match(item('PC판넬및앙카설치', 114.0, unit='EA', spec='2.5X2.5', raw='114.0'), self.ROWS)
        self.assertEqual(m['verdict'], '일치')
        self.assertEqual(m['lines'][0]['name'], 'PC PANEL 설치')
        self.assertEqual(match(item('PC판넬및앙카설치', 100.0, unit='EA', spec='2.5X2.5', raw='100.0'), self.ROWS)['verdict'], '다름')

    def test_a_different_panel_size_is_not_the_same_item(self):
        self.assertIsNone(match(item('PC판넬및앙카설치', 114.0, unit='EA', spec='3.0X3.0', raw='114.0'), self.ROWS))

    def test_the_ignored_word_is_dropped_only_on_the_drawing_side(self):
        self.assertNotIn('앙카', pb.tokens('PC판넬및앙카설치', plan_side=True))
        self.assertIn('앙카', pb.tokens('앙카설치'))                                              # 내역서 줄 이름에서는 빼지 않는다

    def test_traffic_sign_removal_and_reinstall_is_the_same_work_but_lump_sum_is_not_compared(self):
        m = match(item('교통표지판이설', 1.0, unit='EA', raw='1.0'), self.ROWS)
        self.assertEqual(m['verdict'], '')                                                      # 도면 1 EA / 내역서 2 식: 수량을 비교하지 않는다
        self.assertEqual(m['lines'][0]['qty'], 2.0)
        self.assertIn('단위가 달라', m['note'])

    def test_a_name_that_is_only_the_ignored_word_plus_a_generic_word_keeps_it(self):
        rows = [row(1, '설치', '', 'EA', 5.0)]
        self.assertIn('앙카', pb.tokens('앙카설치', plan_side=True))
        self.assertIsNone(match(item('앙카설치', 5.0, unit='EA'), rows))                         # '앙카'를 빼서 아무 '설치' 줄과 같아지지 않는다

    def test_units_are_stripped_only_from_width_x_height_specs(self):
        self.assertEqual(pb._strip_units('2.5M x 2.5M'), '2.5 x 2.5')
        self.assertEqual(pb._strip_units('25m'), '25m')

    def test_curb_and_span_units_stay_reference_only(self):
        m = match(item('부지경계석헐기및재설치', 36.0, unit='m', raw='36.0'), self.ROWS)
        self.assertEqual((m['verdict'], m['lines'][0]['unit']), ('', '㎡'))
        m = match(item('암파쇄방호시설', 200.0, unit='m', raw='200.0'), self.ROWS)
        self.assertEqual((m['verdict'], m['lines'][0]['unit']), ('', '경간'))

    def test_items_without_any_safe_name_stay_unmatched(self):
        self.assertIsNone(match(item('전주이설', 1.0, unit='EA'), self.ROWS))
        self.assertIsNone(match(item('안내표지판이설', 1.0, unit='EA'), self.ROWS))

    def test_a_missing_or_broken_alias_file_leaves_defaults(self):
        old = pb.ALIASES_PATH
        try:
            pb.ALIASES_PATH = os.path.join(tempfile.mkdtemp(), 'none.json')
            self.assertEqual(pb._load_aliases(), ([], []))
            bad = os.path.join(tempfile.mkdtemp(), 'bad.json')
            with open(bad, 'w', encoding='utf-8') as f:
                f.write('{ not json')
            pb.ALIASES_PATH = bad
            self.assertEqual(pb._load_aliases(), ([], []))
        finally:
            pb.ALIASES_PATH = old


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_report_shows_bill_comparison_for_items_without_location_sheet(self):
        from test_plan_quantities import plan_dxf
        d = os.path.join(self.dir, '평면도.dxf')
        with open(d, 'wb') as f:
            f.write(plan_dxf().encode('utf-8'))
        e = os.path.join(self.dir, '내역서.xlsx')
        make_xlsx(e, {'내역서': TWO_ROW_HEAD + [
            ['1.집 수 정', None, 0, None, 0, 500, 0, 100, 0, 200, 0, 200],
            ['레미콘타설', '무 근', 3, '㎥', 100, 300, 100, 300, 0, 0, 0, 0]]})
        r = dp.analyze_project([{'path': d, 'name': '평면도.dxf'}], [], [{'path': e, 'name': '내역서.xlsx'}])
        self.assertIsNotNone(r['plan'])
        self.assertNotIn('위치조서가 없는 항목 ↔ 내역서', r['markdown'])                      # 내역서에서 짝을 찾은 항목이 없으면 표를 만들지 않는다

    def test_report_table_lists_matches_and_reasons(self):
        rows = [dict(r) for r in ROWS]
        plan_rows = [
            {'file': 'a.dxf', 'title': '평면도', 'name': 'ASP포장', 'spec': 'T=5mm', 'unit': 'm ²', 'qty': 2500.0, 'raw': '2,500.0', 'location': None, 'other_drawings': [], 'verdict': '', 'note': ''},
            {'file': 'a.dxf', 'title': '평면도', 'name': '차선도색(백색실선)', 'spec': '', 'unit': 'm', 'qty': 539.0, 'raw': '539.0', 'location': None, 'other_drawings': [], 'verdict': '', 'note': ''},
            {'file': 'a.dxf', 'title': '평면도', 'name': '전주이설', 'spec': '', 'unit': 'EA', 'qty': 1.0, 'raw': '1.0', 'location': None, 'other_drawings': [], 'verdict': '', 'note': ''}]
        self.assertEqual(pb.compare_to_bill(plan_rows, bill(rows)), 2)
        plan = {'items': plan_rows, 'cross': [], 'unmatched': list(plan_rows), 'pages': 1, 'sources': ['dxf'], 'unsure': []}
        md = '\n'.join(dp._plan_markdown(plan))
        self.assertIn('위치조서가 없는 항목 ↔ 내역서', md)
        self.assertIn('내역서와 다름', md)                                                   # ASP포장 2500 / 내역서 2422
        self.assertIn('단위가 달라', md)                                                     # 차선도색 m / ㎡
        self.assertIn('전주이설', md)                                                        # 짝을 못 찾은 항목은 기존 '대조하지 못한 항목' 목록에 남는다


if __name__ == '__main__':
    unittest.main()
