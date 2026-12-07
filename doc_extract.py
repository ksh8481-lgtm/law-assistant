"""여러 문서 형식에서 텍스트를 뽑아내는 공용 유틸리티.

.xlsx/.pdf는 각각 openpyxl/PyMuPDF로 제대로 파싱하고, 그 외 확장자(.docx,
.hwp 등)는 UTF-8 텍스트로 최선을 다해 시도한다. 바이너리 형식이라 이 방식
으로는 내용이 거의 안 읽힐 수 있지만, 설계도서 검토 기능에서는 원본 파일을
Gemini Files API에도 함께 올려서 AI가 직접 읽게 하므로 완전히 못 쓰는
자료가 되지는 않는다. (원래 app.py의 run_design_review/run_commencement_review
안에 각각 따로 있던 동일한 추출 로직을 하나로 합친 것 - 지침 문서함
(guideline_store.py)에서도 그대로 재사용한다.)
"""


def extract_text_from_file(path: str) -> str:
    text = ""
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
        else:
            with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                text += f.read() + "\n"
    except Exception as e:
        print(f"[doc_extract] Text extraction failed for {path}: {e}")
    return text
