"""기준값 대조·옛 기준 찾기 시험. 서류는 모두 지어낸 것이고, 기준값은 앱에 넣어 둔 항만 기준 원문에서 읽는다."""
import os
import tempfile
import unittest
import zipfile

import doc_extract
import kcsc_live
import port_standards
import standard_check as s

NAMES = {'KDS644520': ('방파제', '2024-12'), 'KDS641010': ('설계조건', '2024-12'), 'KCS142010': ('일반콘크리트', '2024')}


def page(rows, loc='1쪽', file='가.pdf'):
    """rows: 줄마다 [(가운데 x, 글자)] 또는 글자 하나"""
    rows = [[(x - 5, x + 5, t) for x, t in r] if isinstance(r, list) else [(0, 10, t) for t in r.split()] for r in rows]
    return dict(file=file, loc=loc, rows=rows, lines=[' '.join(t for _, _, t in r) for r in rows])


HEAD = [(20, '구분'), (100, 'ΣPv'), (180, 'ΣPh'), (260, 'μ'), (340, 'Fs'), (420, '판정')]


def slide(mu, fs):
    return ['방파제 안정', '(1) 활동검토', HEAD, [(20, 'A'), (100, '300.0'), (180, '150.0'), (260, mu), (340, fs), (420, 'O.K')]]


class ColumnTests(unittest.TestCase):
    def test_mu_and_fs(self):
        self.assertEqual(s._columns(page(slide('0.60', '1.31'))), [(0.6, 1.31, '활동', None)])

    def test_allowed_value_is_not_the_result(self):
        p = page(['활동 검토', [(100, 'ΣPv'), (180, 'ΣPh'), (260, 'μ'), (340, '안전율'), (410, '허용'), (430, '안전율'), (500, '판정')],
                  [(100, '88.9'), (180, '21.4'), (260, '0.60'), (340, '2.49'), (430, '1.10'), (500, 'OK')]])
        self.assertEqual(s._columns(p), [(0.6, 2.49, '활동', 1.1)])

    def test_linear_and_circular_sliding_are_other_checks(self):
        for t in ('직선활동 검토', '원호활동 검토', '지지력 검토'):
            p = page(['활동 검토', t, [(100, 'a'), (180, 'b'), (260, 'c'), (340, 'Fs')], [(100, '1.0'), (340, '1.05')]])
            self.assertEqual(s._columns(p)[0][2], '', t)


class PortRowTests(unittest.TestCase):
    def rows(self, pages, other=''):
        rows, missed = s.port_rows(pages, other)
        self.assertEqual(missed, [])
        return rows

    def test_unusually_low_friction_is_not_dropped(self):
        r = [x for x in self.rows([page(['콘크리트와 사석 0.15'])]) if x[0].startswith('마찰계수')]
        self.assertEqual([x[3] for x in r], [s.SEE])

    def test_mat_friction_without_mat(self):
        r = [x for x in self.rows([page(slide('0.75', '1.28'))]) if '마찰계수' in x[0]][0]
        self.assertEqual(r[3], s.SEE)
        self.assertIn('0.6', r[2])
        self.assertIn('KDS 64 10 10 4.9', r[2])
        r = [x for x in self.rows([page(slide('0.75', '1.28'))], '마찰증대용 매트 포설') if '마찰계수' in x[0]][0]
        self.assertEqual(r[3], s.INFO)

    def test_safety_factor_boundary(self):
        for fs, want in (('1.19', s.SEE), ('1.2', s.OK), ('1.31', s.OK)):
            r = [x for x in self.rows([page(slide('0.60', fs))]) if x[0] == '활동 안전율'][0]
            self.assertEqual(r[3], want, fs)

    def test_friction_tables(self):
        wide = page(['구 분 콘크리트와 콘크리트 콘크리트와 사석 사석과 사석', '마찰계수 0.5 0.55 0.8'])
        tall = page(['콘크리트와 사석 0.60 -', '사석과 사석 0.80 -'], '2쪽')
        pairs, _ = s.frictions([wide, tall])
        self.assertEqual(set(pairs['콘크리트와 사석']), {0.55, 0.6})
        self.assertEqual({r[3] for r in self.rows([wide, tall]) if r[0].startswith('마찰계수')}, {s.OK, s.SEE})
        self.assertEqual(s.frictions([page(['콘크리트와 암반 0.7~0.8'])])[0], {})                 # 범위는 값 하나로 보지 않는다

    def test_tide(self):
        p = page(['방파제', '설계고조위 DL(+)3.900 마루높이 산정', '약최고고조위 DL(+)2.500 안정검토'])
        r = [x for x in self.rows([p]) if '조위' in x[0]]
        self.assertEqual((len(r), r[0][3]), (1, s.SEE))
        self.assertIn('+2.5m', r[0][1])
        self.assertFalse([x for x in self.rows([page(['설계고조위 DL(+)3.900 안정검토', '약최고고조위 DL(+)2.500'])]) if '조위' in x[0]])

    def test_block_strength(self):
        get = lambda *lines: [x[3] for x in self.rows([page(list(lines))]) if '소파블록' in x[0]]
        self.assertEqual(get('레미콘 25-30-120 T.T.P 제작', '철근 가공'), [s.INFO])               # 옆 줄의 철근은 근거가 아니다
        self.assertEqual(get('T.T.P 철근가공조립', '레미콘 25-30-120 T.T.P'), [s.SEE])
        self.assertEqual(get('소파블록 35MPa'), [s.OK])
        self.assertEqual(get('T.T.P 010-25-30-120'), [])                                           # 전화번호·관리번호 꼴

    def test_unreadable_standard_is_reported_not_guessed(self):
        o = s._quote
        s._quote = lambda *a: None
        try:
            rows, missed = s.port_rows([page(slide('0.75', '1.0'))])
        finally:
            s._quote = o
        self.assertEqual(rows, [])
        self.assertEqual(set(missed), {'마찰계수', '활동 안전율'})


class WallTests(unittest.TestCase):
    def setUp(self):
        self._o = kcsc_live._document
        kcsc_live._document = lambda code: {'clauses': [('4.4 안정', '활동(sliding) | 1.5 | 1.2 | 전도(overturning) | 2.0 | 1.5')]}

    def tearDown(self):
        kcsc_live._document = self._o

    def test_one_kind_only(self):
        rows, _ = s.wall_rows([page(['역T형 옹벽'] + slide('0.60', '1.31')[1:])])
        self.assertEqual([(r[0], r[3]) for r in rows], [('활동 안전율', s.SEE)])
        self.assertEqual(s.wall_rows([page(['역T형 옹벽 보강토 옹벽'] + slide('0.60', '1.31')[1:])]), ([], []))


class OldTests(unittest.TestCase):
    def test_old_items(self):
        r = s.old_items([page(['자료 : KDS 64 45 20:2017, p.19', 'KDS 64 10 10 : 2024', 'KCS 99 99 10 에 따름', 'KDS 64 10 00',
                               '국토해양부 고시', '콘크리트 표준시방서', 'KCS 14 20 10 (2021)'])], NAMES)
        self.assertEqual(list(r['older']), [('KDS 64 45 20 방파제', '2017', '2024'), ('KCS 14 20 10 일반콘크리트', '2021', '2024')])
        self.assertEqual(list(r['missing']), ['KCS 99 99 10'])
        self.assertEqual((list(r['agency']), list(r['spec'])), (['국토해양부'], ['콘크리트표준시방서']))

    def test_no_catalog_no_number_check(self):
        r = s.old_items([page(['KCS 99 99 10 에 따름'])], None)
        self.assertEqual(r['missing'], {})

    def test_kpcs_number(self):
        self.assertEqual(list(s.old_items([page(['KPCS 64 99 98 참조'])], NAMES)['missing']), ['KPCS 64 99 98'])


class ReportTests(unittest.TestCase):
    def test_pdf_end_to_end(self):
        import pymupdf
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'a.pdf')
        with pymupdf.open() as doc:
            pg = doc.new_page()
            for y, row in enumerate(slide('0.75', '1.10') + ['자료 KDS 64 45 20:2017']):
                for x, t in (row if isinstance(row, list) else [(20, row)]):
                    pg.insert_text((x, 80 + y * 25), t, fontname='korea')
            doc.save(path)
        try:
            md = s.analyze([dict(path=path, name='계산서.pdf')], NAMES, '가상 방파제 공사')
        finally:
            os.remove(path)
            os.rmdir(d)
        for w in ('### 기준값과 설계값', '계산서.pdf 1쪽', '1.2 이상', '### 옛 기준과 옛 이름', '2017년 판', '위반이라는 뜻이 아닙니다'):
            self.assertIn(w, md)

    def test_nothing_to_say(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'a.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('도로 포장 공사 설명입니다.')
        try:
            self.assertEqual(s.analyze([dict(path=path, name='a.txt')], NAMES, '도로 포장'), '')
        finally:
            os.remove(path)
            os.rmdir(d)


class DataTests(unittest.TestCase):
    def test_every_topic_has_a_document(self):
        codes = {c for _, cs in kcsc_live.PORT_TOPICS for c in cs}
        self.assertEqual(codes - set(port_standards.index()), set())

    def test_every_document_opens(self):
        for c in port_standards.index():
            self.assertTrue(port_standards._read(c), c)

    def test_hwpx_inside_hwp_name(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'a.hwp')
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr('Contents/section0.xml', '<s xmlns:hp="h"><hp:p><hp:run><hp:t>속은 새 형식</hp:t></hp:run></hp:p></s>')
        try:
            self.assertIn('속은 새 형식', doc_extract.extract_text_from_file(path))
        finally:
            os.remove(path)
            os.rmdir(d)


if __name__ == '__main__':
    unittest.main()
