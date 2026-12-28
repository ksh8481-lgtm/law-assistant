"""글자가 없는 스캔 PDF(정부가 공개한 지침)를 쪽마다 글자로 옮겨 <파일>.ocr.json 으로 둔다(개발용. build_guides.py 가 읽는다).

사용: python tools/ocr_guide.py <PDF> [시작쪽 끝쪽]   이미 옮긴 쪽은 건너뛴다. 사용자가 올린 서류에는 쓰지 않는다.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gemini_client as gc       # noqa: E402

PROMPT = ('이 쪽에 인쇄된 글자를 보이는 그대로 옮겨 적어라. 요약·설명·추측을 하지 말고, 읽을 수 없는 글자는 [?]로 적어라. '
          '표는 줄마다 칸을 " | "로 나눠 적어라. 옮긴 글만 답하고, 글자가 없는 쪽이면 "없음"이라고만 답하라.')


def main(path, first=1, last=9999):
    import fitz
    from google.genai import types
    out = path + '.ocr.json'
    done = json.load(open(out, encoding='utf-8')) if os.path.exists(out) else {}
    doc = fitz.open(path)
    todo = [i for i in range(first, min(last, len(doc)) + 1) if str(i) not in done]
    images = {i: doc[i - 1].get_pixmap(dpi=130).tobytes('jpeg') for i in todo}

    def read(i):
        try:
            r = gc.generate([types.Part.from_bytes(data=images[i], mime_type='image/jpeg'), PROMPT], temperature=0, label='지침 옮기기', thinking_level='low')
            return i, (r.text or '').strip()
        except gc.GeminiError as e:
            return i, e
    with ThreadPoolExecutor(6) as ex:
        for i, t in ex.map(read, todo):
            if isinstance(t, str) and t:
                done[str(i)] = '' if t == '없음' else t
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(done, f, ensure_ascii=False)
    print(f'{len(done)}/{len(doc)}쪽')


if __name__ == '__main__':
    main(sys.argv[1], *map(int, sys.argv[2:4]))
