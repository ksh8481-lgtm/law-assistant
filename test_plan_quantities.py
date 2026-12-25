"""평면도 수량집계표 대조(plan_quantities.py) 시험. 네트워크·AI 불필요. 실제 도면(금천지구 03·06 평면도)에서 확인한 서식을 합성해 쓴다.
실측: 평면도 한쪽에 '▣ 수량집계표'가 있고 표 위에 평면도 글자('L=48.0m')가 겹쳐 그려져 있으며(도면층이 다름), 03 은 표가 3단으로 옆으로 이어진다.
위치조서의 합계 줄은 '합 계'·'소 계'·'계' 로 적히고, 머리글자는 위 칸이 병합되어 있다."""
import os
import tempfile
import unittest

import drawing_pipeline as dp
import dxf_tables as dx
import plan_quantities as pq
from test_dxf_tables import dxf, grid, line, text
from test_estimate_check import make_xlsx


def tbl(cols, rows, name=''):
    return {'name': name, 'columns': cols, 'rows': rows}


H6 = ['기호', '공종', '규격', '단위', '수량', '비고']


class ReadItemsTests(unittest.TestCase):
    def test_rows_carry_the_item_name_down_and_group_headings_are_not_items(self):
        t = tbl(H6, [['', '배수공', '', '', '', ''], ['', '횡배수관(PE다중벽관)', 'D500', 'm', '5.0', ''], ['', '', 'D600', 'm', '1.3', ''], ['', 'J형측구', 'TYPE-A', 'm', '66.5', '']])
        items = pq.read_plan_items([t])
        self.assertEqual([(i['name'], i['spec'], i['qty'], i['group']) for i in items],
                         [('횡배수관(PE다중벽관)', 'D500', 5.0, '배수공'), ('횡배수관(PE다중벽관)', 'D600', 1.3, '배수공'), ('J형측구', 'TYPE-A', 66.5, '배수공')])

    def test_a_wide_table_with_three_blocks_is_read_block_by_block(self):
        cols = H6 * 3
        row = ['', '횡배수관', 'D500', 'm', '5.0', '', '', 'U형 플륨관', '400C', 'm', '192.9', '', '', '차선도색', '', 'm', '268.0', '']
        row2 = ['', '', 'D600', 'm', '1.3', '', '', '', '600C', 'm', '3.0', '', '', '', '', '', '', '']
        items = pq.read_plan_items([tbl(cols, [row, row2])])
        self.assertEqual([(i['name'], i['spec'], i['qty']) for i in items],
                         [('횡배수관', 'D500', 5.0), ('횡배수관', 'D600', 1.3), ('U형 플륨관', '400C', 192.9), ('U형 플륨관', '600C', 3.0), ('차선도색', '', 268.0)])

    def test_a_title_row_above_the_header_row_is_skipped(self):
        t = tbl(['', '', '▣ 수 량 집 계 표', '', '', ''], [H6, ['', '집수정', '', 'EA', '10.0', '']])
        self.assertEqual([(i['name'], i['qty']) for i in pq.read_plan_items([t])], [('집수정', 10.0)])

    def test_tables_without_the_four_headers_are_ignored(self):
        self.assertEqual(pq.read_plan_items([tbl(['번호', '직경', '길이', '본수'], [['1', 'H13', '5,000', '5']])]), [])

    def test_plan_title(self):
        self.assertTrue(pq.is_plan_title('배수계획평면도(1)'))
        self.assertTrue(pq.is_plan_title('현 황 및 계 획 평 면 도'))
        self.assertFalse(pq.is_plan_title('집수정상세도(9-1)'))


def loc_rows():
    return [(1, {2: '횡 배 수 관 위 치 조 서'}),
            (2, {2: '라인', 3: '번호', 4: '위 치', 6: '횡배수관(PE다중벽관)', 8: '흄관'}),
            (3, {6: 'Ø500', 7: 'Ø600', 8: 'Ø500'}),
            (4, {2: '1라인', 3: 1.0, 6: 2.0, 7: 1.3, 8: 1.3}),
            (5, {2: '합 계', 6: 5.0, 7: 1.3, 8: 1.3}),
            (7, {6: 999.0})]                                              # 합계 줄 아래의 낙서 계산(이름 칸이 없는 줄)은 쓰지 않는다


class LocationTests(unittest.TestCase):
    def totals(self):
        return pq.read_location_totals('횡배수 위치조서', loc_rows())

    def test_totals_come_from_the_sum_row_with_inherited_merged_headers(self):
        t = self.totals()
        self.assertEqual([x['qty'] for x in t], [5.0, 1.3, 1.3])
        self.assertIn('횡배수관(PE다중벽관)', t[1]['header'])                  # 병합된 머리글자를 오른쪽 칸이 이어받는다
        self.assertIn('Ø600', t[1]['header'])
        self.assertIn('흄관', t[2]['header'])

    def test_sum_row_may_be_called_subtotal_or_total_and_the_sum_row_wins(self):
        rows = [(1, {2: '플 륨 관 위 치 조 서'}), (2, {17: 'U형플륨관 (400C)'}), (3, {2: 1.0, 17: 11.0}), (4, {2: '계', 17: 177.4})]
        self.assertEqual([x['qty'] for x in pq.read_location_totals('플륨관위치조서', rows)], [177.4])
        rows = [(1, {2: '집 수 정 위 치 조 서'}), (2, {14: '집수정', 22: '합계'}), (3, {2: '1라인', 3: 1.0, 22: 1.0}), (4, {2: '소 계', 14: 1.0, 22: 10.0}), (5, {2: '합 계', 22: 10.0})]
        self.assertEqual([x['qty'] for x in pq.read_location_totals('집수정조서', rows)], [10.0])

    def test_header_text_of_an_upper_row_is_not_inherited_into_a_column_that_has_its_own(self):
        rows = [(1, {2: '집 수 정 위 치 조 서'}), (2, {14: '집수정', 21: '1.2x1.2x0.7', 22: '합계'}), (3, {21: 'x'}), (4, {2: '1라인', 3: 1.0, 22: 1.0}), (5, {2: '합 계', 22: 3.0})]
        t = pq.read_location_totals('집수정조서', rows)
        self.assertEqual([x['header'] for x in t], ['합계'])

    def test_a_sheet_without_a_sum_row_gives_nothing(self):
        self.assertEqual(pq.read_location_totals('x 위치조서', [(1, {2: '위치조서'}), (2, {2: '1라인', 3: 1.0, 6: 2.0})]), [])


class MatchTests(unittest.TestCase):
    def item(self, name, spec='', qty=1.0, unit='m', where=''):
        return {'group': '', 'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'raw': str(qty), 'where': where}

    def totals(self):
        t = pq.read_location_totals('횡배수 위치조서', loc_rows())
        t += pq.read_location_totals('산마루조서', [(2, {2: '산 마 루 측 구 위 치 조 서'}), (4, {17: '산마루측구', 18: '산마루측구뚜껑'}), (6, {2: 1.0, 17: 85.0}), (21, {2: '합 계', 17: 140.0, 18: 3.0})])
        t += pq.read_location_totals('J형측구위치 ', [(1, {1: 'J 형 측 구 위 치 조 서'}), (2, {9: '연장', 10: 'J형측구'}), (3, {10: 'TYPE-A(H=1.5M)', 11: 'TYPE-B(H=1.9M)'}), (4, {1: 1.0, 9: 48.0, 10: 48.0}), (21, {1: '합 계', 9: 306.5, 10: 66.5, 11: 240.0})])
        return t

    def test_name_spec_and_units_letters_are_matched_without_mixing_columns(self):
        t = self.totals()
        got, _ = pq.find_location(self.item('횡배수관(PE다중벽관)', 'D500'), t)
        self.assertEqual(got['qty'], 5.0)
        got, _ = pq.find_location(self.item('횡배수관(PE다중벽관)', 'D600'), t)
        self.assertEqual(got['qty'], 1.3)
        got, _ = pq.find_location(self.item('횡배수관(흄관)', 'D500'), t)
        self.assertEqual(got['qty'], 1.3)
        got, _ = pq.find_location(self.item('J형측구', 'TYPE-B'), t)
        self.assertEqual(got['qty'], 240.0)

    def test_an_item_without_spec_prefers_the_column_named_exactly_like_it(self):
        got, _ = pq.find_location(self.item('산마루측구'), self.totals())
        self.assertEqual(got['qty'], 140.0)                                  # '산마루측구뚜껑'(3.0)이 아니다

    def test_an_ambiguous_or_unknown_item_is_not_guessed(self):
        t = self.totals()
        self.assertEqual(pq.find_location(self.item('J형측구'), t)[0], None)                 # TYPE-A·B 와 연장 중 어느 것인지 정할 수 없다
        self.assertEqual(pq.find_location(self.item('차선도색'), t)[0], None)
        self.assertEqual(pq.find_location(self.item('횡배수관(PE다중벽관)', 'D50'), t)[0], None)     # '500' 안의 '50' 은 다른 규격이다

    def test_compare_flags_a_difference_to_the_location_total_and_between_drawings(self):
        a = {'file': '06.dxf', 'title': '배수계획평면도', 'items': [self.item('산마루측구', qty=140.0), self.item('횡배수관(PE다중벽관)', 'D500', 5.0)]}
        b = {'file': '03.dxf', 'title': '현황및계획평면도', 'items': [self.item('산마루측구', qty=137.5), self.item('횡배수관(PE다중벽관)', 'D500', 5.0), self.item('전주이설', unit='EA')]}
        r = pq.compare([a, b], self.totals())
        v = {(x['file'], x['name']): x for x in r['items']}
        self.assertEqual(v[('06.dxf', '산마루측구')]['verdict'], '일치')
        self.assertEqual(v[('03.dxf', '산마루측구')]['verdict'], '다름')
        self.assertFalse(v[('03.dxf', '산마루측구')]['other_drawings'][0]['same'])
        self.assertEqual(v[('03.dxf', '횡배수관(PE다중벽관)')]['verdict'], '일치')
        self.assertTrue(v[('03.dxf', '횡배수관(PE다중벽관)')]['other_drawings'][0]['same'])
        self.assertEqual([x['name'] for x in r['unmatched']], ['전주이설'])
        self.assertEqual(len(r['cross']), 1)                                    # 같은 항목은 한 건으로 센다

    def move_sheet(self, title='표 지 판 이 설 위 치 조 서', name='표지판조서', cols=((7, '교통표지판', '단주식', 1.0), (8, '안내표지판', '복주식', 1.0))):
        """금천지구 6.부대공.xlsx 의 표지판조서 서식: 머리글 두 줄(종류·설치 방식), 합계 줄."""
        rows = [(2, {2: title}), (4, {2: '라인', 3: '번호', 7: '표지판 이설'}), (5, {c: a for c, a, _, _ in cols}), (6, {c: b for c, _, b, _ in cols}),
                (7, {2: 1.0, 3: 1.0, 6: 'EA', 8: 1.0}), (22, {2: '합 계', **{c: q for c, _, _, q in cols}})]
        return pq.read_location_totals(name, rows)

    def test_a_move_item_is_matched_to_the_column_of_a_move_location_sheet(self):
        """도면 '안내표지판이설' <-> 이설 위치조서의 '안내표지판' 열. 시트 이름·제목에 '이설'이 있을 때만."""
        t = self.move_sheet()
        got, why = pq.find_location(self.item('안내표지판이설', unit='EA'), t)
        self.assertEqual((got['qty'], why), (1.0, ''))
        self.assertEqual(got['header'], '표지판 이설 안내표지판 복주식')
        self.assertEqual(pq.find_location(self.item('교통표지판이설', unit='EA'), t)[0]['header'], '표지판 이설 교통표지판 단주식')
        r = pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('안내표지판이설', qty=2.0, unit='EA')]}], t)
        self.assertEqual(r['items'][0]['verdict'], '다름')

    def test_the_move_rule_needs_a_move_sheet_and_one_column(self):
        plain = self.move_sheet(title='표 지 판 위 치 조 서', name='표지판조서')
        plain = [dict(x, strings=['표지판조서', '표 지 판 위 치 조 서'] + x['strings'][3:]) for x in plain]      # 시트 이름·제목에 '이설'이 없다
        self.assertEqual(pq.find_location(self.item('안내표지판이설', unit='EA'), plain)[0], None)
        two = self.move_sheet() + self.move_sheet(name='표지판조서2')
        got, why = pq.find_location(self.item('안내표지판이설', unit='EA'), two)
        self.assertIsNone(got)
        self.assertIn('여럿', why)                                                    # 같은 열이 두 시트에 있으면 하나로 정하지 않는다
        self.assertEqual(pq.find_location(self.item('이설', unit='EA'), self.move_sheet())[0], None)          # '이설' 한 낱말만으로는 짝짓지 않는다
        self.assertEqual(pq.find_location(self.item('전주이설', unit='EA'), self.move_sheet())[0], None)     # 열 이름에 없는 말(전주 != 전신주)은 짐작하지 않는다

    def test_same_name_rows_on_one_page_match_the_location_total_by_their_sum(self):
        """금천지구: 차선도색(백색실선) 539 + 277 = 816 = 위치조서 합계. 한 줄씩 816 과 비교해 '다름'으로 보고하면 거짓 경보다."""
        t = pq.read_location_totals('차선도색위치조서', [(2, {2: '차 선 도 색 연 장 위 치 조 서'}), (3, {16: '백색실선'}), (4, {1: '1라인', 16: 100.0}), (20, {2: '합 계', 16: 816.0})])
        pg = {'file': 'a', 'title': 't', 'items': [self.item('차선도색(백색실선)', qty=539.0, where='수량집계표 2번째 줄'), self.item('차선도색(백색실선)', qty=277.0, where='수량집계표 9번째 줄')]}
        r = pq.compare([pg], t)
        self.assertEqual([x['verdict'] for x in r['items']], ['일치', '일치'])
        self.assertEqual(r['items'][0]['sum_of']['qty'], 816.0)
        pg2 = {'file': 'a', 'title': 't', 'items': [self.item('차선도색(백색실선)', qty=539.0, where='수량집계표 2번째 줄'), self.item('차선도색(백색실선)', qty=270.0, where='수량집계표 9번째 줄')]}
        self.assertEqual([x['verdict'] for x in pq.compare([pg2], t)['items']], ['다름', '다름'])           # 합계도 다르면 그대로 다름
        other = {'file': 'b', 'title': 't', 'items': [self.item('차선도색(백색실선)', qty=277.0, where='수량집계표 9번째 줄')]}
        self.assertEqual(pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('차선도색(백색실선)', qty=539.0, where='수량집계표 2번째 줄')]}, other], t)['items'][0]['verdict'], '다름')   # 다른 도면의 줄은 합하지 않는다
        half = lambda w1, w2: {'file': 'a', 'title': 't', 'items': [self.item('차선도색(백색실선)', qty=408.0, where=w1), self.item('차선도색(백색실선)', qty=408.0, where=w2)]}
        self.assertEqual([x['verdict'] for x in pq.compare([half('수량집계표 2번째 줄', '수량집계표 9번째 줄')], t)['items']], ['일치'])     # 값이 같아도 서로 다른 줄이면 합한다(줄 둘 다 408 이라 결과는 한 건)
        self.assertEqual([x['verdict'] for x in pq.compare([half('수량집계표 2번째 줄', '수량집계표 2번째 줄')], t)['items']], ['다름'])     # 같은 줄을 두 번 읽은 것은 한 번만 센다(408 != 816)
        self.assertEqual([x['verdict'] for x in pq.compare([half('표A 2번째 줄', '표B 9번째 줄')], t)['items']], ['다름'])                  # 다른 표의 줄은 합하지 않는다
        self.assertEqual([x['verdict'] for x in pq.compare([half('', '')], t)['items']], ['다름'])                                          # 줄 위치를 모르면 합하지 않는다

    def test_rounding_in_the_third_decimal_is_not_a_difference(self):
        t = pq.read_location_totals('종배수관 위치조서', [(1, {1: '종 배 수 관 연 장 산 출 조 서'}), (2, {14: 'PE다중벽관(M)'}), (3, {14: 'Ø1000'}), (4, {1: '2라인', 2: 1.0, 14: 18.29}), (5, {1: '합 계', 14: 174.19})])
        r = pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('종배수관(PE다중벽관)', 'D1000', 174.2)]}], t)
        self.assertEqual(r['items'][0]['verdict'], '일치')


def text_on(layer, x, y, s, h=0.09):
    return ''.join(f'{c:>3}\n{v}\n' for c, v in ((0, 'TEXT'), (8, layer), (10, x), (20, y), (40, h), (1, s)))


PLAN_ROWS = [['', '', '▣ 수 량 집 계 표', '', '', ''],
             ['기호', '공종', '규격', '단위', '수량', '비고'],
             ['', '횡배수관(PE다중벽관)', 'D500', 'm', '5.0', ''],
             ['', '', 'D600', 'm', '1.5', ''],
             ['', 'J형측구', 'TYPE-A', 'm', '66.5', ''],
             ['', '집수정', '', 'EA', '10.0', ''],
             ['', 'U형수로', '0.5x0.5', 'm', '4.8', ''],
             ['', '산마루측구', '', 'm', '140.0', ''],
             ['', '도수로', '1.0x0.6', 'm', '7.5', ''],
             ['', '저류조', '2.0X3.0X1.5', 'EA', '1.0', '']]


def plan_dxf(extra=''):
    body = grid(0, 0, [0.6, 2.2, 1.4, 0.7, 0.8, 0.7], 0.3, PLAN_ROWS) + extra
    body += text(2, 1.0, '배수계획평면도', 0.3)
    return dxf(body)


class LayerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, body, name='p.dxf'):
        p = os.path.join(self.dir, name)
        with open(p, 'wb') as f:
            f.write(body.encode('utf-8'))
        return p

    def test_plan_labels_drawn_over_the_table_on_another_layer_are_not_put_into_cells(self):
        overlay = ''.join(text_on('7', 0.4 + i * 0.5, -0.9 - (i % 4) * 0.25, f'L={10 + i}.0m') for i in range(8))
        page = dx.read_sheets(self.write(plan_dxf(overlay)))[0]
        flat = ' '.join(c for t in page['tables'] for r in t['rows'] for c in r) + ' '.join(page['tables'][0]['columns'])
        self.assertNotIn('L=1', flat)
        items = pq.read_plan_items(page['tables'])
        self.assertEqual(len(items), 8)

    def test_without_the_collection_title_other_layer_cell_text_is_kept(self):
        # 실측(08 배수구조물): 재료표는 칸마다 도면층이 달라도 모두 읽어야 한다
        rows = [['공종', '규격', '단위', '수량']] + [[f'공종{i}', '규격', 'M', '1.0'] for i in range(8)]
        body = grid(0, 0, [1.5, 1.2, 0.8, 0.8], 0.3, rows) + text_on('9', 0.2, -0.5, '다른층')
        page = dx.read_sheets(self.write(dxf(body)))[0]
        self.assertIn('다른층', ' '.join(c for r in page['tables'][0]['rows'] for c in r) + ' '.join(page['tables'][0]['columns']))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def files(self):
        d = os.path.join(self.dir, '평면도.dxf')
        with open(d, 'wb') as f:
            f.write(plan_dxf().encode('utf-8'))
        q = os.path.join(self.dir, '물량.xlsx')
        make_xlsx(q, {'횡배수 위치조서': [[None, '횡 배 수 관 위 치 조 서'], [None, '라인', '번호', '위 치', None, '횡배수관(PE다중벽관)', None, '흄관'], [None, None, None, None, None, 'Ø500', 'Ø600'],
                                       [None, '1라인', 1.0, None, None, 3.0, 1.3], [None, '합 계', None, None, None, 5.0, 1.3]],
                      '산마루조서': [[None, '산 마 루 측 구 위 치 조 서'], [None, '번호', '위 치', None, None, None, None, None, None, None, None, None, None, None, None, None, None, '산마루측구', '산마루측구뚜껑'],
                                   [None, 1.0] + [None] * 15 + [85.0], [None, '합 계'] + [None] * 15 + [140.0, 3.0]]})
        return [{'path': d, 'name': '평면도.dxf'}], [{'path': q, 'name': '물량.xlsx'}]

    def test_a_dxf_plan_goes_through_the_pipeline_and_differences_are_reported(self):
        dr, qt = self.files()
        r = dp.analyze_project(dr, qt, [])
        plan = r['plan']
        self.assertIsNotNone(plan)
        v = {(x['name'], x['spec']): x for x in plan['items']}
        self.assertEqual(v[('횡배수관(PE다중벽관)', 'D500')]['verdict'], '일치')
        self.assertEqual(v[('횡배수관(PE다중벽관)', 'D600')]['verdict'], '다름')             # 도면 1.5 / 위치조서 1.3
        self.assertEqual(v[('산마루측구', '')]['verdict'], '일치')
        self.assertIn('**⑥ 평면도 수량집계표', r['markdown'])
        self.assertIn('D600', r['markdown'])
        self.assertIn('위치조서와 다름', r['markdown'])
        self.assertNotIn('③ 도면 재료표', r['markdown'])                                     # 평면도는 구조물 재료표로 취급하지 않는다
        self.assertIn('집수정', r['markdown'])                                              # 위치조서가 없는 항목은 '대조하지 못함'에 남는다

    def test_without_location_sheets_nothing_is_guessed(self):
        dr, _ = self.files()
        r = dp.analyze_project(dr, [], [])
        self.assertTrue(all(x['location'] is None for x in r['plan']['items']))
        self.assertIn('위치조서에서 같은 항목을 찾지 못해', r['markdown'])



class CodexRoundTests(unittest.TestCase):
    """Codex 검토(2026-12-06) 지적을 직접 재현한 입력."""
    def item(self, name, spec='', qty=1.0, unit='m', raw=None):
        return {'group': '', 'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'raw': raw if raw is not None else str(qty), 'where': ''}

    def sheet(self, name, title, head_rows, sum_vals):
        rows = [(1, {2: title})] + head_rows + [(10, {2: '1라인', 3: 1.0}), (20, {2: '합 계', **sum_vals})]
        return pq.read_location_totals(name, rows)

    def test_units_that_differ_are_not_compared_and_not_called_equal(self):
        t = self.sheet('포장조서', '포 장 위 치 조 서', [(2, {6: '포장(M)'}), (3, {6: '100'})], {6: 20.0})
        r = pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('포장', '100', 20.0, unit='m ²')]}], t)
        self.assertIsNone(r['items'][0]['location'])
        self.assertIn('단위', r['items'][0]['note'])
        same = pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('포장', '100', 20.0, unit='M')]}], t)
        self.assertEqual(same['items'][0]['verdict'], '일치')

    def test_the_same_name_with_different_units_in_two_drawings_is_not_one_item(self):
        a = {'file': 'a', 'title': 't', 'items': [self.item('X', '1', 5.0, unit='m')]}
        b = {'file': 'b', 'title': 't', 'items': [self.item('X', '1', 9.0, unit='EA')]}
        r = pq.compare([a, b], [])
        self.assertEqual(r['cross'], [])

    def test_two_sum_rows_of_the_same_kind_in_one_sheet_are_not_resolved_by_picking_the_last(self):
        rows = [(1, {2: '위 치 조 서'}), (2, {6: '측구(M)'}), (3, {2: '1라인', 3: 1.0, 6: 50.0}), (4, {2: '합 계', 6: 100.0}), (5, {2: '2라인', 3: 1.0, 6: 3.0}), (6, {2: '합 계', 6: 7.0})]
        self.assertEqual(pq.read_location_totals('측구조서', rows), [])

    def test_a_short_name_is_not_matched_inside_a_longer_word(self):
        t = self.sheet('산마루조서', '산 마 루 측 구 위 치 조 서', [(2, {6: '산마루측구'})], {6: 140.0})
        self.assertIsNone(pq.find_location(self.item('측구'), t)[0])
        self.assertEqual(pq.find_location(self.item('산마루측구'), t)[0]['qty'], 140.0)

    def test_the_quantity_column_tiebreak_is_only_for_counts(self):
        t = self.sheet('맨홀조서', '맨 홀 위 치 조 서', [(2, {6: '원형맨홀 수량', 8: '원형맨홀 길이'})], {6: 7.0, 8: 11.0})
        self.assertEqual(pq.find_location(self.item('원형맨홀', unit='EA'), t)[0]['qty'], 7.0)
        self.assertIsNone(pq.find_location(self.item('원형맨홀', unit='m'), t)[0])

    def test_tolerance_follows_the_precision_written_on_the_drawing(self):
        t = self.sheet('a조서', 'a 위 치 조 서', [(2, {6: '가나(M)'})], {6: 5.4})
        near = pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('가나', '', 5.0, raw='5')]}], t)['items'][0]
        self.assertEqual(near['verdict'], '일치')                                   # 도면이 정수로 적었다(5.4 를 5 로 반올림)
        far = pq.compare([{'file': 'a', 'title': 't', 'items': [self.item('가나', '', 5.0, raw='5.0')]}], t)['items'][0]
        self.assertEqual(far['verdict'], '다름')                                    # 소수 첫째 자리까지 적었는데 5.4 와 다르다


class LayerAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, body, name='p.dxf'):
        p = os.path.join(self.dir, name)
        with open(p, 'wb') as f:
            f.write(body.encode('utf-8'))
        return p

    def test_a_titled_table_whose_cells_are_on_two_layers_is_still_read_completely(self):
        # 머리글자·이름은 층 A, 수량 칸은 층 B(같은 표 도구가 그린 칸이라 줄에 맞게 정렬됨) -> 버리면 안 된다
        body = grid(0, 0, [0.6, 2.2, 1.4, 0.7, 0.8, 0.7], 0.3, [[c if ci != 4 or ri < 2 else '' for ci, c in enumerate(r)] for ri, r in enumerate(PLAN_ROWS)])
        for ri, r in enumerate(PLAN_ROWS):
            if ri >= 2:
                body += text_on('B', 0.6 + 2.2 + 1.4 + 0.7 + 0.1, -(ri + 1) * 0.3 + 0.1, r[4])
        body += text(2, 1.0, '배수계획평면도', 0.3)
        page = dx.read_sheets(self.write(dxf(body)))[0]
        items = pq.read_plan_items(page['tables'])
        self.assertEqual(len(items), 8)
        self.assertEqual(items[0]['qty'], 5.0)


class PdfPlanTests(unittest.TestCase):
    """PDF 평면도: AI 가 두 번 읽은 값이 같은 항목만 확정해 대조한다. 실제 AI 판독(금천지구 06·03 평면도)에서 보인 오독('플룸관')을 합성했다."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def pdf(self):
        import pymupdf
        doc = pymupdf.open()
        doc.new_page(width=420, height=297)
        p = os.path.join(self.dir, '평면도.pdf')
        doc.save(p)
        doc.close()
        return [{'path': p, 'name': '평면도.pdf'}]

    def quantity(self):
        q = os.path.join(self.dir, '물량.xlsx')
        make_xlsx(q, {'플륨관위치조서': [[None, '플 륨 관 위 치 조 서'], [None, '번호', '위 치', '플륨관', None], [None, None, None, '400C', '600C'],
                                      [None, 1.0, None, 100.0, 3.0], [None, '합 계', None, 174.4, 3.0]],
                      '횡배수 위치조서': [[None, '횡 배 수 관 위 치 조 서'], [None, '라인', '번호', '위 치', None, '횡배수관(PE다중벽관)', None],
                                       [None, None, None, None, None, 'Ø500', 'Ø600'], [None, '1라인', 1.0, None, None, 3.0, 1.3], [None, '합 계', None, None, None, 5.0, 1.3]]})
        return [{'path': q, 'name': '물량.xlsx'}]

    def page(self, rows):
        return {'upright': True, 'title': '배수계획평면도(1)', 'structure': '', 'rebar_callouts': [],
                'tables': [{'name': '수량집계표', 'columns': H6, 'rows': rows}]}

    ROWS = [['', '횡배수관(PE다중벽관)', 'D500', 'm', '5.0', ''], ['', '', 'D600', 'm', '1.3', ''],
            ['', '플룸관', '400C', 'm', '174.4', ''], ['', '', '600C', 'm', '3.0', '']]

    def run_flow(self, a_rows, b_rows):
        def read(path, idx):
            return self.page(a_rows), (self.page(b_rows) if b_rows is not None else None), (None if b_rows is not None else '시험')
        return dp.analyze_project(self.pdf(), self.quantity(), [], read_page=read)

    def test_identical_reads_are_compared_and_an_ocr_spelling_variant_still_matches(self):
        r = self.run_flow(self.ROWS, self.ROWS)
        plan = r['plan']
        v = {(x['name'], x['spec']): x for x in plan['items']}
        self.assertEqual(v[('횡배수관(PE다중벽관)', 'D500')]['verdict'], '일치')
        self.assertEqual(v[('횡배수관(PE다중벽관)', 'D600')]['verdict'], '일치')
        self.assertEqual(v[('플룸관', '400C')]['verdict'], '일치')                          # '플룸관' 오독이어도 '플륨관' 위치조서와 맞춘다
        self.assertEqual(v[('플룸관', '600C')]['verdict'], '일치')
        self.assertEqual(plan['unsure'], [])
        self.assertEqual(plan['sources'], ['pdf'])
        self.assertIn('두 번 모두 같은 항목만', r['markdown'])

    def test_a_value_that_differs_between_the_two_reads_is_not_compared(self):
        b = [list(x) for x in self.ROWS]
        b[0][4] = '6.0'                                                                       # 두 번째 읽기에서 5.0 -> 6.0
        r = self.run_flow(self.ROWS, b)
        plan = r['plan']
        names = [(x['name'], x['spec']) for x in plan['items']]
        self.assertNotIn(('횡배수관(PE다중벽관)', 'D500'), names)                               # 어느 쪽 값으로도 대조하지 않는다
        self.assertEqual(len(plan['unsure']), 1)
        self.assertEqual(plan['unsure'][0]['why'], '두 번 읽은 값이 다름')
        self.assertIn('두 번 읽은 값이 달라 대조하지 않은 평면도 항목 1개', r['markdown'])
        self.assertIn('6.0', r['markdown'])

    def test_a_similar_name_is_not_taken_as_the_same_item(self):
        b = [list(x) for x in self.ROWS]
        b[0][1] = '종배수관(PE다중벽관)'                                                         # 횡 -> 종 오독은 같은 항목으로 보지 않는다
        r = self.run_flow(self.ROWS, b)
        self.assertEqual(len(r['plan']['unsure']), 4)

    def test_duplicate_rows_in_a_different_order_are_still_confirmed(self):
        a = [['', '플룸관', '400C', 'm', '1.0', ''], ['', '플룸관', '400C', 'm', '2.0', '']]
        b = [a[1], a[0]]
        items, unsure = pq.confirm_items(pq.read_plan_items([tbl(H6, a)]), pq.read_plan_items([tbl(H6, b)]))
        self.assertEqual((len(items), unsure), (2, []))

    def test_report_says_agreement_of_two_reads_is_not_proof(self):
        r = self.run_flow(self.ROWS, self.ROWS)
        self.assertIn('원본과 같다는 보증은 아니고', r['markdown'])

    def test_ocr_fold_makes_the_two_spellings_equal_names(self):
        self.assertEqual(pq._norm_text('U형 플룸관'), pq._norm_text('U형 플륨관'))

    def test_when_the_second_read_failed_nothing_is_confirmed(self):
        r = self.run_flow(self.ROWS, None)
        self.assertEqual(r['plan']['items'], [])
        self.assertEqual(len(r['plan']['unsure']), 4)
        self.assertIn('두 번째 읽기에 실패', r['markdown'])


class LengthLabelTests(unittest.TestCase):
    """평면도 안 'L=…m' 표기를 이름 글자 바로 옆에 있는 것만 합해 수량집계표와 맞춘다(실제 도면: 06 은 표와 같고 03 의 도수로는 표기 합계가 더 큼)."""
    def txt(self, text, x, y, h=1.6):
        return {'text': text, 'x': x, 'y': y, 'h': h, 'w': 5.0, 'ang': 0.0, 'layer': '7'}

    def test_label_is_paired_with_the_text_right_next_to_it_and_far_ones_are_unpaired(self):
        texts = [self.txt('PE다중벽관Ø500', 0, 0), self.txt('L=2.0m', 0, 2.0), self.txt('L=48.0m', 100, 100), self.txt('집수정설치', 100, 150),
                 self.txt('길가장자리 차선도색(백색실선) L=539.0m', 200, 200)]
        r = dx.length_labels(texts)
        self.assertEqual([(p['name'], p['len']) for p in r['pairs']], [('길가장자리 차선도색(백색실선)', 539.0), ('PE다중벽관Ø500', 2.0)])
        self.assertEqual(r['unpaired'], 1)

    def test_many_texts_are_handled_without_comparing_every_pair(self):
        texts = [self.txt(f'글자{i}', (i % 300) * 20.0, (i // 300) * 20.0) for i in range(30000)] + [self.txt('L=1.0m', 5.0, 3.0)]
        r = dx.length_labels(texts)
        self.assertEqual(len(r['pairs']) + r['unpaired'], 1)

    def page(self, items, labels, file='평면도.dxf'):
        return {'file': file, 'title': '평면도', 'items': items, 'labels': labels}

    def it(self, name, spec, qty, unit='m'):
        return {'group': '', 'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'raw': f'{qty:.1f}', 'where': ''}

    def labels(self, *pairs, unpaired=0):
        return {'pairs': [{'name': n, 'len': v} for n, v in pairs], 'unpaired': unpaired, 'over': 0}

    def test_equal_sums_larger_sums_and_smaller_sums(self):
        items = [self.it('횡배수관(PE다중벽관)', 'D500', 5.0), self.it('도수로', '0.6X0.5', 11.0), self.it('도수로', '0.5x0.45', 5.5), self.it('U형수로', '0.5x0.5', 4.8)]
        lab = self.labels(('PE다중벽관Ø500', 1.0), ('PE다중벽관Ø500', 2.0), ('PE다중벽관Ø500', 2.0), ('도수로설치', 11.0), ('도수로설치', 11.0), ('도수로설치', 5.5), ('U형수로', 1.1), unpaired=9)
        r = {tuple(x['items']): x for x in pq.compare_labels([self.page(items, lab)])}
        self.assertEqual(r[('횡배수관(PE다중벽관) D500',)]['verdict'], '같음')
        big = r[('도수로 0.6X0.5', '도수로 0.5x0.45') if ('도수로 0.6X0.5', '도수로 0.5x0.45') in r else ('도수로 0.6X0.5', '도수로 0.5x0.45')]
        self.assertEqual((big['table'], big['labels'], big['verdict']), (16.5, 27.5, '큼'))
        small = r[('U형수로 0.5x0.5',)]
        self.assertEqual(small['verdict'], '작음')                                             # 이름 옆에 없는 표기가 있을 수 있어 판정하지 않는다
        self.assertIn('9개', small['note'])

    def test_when_some_labels_were_not_read_nothing_is_judged(self):
        items = [self.it('횡배수관(PE다중벽관)', 'D500', 5.0)]
        lab = self.labels(('PE다중벽관Ø500', 5.0))
        lab['over'] = 7
        r = pq.compare_labels([self.page(items, lab)])
        self.assertEqual([x['verdict'] for x in r], [''])
        self.assertIn('불완전', r[0]['note'])

    def test_tolerance_adds_up_the_rounding_of_each_table_item(self):
        items = [self.it('도수로', '0.6X0.5', 10.0), self.it('도수로', '0.5x0.45', 10.0)]
        r = pq.compare_labels([self.page(items, self.labels(('도수로설치', 20.09)))])
        self.assertEqual(r[0]['verdict'], '같음')                                               # 0.05 + 0.05 = 0.1 이내
        r = pq.compare_labels([self.page(items, self.labels(('도수로설치', 20.2)))])
        self.assertEqual(r[0]['verdict'], '큼')

    def test_a_label_without_size_is_compared_with_all_sizes_of_that_name(self):
        items = [self.it('도수로', '0.6X0.5', 10.0), self.it('도수로', '0.5x0.45', 10.0)]
        r = pq.compare_labels([self.page(items, self.labels(('도수로설치', 25.0)))])
        self.assertEqual((r[0]['table'], r[0]['verdict']), (20.0, '큼'))                          # 규격 없는 표기는 그 이름의 모든 규격 합계와 비교한다(보고서에 그렇게 적는다)

    def test_spec_in_the_label_picks_only_that_size(self):
        items = [self.it('횡배수관(PE다중벽관)', 'D500', 5.0), self.it('횡배수관(PE다중벽관)', 'D600', 1.3)]
        r = pq.compare_labels([self.page(items, self.labels(('PE다중벽관Ø600', 1.3)))])
        self.assertEqual([(x['items'], x['verdict']) for x in r], [(['횡배수관(PE다중벽관) D600'], '같음')])

    def test_same_name_twice_in_the_table_is_not_compared(self):
        items = [self.it('차선도색(백색실선)', '', 539.0), self.it('차선도색(백색실선)', '', 277.0)]
        r = pq.compare_labels([self.page(items, self.labels(('차선도색(백색실선)', 539.0)))])
        self.assertEqual([x['verdict'] for x in r], [''])
        self.assertIn('정할 수 없음', r[0]['note'])

    def test_labels_without_a_matching_table_item_and_non_length_units_are_ignored(self):
        items = [self.it('집수정', '', 10.0, unit='EA')]
        self.assertEqual(pq.compare_labels([self.page(items, self.labels(('집수정설치', 1.0), ('파형강관Ø600', 1.3)))]), [])
        self.assertEqual(pq.compare_labels([self.page([self.it('도수로', '', 1.0)], None)]), [])

    def test_a_longer_word_does_not_match_inside_another_word(self):
        items = [self.it('수로', '', 10.0)]
        self.assertEqual(pq.compare_labels([self.page(items, self.labels(('U형수로', 10.0)))]), [])        # '수로'는 'U형수로'의 일부일 뿐 같은 항목이 아니다


class TypeLetterTests(unittest.TestCase):
    def test_type_letters_must_match_completely(self):
        self.assertTrue(pq._spec_in('TYPE-A', '집수정 TYPE-A L=3'))
        self.assertTrue(pq._spec_in('TYPE-A', '집수정(Type A)'))
        self.assertFalse(pq._spec_in('TYPE-A', '집수정 TYPE-AB'))
        self.assertFalse(pq._spec_in('TYPE-A', '집수정 TYPE-A1'))


if __name__ == '__main__':
    unittest.main()
