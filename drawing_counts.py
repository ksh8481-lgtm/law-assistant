"""평면도에 같은 기호(블록)가 몇 번 놓였는지 세어 물량산출서·내역서의 개수와 대조한다. DXF 만, AI 를 쓰지 않는다.

[세는 것] 제목이 '평면도'인 도면에 직접 놓인 이름 있는 블록(예: '락볼트'). 단면도의 기호는 한 단면만 보여 주므로 세지 않는다.
          같은 자리에 겹쳐 놓인 것은 한 번만 센다(겹친 수는 알린다).
[비교]   같은 이름이 있는 줄에서 '120 공'처럼 개수 단위 바로 옆의 숫자. 도면 글자에 '락볼트(50%)' 같은 적용률이 있으면 개수 x 적용률도 본다.
[한계]   꺼 놓은 도면층의 기호도 세고, 다른 블록 안에 들어 있는 기호는 세지 않는다. 결과는 '확인 필요'까지만 쓴다.
"""
import os
import re

import drawing_specs as ds

MIN_COUNT = 3
MAX_KINDS = 40
MAX_VALUES = 200                                                     # 기호마다 기억할 서로 다른 값의 수
_SKIP = re.compile(r'^(xr_|\*|a\$c)|도곽|방위|범례|현황|선형|구간|제목|표제|축척|화살|치수|글자|단면', re.I)
_COUNT_UNIT = {'공', '개', '개소', 'ea', '본', '주', '기', '조', '그루'}
_PCT = re.compile(r'(\d+(?:\.\d+)?)%')


def _word(text):
    """이름 비교용: 영문·한글만 남기고 같은 말(ROCK BOLT = 락볼트)을 통일한다."""
    import estimate_check as ec
    t = re.sub(r'[^a-z가-힣]', '', str(text or '').lower())
    for a, b in ec.SAME_WORDS:
        t = t.replace(a, b)
    return t


def _is_about(key, name):
    """이름의 끝(무엇인지를 정하는 말)이 기호 이름인가. '랜덤 락볼트 제작 및 설치'는 락볼트지만 '락볼트 설치용 앵커'는 앵커다."""
    import estimate_check as ec
    return ec.COMMON_WORDS_RE.sub('', name).endswith(ec.COMMON_WORDS_RE.sub('', key) or key)


def extract(inserts, texts, title):
    """inserts: [(블록 이름, x, y, 가로·세로 배열 개수)] -> [{'name','key','count','stacked','rates'}]"""
    if '평면도' not in re.sub(r'\s+', '', title or ''):
        return []
    kinds = {}
    for name, x, y, n in inserts:
        key = _word(name)
        if _SKIP.search(name) or not re.search(r'[가-힣]{2}', key):
            continue
        k = kinds.setdefault(key, {'name': re.sub(r'^[\d_\s]+', '', name) or name, 'key': key, 'pos': set(), 'count': 0, 'stacked': 0})
        pos = (round(x, 3), round(y, 3))
        if pos in k['pos']:
            k['stacked'] += n
            continue
        k['pos'].add(pos)
        k['count'] += n
    out = sorted((k for k in kinds.values() if k['count'] >= MIN_COUNT), key=lambda k: -k['count'])[:MAX_KINDS]
    for k in out:
        del k['pos']
        rates = set()
        for t in texts:
            s = t['text'].replace('%%%', '%')
            if '%' in s and len(s) <= 40 and k['key'] in _word(s):
                rates |= {float(v) for v in _PCT.findall(s) if 0 < float(v) < 100}
        k['rates'] = sorted(rates)
    return out


def _counts_in(cells):
    """한 줄에서 개수 단위 칸 바로 앞의 숫자(120 | 공). 앞이 숫자가 아니면 바로 뒤의 숫자(공 | 120).
    내역서는 수량 | 단위 | 단가 차례라, 앞에 숫자가 있을 때 뒤 숫자까지 읽으면 단가를 개수로 읽는다."""
    vals = [cells[c] for c in sorted(cells) if cells[c] not in (None, '')]
    is_num = lambda i: 0 <= i < len(vals) and isinstance(vals[i], (int, float)) and not isinstance(vals[i], bool) and vals[i] >= 0
    out = []
    for i, v in enumerate(vals):
        if isinstance(v, str) and v.strip().lower() in _COUNT_UNIT:
            j = i - 1 if is_num(i - 1) else i + 1 if is_num(i + 1) else None
            if j is not None and float(vals[j]) not in out:
                out.append(float(vals[j]))
    return out


def compare(drawings, quantity_inputs, estimate_inputs):
    """drawings: [{'file','counts': extract() 결과}] -> {'rows','notes'} 또는 None"""
    import estimate_check as ec
    kinds = [dict(k, file=d['file'], found={}) for d in drawings for k in d['counts']]
    if not kinds:
        return None
    notes = []
    for label, inputs in (('물량산출서', quantity_inputs), ('내역서', estimate_inputs)):
        for p in inputs:
            path = p['path'] if isinstance(p, dict) else p
            fname = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(path))
            if not fname.lower().endswith(('.xlsx', '.xlsm')):
                continue
            try:
                for sheet, rows, _cut in ec.iter_grid(path):
                    if '단위수량' in re.sub(r'\s+', '', sheet) or (label == '내역서' and ec._is_unit_cost_sheet(sheet)):
                        continue
                    for rn, cells in rows:
                        name = next((_word(c) for _, c in sorted(cells.items()) if isinstance(c, str) and len(_word(c)) >= 2), '')
                        if not name:
                            continue
                        for k in kinds:
                            if _is_about(k['key'], name):
                                for v in _counts_in(cells):
                                    if v in k['found'] or len(k['found']) < MAX_VALUES:
                                        k['found'].setdefault(v, []).append(f'{label} {sheet.strip()} {rn}행')
            except Exception as e:
                notes.append(f'{label} "{fname}": 기호 개수와 대조하려고 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    for k in kinds:
        group = [x for x in kinds if x['key'] == k['key']]
        bases = [(k['count'], '')]
        if len(group) > 1:                                              # 평면도가 여러 장으로 나뉜 경우: 서류에는 합계가 적힌다
            bases.append((sum(x['count'] for x in group), f'평면도 {len(group)}장 합계'))
        ok = {}
        for n, why in bases:
            ok.setdefault(float(n), why)
            for r in sorted({r for x in group for r in x['rates']}):
                for v in {n * r / 100, float(int(n * r / 100)), float(-(-n * r // 100))}:
                    ok.setdefault(v, f'{why}{" " if why else ""}{r:g}% 적용')
        vals = set(k['found'])
        odd = sorted(vals - set(ok))
        k['ok'] = [(v, ok[v]) for v in sorted(vals & set(ok), reverse=True)]
        k['odd'] = odd
        k['verdict'] = '서류에서 못 찾음' if not vals else '일치' if not odd else '일부만 같음(확인 필요)' if k['ok'] else '다름(확인 필요)'
    return {'rows': kinds, 'notes': notes}


def markdown(res):
    if not res:
        return ''
    cell = ds._cell
    rows = [k for k in res['rows'] if k['found']]
    lost = [k for k in res['rows'] if not k['found']]
    if not rows and not res['notes']:
        return ''
    L = ['**⑨ 평면도 기호 개수 ↔ 물량산출서·내역서** (평면도에 놓인 같은 기호를 프로그램이 셈. 어느 쪽이 맞는지는 판정하지 않음)']
    L += ['- ⚠️ ' + cell(n) for n in res['notes']]
    if rows:
        L += ['', '| 도면 | 기호 | 도면 개수 | 서류의 개수 | 판정 |', '|---|---|---|---|---|']
        for k in sorted(rows, key=lambda k: k['verdict'] == '일치'):
            parts = []
            for v in [v for v, _ in k['ok']] + k['odd']:
                why = dict(k['ok']).get(v, '')
                at = k['found'][v]
                parts.append(f'{v:g}{f" ({why})" if why else ""}: {", ".join(at[:2])}{f" 외 {len(at) - 2}곳" if len(at) > 2 else ""}')
            more = f' / 외 {len(parts) - 6}개 값' if len(parts) > 6 else ''
            dup = f' (같은 자리에 겹친 {k["stacked"]}개는 뺌)' if k['stacked'] else ''
            L.append(f'| {cell(k["file"])} | {cell(k["name"])} | {k["count"]:g}{dup} | {cell(" / ".join(parts[:6]) + more)} | {k["verdict"]} |')
    if lost:
        L += ['', '서류에서 같은 이름의 개수를 찾지 못한 기호: ' + ', '.join(f'{cell(k["name"])} {k["count"]:g}개' for k in lost[:10])]
    return '\n'.join(L)
