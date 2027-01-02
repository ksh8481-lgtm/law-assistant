"""시험용 PDF 를 만들 때 쓰는 한글 글꼴을 찾는다(윈도·리눅스·안드로이드). 앱은 쓰지 않는다."""
import os
import unittest

PATHS = ('C:/Windows/Fonts/malgun.ttf', '/usr/share/fonts/truetype/nanum/NanumGothic.ttf', '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', '/system/fonts/NotoSansCJK-Regular.ttc')
KOREAN = next((p for p in (os.environ.get('KOREAN_FONT', ''), *PATHS) if p and os.path.exists(p)), PATHS[0])


class FontTest(unittest.TestCase):
    def test_hangul_survives_a_pdf(self):
        if not os.path.exists(KOREAN):
            self.skipTest('한글 글꼴 없음')
        import pymupdf
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_font(fontname='kr', fontfile=KOREAN)
            page.insert_text((50, 50), '흙깎기 12.5', fontname='kr')
            self.assertIn('흙깎기 12.5', page.get_text().replace('\xa0', ' '))


if __name__ == '__main__':
    unittest.main()
