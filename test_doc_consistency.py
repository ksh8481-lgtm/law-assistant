"""서류끼리 값이 다른 곳 찾기(doc_consistency.py) 시험. `python test_doc_consistency.py`. 네트워크·키 불필요(Gemini 는 가짜). 값은 모두 지어낸 것이다."""
import json
import os
import re
import struct
import tempfile
import unittest
import zlib

import doc_consistency as dc
import doc_extract
import gemini_client as gc
from test_design_review import FlowBase


class Resp:
    def __init__(self, d):
        self.text = d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)


def fact(t, i, v, u, p, q, c=''):
    return dict(t=t, i=i, c=c, v=v, u=u, p=p, q=q)


class FakeAI:
    """지시문 종류별로 정해 둔 답을 준다. facts: {파일 이름: [fact]}, groups(이름표 줄들) -> 번호 묶음, verdict(묶음 글) -> 판단."""

    def __init__(self, facts, groups=None, verdict=None, fail=None):
        self.facts, self.groups, self.verdict, self.fail, self.prompts = facts, groups, verdict, fail, []

    def __call__(self, prompt, **k):
        self.prompts.append(prompt)
        kind = 'read' if '[서류 이름]' in prompt else 'group' if '이름표다' in prompt else 'judge'
        if self.fail and self.fail[0] == kind:
            raise self.fail[1]
        if kind == 'read':
            name = re.search(r'\[서류 이름\] (.*)', prompt).group(1)
            pages = {int(n) for n in re.findall(r'<<<쪽 (\d+)>>>', prompt.split('[글]')[1])}
            return Resp({'facts': [f for f in self.facts.get(name, []) if f['p'] in pages or f['p'] > 90]})
        if kind == 'group':
            lines = [l.split(' | ') for l in prompt.split('\n') if re.match(r'\d+ \| ', l)]
            return Resp({'groups': self.groups(lines) if self.groups else []})
        n = len(re.findall(r'^## 묶음 ', prompt, re.M))
        return Resp(self.verdict(prompt) if self.verdict else {'r': [{'n': i, 'k': 'diff', 'm': ['가', '나']} for i in range(1, n + 1)]})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gen, self.sleep = gc.generate, dc.time.sleep
        dc.time.sleep = lambda s: None

    def tearDown(self):
        gc.generate, dc.time.sleep = self.gen, self.sleep
        self.tmp.cleanup()

    def doc(self, name, *lines):
        p = os.path.join(self.tmp.name, name)
        with open(p, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n' + '채움 글입니다. ' * 40)
        return {'path': p, 'name': name}

    def run_two(self, a, b, qa, qb, **k):
        """대상은 같고 이름이 다른 값 둘을 두 서류에 적는다. a, b = (값, 단위)."""
        docs = [self.doc('보고서.txt', qa), self.doc('시방서.txt', qb)]
        ai = FakeAI({'보고서.txt': [fact('시험둑', '총 연장', *a, 1, qa)], '시방서.txt': [fact('시험둑 전체', '연장', *b, 1, qb)]},
                    groups=lambda ls: [[1, 2]] if len(ls) > 1 else [], **k)
        gc.generate = ai
        return dc.analyze(docs), ai


class NumberTests(unittest.TestCase):
    def eq(self, a, b):
        return dc.same(dc.number(*a), dc.number(*b))

    def test_units_rounding_and_datum(self):
        self.assertTrue(self.eq(('320', 'm'), ('0.32', 'km')))
        self.assertTrue(self.eq(('4,820', '백만원'), ('48.2', '억원')))
        self.assertTrue(self.eq(('137.25', '억원'), ('13,725,234,000', '원')))
        self.assertTrue(self.eq(('EL.(+)3.10', 'm'), ('3.1', 'm')))
        self.assertTrue(self.eq(('24MPa', ''), ('24', 'MPa')))
        self.assertFalse(self.eq(('320', 'm'), ('302', 'm')))
        self.assertFalse(self.eq(('EL.(-)3.10', 'm'), ('EL.(+)3.10', 'm')))
        self.assertFalse(self.eq(('0.60', ''), ('0.65', '')))
        self.assertFalse(self.eq(('1:2.0', ''), ('1:1.5', '')))
        self.assertFalse(self.eq(('5', 'm'), ('5', 'ton')))


class AnalyzeTests(Base):
    def test_difference_between_documents_is_reported_with_places(self):
        r, ai = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다')
        self.assertEqual(len(r['diff']), 1)
        self.assertIn('**320 m** — 보고서.txt', r['markdown'])
        self.assertIn('**302 m** — 시방서.txt', r['markdown'])
        grouping = next(p for p in ai.prompts if '이름표다' in p)
        self.assertNotIn('320', grouping)                                     # 묶을 때는 값을 보여 주지 않는다

    def test_same_value_in_other_units_is_not_reported(self):
        r, ai = self.run_two(('320', 'm'), ('0.32', 'km'), '총 연장은 320m 이다', '연장은 0.32km 로 한다')
        self.assertEqual((r['diff'], r['unsure']), ([], []))
        self.assertFalse(any('묶음 1' in p for p in ai.prompts))

    def test_values_not_in_the_text_are_dropped(self):
        for v, q in (('999', '총 연장은 999m 이다'), ('20', '총 연장은 320m 이다'), ('302', '총 연장은 320m 이다')):
            r, _ = self.run_two((v, 'm'), ('302', 'm'), '총 연장은 320m 이다' if v != '999' else '총 연장은 320m', '연장은 302m 로 한다')
            docs = [self.doc('보고서.txt', '총 연장은 320m 이다')]
            gc.generate = FakeAI({'보고서.txt': [fact('시험둑', '총 연장', v, 'm', 1, q)]})
            self.assertEqual(dc.analyze(docs)['facts'], 0, (v, q))

    def test_wrong_page_number_is_corrected(self):
        sec = lambda n, t: {'file': 'a', 'no': n, 'loc': f'{n}쪽', 'text': t}
        got, bad = dc.verify([fact('둑', '폭', '5.0', 'm', 99, '폭은 5.0m')], [sec(1, '없음'), sec(2, '둑 폭은\n5.0m 이다')])
        self.assertEqual((got[0]['sec']['no'], bad), (2, 0))

    def test_unit_is_taken_from_the_text(self):
        sec = [{'file': 'a', 'no': 1, 'loc': '1쪽', 'text': '연장은 5m 이다. 두께 30 (단위: mm) 강도 24MPa로'}]
        got, _ = dc.verify([fact('길', '연장', '5', 'km', 1, '연장은 5m'), fact('길', '두께', '30', 'mm', 1, '두께 30'), fact('길', '두께', '30', 'ton', 1, '두께 30'),
                            fact('길', '강도', '24', '', 1, '강도 24MPa로')], sec)
        self.assertEqual([f['u'] for f in got], ['m', 'mm', '', 'mpa'])

    def test_neighbouring_table_cells_are_not_joined(self):
        sec = dict(file='a', no=1, loc='1쪽', text='옹벽 3.5m\n150.0m\n24MPa\n활동 1.62\n1.5\n체적 12.0 m 3 이다\n면적 7.5m2 이다\n총액 1,250 천원\n관 11.5')
        def one(v, u, q):
            ok, bad = dc.verify([fact('옹벽', '값', v, u, 1, q)], [sec])
            return ok[0]['num'][:2] if ok else None
        self.assertEqual(one('150.0', 'm', '옹벽 3.5m 150.0m 24MPa'), ('길이', 150.0))
        self.assertEqual(one('1.62', '', '활동 1.62 1.5')[1], 1.62)
        self.assertEqual(one('1.5', '', '활동 1.62 1.5')[1], 1.5)
        self.assertEqual(one('12.0', 'm3', '체적 12.0 m 3 이다'), ('부피', 12.0))
        self.assertEqual(one('7.5', 'm', '면적 7.5m2 이다'), ('면적', 7.5))                 # AI 가 단위를 잘못 적으면 원문을 믿는다
        self.assertEqual(one('1,250', '천원', '총액 1,250 천원'), ('돈', 1250000.0))
        self.assertIsNone(one('1.5', '', '관 11.5'))
        self.assertIsNone(one('621', '', '활동 1.62 1.5'))

    def test_a_huge_page_is_split(self):
        ch = dc.chunks([{'file': 'a', 'no': 3, 'loc': '3쪽', 'text': '가' * 30000}])
        self.assertEqual([len(c[0]['text']) for c in ch], [14000, 14000, 2000])

    def test_a_hanging_call_does_not_block_forever(self):
        import threading
        ev, old = threading.Event(), (dc.MAX_SECONDS, dc.GRACE)
        dc.MAX_SECONDS, dc.GRACE = 0.2, 0
        gc.generate = lambda *a, **k: ev.wait(20)
        try:
            r = dc.analyze([self.doc('보고서.txt', '총 연장은 320m 이다')])
        finally:
            dc.MAX_SECONDS, dc.GRACE = old
            ev.set()
        self.assertIn('읽지 못한 부분이 있습니다', r['markdown'])

    def test_malformed_answers_do_not_crash(self):
        sec = {'file': 'a', 'no': 1, 'loc': '1쪽', 'text': '폭은 5.0m'}
        self.assertEqual(dc.verify(None, [sec]), ([], 0))
        self.assertEqual(dc.verify([None, 3, {}, {'p': 'x', 'q': 1, 'v': 2}], [sec])[0], [])

    def test_dropped_and_unsure_items_stay_visible(self):
        r, _ = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다', verdict=lambda p: {'r': [{'n': 1, 'k': 'ok'}]})
        self.assertEqual(r['diff'], [])
        self.assertRegex(r['markdown'], r'AI 가 판단해 뺀 것 1건: 시험둑')
        r, _ = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다', verdict=lambda p: '이상한 답')
        self.assertEqual((r['diff'], len(r['unsure'])), ([], 1))

    def test_same_name_in_two_documents_is_never_dropped_silently(self):
        f = lambda file, c, v, t='시험교': dict(fact(t, '연장', v, 'm', 1, v, c), sec={'file': file, 'no': 1, 'loc': '1쪽', 'text': ''}, num=dc.number(v, 'm'))
        self.assertIsNotNone(dc.suspicious([[f('가', '현황', '60')], [f('나', '검토 조건', '65')]]))
        self.assertIsNone(dc.suspicious([[f('가', '현황', '60')], [f('나', '계획', '65')]]))
        self.assertIsNone(dc.suspicious([[f('가', '', '60')], [f('가', '', '65')]]))
        self.assertIsNone(dc.suspicious([[f('가', '', '60')], [f('나', '', '65', '다른교')]]))

    def test_split_opinions_are_shown_as_unsure(self):
        said = []

        def verdict(p):
            said.append(1)
            return {'r': [{'n': 1, 'k': 'ok' if len(said) == 1 else 'diff'}]}
        r, _ = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다', verdict=verdict)
        self.assertEqual((r['diff'], len(r['unsure']), len(said)), ([], 1, 2))

    def test_ai_failure_says_what_was_not_read(self):
        err = gc.as_gemini_error(RuntimeError('402 prepayment credits are depleted'))
        r, ai = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다', fail=('read', err))
        self.assertIn('읽지 못한 부분이 있습니다', r['markdown'])
        self.assertIn('크레딧', r['markdown'])
        self.assertLessEqual(len(ai.prompts), 2)
        r, _ = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다', fail=('group', ValueError('x')))
        self.assertIn('묶는 일이', r['markdown'])

    def test_limits_are_announced(self):
        old, dc.MAX_CHUNKS = dc.MAX_CHUNKS, 1
        try:
            r, _ = self.run_two(('320', 'm'), ('302', 'm'), '총 연장은 320m 이다', '연장은 302m 로 한다')
        finally:
            dc.MAX_CHUNKS = old
        self.assertIn('읽지 못한 부분이 있습니다', r['markdown'])
        self.assertIn('"시방서.txt"', r['markdown'])

    def test_every_page_is_sent_once_and_blank_pages_are_announced(self):
        import pymupdf
        p = os.path.join(self.tmp.name, 'r.pdf')
        with pymupdf.open() as d:
            for i in range(30):
                page = d.new_page()
                if i != 4:
                    for k in range(30):
                        page.insert_text((40, 40 + 20 * k), f'PAGE{i + 1:02d} ' + 'filler ' * 9)
            d.save(p)
        gc.generate = ai = FakeAI({})
        r = dc.analyze([{'path': p, 'name': 'r.pdf'}])
        sent = [int(n) for q in ai.prompts for n in re.findall(r'<<<쪽 (\d+)>>>\nPAGE', q)]
        self.assertEqual(sorted(sent), [i for i in range(1, 31) if i != 5])
        self.assertGreater(len(ai.prompts), 1)
        self.assertIn('30쪽 중 1쪽은 글자가 없어(그림·스캔) 읽지 못했습니다: 5쪽', r['markdown'])

    def test_nothing_to_compare_makes_no_call(self):
        gc.generate = ai = FakeAI({})
        p = os.path.join(self.tmp.name, 's.txt')
        open(p, 'w').close()
        self.assertEqual(dc.analyze([])['markdown'], '')
        self.assertIn('읽을 수 있는 글을 찾지 못해', dc.analyze([{'path': p, 'name': 's.txt'}])['markdown'])
        self.assertEqual(ai.prompts, [])


class PictureTests(Base):
    """그림으로 된 쪽. 그림을 읽는 AI 는 가짜(ask_image)."""

    def scan(self, name, blank=False):
        import pymupdf
        p = os.path.join(self.tmp.name, name)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 500), False)
        pix.clear_with(200)
        with pymupdf.open() as d:
            page = d.new_page()
            page.insert_image(page.rect, pixmap=pix)
            if blank:
                d.new_page()
            d.save(p)
        return {'path': p, 'name': name}

    ITEMS = ['가상천 도로 계획', ['구분', '연장', '폭'], ['시험도로', '275.0m', '6.0m']]

    def run_scan(self, ask, store=None, **k):
        a = self.doc('a.txt', '시험도로 연장은 240.0m 이다')
        gc.generate = self.ai = FakeAI({'a.txt': [fact('시험도로', '연장', '240.0', 'm', 1, '연장은 240.0m')], 's.pdf': [fact('시험도로', '연장', '275.0', 'm', 1, '시험도로 275.0m')]})
        return dc.analyze([a, self.scan('s.pdf', **k)], ask_image=ask, store=store)['markdown']

    def test_value_in_a_picture_is_compared_and_reused(self):
        import image_tables
        calls, store = [], {}

        def ask(png, second=False):
            calls.append(second)
            return self.ITEMS
        md = self.run_scan(ask, store, blank=True)
        self.assertIn('서로 다르게 적힌 값 1건', md)
        self.assertIn('s.pdf 1쪽(그림)', md)
        self.assertIn('원본 그림과 맞춰', md)
        self.assertIn('2쪽 중 1쪽은 글자가 없어(그림·스캔) 읽지 못했습니다: 2쪽', md)          # 정말 빈 쪽만 남는다
        self.assertEqual(calls, [False, True])
        got = image_tables.read([('s.pdf', '1쪽(그림)', None)], 0, ask, store=store)                 # 뒤의 기준값 대조는 AI 를 다시 부르지 않는다
        self.assertEqual((got[0], got[1], len(calls)), ([], 0, 2))                                   # 안전율 같은 말이 없으니 쓰지 않는다

    def test_numbers_that_differ_between_two_readings_are_dropped(self):
        md = self.run_scan(lambda png, second=False: json.loads(json.dumps(self.ITEMS).replace('275.0', '215.0')) if second else self.ITEMS)
        self.assertIn('서로 다르게 적힌 값을 찾지 못했습니다', md)
        self.assertNotIn('275.0', [q for q in self.ai.prompts if '이름] s.pdf' in q][0])

    def test_failure_is_told_and_the_rest_goes_on(self):
        def ask(png, second=False):
            raise RuntimeError('x')
        md = self.run_scan(ask)
        self.assertIn('그림으로 된 1곳은 읽지 못했습니다', md)
        self.assertIn('1쪽 중 1쪽은 글자가 없어', md)

    def test_picture_without_values_is_not_called_unread(self):
        md = self.run_scan(lambda png, second=False: ['현장 사진'])
        self.assertNotIn('읽지 못했습니다', md)


class HwpTests(unittest.TestCase):
    def test_paragraph_text_skips_control_characters(self):
        q = '가나'.encode('utf-16-le') + struct.pack('<H', 11) + b'\xff' * 14 + '다 1.5m'.encode('utf-16-le') + struct.pack('<H', 13)
        self.assertEqual(doc_extract._hwp_paragraph(q), '가나 다 1.5m ')

    def test_records_are_read_from_compressed_sections(self):
        import olefile
        rec = lambda tag, b: struct.pack('<I', tag | len(b) << 20) + b if len(b) < 4095 else struct.pack('<II', tag | 4095 << 20, len(b)) + b
        body = rec(66, b'\0' * 22) + rec(67, '첫 문단'.encode('utf-16-le')) + rec(67, ('긴' * 3000).encode('utf-16-le')) + b'\1'
        z = zlib.compressobj(9, zlib.DEFLATED, -15)
        packed = z.compress(body) + z.flush()
        import io

        class Ole:
            flags = 1

            def __init__(self, path): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def listdir(self): return [['FileHeader'], ['BodyText', 'Section0']]
            def openstream(self, s): return io.BytesIO(b'\0' * 36 + struct.pack('<I', Ole.flags) if s == 'FileHeader' else packed)
        old, olefile.OleFileIO = olefile.OleFileIO, Ole
        try:
            self.assertEqual(doc_extract.hwp_text('x.hwp'), '첫 문단\n' + '긴' * 3000)
            Ole.flags = 3
            self.assertEqual(doc_extract.extract_text_from_file('x.hwp'), '')         # 암호가 걸린 파일은 깨진 글자를 만들지 않는다
        finally:
            olefile.OleFileIO = old

    def test_broken_hwp_gives_no_garbage(self):
        with tempfile.NamedTemporaryFile(suffix='.hwp') as f:
            f.write(b'\xd0\xcf\x11\xe0' + os.urandom(3000))
            f.flush()
            self.assertEqual(doc_extract.extract_text_from_file(f.name), '')


class FlowTests(FlowBase):
    def test_section_is_attached_and_given_to_the_final_review(self):
        old = gc.generate
        p = os.path.join(self.dir, 'r.txt')
        with open(p, 'w', encoding='utf-8') as f:
            f.write('시험둑 폭은 5.0m 이다\n시험둑 폭은 6.0m 이다\n' + '채움 글입니다. ' * 40)
        gc.generate = FakeAI({'보고서.txt': [fact('시험둑', '폭', '5.0', 'm', 1, '폭은 5.0m'), fact('시험둑', '폭', '6.0', 'm', 1, '폭은 6.0m')]})
        try:
            d = self.run_review([('file_report', p, '보고서.txt')])
        finally:
            gc.generate = old
        self.assertIn('## 📖 서류끼리 다르게 적힌 값', d['result'])
        self.assertIn('서로 다르게 적힌 값 1건', d['result'])
        self.assertIn('서로 다르게 적힌 값 1건', self.prompts[-1])
        self.assertTrue(any('처음부터 끝까지' in s for s in self.stages))
        self.assertFalse([x for x in self.temp_paths if os.path.exists(x)])


    def test_files_with_the_same_name_are_told_apart(self):
        import app as appmod
        seen, orig = [], appmod.doc_consistency.analyze
        appmod.doc_consistency.analyze = lambda docs, *a, **k: seen.extend(d['name'] for d in docs) or {'markdown': ''}
        try:
            ps = [os.path.join(self.dir, n) for n in ('x1.txt', 'x2.txt')]
            for p in ps:
                with open(p, 'w', encoding='utf-8') as f:
                    f.write('시험')
            self.run_review([('file_report', p, '계산서.txt') for p in ps])
        finally:
            appmod.doc_consistency.analyze = orig
        self.assertEqual(seen, ['계산서.txt', '계산서 (2번째).txt'])


class ShortTextTests(unittest.TestCase):
    def test_two_short_documents_are_explained_and_one_is_silent(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            docs = []
            for n in ('a.txt', 'b.txt'):
                with open(os.path.join(d, n), 'w', encoding='utf-8') as f:
                    f.write('가상천 옹벽 총연장은 240m 로 계획하였다.')
                docs.append({'path': os.path.join(d, n), 'name': n})
            self.assertIn('너무 짧아', dc.analyze(docs)['markdown'])
            self.assertEqual(dc.analyze(docs[:1])['markdown'], '')


if __name__ == '__main__':
    unittest.main()
