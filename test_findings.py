# -*- coding: utf-8 -*-
"""보고서 맨 앞 '먼저 볼 것'(findings) 시험. 모두 지어낸 자료."""
import os
import tempfile
import unittest

import cost_sheet
import estimate_check as ec
import findings as f
import read_scope
from doc_extract import extract_text_from_file


def grid(rows):
    return [(i, dict(enumerate(r, 1))) for i, r in enumerate(rows, 1)]


class ReportTests(unittest.TestCase):
    def test_largest_money_first_and_doubtful_last(self):
        out = []
        f.add(out, '🧮', 'ㄱ', text='작은 것', won=-10_000, total=-15_000)
        f.add(out, '🧮', 'ㄱ', text='큰 것', won=500_000)
        f.add(out, '🧮', 'ㄱ', text='의심스러운 것', won=90_000_000, doubt='3배 넘게 다름')
        f.add(out, '💰', 'ㄴ', text='줄이는 것', won=-700_000, total=-900_000)
        md = f.report(out)
        at = [md.index(x) for x in ('줄이는 것', '큰 것', '작은 것', '의심스러운 것')]
        self.assertEqual(at, sorted(at))
        self.assertIn('확인할 것 4건.**', md)
        self.assertIn('| 1 | 줄이는 것 | -700,000원 | -900,000원 |', md)
        self.assertIn('| 2 | 큰 것 | +500,000원 | - |', md)                       # 모르는 총공사비는 지어내지 않는다

    def test_nothing_is_dropped_from_the_counts(self):
        out = []
        for i in range(15):
            f.add(out, '🧮', '금액', text=f'항목{i}', won=1000 * (i + 1))
        for i in range(30):
            f.add(out, '📐', f'종류{i:02d}', 2, '보기')
        md = f.report(out)
        self.assertIn('확인할 것 75건.**', md)
        self.assertIn('15건 중 10건', md)
        self.assertIn('나머지: 🧮 금액 5건', md)
        self.assertIn('그 밖의 5가지 | 10 |', md)

    def test_unmatched_items_are_told_apart(self):
        out = []
        f.from_estimate(out, {'compare': {'unit_diff': [], 'spec_diff': [], 'only_quantity': [{'name': '가', 'spec': '', 'where': 'x'}] * 3, 'only_estimate': [{'name': '나', 'spec': 'D50', 'where': 'y'}] * 2}})
        md = f.report(out)
        self.assertIn('그중 5건은 내역서와 산출서에서 짝을 찾지 못한', md)
        self.assertIn('| 2 | 나 (D50) - y | 🧮 |', md)

    def test_nothing_found_and_warnings(self):
        md = f.report([], [], 2, ['📖 서류끼리 비교'], ai_ok=False)
        self.assertIn('확인할 것 0건', md)
        self.assertIn('AI 검토는 실패했습니다', md)
        self.assertIn('서류 중 2개', md)
        self.assertIn('건너뛴 점검이 있습니다: 📖 서류끼리 비교', md)
        self.assertNotIn('금액이 큰 순서', md)

    def test_cells_cannot_break_the_table(self):
        out = []
        f.add(out, '🧮', 'ㄱ', text='가|나\n다', where='시트|1', won=5)
        row = next(x for x in f.report(out).split('\n') if x.startswith('| 1 |'))
        self.assertEqual(row.count('|'), 6)

    def test_zero_and_missing_list_add_nothing(self):
        out = []
        f.add(out, '🧮', 'ㄱ', 0)
        f.add(None, '🧮', 'ㄱ')
        self.assertEqual(out, [])


class AiTitleTests(unittest.TestCase):
    def test_only_problems_with_a_mark_are_counted(self):
        text = '\n'.join(['### 🔴 오류', '1. **배수관 길이가 다름** [근거 1]', '설명 문장 [근거 1]', '### 🟡 확인', '- 두께가 없음 [근거 2]', '### 🟢 적정', '- 좋음 [근거 3]',
                          '- 🔴 **바로 적은 것** [근거 4]', '### 💡 제안', '- 바꾸면 좋음 [근거 5]'])
        self.assertEqual(f.ai_titles(text), [('🔴', '배수관 길이가 다름'), ('🟡', '두께가 없음'), ('🔴', '바로 적은 것')])

    def test_same_number_and_new_headings(self):
        text = '\n'.join(['### 🔴 오류', '1. **길이 다름** [근거 1]', '   - 도면 100m [근거 1]', '#### 2. 번호 제목 [근거 2]', '## 종합 의견', '- 전반적으로 적정 [근거 3]',
                          '### 🟡 [근거 4] 번호가 앞에 온 것'])
        self.assertEqual(f.ai_titles(text), [('🔴', '길이 다름'), ('🔴', '번호 제목'), ('🟡', '번호가 앞에 온 것')])

    def test_several_numbers_and_side_notes(self):
        text = '\n'.join(['## 🔴 주요 지적', '- 수량 오류 [근거 1]', '  - 💡 참고: 도면 재확인', '- 단가 오류 [근거 1, 2]', '  - 설명 [근거 2]'])
        self.assertEqual(f.ai_titles(text), [('🔴', '수량 오류'), ('🔴', '단가 오류')])

    def test_empty(self):
        self.assertEqual(f.ai_titles(None), [])


class GatherTests(unittest.TestCase):
    def test_one_broken_result_does_not_lose_the_others(self):
        out = []
        broken = f.gather(out, {'estimate': {'errors': [{'value': '#REF!', 'sheet': 'ㄱ', 'cell': 'A1'}]}, 'earthwork': [{'bad': 1}], 'consistency': {'diff': []}})
        self.assertEqual(broken, ['🏗️ 지적 모으기'])
        self.assertEqual([x['kind'] for x in out], ['엑셀 수식 오류 칸'])

    def test_skipped_checks_are_named(self):
        self.assertEqual(f.skipped({'💰': '- ⚠️ 제비율 대조 중 오류가 나 건너뛰었습니다.', '🧮': '정상', '📏': None}), ['💰 제비율·원가계산서'])

    def test_wrong_amounts_in_one_row_are_one_item(self):
        cols = [('품명', '규격', '수량', '단위', '재료비', '', '노무비', '', '경비', '', '합계', ''), ('', '', '', '') + ('단가', '금액') * 4]
        rows = grid(cols + [('터파기', '', 10, 'm3', 100, 1000, 200, 9000, 0, 0, 300, 10000)])
        r = ec.check_estimate([{'sheet': '내역서', 'rows': ec.parse_table(rows, t), 'columns': t['columns'], 'truncated': False, 'title': ''} for t in ec.find_tables(rows)])
        out = []
        f.from_estimate(out, {'estimate_findings': r})
        money = [x for x in out if x['won'] is not None]
        self.assertEqual(len(money), 1)
        self.assertEqual(money[0]['won'], -7000)


    def test_right_total_with_a_wrong_part_changes_nothing(self):
        base = {'sheet': 'ㄱ', 'row': 3, 'name': '터파기', 'spec': ''}
        xs = [{**base, 'kind': '금액 불일치', 'gap': -7000}, {**base, 'kind': '합계 불일치', 'gap': 7000, 'whole': True}]
        out = []
        f.from_estimate(out, {'estimate_findings': xs})
        self.assertEqual([(x['n'], x['won']) for x in out], [(1, None)])
        out = []
        f.from_estimate(out, {'estimate_findings': [{**base, 'file': n, 'kind': '합계 불일치', 'gap': 50, 'whole': True} for n in ('a', 'b')]})
        self.assertEqual(len(out), 2)                                          # 다른 파일의 같은 시트·줄은 다른 건


    def test_a_single_wrong_part_under_a_right_total(self):
        cols = [('품명', '규격', '수량', '단위', '재료비', '', '노무비', '', '경비', '', '합계', ''), ('', '', '', '') + ('단가', '금액') * 4]
        rows = grid(cols + [('관', '', 10, 'm', 10000, 200000, None, None, None, None, 10000, 100000)])
        out = []
        f.from_estimate(out, {'estimate_findings': ec.check_estimate([{'sheet': '내역서', 'rows': ec.parse_table(rows, t), 'columns': t['columns'], 'truncated': False, 'title': ''} for t in ec.find_tables(rows)])})
        self.assertEqual([x['won'] for x in out if x['kind'] == '내역서 금액 계산'], [None])


class QuantityMoneyTests(unittest.TestCase):
    def compare(self, **line):
        it = {'name': '관', 'spec': '', 'unit': 'm', 'qty': 10, 'where': '내역서 5행', **line}
        d = {'name': '관', 'spec': '', 'unit_est': 'm', 'qty_est': 10, 'qty_qty': 12, 'where_est': '내역서 5행'}
        return {'items': ([it], []), 'diff': [d]}

    def test_quantity_difference_has_a_name_even_without_money(self):
        out = []
        cost_sheet.collect(out, [], self.compare(), [])
        self.assertEqual([(x['n'], x['won']) for x in out], [(1, None)])
        self.assertIn('관 10 → 12 m', out[0]['text'])

    def test_total_amount_alone_gives_a_direct_cost(self):
        out = []
        cost_sheet.collect(out, [], self.compare(amount=1000), [])
        self.assertAlmostEqual(out[0]['won'], 200)
        self.assertIsNone(out[0]['total'])


class PictureTests(unittest.TestCase):
    def test_a_picture_is_not_read_as_text(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'x.jpg')
        with open(p, 'wb') as h:
            h.write(b'\xff\xd8' + '글자처럼 보이는 것'.encode() * 50)
        try:
            self.assertEqual(extract_text_from_file(p), '')
            rows = read_scope.collect([{'name': 'x.jpg', 'label': '도면', 'category': 'file_drawing', 'text': '', 'ai': ('', '파일째 전달'), 'by_file': True}], {}, {}, {}, False, None)
            self.assertIn('사진', read_scope.table(rows))
        finally:
            os.remove(p)
            os.rmdir(d)


if __name__ == '__main__':
    unittest.main()
