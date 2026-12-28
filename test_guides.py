"""부처 지침 고르기(guides.py)와 단가 대조(price_check.py), 수집기의 새 부분(crawler.py)을 확인한다. 인터넷을 쓰지 않는다."""
import os
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

import crawler
import guides
import price_check


class GuideTests(unittest.TestCase):
    def names(self, q, **k):
        return [u['name'] for u in guides.build(q, **k)['used']]

    def test_every_topic_has_a_document(self):
        for words, key in guides.TOPICS + [(w, 'safety_' + k) for w, k in guides.SAFETY]:
            self.assertIn(key, guides.index(), words)
        for _words, name in guides.LAW_TOPICS:
            self.assertTrue(os.path.exists(guides._law_path(name)), name)
            self.assertIn(name, crawler.EXACT_LAWS)

    def test_question_brings_the_right_guide(self):
        for q, name in (('회전교차로 내접원 지름은?', '회전교차로 설계지침'), ('차로를 막는 공사의 교통관리 신호수', '도로공사장 교통관리지침'),
                        ('저수지 비상대처계획 수립 대상', '저수지·댐 비상대처계획 수립 지침'), ('소하천정비종합계획 수립', '소하천정비종합계획 수립 지침')):
            self.assertIn(name, self.names(q, laws=False), q)

    def test_unrelated_question_brings_nothing(self):
        self.assertEqual(guides.build('농지전용 허가를 받으려면?', laws=False), {'context': '', 'used': []})
        self.assertEqual(guides.build(''), {'context': '', 'used': []})

    def test_sewer_plan_is_not_water_plan(self):
        self.assertEqual(self.names('하수도정비기본계획 변경 승인', laws=False), ['하수도정비기본계획 수립지침'])
        self.assertEqual(self.names('수도정비기본계획 변경 승인', laws=False), ['수도정비기본계획 수립지침'])

    def test_new_bridge_design_does_not_bring_inspection_guide(self):
        self.assertFalse([n for n in self.names('교량 신설 교량 하부공 교량 상부공') if '세부지침' in n])
        self.assertTrue([n for n in self.names('교량 정밀안전점검 상태평가') if '교량편' in n])

    def changed(self, q):
        return {(c['law'], c['article'].split('(')[0]) for u in guides.build(q, laws=False)['used'] for c in u['changed']}

    def test_law_amended_after_guide_is_given_with_it(self):
        q = '저수지 비상대처계획은 어떤 저수지에 세워야 하나요? 근거와 함께 알려 주세요.'
        decree = '저수지ㆍ댐의 안전관리 및 재해예방에 관한 법률 시행령'
        self.assertIn((decree, '제22조의2'), self.changed(q))
        r = guides.build(q, laws=False)
        self.assertIn('관리하는 저수지 중에서 총저수용량이 20만세제곱미터 이상', r['context'])      # 2022년 지침에는 30만으로 적혀 있다
        self.assertIn('현행 법령(법·시행령·시행규칙)이 앞섭니다', r['context'])
        self.assertIn(decree + ' 제22조의2', guides.footer(r['used']))
        self.assertIn(('수도법', '제5조'), self.changed('수도정비기본계획 수립 주기'))       # 법에서는 이름이 '수도정비계획'으로 바뀌었다
        self.assertEqual(self.changed('회전교차로 내접원 지름'), set())
        self.assertNotIn('바뀐 법령 조문', guides.footer(guides.build('회전교차로 내접원 지름', laws=False)['used']))

    ADDENDA = [('20190101', '부칙 <제100호,2019.1.1>\n제2조(경과조치) 제22조의2의 개정규정은 옛 것이다.'),
               ('20250304', '부칙 <제200호,2025.3.4>\n\n제1조(시행일) 이 영은 공포한 날부터 시행한다.\n\n제2조(경과조치) 제22조의2제1항의 개정규정에도 불구하고 2028년 12월 31일까지 수립해야 한다.\n'
                '제3조(적용례) 제22조의 개정규정은 새로 짓는 것부터 적용한다.\n제4조(특례) 「하천법」 제22조의2와 도로법 제22조의2, 농지법 시행령 제22조의2에 따른 것은 그대로 둔다.\n제5조(다른 법령의 개정) 다른 영 일부를 다음과 같이 개정한다. 제3조 중 "제22조의2"를 "제23조"로 한다.'),
               ('20250401', '부칙(다른 법 시행령) <제300호,2025.4.1>\n제2조(경과조치) 제22조의2에 따른 것은 종전대로 한다.')]

    def test_only_addenda_about_the_changed_article(self):
        got = guides.addenda_for(self.ADDENDA, '제22조의2(대상)', (2022, 12))
        self.assertEqual([n for n, _ in got], ['부칙(제200호, 2025-03-04) 제2조'])
        self.assertIn('2028년 12월 31일까지', got[0][1])
        self.assertEqual([n for n, _ in guides.addenda_for(self.ADDENDA, '제22조(대상)', (2022, 12))], ['부칙(제200호, 2025-03-04) 제3조'])

    def test_deadline_reaches_the_ai_and_the_footer(self):
        with mock.patch('citation_check._load_law', side_effect=lambda n: {'buchik': self.ADDENDA} if n.endswith('시행령') else None):
            g = guides.build('저수지 비상대처계획 수립 대상', laws=False, live=True)
        self.assertIn('2028년 12월 31일까지', g['context'])
        foot = guides.footer(g['used'])
        self.assertIn('2028년 12월 31일까지', foot)
        self.assertIn('받지 못해 확인하지 못했습니다', foot)                 # 못 받은 법령은 밝힌다

    def test_law_site_failure_does_not_stop_the_answer(self):
        with mock.patch('citation_check._load_law', side_effect=RuntimeError):
            g = guides.build('저수지 비상대처계획 수립 대상', laws=False, live=True)
        self.assertTrue(g['context'])
        self.assertIn('받지 못해 확인하지 못했습니다', guides.footer(g['used']))

    def test_only_paragraphs_changed_after_the_guide(self):
        a = '제3조(대상)\n  ① 옛 내용 <개정 2020.1.2>\n    1. 가\n  ② 새 내용 <신설 2019.3.4, 2023.5.6>\n    1. 나'
        text, day = guides._new_parts(a, (2022, 12))
        self.assertEqual(day, (2023, 5, 6))
        self.assertIn('1. 나', text)
        self.assertNotIn('옛 내용', text)
        self.assertIsNone(guides._new_parts(a, (2023, 6)))
        self.assertIsNotNone(guides._new_parts(a, (2023, 5)))                 # 같은 달이면 알린다
        self.assertEqual([guides._written('x', e) for e in ('2022년 12월', '2023년', '')], [(2022, 12), (2023, 1), None])

    def test_base_laws_exist(self):
        for names in guides.BASE_LAWS.values():
            for name in names:
                self.assertTrue(os.path.exists(guides._law_path(name)), name)

    def test_size_limit(self):
        r = guides.build('소하천 급경사지 가드레일 보도블록 회전교차로 측구 굴착 노면표시 홍수량 ' * 5)
        self.assertLessEqual(len(r['used']), guides.MAX_DOCS)
        self.assertLess(len(r['context']), guides.MAX_DOCS * (guides.DOC_CHARS + 300 + guides.CHANGED_MAX * (guides.CHANGED_CHARS + 120)) + 1200)
        self.assertIn('기억으로 쓰지 말고', r['context'])

    def test_broken_file_does_not_stop_review(self):
        guides.index.cache_clear()
        try:
            with mock.patch.object(guides, 'PATH', '/없는/파일.zip'):
                self.assertEqual(guides.build('회전교차로', laws=False)['used'], [])
        finally:
            guides.index.cache_clear()

    def test_footer_shows_edition_and_page(self):
        t = guides.footer(guides.build('회전교차로 내접원 지름', laws=False)['used'])
        self.assertIn('2022년 8월', t)
        self.assertIn('PDF ', t)
        self.assertEqual(guides.footer([]), '')
        self.assertIn('스캔본', guides.footer(guides.build('수도정비기본계획 급수구역', laws=False)['used']))


WAGE = '표지\n공 표 일 \n번 호         직 종 명 \n2026.9.1 \n2026.1.1 \n' + ''.join(f'{1000 + i} \n직종{i} \n{100000 + i:,} \n{90000 + i:,} \n' for i in range(1, 60)) \
    + '- 9 -\n번 호   직 종 명 \n2026.9.1 \n2026.1.1 \n' + ''.join(f'*{1000 + i} \n직 종{i} \n{100000 + i:,} \n- \n' for i in range(60, 120)) + '주)「*」표시\n1001 \n작업반장 \n설명 \n'


class PriceTests(unittest.TestCase):
    def setUp(self):
        dates, rows = price_check.parse_wages(WAGE)
        rows['보통인부'] = [172698, 172068]
        rows['기계운전사'] = [None, 150000]
        self.book = {'title': '2026년 하반기', 'dates': dates, 'rows': rows}

    def run_rows(self, rows, sheet='일위대가'):
        import estimate_check
        with mock.patch.object(estimate_check, 'iter_grid', lambda p: [(sheet, [(i + 1, dict(enumerate(r))) for i, r in enumerate(rows)], False)]), mock.patch.object(price_check, 'wages', lambda: self.book):
            return price_check.analyze([{'path': 'a.xlsx', 'name': 'a.xlsx'}])['markdown']

    def test_wage_table_over_two_pages(self):
        dates, rows = price_check.parse_wages(WAGE)
        self.assertEqual((dates, len(rows)), (['2026.9.1', '2026.1.1'], 119))
        self.assertEqual((rows['직종1'], rows['직종119']), ([100001, 90001], [100119, None]))

    def test_changed_report_is_an_error_not_wrong_numbers(self):
        for bad in ('아무 글', WAGE.replace('100,030', '십만')):
            with self.assertRaises(price_check.PriceError):
                price_check.parse_wages(bad)

    def test_current_old_and_odd(self):
        t = self.run_rows([['보통인부', '일반공사 직종', 0.2, '인', 172698, 34539.6]])
        self.assertIn('1개가 지금 단가와 같습니다', t)
        self.assertNotIn('🟡', t)
        self.assertNotIn('🟡', self.run_rows([['보통인부', '인', 172699]]))
        self.assertIn('2026.1.1 공표 단가', self.run_rows([['보통인부', '인', 0.2, 172068]]))
        self.assertIn('할증', self.run_rows([['보통인부', '인', 0.2, 215872]]))
        self.assertIn('조사되지 않은', self.run_rows([['기계운전사', '인', 0.2, 175703]]))

    def test_amount_is_not_taken_for_unit_price(self):
        self.assertNotIn('지금 단가와 같습니다', self.run_rows([['보통인부', '인', 2, 86349, 172698]]).replace('0개가 지금 단가와 같습니다', ''))
        self.assertIn('1개가 지금 단가와 같습니다', self.run_rows([['보통인부', '인', 1, 172698, 172698]]))
        self.assertIn('1개가 지금 단가와 같습니다', self.run_rows([['보통인부', '인', 2, 172698, 345396]]))
        self.assertIn('0개가 공고 단가와', self.run_rows([['AA310.02010', 'm2', 2, 8290.5, 16581]]))

    def test_engineer_wages(self):
        row = lambda n, g, a, b: f'<tr><td>{n}</td><td><span title="x">{g} </span></td><td> {a} </td><td>{b}</td><td>1 %</td></tr>'
        date, rows = price_check.parse_engineers('적용일자 : <b>2026-01-01</b><table>' + row(1, '기술사(건설)', '467,217', '452,718') + row(7, '중급숙련기술자(건설..', '250,087', '240,710') + '</table>')
        self.assertEqual((date, rows), ('2026-01-01', [('기술사', 467217, 452718), ('중급숙련기술자', 250087, 240710)]))
        book = {'date': date, 'rows': {'특급기술자': [(373353, 358273), (362012, 347410)]}}
        with mock.patch.object(price_check, 'engineers', lambda: book):
            self.assertIn('1개가 지금 단가와', self.run_rows([['특급기술자', '인', 0.5, 362012, 181006]]))
            self.assertIn('바로 전 공표', self.run_rows([['특급기술자(건설)', '인', 0.5, 358273]]))
            self.assertIn('다른 단가표', self.run_rows([['특급기술자', '인', 0.5, 330000]]))
        with mock.patch.object(price_check, 'engineers', side_effect=price_check.PriceError('접속 실패')):
            self.assertIn('견주지 못했습니다', self.run_rows([['특급기술자', '인', 0.5, 330000]]))
            self.assertEqual(self.run_rows([['보통인부', '인', 3]]), '')      # 기술자 줄이 없으면 접속하지 않는다

    def test_report_is_downloaded_once_for_parallel_reviews(self):
        from concurrent.futures import ThreadPoolExecutor
        import doc_extract
        calls = []
        def get(url):
            calls.append(url)
            time.sleep(0.05)
            return b''
        with mock.patch.dict(price_check._cache, clear=True), mock.patch.object(price_check, '_get', get), mock.patch.object(price_check, '_latest', lambda p: ('t', 'n')), mock.patch.object(doc_extract, 'hwp_text', lambda p: WAGE):
            with ThreadPoolExecutor(4) as ex:
                self.assertEqual(len({id(x) for x in ex.map(lambda _: price_check.wages(), range(4))}), 1)
        self.assertEqual(len(calls), 2)

    def test_rows_that_are_not_prices(self):
        self.assertEqual(self.run_rows([['보통인부', 3], ['보통인부', '인', 0.35], ['보통인부의 작업', '인', 172068]]), '')

    def test_market_price_code(self):
        codes, edition = price_check.market()
        self.assertGreater(len(codes), 1700)
        self.assertEqual([x[1:] for x in codes['AA310.02010']], [('m2', 16581), ('m2', 15148)])      # 토목과 건축의 단가가 다르다
        name, _unit, price = codes['AA310.02010'][1]
        self.assertIn('1개가 공고 단가와 같습니다', self.run_rows([['AA310.02010', name, 'm2', 16581]]))
        self.assertIn('1개가 공고 단가와 같습니다', self.run_rows([['AA310.02010', name, 'm2', 10, price, price * 10]]))
        self.assertIn('16,581 또는 15,148 | 🟡', self.run_rows([['AA310.02010', name, 'm2', 10, 15000]]))

    def test_site_failure_is_told(self):
        with mock.patch.object(price_check, 'wages', side_effect=price_check.PriceError('접속하지 못했습니다')):
            import estimate_check
            with mock.patch.object(estimate_check, 'iter_grid', lambda p: []):
                self.assertIn('노임단가는 견주지 못했습니다', price_check.analyze([{'path': 'a.xlsx'}])['markdown'])

    def test_outdated_edition(self):
        at = lambda d: time.strptime(d, '%Y-%m-%d')
        self.assertEqual(price_check._outdated('2026년 하반기(공고)', at('2026-12-31')), '')
        self.assertIn('2026년 하반기', price_check._outdated('2026년 하반기(공고)', at('2027-01-02')))

    def test_newest_report_is_chosen(self):
        u = '0' * 8 + '-0000-0000-0000-' + '0' * 11
        page = ''.join(f"""<a href="#" onclick="fnFileView('attach', '{u}{i}.hwp')" class="down">{t} 적용 건설업 임금실태조사 보고서.hwp</a>""" for i, t in enumerate(('2026년 상반기', '2026년 하반기', '2025년 하반기')))
        self.assertEqual(price_check._latest(page), ('2026년 하반기', u + '1.hwp'))


class CrawlerTests(unittest.TestCase):
    def test_items_stay_under_their_paragraph(self):
        x = ET.fromstring('<법령><조문단위><조문내용>제1조(가)</조문내용><항><항내용>① 하나</항내용><호><호내용>1. 호</호내용><목><목내용>가. 목</목내용></목></호></항><항><항내용>② 둘</항내용></항></조문단위></법령>')
        self.assertEqual([l.strip() for l in crawler.article_lines(x) if l], ['제1조(가)', '① 하나', '1. 호', '가. 목', '② 둘'])

    def test_no_similar_name_for_new_laws(self):
        listing = ET.fromstring('<r><law><법령명한글>하수도법 시행령 특례</법령명한글><법령일련번호>1</법령일련번호></law><admrul><행정규칙명>하수도법 시행령 고시</행정규칙명><행정규칙일련번호>2</행정규칙일련번호></admrul></r>')
        with tempfile.TemporaryDirectory() as d, mock.patch.object(crawler, 'OUTPUT_DIR', d), mock.patch.object(crawler, 'fetch_law_xml', lambda u: listing):
            self.assertFalse(crawler.process_law('하수도법 시행령'))
            self.assertEqual(os.listdir(d), [])

    def test_empty_answer_does_not_replace_file(self):
        listing = ET.fromstring('<r><law><법령명한글>하수도법 시행령</법령명한글><법령일련번호>1</법령일련번호></law></r>')
        with tempfile.TemporaryDirectory() as d, mock.patch.object(crawler, 'OUTPUT_DIR', d), mock.patch.object(crawler, 'fetch_law_xml', lambda u: listing if 'lawSearch' in u else ET.fromstring('<법령/>')):
            self.assertFalse(crawler.process_law('하수도법 시행령'))
            self.assertEqual(os.listdir(d), [])

    def test_every_law_is_reached_within_two_days(self):
        laws = list('가나다라마')
        self.assertEqual(sorted(crawler.todays_order(laws, 1)), sorted(laws))
        self.assertTrue(set(crawler.todays_order(laws, 0)[:3]) | set(crawler.todays_order(laws, 1)[:3]) == set(laws))
        self.assertEqual(len(crawler.TARGET_LAWS), len(set(crawler.TARGET_LAWS)))


if __name__ == '__main__':
    unittest.main()
