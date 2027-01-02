"""여러 문서 형식에서 텍스트를 뽑아내는 공용 유틸리티.

.xlsx/.pdf는 각각 openpyxl/PyMuPDF로 제대로 파싱하고, .hwp/.hwpx/.docx는 본문 글자를 뽑는다
(예전에는 .hwp를 글자 파일처럼 열어 깨진 글자를 AI 지시문에 넣었다). 그 외 확장자는 UTF-8 텍스트로 시도한다. 못 읽더라도 설계도서 검토 기능에서는 원본 파일을
Gemini Files API에도 함께 올려서 AI가 직접 읽게 하므로 완전히 못 쓰는
자료가 되지는 않는다. (원래 app.py의 run_design_review/run_commencement_review
안에 각각 따로 있던 동일한 추출 로직을 하나로 합친 것 - 지침 문서함
(guideline_store.py)에서도 그대로 재사용한다.)
"""


MAX_HWP_BYTES = 40 * 1024 * 1024          # 압축을 푼 본문 하나의 상한(작은 파일이 거대하게 풀리는 것을 막는다)


def hwp_text(path):
    """옛 한글(.hwp 5.x) 본문 글자. 문단 글자 기록(태그 67)만 차례로 읽는다. 암호가 걸렸거나 배포용이면 ValueError."""
    import struct
    import zlib
    import olefile
    out = []
    with olefile.OleFileIO(path) as o:
        flags = struct.unpack_from('<I', o.openstream('FileHeader').read(), 36)[0]
        if flags & 0b110:
            raise ValueError('암호가 걸렸거나 배포용인 한글 파일')
        for s in sorted((e for e in o.listdir() if e[0] == 'BodyText' and e[1][7:].isdigit()), key=lambda e: int(e[1][7:])):
            b = o.openstream(s).read()
            if flags & 1:
                b = zlib.decompressobj(-15).decompress(b, MAX_HWP_BYTES)
            i = 0
            while i + 4 <= len(b):
                h = struct.unpack_from('<I', b, i)[0]
                i += 4
                n = h >> 20
                if n == 4095:
                    if i + 4 > len(b):
                        break
                    n = struct.unpack_from('<I', b, i)[0]
                    i += 4
                if h & 1023 == 67:
                    out.append(_hwp_paragraph(b[i:i + n]))
                i += n
    return '\n'.join(out)


def _hwp_paragraph(q):
    j, raw = 0, bytearray()
    while j + 2 <= len(q):
        u = q[j] | q[j + 1] << 8
        if u >= 32:
            raw += q[j:j + 2]
            j += 2
        else:                                                    # 조절 문자: 표·그림·탭 등은 16바이트, 줄바꿈 등은 2바이트를 차지한다
            raw += b' \x00'
            j += 2 if u in (0, 10, 13, 24, 25, 26, 27, 28, 29, 30, 31) else 16
    return raw.decode('utf-16-le', errors='ignore')


def hangul_text(path):
    """한글 파일의 글자. 이름은 .hwp 인데 속은 새 형식(.hwpx, zip)인 파일이 있어 이름이 아니라 내용으로 가른다."""
    with open(path, 'rb') as f:
        new = f.read(4) == b'PK\x03\x04'
    if new:
        import project_docs
        return project_docs.hwpx_text(path)
    return hwp_text(path)


def extract_text_from_file(path: str) -> str:
    text = ""
    if path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp')):
        return text                                                          # 사진을 글로 열면 깨진 글자가 나온다
    try:
        if path.lower().endswith(('.xlsx', '.xlsm')):
            # openpyxl 은 requirements.txt 에 없어 운영 서버에서 import 가 실패하고 빈 글이 되었을 가능성이 크다(2026-12-02 코드·의존성 목록으로 확인,
            # 운영 서버에서 직접 확인하지는 못함). 표준 라이브러리(zip+XML)로 읽는 project_docs 를 쓴다. 설계도서는 줄이 많아 읽는 줄 수를 넉넉히 둔다.
            import project_docs
            text, _truncated, _sheets = project_docs.xlsx_text(path, max_rows=3000)
            text += "\n"
        elif path.endswith('.xls'):
            text = "[옛 엑셀(.xls)은 읽지 못했습니다. .xlsx 로 저장해 올려 주세요]\n"
        elif path.endswith('.pdf'):
            import fitz
            doc = fitz.open(path)
            for page in doc:
                text += page.get_text() + "\n"
            doc.close()
        elif path.lower().endswith(('.hwp', '.hwpx')):
            text = hangul_text(path) + "\n"
        elif path.lower().endswith('.docx'):
            import project_docs
            text = project_docs.docx_text(path) + "\n"
        elif path.lower().endswith('.doc'):
            text = "[옛 워드(.doc)는 읽지 못했습니다. .docx 나 PDF 로 저장해 올려 주세요]\n"
        else:
            with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                text += f.read() + "\n"
    except Exception as e:
        print(f"[doc_extract] Text extraction failed for {path}: {e}")
    return text
