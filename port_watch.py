"""앱에 넣어 둔 항만 기준(data/port_standards.zip)이 그 뒤에 개정되었는지 확인한다.

항만기술기준 정보시스템은 프로그램 접속을 막으므로, 해양수산부가 공공데이터포털에 올린 "기술기준 제개정연혁정보"(15128520)와 견준다.
이 자료는 해양수산부가 갱신해야 새 개정이 보인다. 그래서 자료가 갱신된 날도 함께 적는다.

사용: python port_watch.py [--out 보고서.md]   개정이 보이면 --out 에 보고서를 쓴다. 종료 코드는 항상 0(매일 도는 크롤링을 실패로 만들지 않는다).
"""
import csv
import io
import re
import sys

import requests

import port_standards

PK = '15128520'
PAGE = f'https://www.data.go.kr/data/{PK}/fileData.do'
SITE = 'https://www.data.go.kr'


def _find_id(o):
    """답에서 atchFileId 를 찾는다."""
    if isinstance(o, dict):
        for k, v in o.items():
            if k == 'atchFileId' and isinstance(v, str) and re.fullmatch(r'FILE_\d+', v):
                return v
        o = list(o.values())
    if isinstance(o, list):
        return next((x for x in map(_find_id, o) if x), None)
    return None


def fetch(get=requests.get):
    """-> CSV 글자. 못 받으면 ValueError 나 requests 오류."""
    page = get(PAGE, timeout=30)
    page.raise_for_status()
    m = re.search(r'uddi:[0-9a-f-]{30,}(?:_\d+)?', page.text)
    if not m:
        raise ValueError('자료 번호를 찾지 못함')
    r = get(f'{SITE}/tcs/dss/selectFileDataDownload.do', params={'publicDataPk': PK, 'publicDataDetailPk': m[0], 'fileDetailSn': 1}, timeout=30)
    r.raise_for_status()
    fid = _find_id(r.json())
    if not fid:
        raise ValueError('파일 번호를 찾지 못함')
    f = get(f'{SITE}/cmm/cmm/fileDownload.do', params={'atchFileId': fid, 'fileDetailSn': 1}, timeout=60)
    f.raise_for_status()
    for enc in ('utf-8-sig', 'cp949'):
        try:
            return f.content.decode(enc)
        except UnicodeDecodeError:
            pass
    raise ValueError('글자를 읽지 못함')


def latest(text):
    """-> {'KDS644520': (이름, '2024-12', 개정 내용)}"""
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        code, ym = re.sub(r'\s+', '', r.get('문서번호') or ''), (r.get('제개정년월') or '').strip()[:7]
        if re.fullmatch(r'K(DS|CS|PCS)\d{6}', code) and re.fullmatch(r'\d{4}-\d{2}', ym) and ym > out.get(code, ('', '', ''))[1]:
            out[code] = ((r.get('문서명') or '').strip(), ym, re.sub(r'\s+', ' ', r.get('주요내용') or '')[:200])
    if len(out) < 50:
        raise ValueError(f'기준이 {len(out)}개뿐이라 자료 형식이 바뀐 것으로 보임')
    return out


def _next_month(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    return f'{y + m // 12}-{m % 12 + 1:02d}'


def report(now, have=None):
    """-> 마크다운. 바뀐 것이 없으면 ''. 의결한 달과 고시한 달이 한 달 어긋나는 일이 있어 한 달 차이는 개정으로 보지 않는다."""
    have = have if have is not None else port_standards.index()
    changed = [(c, n, have[c][1], ym, why) for c, (n, ym, why) in sorted(now.items()) if c in have and have[c][1] and ym > _next_month(have[c][1])]
    new = [(c, n, '없음', ym, why) for c, (n, ym, why) in sorted(now.items()) if c not in have]
    if not changed and not new:
        return ''
    L = ['항만·어항 기준이 개정된 것으로 보입니다. 앱은 아직 옛 원문을 쓰고 있습니다.', '', '| 기준 | 이름 | 앱에 있는 판 | 새 판 | 바뀐 내용 |', '|---|---|---|---|---|']
    L += [f"| {c} | {n} | {a} | {b} | {w.replace('|', '/')} |" for c, n, a, b, w in changed + new]
    L += ['', '할 일: 항만기술기준 정보시스템(https://kpcs.portcals.go.kr)에서 위 기준의 한글 파일을 받아 `python tools/build_port_standards.py <기준 파일을 모두 모은 폴더>` 를 실행하고 커밋합니다.']
    return '\n'.join(L) + '\n'


def main(argv):
    try:
        md = report(latest(fetch()))
    except (requests.RequestException, ValueError) as e:
        print(f'[port_watch] 확인하지 못함: {type(e).__name__}: {e}')
        return
    print(md or '[port_watch] 개정 없음')
    if md and '--out' in argv:
        with open(argv[argv.index('--out') + 1], 'w', encoding='utf-8') as f:
            f.write(md)


if __name__ == '__main__':
    main(sys.argv)
