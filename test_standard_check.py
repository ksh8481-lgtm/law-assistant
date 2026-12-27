"""기준값 대조·옛 기준 찾기 시험. 서류는 모두 지어낸 것이고, 기준값은 앱에 넣어 둔 항만 기준 원문에서 읽는다."""
import io
import json
import os
import struct
import tempfile
import unittest
import zipfile

import doc_extract
import doc_tables
import image_tables
import kcsc_live
import port_standards
import port_watch
import standard_check as s

NAMES = {'KDS644520': ('방파제', '2024-12'), 'KDS641010': ('설계조건', '2024-12'), 'KCS142010': ('일반콘크리트', '2024')}


def page(rows, loc='1쪽', file='가.pdf'):
    """rows: 줄마다 [(가운데 x, 글자)] 또는 글자 하나"""
    rows = [[(x - 5, x + 5, t) for x, t in r] if isinstance(r, list) else [(0, 10, t) for t in r.split()] for r in rows]
    return s._page(file, loc, rows)


def got(p):
    return [(f['mu'], f['fs'], f['kind'], f['allow']) for f in s._facts(p)]


HEAD = [(20, '구분'), (100, 'ΣPv'), (180, 'ΣPh'), (260, 'μ'), (340, 'Fs'), (420, '판정')]


def slide(mu, fs):
    return ['방파제 안정', '(1) 활동검토', HEAD, [(20, 'A'), (100, '300.0'), (180, '150.0'), (260, mu), (340, fs), (420, 'O.K')]]


class ColumnTests(unittest.TestCase):
    def test_mu_and_fs(self):
        self.assertEqual(got(page(slide('0.60', '1.31'))), [(0.6, 1.31, '활동', None)])

    def test_allowed_value_is_not_the_result(self):
        p = page(['활동 검토', [(100, 'ΣPv'), (180, 'ΣPh'), (260, 'μ'), (340, '안전율'), (410, '허용'), (430, '안전율'), (500, '판정')],
                  [(100, '88.9'), (180, '21.4'), (260, '0.60'), (340, '2.49'), (430, '1.10'), (500, 'OK')]])
        self.assertEqual(got(p), [(0.6, 2.49, '활동', 1.1)])

    def test_linear_and_circular_sliding_are_other_checks(self):
        for t in ('직선활동 검토', '원호활동 검토', '지지력 검토'):
            p = page(['활동 검토', t, [(100, 'a'), (180, 'b'), (260, 'c'), (340, 'Fs')], [(100, '1.0'), (340, '1.05')]])
            self.assertNotIn(got(p)[0][2], ('활동', '전도'), t)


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


KCSC = {
    'KDS118005': [('4.4 안전율 기준', '표 4.4-1 콘크리트옹벽의 기준안전율 검토항목 | 평상시 | 지진 시 | 활동(sliding) | 1.5 / 2.0* | 1.2 | 전도(overturning) | 2.0 | 1.5 | 지지력(bearing capacity) | 3.0 | 2.0 | 전체안정성(overall stability) | 1.5 | 1.1 |')],
    'KDS118010': [('4.4 안전율 기준', '표 4.4-1 보강토옹벽의 기준안전율 구분 | 검토항목 | 평상시 | 지진 시 | 비고 | 외적안정 | 저면활동 | 1.5 | 1.1 | | 전 도 | 2.0 | 1.5 | | 지지력 | 2.5 | 2.0 | | 전체 및 복합 안정성 | 1.5 | 1.1 |')],
    'KDS118015': [('4.2 안전율기준', '표 4.2-1 돌망태옹벽의 기준안전율 구분 | 검토항목 | 평상시 | 지진 시 | 외적 안정 | 활 동 | 1.5 | 1.1 | 전 도 | 1.5 | 1.1 | 지지력 | 2.5 | 2.0 | 전체 안정성 | 1.5 | 1.1 |')],
    'KDS118025': [('4.3 안전율 기준', '구분 | 검토항목 | 평상시 | 지진 시 | 외적 안정 | 저면활동 | 1.5 | 1.1 | 전 도 | 1.5 | 1.1 | 지 지 력 | 2.5 | 2.0 | 전체 안정성 | 1.5 | 1.1 |')],
    'KDS117005': [('4.1.1 쌓기비탈면', '표 4.1-1 쌓기비탈면의 표준경사 암버력 | 0～5 | 1:1.5 | 1:1.5 | 5～10 | 1:1.8 |'),
                  ('4.1.2 깎기비탈면', '표 4.1-3 토사원지반 | 사질토 | 밀실한 것 | 5 이하 | 1:0.8～1:1.0 | 풍화암 | - | 1:1.0～1:1.2 |'),
                  ('4.3.1 쌓기비탈면', '표 4.3-1 일반 쌓기비탈면 안정해석 시 적용하는 기준안전율 구분 | 기준안전율 | 참조 | 장기 | 건기 | 1.5 | ∙없음 | 우기 | 1.3 |'),
                  ('4.3.2 깎기비탈면', '표 4.3-3 깎기비탈면 안정해석 시 적용하는 기준안전율 구분 | 기준안전율 | 참조 | 장기 | 건기 | 1.5 | ∙없음 | 우기 | 1.2 또는 1.3 |')],
    'KDS117015': [('4.1.1 설계 일반사항', '네일의 인장 및 전단 | 평상 시 | 2.0 | 지진 시 | 1.5 | 네일의 극한인발력 | 평상 시 | 3.0 | 지진 시 | 2.0 |'), ('4.2.1 일반사항', '보강재의 인장강도 | 평상 시 | 2.0 | 지진 시 | 1.5 |')],
    'KDS116000': [('4.2 안전율 기준', '가설앵커 | 2년 미만 | 1.5 | 영구앵커 | 평상시 | 2년 이상 | 2.5 | 지진시 | 2년 이상 | 1.5∼2.0 |')],
    'KDS142050': [('4.3.1 현장치기콘크리트', '② 흙에 접하여 콘크리트를 친 후 영구히 흙에 묻혀 있는 콘크리트 75mm'), ('4.3.1 현장치기콘크리트', '가. D19 이상의 철근 50mm'), ('4.3.1 현장치기콘크리트', '나. D16 이하의 철근, 지름 16mm 이하의 철선 40mm')],
}


class KcscCase(unittest.TestCase):
    """KCSC 원문은 접속하지 않고, 2026-12-27 에 받은 표의 모양을 그대로 옮긴 것으로 시험한다."""

    def setUp(self):
        self._o = kcsc_live._document
        kcsc_live._document = lambda c: {'clauses': KCSC[c]} if c in KCSC else port_standards.document(c)

    def tearDown(self):
        kcsc_live._document = self._o


class WallTests(KcscCase):
    def result(self, *lines):
        rows, missed = s.wall_rows([page(list(lines))])
        self.assertEqual(missed, [])
        return {r[0]: r[3] for r in rows}

    def test_every_wall_kind(self):
        for name, over in (('역T형 옹벽', 2.0), ('보강토 옹벽', 2.0), ('돌망태 옹벽', 1.5), ('돌쌓기 옹벽', 1.5)):
            r = self.result(name + ' 안정계산', '활동에 대한 검토', '상시', 'F.S = 120.0/80.0 = 1.50 > 1.5 O.K', '전도에 대한 검토', '상시', f'F.S = 3.0 / 2.0 = {over - .01:.2f} > 1.5 O.K')
            self.assertEqual(sorted(r.values()), [s.SEE, s.OK], (name, r))

    def test_earthquake_uses_its_own_limit(self):
        self.assertEqual(list(self.result('역T형 옹벽', '활동 검토', '지진시', 'Fs = 1.25 > 1.2 O.K').values()), [s.OK])
        self.assertEqual(list(self.result('역T형 옹벽', '활동 검토', '상시', 'Fs = 1.25 > 1.2 O.K').values()), [s.SEE])
        self.assertEqual(list(self.result('역T형 옹벽', '활동 검토', 'Fs = 1.25 > 1.2 O.K').values()), [s.INFO])       # 때를 모르면 단정하지 않는다

    def test_another_structure_ends_the_wall(self):
        rows, _ = s.wall_rows([page(['1. 역T형 옹벽 설계']), page(['2. 맨홀 안정검토', '활동 검토', '상시', 'Fs = 1.30 > 1.2'], '2쪽')])
        self.assertEqual(rows, [])

    def test_side_by_side_states(self):
        self.assertEqual(list(self.result('역T형 옹벽', '활동 검토', '상 시 지진시', 'Fs= 1.60 > 1.5 ∴ OK Fs= 1.21 > 1.2 ∴ OK').values()), [s.OK])

    def test_wall_follows_to_next_pages_and_two_kinds_are_not_guessed(self):
        a, b = page(['1. 보강토 옹벽 설계']), page(['활동 검토', '상시', 'Fs = 1.40 > 1.3'], '2쪽')
        self.assertEqual([r[3] for r in s.wall_rows([a, b])[0]], [s.SEE])
        rows, missed = s.wall_rows([page(['보강토 옹벽 및 돌망태 옹벽', '활동 검토', 'Fs = 1.40 > 1.3'])])
        self.assertEqual(rows, [])
        self.assertIn('어느 옹벽', missed[0])

    def test_table_with_items_in_rows(self):
        p = page(['역T형 옹벽 안정성', [(20, '검토항목'), (120, '안전율'), (200, '허용안전율'), (300, '판정')],
                  [(20, '활동'), (120, '1.72'), (200, '1.5'), (300, 'O.K')], [(20, '전도'), (120, '1.90'), (200, '2.0'), (300, 'N.G')]])
        rows, _ = s.wall_rows([p])
        self.assertEqual([(r[0], r[3]) for r in rows], [('콘크리트옹벽 활동 안전율', s.OK), ('콘크리트옹벽 전도 안전율', s.INFO)])


class SlopeAnchorTests(KcscCase):
    def test_slope_safety(self):
        f = lambda *x: [(r[0], r[3]) for r in s.slope_rows([page(list(x))])[0]]
        self.assertEqual(f('깎기 비탈면 안정검토', '건기', 'FS = 1.45 > 1.3'), [('비탈면 안전율(깎기)', s.SEE)])
        self.assertEqual(f('깎기 비탈면 안정검토', '우기', 'FS = 1.25 > 1.2'), [('비탈면 안전율(깎기)', s.OK)])
        self.assertEqual(f('쌓기 비탈면 안정검토', '우기', 'FS = 1.25 > 1.2'), [('비탈면 안전율(쌓기)', s.SEE)])
        self.assertIn('지진', s.slope_rows([page(['깎기 비탈면 안정검토', '지진시', 'FS = 1.05 > 1.0'])])[1][0])

    def test_grade(self):
        f = lambda x: [r[3] for r in s.slope_rows([page([x])])[0]]
        self.assertEqual(f('깎기 경사 풍화암 1:0.7'), [s.SEE])
        self.assertEqual(f('깎기 경사 풍화암 1:1.0'), [s.OK])
        self.assertEqual(f('성토 비탈면 경사 1:1.2'), [s.SEE])
        for x in ('쌓기 모르타르 배합 1:1', '성토 층따기 경사 1:4', '토사 풍화암 경사 1:0.5', '깎기 풍화암 표준경사 1:0.5'):
            self.assertEqual(f(x), [], x)

    def test_anchor_nail_bolt(self):
        f = lambda *x: [(r[0], r[3]) for r in s.anchor_rows([page(list(x))])[0]]
        self.assertEqual(f('영구앵커 설계', '인발 검토', 'Fs = 2.40 > 2.0'), [('영구 앵커 인발 안전율', s.INFO)])
        self.assertEqual(f('영구앵커 설계', '인발 검토', '상시', 'Fs = 2.40 > 2.0'), [('영구 앵커 인발 안전율', s.SEE)])
        self.assertEqual(f('가설앵커 설계', '인발 검토', 'Fs = 1.60 > 1.5'), [('가설 앵커 인발 안전율', s.OK)])
        self.assertEqual(f('쏘일네일 설계', '인발 검토', '평상시', 'Fs = 2.90 > 2.0'), [('네일 인발 안전율', s.SEE)])
        self.assertEqual(f('록볼트 설계', '인장 검토', '평상시', 'Fs = 2.00 > 2.0'), [('록볼트 인장·전단 안전율', s.OK)])


class CoverAndOvertoppingTests(KcscCase):
    def test_cover(self):
        f = lambda port, *x: [r[3] for r in s.cover_rows([page(list(x))], port)[0]]
        self.assertEqual([f(False, f'벽체 피복두께 {v}') for v in ('30mm', '50mm', '8cm')], [[s.SEE], [s.INFO], [s.OK]])
        self.assertIn('D16 이하 40,', s.cover_rows([page(['벽체 피복두께 50mm'])], False)[0][0][2])
        self.assertEqual([f(True, f'상치콘크리트 피복두께 {v}mm') for v in (50, 70, 80)], [[s.SEE], [s.INFO], [s.OK]])
        self.assertEqual(f(True, '피복두께 (mm) 비고', '프리캐스트 콘크리트 50'), [s.OK])
        for x in ('피복석 두께 100mm', '피복두께 허용오차 10mm', '아스팔트 피복 50mm'):
            self.assertEqual(f(False, x), [], x)

    def test_overtopping(self):
        rows, missed = s.overtopping_rows([page(['2.4 16.5 0.030(허용월파량 초과) 0.015(허용월파량 이내)', '※허용월파량 설계기준(항만 설계기준 KDS 64 10 10) 민가 : 0.01(㎥/sec/m)'])])
        self.assertEqual(missed, [])
        self.assertEqual([(r[0], r[3]) for r in rows], [('검토에 쓴 허용월파량', s.INFO), ('월파량 판정', s.SEE)])
        self.assertIn('0.015', rows[1][1])
        rows, _ = s.overtopping_rows([page(['허용월파만족 ( 0.01 ) > 0.0062', '허용월파초과 ( 0.01 ) < 0.013'])])
        self.assertEqual([r[0] for r in rows], ['검토에 쓴 허용월파량'])
        self.assertEqual(s.overtopping_rows([page(['허용월파량 0.10 ㎥/m·s 적용'])])[0][0][3], s.SEE)


class FactTests(unittest.TestCase):
    def test_document_that_already_says_short_is_not_reported(self):
        self.assertEqual(got(page(['활동 검토', 'S.F = Pv/V = 0.30 < 1.20 => Anchor 필요'])), [])

    def test_criteria_lines_are_not_results(self):
        for x in ('허용안전율 = 1.5', '기준안전율 : 1.2', '안전율 1.2 이상'):
            self.assertEqual(got(page(['활동 검토', x])), [], x)

    def test_long_line_does_not_hang(self):
        import time
        t = time.time()
        page(['안전율=' + '1.2=' * 20000, 'F.S' * 20000, '1:' * 20000 + '경사 토사'])
        self.assertLess(time.time() - t, 5)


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


DOCX = ('<w:document xmlns:w="w"><w:body><w:p><w:r><w:t>역T형 옹벽 안정검토</w:t></w:r></w:p><w:tbl>{}</w:tbl></w:body></w:document>')
TR = lambda *cells: '<w:tr>' + ''.join(f'<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>' for c in cells) + '</w:tr>'


class TableFileTests(KcscCase):
    def zipped(self, name, files):
        d = tempfile.mkdtemp()
        path = os.path.join(d, name)
        with zipfile.ZipFile(path, 'w') as z:
            for n, t in files.items():
                z.writestr(n, t)
        self.addCleanup(lambda: (os.remove(path), os.rmdir(d)))
        return path

    def test_word_table(self):
        path = self.zipped('a.docx', {'word/document.xml': DOCX.format(TR('검토항목', '안전율', '허용안전율', '판정') + TR('활동(상시)', '1.40', '1.5', 'N.G') + TR('전도(상시)', '2.10', '2.0', 'O.K'))})
        md = s.analyze([dict(path=path, name='계산서.docx')], NAMES)
        self.assertRegex(md, r'콘크리트옹벽 활동 안전율 \| 1곳 가운데 가장 작은 값 1.4 .*확인 필요')
        self.assertRegex(md, r'콘크리트옹벽 전도 안전율 .*기준과 맞음')

    def test_word_row_that_starts_late(self):
        path = self.zipped('a.docx', {'word/document.xml': DOCX.format('<w:tr><w:trPr><w:gridBefore w:val="1"/></w:trPr><w:tc><w:p><w:r><w:t>가</w:t></w:r></w:p></w:tc></w:tr>')})
        self.assertEqual(doc_tables.blocks(path)[1], ('t', [[(1, 1, '가')]]))

    def test_images_one_by_one(self):
        path = self.zipped('a.docx', {'word/media/a.png': b'1', 'word/media/b.png': b'2', 'word/media/c.txt': b'3'})
        self.assertEqual(list(doc_tables.images(path)), [('a.png', b'1'), ('b.png', b'2')])
        self.assertEqual(list(doc_tables.images(path, 'b.png')), [('b.png', b'2')])

    def test_hwpx_table_with_two_line_header(self):
        cell = lambda r, c, t, w=1: f'<hp:tc><hp:subList><hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList><hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="{w}" rowSpan="1"/></hp:tc>'
        rows = [[cell(0, 0, '구 분'), cell(0, 1, '안 전 율', 2), cell(0, 3, '판정')], [cell(1, 1, '계산값'), cell(1, 2, '허용값')], [cell(2, 0, '활동 상시'), cell(2, 1, '1.62'), cell(2, 2, '1.5'), cell(2, 3, 'O.K')]]
        xml = '<s xmlns:hp="h"><hp:p><hp:run><hp:t>돌망태 옹벽</hp:t><hp:tbl>' + ''.join('<hp:tr>' + ''.join(r) + '</hp:tr>' for r in rows) + '</hp:tbl></hp:run></hp:p></s>'
        path = self.zipped('a.hwp', {'Contents/section0.xml': xml})
        self.assertEqual(doc_tables.blocks(path)[0], ('p', '돌망태 옹벽'))
        self.assertEqual(got(s.read(path, 'a.hwp')[0][0]), [(None, 1.62, '활동', 1.5)])

    def test_old_hwp_table_records(self):
        rec = lambda tag, lv, d: struct.pack('<I', tag | lv << 10 | len(d) << 20) + d
        para = lambda lv, t: rec(67, lv, t.encode('utf-16-le'))
        cell = lambda r, c, t: rec(72, 2, struct.pack('<HHIHHHH', 1, 0, 0, c, r, 1, 1)) + para(3, t)
        body = para(1, '앞 글') + rec(71, 1, b' lbt' + b'\0' * 20) + cell(0, 0, '활동') + cell(0, 1, '1.50') + cell(1, 0, '전도') + para(1, '뒤 글')

        class Ole:
            def __init__(self, path): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def listdir(self): return [['BodyText', 'Section0']]
            def openstream(self, n): return io.BytesIO(b'\0' * 40 if n == 'FileHeader' else body)
        import olefile
        o, olefile.OleFileIO = olefile.OleFileIO, Ole
        try:
            self.assertEqual(doc_tables._hwp('x'), [('p', '앞 글'), ('t', [[(0, 1, '활동'), (1, 1, '1.50')], [(0, 1, '전도')]]), ('p', '뒤 글')])
        finally:
            olefile.OleFileIO = o


class ImageTests(KcscCase):
    ITEMS = ['역T형 옹벽 안정검토', ['검토항목', '안전율', '허용안전율'], ['활동(상시)', '1.40', '1.5'], ['전도(상시)', '2.10', '2.0']]

    def scan(self):
        import pymupdf
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'a.pdf')
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 500), False)
        pix.clear_with(200)
        with pymupdf.open() as doc:
            pg = doc.new_page()
            pg.insert_image(pg.rect, pixmap=pix)
            doc.save(path)
        self.addCleanup(lambda: (os.remove(path), os.rmdir(d)))
        return path

    def test_scanned_page(self):
        calls = []

        def ask(png, second=False):
            calls.append(second)
            self.assertTrue(png.startswith(b'\x89PNG'))
            return [x if isinstance(x, str) else list(x) for x in self.ITEMS] if not second else json.loads(json.dumps(self.ITEMS).replace('2.10', '2.70'))
        md = s.analyze([dict(path=self.scan(), name='스캔.pdf')], NAMES, ask_image=ask)
        self.assertEqual(calls, [False, True])
        self.assertIn('스캔.pdf 1쪽(그림)', md)
        self.assertRegex(md, '콘크리트옹벽 활동 안전율 .*확인 필요')
        self.assertNotIn('전도 안전율', md)                                # 두 번의 읽기가 다른 숫자는 쓰지 않는다
        self.assertIn('AI가 그림에서 옮겨 적었습니다', md)

    def test_numbers_must_agree_in_place(self):
        f = image_tables._agree
        self.assertEqual(f([['활동', '1.8', '1.5']], [['활동', '1.3', '1.8']]), [['활동', '?', '?']])            # 다른 칸에 있는 숫자로는 확인되지 않는다
        self.assertEqual(f([['활동', '1.8', '1.5']], [['활 동', '1.8', '1.2']]), [['활동', '1.8', '?']])
        self.assertEqual(f(['FS = 1.8 > 1.5', '제목'], ['FS = 1.3 > 1.5']), ['제목'])

    def test_pictures_already_read_are_reused_and_new_ones_still_have_room(self):
        calls = []

        def ask(png, second=False):
            calls.append(second)
            return self.ITEMS
        md = s.analyze([dict(path=self.scan(), name='스캔.pdf')], NAMES, ask_image=ask, store={('스캔.pdf', '1쪽(그림)'): self.ITEMS})
        self.assertIn('스캔.pdf 1쪽(그림)', md)
        self.assertEqual(calls, [])
        full = {('다른.pdf', f'{i}쪽(그림)'): [] for i in range(image_tables.MAX_IMAGES)}
        self.assertIn('스캔.pdf 1쪽(그림)', s.analyze([dict(path=self.scan(), name='스캔.pdf')], NAMES, ask_image=ask, store=full))
        self.assertEqual(calls, [False, True])

    def test_failure_is_told(self):
        def ask(png, second=False):
            raise RuntimeError('x')
        self.assertIn('그림으로 된 1곳은 읽지 못했습니다', s.analyze([dict(path=self.scan(), name='스캔.pdf')], NAMES, ask_image=ask))



class ConflictTests(unittest.TestCase):
    MD = '\n'.join('| ' + ' | '.join(r) + ' |' for r in (
        ('안정계산에 쓴 조위', '약최고고조위 +2.5m (서류에 적힌 가장 높은 조위는 +3.9m) — a.pdf 1쪽', '원문', s.SEE, ''),
        ('월파량 판정', "0.013 을(를) '이내'(으)로 적음 — a.pdf 2쪽", '같은 쪽에 적힌 허용값 0.01', s.SEE, ''),
        ('활동 안전율', '1곳 가운데 가장 작은 값 1.1 — a.pdf 2쪽', '1.2 이상', s.SEE, ''),
        ('보강토옹벽 활동 안전율', '1곳 가운데 가장 작은 값 1.62 — b.docx', '1.5 이상', s.OK, '')))
    GOOD = '### 🟢 [적정 및 우수 반영 사항]\n\n'

    def test_praise_against_table_is_found(self):
        ai = self.GOOD + '1. **설계조위 분리 적용**\n   - 계산서 1쪽에서 약최고고조위 DL(+)2.500을 적용함. KDS 64 10 10 (4.4.1 설계조위)에 부합함.\n'
        self.assertEqual(s.conflicts(self.MD, ai), ['안정계산에 쓴 조위'])
        self.assertEqual(s.conflicts(self.MD, self.GOOD + '- 조위를 KDS 64 10 10에 맞게 적용함'), ['안정계산에 쓴 조위'])       # 값을 적지 않은 칭찬
        self.assertEqual(s.conflicts(self.MD, '| 활동 안전율 | 1.10 | 🟢 적정 |'), ['활동 안전율'])

    def test_other_values_and_other_sections_are_not(self):
        ok = self.GOOD + '- 허용월파량을 0.01로 정함(표 4.3-9)\n- 보강토 옹벽 활동 안전율 1.62로 1.5 이상 확보\n'
        self.assertEqual(s.conflicts(self.MD, ok), [])
        self.assertEqual(s.conflicts(self.MD, self.GOOD + '- 해당 없음\n\n### 💡 [권고]\n- 약최고고조위 2.5m 재검토'), [])
        self.assertEqual(s.conflicts(self.MD, '### 🟡 [불일치]\n- 활동 안전율 1.10 확인 필요'), [])
        self.assertEqual(s.conflicts(self.MD, self.GOOD + '- 🟡 활동 안전율 1.10 확인 필요'), [])
        self.assertEqual(s.conflicts('', self.GOOD + '- 조위 적정'), [])
        self.assertEqual(s.conflicts(self.MD, ''), [])


class WatchTests(unittest.TestCase):
    CSV = '문서구분,문서번호,문서명,제정날짜,건설기준,주요내용,제개정구분,제개정년월\n' + ''.join(f'설계기준,KDS 64 {i:02d} 10,이름,,,내용,개정,2024-12\n' for i in range(60))

    def test_latest_and_report(self):
        now = port_watch.latest(self.CSV + '설계기준,KDS 64 45 20,방파제,,,두부 안정,일부개정,2026-05\n')
        have = {c: ('이름', '2024-12') for c in now}
        md = port_watch.report(now, have)
        self.assertIn('| KDS644520 | 방파제 | 2024-12 | 2026-05 | 두부 안정 |', md)
        self.assertEqual(port_watch.report(port_watch.latest(self.CSV), have), '')
        self.assertEqual(port_watch.report({'KDS644520': ('방파제', '2025-01', '')}, have), '')          # 의결과 고시가 한 달 어긋난 것
        self.assertIn('없음', port_watch.report({'KDS649999': ('새 기준', '2025-01', '')}, have))

    def test_changed_format_is_an_error(self):
        with self.assertRaises(ValueError):
            port_watch.latest('a,b\n1,2\n')


if __name__ == '__main__':
    unittest.main()
