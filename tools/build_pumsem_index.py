"""건설공사 표준품셈 원문 PDF 의 목차에서 절 번호와 제목만 뽑아 data/pumsem_index.json 을 만든다(개발용, 앱과 무관).

쓰는 법: python tools/build_pumsem_index.py "2025년 하반기=원문.pdf" "2026년=원문.pdf"   (새 판을 뒤에)
원문은 한국건설기술연구원 공사비원가관리센터(https://cost.kict.re.kr) 표준품셈 게시판에서 받는다. 품(숫자)은 넣지 않는다.
"""
import json
import os
import re
import sys

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'pumsem_index.json')


def contents(lines):
    """목차 줄 -> {'공통': {'1-1-1': '목적', …}, …}"""
    out, part = {}, None
    for line in lines:
        t = re.sub(r'\s+', ' ', line).strip()
        m = re.fullmatch(r'(공통|토목|건축|기계설비|유지관리)부문', t.replace(' ', ''))
        if m:
            part = m.group(1)
            continue
        m = re.match(r'(\d{1,2}-\d{1,2}(?:-\d{1,2})?)\s+(.+?)\s*[·․‥…･.]{3,}\s*\d*$', t)
        if m and part:
            out.setdefault(part, {})[m.group(1)] = m.group(2).strip()
    return out


def main(args):
    import pymupdf
    editions = []
    for a in args:
        name, path = a.split('=', 1)
        with pymupdf.open(path) as d:
            got = contents(x for i in range(min(60, len(d))) for x in d[i].get_text().split('\n'))
        if len(got) != 5 or sum(map(len, got.values())) < 1000:
            raise SystemExit(f'{name}: 목차를 제대로 읽지 못했습니다 {({k: len(v) for k, v in got.items()})}')
        editions.append({'name': name, 'sections': got})
        print(name, {k: len(v) for k, v in got.items()})
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump({'source': '국토교통부 공고 건설공사 표준품셈 목차(한국건설기술연구원 공사비원가관리센터 게시)', 'editions': editions}, f, ensure_ascii=False, separators=(',', ':'))


if __name__ == '__main__':
    main(sys.argv[1:])
