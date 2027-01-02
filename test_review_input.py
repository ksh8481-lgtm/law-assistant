"""AI 에 줄 서류 고르기 시험(지어낸 글)."""
import unittest

import review_input as ri


def doc(name, text='', file=None):
    return {'name': name, 'label': '설계보고서', 'text': text, 'file': file}


class InputTest(unittest.TestCase):
    def test_attachable(self):
        self.assertEqual([ri.can_attach(x) for x in ('a.PDF', 'a.xlsx', 'a.png', 'a.hwp', 'a.hwpx', 'a.xlsm', 'a.docx', 'a.dxf')], [True] * 3 + [False] * 5)

    def test_share(self):
        self.assertEqual(ri.share([10, 20, 30], 100), [10, 20, 30])
        self.assertEqual(ri.share([10, 500, 300], 210), [10, 100, 100])
        self.assertEqual(ri.share([], 5), [])

    def test_whole_and_cut(self):
        text, notes, files = ri.build([doc('a.hwp', '가' * 50), doc('b.hwpx', '나' * 900 + '끝')], 450)
        self.assertEqual((text.count('가'), text.count('나'), files), (50, 400, []))
        self.assertIn('끝까지 읽었습니다. 그림과 사진은', notes[0])
        self.assertIn('901자 중 **앞 400자(44%)만**', notes[1])

    def test_attached_files(self):
        docs = [doc('a.pdf', '쀍' * 30000, 'F'), doc('b.dxf'), doc('c.hwp', '  ')]
        text, notes, files = ri.build(docs)
        self.assertEqual((files, text.count('쀍')), (['F'], ri.HEAD_TEXT))
        md = ri.coverage(notes, docs)
        self.assertLess(md.index('AI가 보지 못했습니다'), md.index('파일째 전달'))
        self.assertIn('CAD 파일이라', md)
        self.assertIn('PDF로 저장해 올려', md)
        text, notes, files = ri.build(docs, attach=False)
        self.assertEqual((files, text.count('쀍')), ([], 30000))
        self.assertEqual(ri.build([]), ('', [], []))
        self.assertEqual(ri.coverage([], []), '')

    def test_honest_about_what_was_not_read(self):
        docs = [doc('a.xls', '[옛 엑셀(.xls)은 읽지 못했습니다. .xlsx 로 저장해 올려 주세요]'), doc('b.xlsm', '[엑셀 시트: 가]\n1\n... (이 시트는 줄이 많아 앞의 3000줄만 읽었습니다)'), doc('c.txt', '짧음')] + [doc(f'{i}.pdf', '', 'F') for i in range(60)] + [doc('z.hwp')]
        text, notes, files = ri.build(docs)
        md = ri.coverage(notes, docs)
        self.assertIn('"a.xls": 글을 뽑지 못해', md)
        self.assertIn('"b.xlsm": 줄이 아주 많은 시트는 **앞부분만**', md)
        self.assertIn('"z.hwp": 글을 뽑지 못해', md)
        self.assertIn('짧음', text)
        self.assertIn('그 밖에 전달한 파일 21개', md)

    def test_clip(self):
        self.assertEqual(ri.clip('가\n나', 10), '가\n나')
        self.assertTrue(ri.clip('가나다\n라마바사', 6).startswith('가나다\n\n(길어서 뒤의 5자는'))
        self.assertEqual(ri.clip(None), '')


if __name__ == '__main__':
    unittest.main()
