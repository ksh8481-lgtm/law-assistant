"""제비율 대조 시험. 표와 비율은 모두 시험용 가짜 숫자다(접속·키 불필요)."""
import os
import tempfile
import unittest
from unittest import mock

import requests

import overhead_rates as o
from test_estimate_check import make_xlsx


def grid(cells):
    """{(행, 열): 값} -> make_xlsx 가 받는 줄 목록"""
    rows, cols = max(r for r, _ in cells), max(c for _, c in cells)
    return [[cells.get((r, c)) for c in range(1, cols + 1)] for r in range(1, rows + 1)]


def official(notice='2099-1'):
    c = {(1, 1): '※ 적용시기 : 2020. 01. 02. 입찰공고분부터',
         (2, 3): '[간접노무비]', (2, 4): '[기타경비]', (2, 6): '[일반관리비]', (2, 7): '[이윤]', (2, 9): '[산업안전보건관리비]',
         (3, 1): '공사규모', (3, 2): '공사기간', (3, 5): '공사규모', (4, 3): '토목', (4, 4): '토목', (4, 6): '토목',
         (5, 9): '산업안전보건관리비 대상액', (5, 10): '구분', (5, 11): '요율', (5, 12): '기초액(천원)',
         (6, 1): '10억 미만', (6, 2): '6개월 이하', (6, 3): 11.0, (6, 4): 2.0, (6, 5): '5억 미만', (6, 6): 7.0, (6, 7): 13.0,
         (7, 2): '7~12개월', (7, 3): 12.0, (7, 4): 2.5, (7, 5): '5억 - 30억 미만',
         (8, 1): '10억 - 50억 미만', (8, 2): '6개월 이하', (8, 3): 14.0, (8, 4): 3.0, (8, 5): '30억 이상', (8, 6): 6.0, (8, 7): 10.0,
         (6, 9): '5억 미만', (6, 10): '건축공사', (6, 11): 4.0, (7, 10): '토목공사', (7, 11): 5.0,
         (8, 9): '5억 ~ 50억 미만', (8, 10): '토목공사', (8, 11): 3.0, (8, 12): 1000.0,
         (12, 1): '[고용보험료]', (12, 5): '[환경보전비]', (12, 9): f'※ 건설업 산업안전보건관리비 계상 및 사용기준 (고용노동부 고시 제{notice}호)',
         (13, 1): '공사배정규모', (13, 3): '요율', (13, 5): '공사의 종류', (13, 7): '요율',
         (14, 1): '[1등급] 1400억 이상', (14, 3): 1.9, (15, 1): '[2등급] 1400억 미만', (15, 3): 1.2, (14, 5): '도로', (14, 7): 0.7, (15, 5): '하천', (15, 7): 0.6,
         (20, 1): '[산재보험료]', (20, 5): '[연금보험료]', (21, 1): '(노) x 3.21', (21, 5): '(직노) x 4.32',
         (24, 1): '[건강보험료]', (25, 1): '(직노) x 3.111'}
    return grid(c)


HEAD = ['공종명', '규격', '수량', '단위', '합계']


def estimate(**rate):
    r = dict(간노='12', 산재='3.21', 고용='1.2', 환경='0.6', 안전='5', 안전금액=20_000_000)
    r.update(rate)
    return [HEAD, ['가. 직 접 공 사 비', None, None, None, 800_000_000], ['나. 간 접 노 무 비', f'직노x{r["간노"]}%', 1, '식', 5_000_000],
            ['1) 산 재 보 험 료', f'노무비x{r["산재"]}%', 1, '식', 3_000_000], ['2) 고 용 보 험 료', f'노무비x{r["고용"]}%', 1, '식', 2_000_000],
            ['7) 산업안전보건관리비', f'(재+직노)*{r["안전"]}%', 1, '식', r['안전금액']], ['8) 환 경 보 전 비', f'직공비x{r["환경"]}%', 1, '식', 4_000_000]]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        o._cache.clear()
        self.xl = os.path.join(self.tmp.name, 't.xlsx')
        make_xlsx(self.xl, {'표': official(), '관련규정 링크': [['[산재보험료]', '(노) x 99']]})
        self.post, self.calls, self.down = '2604070010', [], False
        p = mock.patch.object(o.requests, 'get', self.get)
        p.start()
        self.addCleanup(p.stop)

    def get(self, url, params=None, **k):
        self.calls.append((url, dict(params or {})))
        if self.down:
            raise requests.ConnectionError('KEYKEY')
        if 'law.go.kr' in url:
            return mock.Mock(text=f'<admrul id="1"><행정규칙명><![CDATA[{o.SAFETY_NOTICE}]]></행정규칙명><발령번호>2099-1</발령번호><현행연혁구분>현행</현행연혁구분></admrul>')
        row = '<tr><td><a href="#none" onclick="goView(\'{}\', \'0001\');">{} </a></td><td>김가짜</td><td>{}</td></tr>'
        if 'list.do' in url:
            body = row.format('9999', '물가변동 질의응답집 (제비율 포함)', '2026-12-01') + row.format('1111', '2025년 간접공사비(제비율) 적용기준', '2025-01-01') + row.format(self.post, '2026년 간접공사비(제비율) 적용기준', '2026-04-07')
        elif 'view.do' in url:
            body = ''.join(f'<a href="/common/fileDown.do?key=77&amp;sn={n}">{k}공사 간접공사비 적용기준</a>' for n, k in ((1, '토목'), (2, '건축')))
        else:
            body = open(self.xl, 'rb').read()
        body = body if isinstance(body, bytes) else body.encode()
        return mock.Mock(status_code=200, iter_content=lambda n: [body])

    def run_it(self, rows=None, domain='civil', **rate):
        p = os.path.join(self.tmp.name, 'e.xlsx')
        make_xlsx(p, {'원가계산서': rows or estimate(**rate)})
        with mock.patch.object(o, '_MIN_ITEMS', 5):
            return o.analyze([{'path': p, 'name': 'e.xlsx'}], domain, 'KEYKEY')['markdown']


class ParseTests(Base):
    def test_layout(self):
        t = o.parse(self.xl)
        self.assertEqual((t['applies'], t['notice']), ('2020. 01. 02. 입찰공고분부터', '2099-1'))
        i = t['items']
        self.assertEqual([x['rate'] for x in i['간접노무비']], [11.0, 12.0, 14.0])
        self.assertEqual(i['간접노무비'][1]['cond'], '10억 미만 · 7~12개월 · 토목')
        self.assertEqual([x['rate'] for x in i['기타경비']], [2.0, 2.5, 3.0])
        self.assertEqual(i['일반관리비'][0]['cond'], '5억 미만 ~ 5억 - 30억 미만 · 토목')     # 합친 칸
        self.assertEqual([x['rate'] for x in i['이윤']], [13.0, 10.0])
        self.assertEqual([(x['rate'], x['cond'], x['base']) for x in i['산업안전보건관리비']], [(4.0, '5억 미만 · 건축공사', 0.0), (5.0, '5억 미만 · 토목공사', 0.0), (3.0, '5억 ~ 50억 미만 · 토목공사', 1_000_000.0)])
        self.assertEqual([(x['rate'], x['cond']) for x in i['환경보전비']], [(0.7, '도로'), (0.6, '하천')])
        self.assertEqual([x['rate'] for x in i['고용보험료']], [1.9, 1.2])
        self.assertEqual((i['산재보험료'][0]['rate'], i['연금보험료'][0]['rate']), (3.21, 4.32))

    def test_range(self):
        for s, want in (('5억 미만', (0, 5e8)), ('10억 - 50억 미만 · x', (1e9, 5e9)), ('1000억 이상', (1e11, float('inf'))), ('5억 미만 ~ 30억 - 50억 미만', (0, 5e9)), ('300억 - 1000억 미만 ~ 1000억 이상', (3e10, float('inf')))):
            self.assertEqual(o._range(s), want, s)


class CompareTests(Base):
    def test_all_match(self):
        md = self.run_it()
        self.assertNotIn('(확인 필요)', md)
        self.assertIn('| 산재보험료 | 3.21% | 같음 |', md)
        self.assertIn('대상액 약 4.00억 원', md)
        self.assertIn('현행 고시 제2099-1호와 같은', md)
        self.assertIn('찾지 못한 항목: 퇴직공제부금비', md)

    def test_differences(self):
        self.assertIn('| 산재보험료 | 3.2% | 표에 없는 비율(확인 필요) | 표의 비율: 3.21% |', self.run_it(산재='3.2'))
        self.assertIn('공사규모 구간이 다름(확인 필요)', self.run_it(간노='14'))                  # 직접공사비 8억인데 10억~50억의 비율

    def test_safety_cost_bracket(self):
        self.assertIn('대상액 구간이 다름(확인 필요)', self.run_it(안전금액=50_000_000))            # 5%면 대상액 10억
        self.assertNotIn('(확인 필요)', self.run_it(안전='3', 안전금액=31_000_000))                 # 10억 x 3% + 100만원
        self.assertIn('공사 종류가 다름(확인 필요)', self.run_it(안전='4', 안전금액=16_000_000))

    def test_wrong_safety_rate_shows_the_rates_of_this_kind_of_work(self):
        self.assertIn('토목공사: 5억 미만 5%, 5억 ~ 50억 미만 3% + 1,000,000원', self.run_it(안전='1.1'))

    def test_second_cost_sheet_is_not_hidden(self):
        p = os.path.join(self.tmp.name, 'two.xlsx')
        make_xlsx(p, {'도급': estimate(), '관급': estimate(안전금액=50_000_000)})
        with mock.patch.object(o, '_MIN_ITEMS', 5):
            md = o.analyze([{'path': p, 'name': 'two.xlsx'}])['markdown']
        self.assertIn('대상액 구간이 다름(확인 필요)', md)
        self.assertEqual(md.count('| 산재보험료 |'), 1)

    def test_unit_price_sheets_are_ignored(self):
        self.assertIn('찾지 못했습니다', self.run_it(rows=[HEAD, ['기타경비', '노무비의 5%', 1, '식', 5000]]))

    def test_rate_missing(self):
        rows = estimate()
        rows[3][1] = None
        self.assertIn('| 산재보험료 | - | 비율이 적혀 있지 않음 |', self.run_it(rows=rows))

    def test_notice_changed(self):
        make_xlsx(self.xl, {'표': official('2098-7')})
        self.assertIn('제2099-1호로 바뀌었는데', self.run_it())


class FetchTests(Base):
    def test_newest_post_and_no_repeat_download(self):
        self.run_it()
        self.assertIn('2604070010', str(self.calls))
        self.assertNotIn('9999', str(self.calls))
        n = sum('fileDown' in u for u, _ in self.calls)
        self.run_it()
        self.assertEqual(sum('fileDown' in u for u, _ in self.calls), n)
        self.assertEqual(sum('list.do' in u for u, _ in self.calls), 2)                          # 최신 글 확인은 매번 한다
        self.post = '2700000000'
        self.run_it()
        self.assertEqual(sum('fileDown' in u for u, _ in self.calls), n + 1)

    def test_offline(self):
        self.down = True
        md = self.run_it()
        self.assertIn('맞춰 보지 못했으니', md)
        self.assertNotIn('KEYKEY', md)

    def test_offline_uses_the_last_table_with_a_warning(self):
        self.run_it()
        self.down = True
        md = self.run_it()
        self.assertIn('전에 받아 둔 표(2026-04-07 게시)', md)
        self.assertIn('| 산재보험료 | 3.21% | 같음 |', md)

    def test_changed_layout_is_reported(self):
        make_xlsx(self.xl, {'표': [['모양이 바뀐 표']]})
        self.assertIn('모양이 바뀌어', self.run_it())

    def test_building_uses_the_building_file(self):
        self.run_it(domain='building')
        self.assertIn({'key': '77', 'sn': '2'}, [p for _, p in self.calls])

    def test_nothing_from_the_estimate_is_sent(self):
        self.run_it()
        self.assertNotIn('800000000', str(self.calls))


if __name__ == '__main__':
    unittest.main()
