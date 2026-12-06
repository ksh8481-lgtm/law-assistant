"""평면도 수량집계표 항목 중 위치조서가 없는 것(포장·차선도색·표지판 등)을 내역서와 대조한다.
이름이 도면과 내역서에서 다르게 적히는 일이 많으므로(ASP포장 = 아스팔트 포장, 아스콘 = 아스팔트) 아래 규칙으로만 짝짓고, 애매하면 대조하지 않고 참고 줄만 보여 준다.
 1) 줄 이름: 도면 항목 이름의 핵심 단어 모음이 내역서 줄 이름의 핵심 단어 모음과 **똑같고** 단위 분류(길이·면적·부피·개수)가 같은 줄이 하나일 때 수량을 맞춘다.
 2) 구간 제목: 내역서의 공종 제목 줄('1.아스팔트 포장(TYPE-1)') 이름이 같고, 그 구간에서 단위 분류가 같은 줄이 **두 줄 이상 같은 수량**이면 그 수량(표층·기층·택코팅이 모두 같은 면적)을 구간 수량으로 본다.
 3) 구간 제목이 도면 이름의 일부이고 나머지 단어('백색실선')가 줄 이름·규격에 들어 있는 줄이 하나면(차선도색 구간의 '백색실선' 줄) 그 줄과 맞춘다.
단위 분류가 다르면(도면 m, 내역서 ㎡) 수량을 비교하지 않고 줄만 참고로 보인다. 계산해서 단위를 바꾸지 않는다(폭·두께를 도면 표에서 알 수 없다)."""
import json
import logging
import os
import re

import plan_quantities as pq

SKIP_SHEETS = ('일위대가', '집계', '단가', '산근', '총공사비', '원가계산')
_LEX = sorted(['및', '아스팔트', '절삭후', '덧씌우기', '콘크리트', '차선도색', '경계석', '표지판', '헐기', '깨기', '철거', '재설치', '이설', '설치'], key=len, reverse=True)
_STOP = {'포장', '공', '시공'}
_GENERIC = {'설치', '철거', '재설치', '이설', '시공', '공', '포장'}
_ALWAYS_DROP = {'및'}                                              # '철거 및 설치'의 '및'은 어느 비교에서도 뺀다


def _plain(s):
    return re.sub(r'[\s·,:;]+', '', str(s or '')).lower()


def _load_aliases():
    """plan_name_aliases.json: 같은말 묶음(첫 말이 대표)과 도면쪽에서 무시할 말. 파일이 없거나 깨졌으면 비워 두고 기본 동작만 한다."""
    try:
        with open(ALIASES_PATH, encoding='utf-8') as f:
            d = json.load(f)
        same = []
        for grp in d.get('같은말', []):
            words = [_plain(w) for w in grp if _plain(w)]
            if len(words) >= 2:
                same += [(w, words[0]) for w in words[1:]]
        same.sort(key=lambda p: -len(p[0]))                         # 긴 말부터 바꿔야 짧은 말이 긴 말의 일부를 먼저 바꾸지 않는다
        ignore = [_plain(x.get('말') if isinstance(x, dict) else x) for x in d.get('도면쪽에서_무시할_말', [])]
        return same, [w for w in ignore if w]
    except (OSError, ValueError, AttributeError, TypeError) as e:
        logging.getLogger(__name__).warning('plan_name_aliases.json 을 읽지 못해 이름 대응표 없이 대조합니다: %s', e)       # 조용히 넘어가면 배포 뒤 대응표가 안 걸려도 알 수 없다
        return [], []


ALIASES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'plan_name_aliases.json')
_SAME, _IGNORE = _load_aliases()


def _canon_words(s, plan_side=False):
    t = _plain(s)
    t = t.replace('아스팔트콘크리트', '아스팔트').replace('아스콘', '아스팔트').replace('asp', '아스팔트').replace('ø', '')
    for a, b in _SAME:
        t = t.replace(a, b)
    if plan_side:
        for w in _IGNORE:
            t = t.replace(w, '')
    return t


def _split(t):
    toks, i, buf = [], 0, ''
    while i < len(t):
        hit = next((w for w in _LEX if t.startswith(w, i)), None)
        if hit:
            if buf:
                toks.append(buf)
                buf = ''
            toks.append(hit)
            i += len(hit)
        else:
            buf += t[i]
            i += 1
    if buf:
        toks.append(buf)
    return toks


def tokens(name, keep_paren=True, drop_stop=True, plan_side=False):
    """핵심 단어 모음(정렬된 튜플). 머리 번호('1.', '가.', '2)')는 뺀다. 흔한 말('포장'·'및'·'공')은 drop_stop 일 때만 뺀다(구간 제목 비교용; 줄 이름 비교에서는 남겨 '아스콘'과 '아스팔트 포장'이 섞이지 않게 한다). 괄호 안은 keep_paren 일 때만 단어로 넣는다."""
    s = re.sub(r'^\s*(?:[0-9]+|[가-힣A-Za-z])\s*[.)]\s*', '', str(name or ''))
    main = re.sub(r'\([^)]*\)', ' ', s)
    inner = ' '.join(re.findall(r'\(([^)]*)\)', s)) if keep_paren else ''
    def build(ps):
        out = []
        for part in (main, inner):
            out += [w for w in _split(_canon_words(part, ps)) if w and w not in _ALWAYS_DROP and not (drop_stop and w in _STOP)]
        return tuple(sorted(out))
    res = build(plan_side)
    if plan_side and _IGNORE and (not res or set(res) <= _GENERIC):               # 무시할 말을 빼고 나면 '설치' 같은 흔한 말만 남는 이름('앙카설치')은 빼지 않는다(아무 '설치' 줄과 같아지지 않게)
        res = build(False)
    return res


def bill_lines(tables):
    """내역서 표들 -> 줄 목록. 각 줄에 소속 구간(바로 위 제목 줄)을 붙인다. 일위대가·집계 시트는 뺀다."""
    out = []
    for t in tables or []:
        sheet = str(t.get('sheet') or '')
        if any(k in re.sub(r'\s+', '', sheet) for k in SKIP_SHEETS):
            continue
        head = ''
        for r in t.get('rows') or []:
            name = (r.get('name') or '').strip()
            if not name or (r.get('is_total') and not r.get('is_heading')):                 # 소계·합계 줄은 구간 경계로 쓰지 않는다
                continue
            numbered = bool(re.match(r'^\s*(?:[0-9]+|[가-힣A-Za-z])\s*[.)]\s*\S', name))              # '1.아스팔트 포장'·'라.포 장 공' 같은 번호 붙은 제목
            is_head = bool(r.get('is_heading')) or (numbered and not (r.get('unit') or '').strip() and r.get('qty') in (None, 0, 0.0))
            if not is_head and not re.search(r'[0-9A-Za-z가-힣]', name):
                continue
            if is_head:
                head = name
                out.append({'sheet': sheet, 'row': r['row'], 'name': name, 'spec': '', 'unit': '', 'qty': None, 'head': '', 'is_head': True})
            elif r.get('qty') is not None:
                out.append({'sheet': sheet, 'row': r['row'], 'name': name, 'spec': r.get('spec') or '', 'unit': r.get('unit') or '', 'qty': r['qty'], 'head': head, 'is_head': False})
    return out


def _ref(l):
    return {'sheet': l['sheet'], 'row': l['row'], 'name': l['name'], 'spec': l['spec'], 'unit': l['unit'], 'qty': l['qty'], 'head': l['head']}


def _contains(line, word):
    return word in _canon_words(line['name'] + line['spec'])


def _uc(u):
    """단위 분류. 평면도 쪽 분류(pq.unit_class)는 위치조서 열 때문에 '식'·'경간'을 개수로 묶지만, 내역서와는 '1식'이나 '경간'(구간 수)이 개수(EA)와 같은 양이 아니므로 따로 둔다."""
    n = re.sub(r'\s+', '', str(u or ''))
    if n in ('식', '일식', '경간', '공', '회', '구간'):
        return 'other:' + n
    return pq.unit_class(u)


def _strip_units(s):
    s = str(s)
    if not re.search(r'\d\s*(?:mm|cm|m)?\s*[x×]\s*\d', s, re.I):                        # 가로x세로 규격에서만 단위를 뗀다('25m'와 '25'는 같은 규격으로 보지 않는다)
        return s
    return re.sub(r'(?<=\d)\s*(?:mm|cm|m)(?![a-z가-힣])', '', s, flags=re.I)             # '2.5M x 2.5M' 과 '2.5X2.5' 는 같은 규격


def _spec_free(item):
    sp = str(item.get('spec') or '').strip()
    return not sp or bool(re.match(r'(?i)^t\s*=', sp))


def _spec_ok(item, line):
    sp = str(item.get('spec') or '').strip()
    if not sp or re.match(r'(?i)^t\s*=', sp):                                  # 두께(T=5mm)·빈 규격은 이름 짝짓기에 쓰지 않는다. 그 밖의 규격(D500, TYPE-A)은 줄 이름·규격에 있어야 한다
        return True
    return pq._spec_in(_strip_units(sp), _strip_units(line['name'] + ' ' + line['spec']))


def _verdict(item, qty):
    return '일치' if abs(qty - item['qty']) <= pq._tol(item['raw']) else '다름'


def match_item(item, lines):
    """도면 항목 하나 -> {'verdict': '일치'|'다름'|'', 'lines': [...], 'note': 문구, 'how': 짝지은 방법} 또는 None(참고할 줄도 없음)."""
    toks = tokens(item['name'], plan_side=True)
    if not toks:
        return None
    uc = _uc(item.get('unit'))
    real = [l for l in lines if not l['is_head']]

    # 1) 줄 이름이 똑같은 줄
    toks_row = tokens(item['name'], drop_stop=False, plan_side=True)
    named = [l for l in real if tokens(l['name'], keep_paren=False, drop_stop=False) == toks_row and _spec_ok(item, l)]
    same = [l for l in named if uc and _uc(l['unit']) == uc]
    if len(same) == 1:
        return {'verdict': _verdict(item, same[0]['qty']), 'lines': [_ref(same[0])], 'how': '내역서 줄 이름이 같음', 'note': ''}
    if len(same) > 1:
        tot = sum(l['qty'] for l in same)
        v = '일치' if abs(tot - item['qty']) <= pq._tol(item['raw']) else ''
        return {'verdict': v, 'lines': [_ref(l) for l in same], 'how': '같은 이름 여러 줄의 합계', 'note': '' if v else f'같은 이름의 줄이 {len(same)}개라 하나로 정할 수 없고 합계({_num(tot)})도 도면과 다름'}
    if named:
        return {'verdict': '', 'lines': [_ref(l) for l in named[:5]], 'how': '내역서 줄 이름이 같음', 'note': '내역서 단위가 달라(도면 %s) 수량을 비교하지 않음' % (item.get('unit') or '단위 없음')}

    # 2) 구간 제목이 같은 구간
    heads = [l for l in lines if l['is_head'] and tokens(l['name'], keep_paren=False) == toks and _spec_free(item)]      # 구간 제목에는 규격이 없으므로 규격(2.5X2.5 등)이 있는 항목은 구간으로 짝짓지 않는다
    found = []
    for h in heads:
        sect = _section(lines, h)
        sec = [l for l in sect if uc and _uc(l['unit']) == uc and l['qty'] and l['qty'] > 0]
        groups = {}
        for l in sec:
            groups.setdefault(round(l['qty'], 6), []).append(l)
        if len(sec) >= 2:
            found.append((h, sec, groups))
    if len(found) == 1:                                                        # 같은 이름의 제목이 여럿이면(예: 3곳의 '아스팔트') 같은 단위 줄이 2개 이상 있는 구간이 하나일 때만 쓴다
        h, sec, groups = found[0]
        if len(groups) == 1:                                                   # 구간의 같은 단위 줄이 모두 같은 수량일 때만 구간 수량으로 본다(수량이 섞인 구간에서 우연히 같은 값을 고르지 않는다)
            g = next(iter(groups.values()))
            return {'verdict': _verdict(item, g[0]['qty']), 'lines': [_ref(l) for l in g[:6]], 'how': f'내역서 구간 "{h["name"]}"의 {len(g)}줄이 같은 수량', 'note': ''}
        return {'verdict': '', 'lines': [_ref(l) for l in sec[:6]], 'how': f'내역서 구간 "{h["name"]}"', 'note': '구간 안에서 같은 단위의 줄 수량이 서로 달라 하나로 정할 수 없음'}

    # 3) 구간 제목이 도면 이름의 일부이고 남은 단어가 줄에 있는 경우(차선도색 구간의 '백색실선' 줄). 후보가 모든 구간을 통틀어 하나일 때만 쓴다
    cands = []
    for h in [l for l in lines if l['is_head']]:
        ht = tokens(h['name'], keep_paren=False)
        if not ht or not set(ht) < set(toks):
            continue
        extra = list(toks)
        for w in ht:
            extra.remove(w)
        cands += [(h, l) for l in _section(lines, h) if extra and all(_contains(l, w) for w in extra)]
    if cands:
        ok = [(h, l) for h, l in cands if uc and _uc(l['unit']) == uc]
        h0 = cands[0][0]
        if len(ok) == 1 and len(cands) == 1:
            return {'verdict': _verdict(item, ok[0][1]['qty']), 'lines': [_ref(ok[0][1])], 'how': f'내역서 구간 "{ok[0][0]["name"]}"의 같은 종류 줄', 'note': ''}
        return {'verdict': '', 'lines': [_ref(l) for _, l in cands[:4]], 'how': f'내역서 구간 "{h0["name"]}"' + (' 등' if len({id(h) for h, _ in cands}) > 1 else ''),
                'note': ('내역서 단위가 달라(도면 %s) 수량을 비교하지 않음' % (item.get('unit') or '단위 없음')) if not ok else '같은 종류의 줄이 여럿(또는 여러 구간)이라 하나로 정할 수 없음'}
    return None


def _section(lines, head):
    i = lines.index(head)
    out = []
    for l in lines[i + 1:]:
        if l['is_head']:
            break
        out.append(l)
    return out


def _num(v):
    return ('%f' % v).rstrip('0').rstrip('.')


def compare_to_bill(plan_rows, bill_tables):
    """pq.compare 가 위치조서에서 짝을 못 찾은 항목들에 'bill' 칸을 채운다. 반환: 짝지어진(참고 포함) 항목 수."""
    lines = bill_lines(bill_tables)
    n = 0
    for r in plan_rows:
        if r.get('location') is not None:
            continue
        m = match_item({'name': r['name'], 'spec': r['spec'], 'unit': r['unit'], 'qty': r['qty'], 'raw': r['raw']}, lines) if lines else None
        if m:
            r['bill'] = m
            n += 1
    return n
