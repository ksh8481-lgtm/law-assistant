"""AI 에 줄 서류 고르기 시험(지어낸 글)."""
import unittest

import review_input as ri


def doc(name, text='', file=None):
    return {'name': name, 'label': '설계보고서', 'text': text, 'file': file}


class InputTest(unittest.TestCase):
    def test_attachable(self):
        self.assertEqual([ri.can_attach(x) for x in ('a.PDF', 'a.xlsx', 'a.png', 'a.hwp', 'a.hwpx', 'a.xlsm', 'a.docx', 'a.dxf')], [True] * 3 + [False] * 5)

    def test_mime_type(self):
        self.assertTrue(ri.mime_type('/tmp/A.XLSX').endswith('spreadsheetml.sheet'))
        self.assertEqual((ri.mime_type('x.webp'), ri.mime_type('/tmp/abc', '사진.JPG'), ri.mime_type('a.docx', None)), ('image/webp', 'image/jpeg', None))

    def test_upload_without_type_list(self):
        """형식 목록이 없는 서버처럼 만들어도 첨부할 수 있는 형식은 모두 형식을 적어 올린다."""
        import types
        from unittest import mock
        import app
        sent = []
        client = mock.Mock()
        client.files.upload.side_effect = lambda file, config: sent.append(config) or types.SimpleNamespace(state=types.SimpleNamespace(name='ACTIVE'))
        with mock.patch('google.genai.Client', return_value=client), mock.patch('mimetypes.guess_type', return_value=(None, None)):
            for e in ri.ATTACH:
                app.upload_file_for_gemini('/tmp/a' + e, display_name='가' + e)
            app.upload_file_for_gemini('/tmp/a.docx')
        self.assertEqual([c['mime_type'] for c in sent[:-1]], [ri.MIME[e] for e in ri.ATTACH])
        self.assertIsNone(sent[-1])

    def test_big_book_steps_down_alone(self):
        """큰 엑셀 하나 때문에 스캔 PDF 까지 첨부에서 빠지지 않는다."""
        docs = [doc('a.xlsx', '표' * 9, 'X'), doc('scan.pdf', '', 'P')]
        self.assertEqual(ri.build(docs, 100, ri.NO_BOOKS)[1], ['P'])
        self.assertEqual([d['ai'][1] for d in docs], ['글 9자를 끝까지 전달', '파일째 전달'])
        self.assertEqual(len(ri.steps(docs)), 5)
        self.assertEqual([a for _n, a in ri.steps([docs[1], doc('b.xlsx')])], [True, True, False])

    def test_fit_books(self):
        book, pdf = ({'file_data': {'mime_type': ri.MIME[e], 'file_uri': e}} for e in ('.xlsx', '.pdf'))
        big = ri.MAX_TOKENS + 1
        size = lambda c: big if book in c else len(c[-1])
        left, text, dropped = ri.fit_books([book, pdf], '질문', ['표글'], size)
        self.assertEqual((left, dropped, text.startswith('질문'), text.endswith('표글')), ([pdf], True, True, True))
        long = ri.fit_books([book, pdf], '', ['쀍' * 10 ** 6], lambda c: big if book in c or c[-1].count('쀍') > 60000 else 5)[1]
        self.assertEqual(long.count('쀍'), ri.LESS_TEXT // 4)                                    # 붙인 글 때문에 다시 넘치면 줄인다
        self.assertIn('뒤쪽표', ri.fit_books([book], '', ['쀍' * 10 ** 6, '뒤쪽표'], lambda c: big if book in c else 5)[1])        # 앞의 큰 엑셀이 뒤의 엑셀을 밀어내지 않는다
        self.assertEqual(ri.fit_books([book, pdf], '질문', ['표글'], lambda c: 5), ([book, pdf], '질문', False))
        self.assertEqual(ri.fit_books([book], '질문', ['표글'], lambda c: None), ([book], '질문', False))        # 세지 못하면 그대로 부른다
        self.assertEqual(ri.fit_books([pdf], '질문', [], lambda c: self.fail('엑셀이 없으면 세지 않는다')), ([pdf], '질문', False))

    def test_other_review_keeps_extension(self):
        """한글 이름이어도 임시 파일의 확장자가 남고, 이름으로 다른 폴더에 쓰지 못한다."""
        import io, os, tempfile
        from unittest import mock
        import app
        for name, ext in (('내역서.xlsx', '.xlsx'), ('보고서.pdf', '.pdf'), ('../../가/나.hwp', '.hwp'), ('확장자없음', '')):
            with mock.patch('threading.Thread') as thread:
                r = app.app.test_client().post('/api/analyze/other_review', data={'file': (io.BytesIO(b'x'), name)})
            self.assertTrue(r.get_json()['success'], r.data)
            _job, _text, path, shown, _has = thread.call_args.kwargs['args']
            os.remove(path)
            self.assertEqual((os.path.splitext(path)[1], os.path.dirname(path), '/' in shown), (ext, tempfile.gettempdir(), False))

    def test_share(self):
        self.assertEqual(ri.share([10, 20, 30], 100), [10, 20, 30])
        self.assertEqual(ri.share([10, 500, 300], 210), [10, 100, 100])
        self.assertEqual(ri.share([], 5), [])

    def test_whole_and_cut(self):
        docs = [doc('a.hwp', '가' * 50), doc('b.hwpx', '나' * 900 + '끝')]
        text, files = ri.build(docs, 450)
        self.assertEqual((text.count('가'), text.count('나'), files), (50, 400, []))
        self.assertEqual(docs[0]['ai'], ('', '글 50자를 끝까지 전달(그림과 사진은 보지 못함)'))
        self.assertIn('901자 중 **앞 400자(44%)만**', docs[1]['ai'][1])

    def test_attached_files(self):
        docs = [doc('a.pdf', '쀍' * 30000, 'F'), doc('b.dxf'), doc('c.hwp', '  ')]
        text, files = ri.build(docs)
        self.assertEqual((files, text.count('쀍')), (['F'], ri.HEAD_TEXT))
        self.assertEqual([d['ai'][0] for d in docs], ['', '🟡', '🔴'])
        self.assertIn('CAD 파일이라', docs[1]['ai'][1])
        self.assertIn('PDF로 저장해 다시 올려', docs[2]['ai'][1])
        text, files = ri.build(docs, attach=False)
        self.assertEqual((files, text.count('쀍'), docs[0]['by_file']), ([], 30000, False))
        self.assertEqual(ri.build([]), ('', []))

    def test_honest_about_what_was_not_read(self):
        docs = [doc('a.xls', '[옛 엑셀(.xls)은 읽지 못했습니다. .xlsx 로 저장해 올려 주세요]'), doc('b.xlsm', '[엑셀 시트: 가]\n1\n... (이 시트는 줄이 많아 앞의 3000줄만 읽었습니다)'), doc('c.txt', '짧음')]
        text, files = ri.build(docs)
        self.assertEqual([d['ai'][0] for d in docs], ['🔴', '🟡', ''])
        self.assertIn('**앞부분만**', docs[1]['ai'][1])
        self.assertIn('짧음', text)

    def test_clip(self):
        self.assertEqual(ri.clip('가\n나', 10), '가\n나')
        self.assertTrue(ri.clip('가나다\n라마바사', 6).startswith('가나다\n\n(길어서 뒤의 5자는'))
        self.assertEqual(ri.clip(None), '')


if __name__ == '__main__':
    unittest.main()
