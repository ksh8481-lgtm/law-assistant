"""항만·어항 기준(KDS 64·KCS 64·KPCS 64) 한글 파일 -> data/port_standards.zip (개발용. 앱은 만들어진 zip 만 읽는다)

사용: python tools/build_port_standards.py <한글 파일이 든 폴더>
원본은 해양수산부 항만기술기준 정보시스템(kpcs.portcals.go.kr)에서 사람이 내려받는다. 개정되면 새 파일로 다시 만든다.
"""
import json
import os
import re
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from doc_extract import hangul_text       # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'port_standards.zip')
HEAD = re.compile(r'^([1-9]\d?(?:\.\d{1,2}){1,4})\.?\s+(\S.{0,60})$')
PART = 650                                # 조각 하나의 글자 수(표와 문단이 중간에서 잘리지 않게 줄 단위로 나눈다)


def _join(lines):
    """표의 칸은 한 줄에 하나씩 나온다. 짧은 줄은 ' | '로 이어 칸이 섞이지 않게 한다."""
    out = ''
    for x in lines:
        out += (' | ' if out and len(x) < 45 and not re.search(r'[.:]$', out) and not re.match(r'[(①-⑳가-하]\W', x) else ' ' if out else '') + x
    return out


def parse(text):
    """-> (판, [(조항 제목, 내용)])"""
    lines = [re.sub(r'\s+', ' ', x).strip() for x in text.split('\n')]
    lines = [x for x in lines if x]
    heads = [i for i, x in enumerate(lines) if HEAD.match(x)]
    first = next((i for i in heads if re.match(r'1\.1\D', lines[i]) and not re.search(r'\s\d+$', lines[i])), None)      # 차례의 줄은 쪽 번호로 끝난다
    front = ' '.join(lines[:first or 150])                   # 판은 앞쪽 제·개정 연혁의 가장 늦은 달
    version = max((f'{y}-{int(m):02d}' for y, m in re.findall(r'(20\d\d)\s*[년.]\s*(\d{1,2})(?!\d)', front) if 1 <= int(m) <= 12), default='')
    if first is None:
        return version, []
    clauses, title, buf = [], '', []

    def flush():
        cur, size = [], 0
        for x in buf + [None]:
            new = x is not None and cur and (size > 120 and re.match(r'(참고|해설)?\s*표\s*\(', x) or size + len(x) > PART)
            if (x is None or new) and cur:
                body = _join(cur)
                if len(body) > 15:
                    clauses.append((title, body))
                cur, size = [], 0
            if x is not None:
                cur.append(x)
                size += len(x) + 3
    for x in lines[first:]:
        m = HEAD.match(x)
        if m and not re.search(r'[.다]$', x) and not re.fullmatch(r'[\d\s.,~∼×%|a-zA-Z/㎜㎝㎡㎥°]+', m[2]):
            if x != title:                                   # 쪽마다 되풀이되는 머리글
                flush()
                buf, title = [], x
        else:
            buf.append(x)
    flush()
    return version, [c for c in clauses if not re.match(r'1\.[34]\D', c[0])]


def main(folder):
    index, docs, bad = {}, {}, []
    for root, _, files in os.walk(folder):
        for f in sorted(files):
            m = re.match(r'(KDS|KCS|KPCS)\s*(64)\s*(\d\d)\s*(\d\d)[\s_]*(.*)\.hwpx?$', f)
            if not m:
                continue
            code = m[1] + m[2] + m[3] + m[4]
            name = re.sub(r'\s*개정\s*(?=\(안\))|\s*\((?:개정|일부개정|전부개정|신규|\d0 )[^)]*\)|\s*\(안\)', '', m[5]).strip(' _')
            try:
                version, clauses = parse(hangul_text(os.path.join(root, f)))
            except Exception as e:
                version, clauses = '', []
                print(f, type(e).__name__, e)
            if not clauses:
                bad.append(f)
                continue
            index[code] = [name, version]
            docs[code] = clauses
    with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for n, d in [('index', dict(sorted(index.items())))] + sorted(docs.items()):
            z.writestr(zipfile.ZipInfo(n + '.json', (2026, 1, 1, 0, 0, 0)), json.dumps(d, ensure_ascii=False, separators=(',', ':')), zipfile.ZIP_DEFLATED)
    print(len(docs), '개,', sum(len(c) for c in docs.values()), '조각,', os.path.getsize(OUT) // 1024, 'KB, 못 읽음:', bad)


if __name__ == '__main__':
    main(sys.argv[1])
