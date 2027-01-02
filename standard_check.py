"""기준값 ↔ 설계값 나란히 보기, 옛 기준·옛 기관 이름 찾기.

- 대조와 계산에는 AI 를 쓰지 않는다. 그림으로 된 표만 AI 가 글자를 옮겨 적고(image_tables.py) 위치에 '(그림)'이라고 밝힌다.
- 기준값은 코드에 적어 두지 않고 기준 원문에서 그때 읽는다. 원문에서 못 읽으면 그 항목은 대조하지 않고 밝힌다.
- 기준마다 적용 조건이 있어 '위반'이라고 하지 않는다. 값과 위치를 나란히 보이고, 다르면 '확인 필요'라고만 한다.
- 표는 글자 순서가 뒤섞여 나오므로 PDF 는 글자 위치로, 한글·워드는 표의 칸 번호로 줄과 칸을 맞춘다. 짝이 분명하지 않으면 버린다.
"""
import re
import time

import doc_tables
import image_tables
import kcsc_live
import port_standards

MAX_SECONDS = 90
IMAGE_SECONDS = 240
MAX_LOCS = 6
_N = r'\d+(?:\.\d+)?'
_NUMBER = re.compile(rf'^{_N}$')
_flat = lambda s: re.sub(r'\s+', '', s or '')


# ------------------------------------------------------------------ 서류를 줄로 읽기
def page_rows(words, gap=4):
    """PDF 낱말 -> 같은 높이끼리 묶은 줄 [[(왼쪽, 오른쪽, 글자), ...]]"""
    out, cur, y = [], [], None
    for c, x0, x1, t in sorted(((w[1] + w[3]) / 2, w[0], w[2], w[4]) for w in words):
        if y is None or c - y > gap:
            if cur:
                out.append(sorted(cur))
            cur, y = [], c
        cur.append((x0, x1, t))
    if cur:
        out.append(sorted(cur))
    return out


def _page(name, loc, rows, tol=25):
    """줄(글자 위치 포함) -> 대조에 쓸 쪽 하나. 글자 위치는 표를 읽고 바로 버린다(메모리)."""
    p = dict(file=name, loc=loc, rows=rows, tol=tol, lines=[' '.join(t for _, _, t in r) for r in rows])
    p['facts'], p['rows'] = _facts(p), []
    return p


def _grid_rows(items):
    """[글 또는 [(열, 너비, 칸 글자)]] -> 위치가 붙은 줄. 칸 하나를 폭 100 으로 본다."""
    return [[(0, 1000, x)] if isinstance(x, str) else [(c * 100, (c + w) * 100, t) for c, w, t in x if t] for x in items]


def _segments(path):
    """한글·워드 -> [(위치, 줄들)]. 쪽 번호를 알 수 없어 전체에서 몇 % 지점인지 적는다. 표는 중간에서 자르지 않는다."""
    parts, cur, size = [], [], 0
    for kind, v in doc_tables.blocks(path):
        n = len(v) if kind == 'p' else sum(len(c[2]) for r in v for c in r)
        if cur and size + n > 1500:
            parts.append(cur)
            cur, size = [], 0
        cur += [v] if kind == 'p' else [r for r in v if any(c[2] for c in r)]
        size += n
    if cur:
        parts.append(cur)
    return [(f'전체의 {round(100 * i / len(parts))}% 지점', _grid_rows(x)) for i, x in enumerate(parts)]


def read(path, name, deadline=None):
    """-> (쪽들, 다 읽었는지, 그림으로 된 쪽 [(이름, 위치, PNG 를 만드는 함수)])."""
    low = path.lower()
    if low.endswith(('.hwp', '.hwpx', '.docx')):
        out = [_page(name, loc, rows, 45) for loc, rows in _segments(path)]
        return out, True, image_tables.pictures(path, name)
    if not low.endswith('.pdf'):
        import doc_consistency
        return [_page(name, x['loc'], _grid_rows([q for q in (re.sub(r'\s+', ' ', q).strip() for q in x['text'].split('\n')) if q])) for x in doc_consistency.sections(path, name)], True, []
    import pymupdf
    out, scans, mixed = [], [], []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            if deadline and time.time() > deadline:
                return out, False, mixed + scans
            p = _page(name, f'{i + 1}쪽', page_rows(page.get_text('words', flags=pymupdf.TEXTFLAGS_WORDS & ~pymupdf.TEXT_PRESERVE_IMAGES)))
            out.append(p)
            text = ''.join(p['lines'])
            if not p['facts'] and (len(_flat(text)) < 60 or re.search(r'안전율|마찰계수|허용월파|피복 ?두께|[Ff]\.?[Ss] ?=', text)):
                area = image_tables.scan_area(page)
                task = (name, f'{i + 1}쪽(그림)', lambda i=i: image_tables.page_png(path, i))
                if area > .5 and len(_flat(text)) < 60:
                    scans.append(task)
                elif area > .15 and len(_flat(text)) >= 60:
                    mixed.append(task)
            page = None
            if i % 10 == 9:
                pymupdf.TOOLS.store_shrink(100)                    # PDF 가 쥐고 있는 그림·글꼴을 놓는다
    return out, True, mixed + scans


# ------------------------------------------------------------------ 기준값(원문에서 읽는다)
def _quote(code, pattern):
    """기준 원문에서 pattern 을 찾아 (조항 제목, match). 없으면 None."""
    try:
        doc = kcsc_live._document(code)
    except Exception as e:
        print(f'[standard_check] {code} 원문을 읽지 못함: {type(e).__name__}')
        return None
    for title, body in doc['clauses']:
        m = re.search(pattern, body)
        if m:
            return title, m
    return None


def _cite(code, title):
    n = re.match(r'[\d.]+', title or '')
    return f"{kcsc_live.label(code)}{' ' + n[0].rstrip('.') if n else ''}"


# ------------------------------------------------------------------ 서류에서 값 찾기
def frictions(pages):
    """-> (재료 짝별 값 {짝: {값: [위치]}}, 계산에 쓴 μ [(값, 안전율 또는 None, 위치)])"""
    pairs, used = {}, []

    def add(a, b, v, p):
        if 0.05 <= float(v) <= 1.5:
            pairs.setdefault((a + '와 ' + b), {}).setdefault(float(v), []).append(_loc(p))
    for p in pages:
        for i, line in enumerate(p['lines']):
            found = re.findall(r'(콘크리트|사석|매트|암반)[와과]\s*(콘크리트|사석|암반)', line)
            m = re.search(rf'(콘크리트|사석|매트)[와과]\s*(콘크리트|사석|암반)\s*[:=|]?\s*({_N})(?!\s*(?:[~∼%]|\d))', line)
            if m and len(found) == 1:
                add(m[1], m[2], m[3], p)
            elif len(found) >= 2:                                 # 가로 표: 머리글 아래 '마찰계수 0.5 0.6 …' 줄
                for below in p['lines'][i + 1:i + 3]:
                    if re.match(r'마\s*찰\s*계\s*수', below):
                        vals = re.findall(_N, below)
                        if len(vals) == len(found):
                            for (a, b), v in zip(found, vals):
                                add(a, b, v, p)
                        break
        for f in _facts(p):
            if f['mu'] is not None and 0.05 <= f['mu'] <= 1.5:
                used.append((f['mu'], f['fs'], _loc(p)))
    return pairs, used


_KIND = re.compile(r'(직선|원호|평면|쐐기|내적|블록간)?(활동|전도|지지력|인발|인장|전단|파단)|(전체)(?:및복합)?안정|(비탈면|사면)(?:의)?안정')
_STATES = (('지진', '지진'), ('건기', '건기'), ('우기', '우기'), ('강우', '우기'), ('단기', '단기'), ('시공중', '단기'), ('상시', '평상시'), ('파압', '평상시'), ('장기', '평상시'))


def _kind(flat):
    """줄에서 무엇을 검토하는지. 둘 이상이 섞인 줄이면 ''."""
    ks = {('사면' if m[4] or m[1] == '원호' and m[2] == '활동' else '전체안정' if m[3] else (m[1] or '') + m[2]) for m in _KIND.finditer(flat)}
    return ks.pop() if len(ks) == 1 else ''


def _state(flat):
    hit = [v for w, v in _STATES if w in flat and not (w == '상시' and '비상시' in flat)]
    return hit[0] if len(set(hit)) == 1 else ''


def _facts(p):
    """쪽에 적힌 계산 안전율 -> [{'kind','state','mu','fs','allow'}]. 표(머리글 아래 숫자)와 'F.S = 2.31 > 1.5' 꼴을 읽는다."""
    if 'facts' in p:
        return p['facts']
    out, kind, state, heads, left, order = [], '', '', None, 0, []
    for i, row in enumerate(p['rows']):
        line = _flat(p['lines'][i])
        states = [w for w in re.findall(r'지진시?|(?<!비)상시|건기|우기', line)]
        if len(states) >= 2 and not _NUMBER.search(line):            # '상시  지진시' 처럼 옆으로 나란한 머리글
            order, state = [_state(w) for w in states], ''
        cells = [((a + b) / 2, _flat(t)) for a, b, t in row]
        new = {}
        for j, (x, t) in enumerate(cells):
            if re.fullmatch(r'[μµ]|마찰계수', t):
                new.setdefault('mu', x)
            elif re.fullmatch(r'(?:허용|기준)(?:안전율|값|치)?(?:\(.*\))?', t) and (t not in ('허용', '기준') or heads and left and not out_row(cells)) or t == '안전율' and j and cells[j - 1][1] in ('허용', '기준'):
                new.setdefault('allow', x)                         # 계산한 안전율이 아니라 서류가 정한 기준
            elif re.fullmatch(r'F\.?[sS]\.?|S\.?F\.?|(?:계산|산정|최소|적용)?안전율(?:\(.*\))?|F\.?S\.?\(?안전율\)?', t):
                new.setdefault('fs', x)
            elif heads and left and re.fullmatch(r'(?:계산|산정|검토)(?:값|치|결과)?', t):
                new.setdefault('fs', x)                            # 두 줄 머리글: '안전율' 아래의 '계산값·허용값'
        if 'fs' in new and (len(cells) >= 3 or heads and left) and not out_row(cells):
            heads, left = {**({'mu': heads['mu']} if heads and 'mu' in heads and left else {}), **new}, 14
            continue
        numbers = [(x, float(t)) for x, t in cells if _NUMBER.match(t)]
        if heads and left:
            left -= 1
            got = {}
            for h, x in heads.items():
                near = min(((abs(a - x), v) for a, v in numbers), default=(999, 0))
                if near[0] < p.get('tol', 25):
                    got[h] = near[1]
            if 'fs' in got and not _bare_criteria(line):
                words = ' '.join(t for _, t in cells if not _NUMBER.match(t))
                out.append(dict(kind=_kind(_flat(words)) or ('활동' if 'mu' in got and kind in ('', '활동') else kind), state=_state(_flat(words)) or state, mu=got.get('mu'), fs=got['fs'], allow=got.get('allow')))
                continue
        many = list(re.finditer(rf'(?<![가-힣])(?:F\.?[Ss]\.?|S\.?F\.?|안전율)(?:\([^)]{{0,12}}\))?[:=].{{0,120}}?({_N})(?:≥|≧|>|＞|<|＜|≤)(?:F\.?[sSaA]\.?a?|허용안전율|기준안전율)?=?({_N})', line))
        if re.search(r'필요|N\.?G|보강(?:후|전)', line) and many and float(many[0][1]) < float(many[0][2]):
            continue                                                 # 서류가 스스로 모자란다고 적고 대책을 정한 중간 계산
        if len(many) > 1:
            for n, m in enumerate(many):
                out.append(dict(kind=_kind(line) or kind, state=order[n] if len(order) == len(many) else '', mu=None, fs=float(m[1]), allow=float(m[2])))
            continue
        m = many[0] if many else re.search(rf'(?<![가-힣])(?:F\.?[Ss]\.?|S\.?F\.?|안전율)(?:\([^)]{{0,12}}\))?[:=](?:[^가-힣]{{0,80}}=)?({_N})()(?:\(?O\.?K\.?\)?|\(?N\.?G\.?\)?)?$', line)
        k, st = _kind(line), _state(line)
        if m:
            out.append(dict(kind=k or kind, state=st or state, mu=None, fs=float(m[1]), allow=float(m[2]) if m[2] else None))
            continue
        if k and len(line) < 45 and re.search(r'검토|계산|안정|에대한', line):
            kind, state, heads, left = k, st, None, 0
        elif re.search(r'(?:지지력|침하|응력|부등침하|편심)[^.]{0,8}(?:검토|계산)', line) and len(line) < 45:
            kind, heads, left = '', None, 0
        elif st and len(line) < 40:
            state = st
    return out


def out_row(cells):
    """숫자만 든 칸이 있으면 머리글이 아니라 값이 적힌 줄."""
    return any(_NUMBER.match(t) for _, t in cells)


def _bare_criteria(line):
    return bool(re.search(r'기준안전율|허용안전율|이상$', line))


def _loc(p):
    return (p['file'], p['loc'])


def _locs(ls):
    by = {}
    for f, l in ls:
        if l not in by.setdefault(f, []):
            by[f].append(l)
    return ' / '.join(f"{f} {', '.join(v[:MAX_LOCS])}{f' 외 {len(v) - MAX_LOCS}곳' if len(v) > MAX_LOCS else ''}" for f, v in by.items())


# ------------------------------------------------------------------ 대조 항목
OK, SEE, INFO = '🟢 기준과 맞음', '🟡 확인 필요', '⚪ 참고'


def safety_rows(facts, title, need, std, eased=None, eased_std=''):
    """facts: [(fact, 위치)]. need: 평상시 기준. eased: 지진 시(또는 조건에 따라 낮아지는) 기준.
    - 지진 시라고 적힌 값은 eased 와 견준다. 때를 알 수 없는 값이 두 기준 사이에 있으면 '참고'."""
    if not facts:
        return []
    bad, unsure = [], []
    for f, l in facts:
        limit = eased if f['state'] == '지진' and eased is not None else need
        if f['fs'] < limit:
            (unsure if eased is not None and f['fs'] >= eased and f['state'] != '평상시' else bad).append((f, l))
    low = min(f['fs'] for f, _ in facts)
    note = ''
    if bad:
        note = f'기준보다 작은 곳: {_locs([l for _, l in bad])}. 어떤 경우의 계산인지와 적용한 기준을 확인하십시오.'
        if all(f['allow'] is not None and f['allow'] <= f['fs'] for f, _ in bad):
            note += ' 서류에는 더 낮은 허용값이 적혀 있습니다. 그 허용값이 맞는 경우인지 확인하십시오.'
    elif unsure:
        note = f'{_locs([l for _, l in unsure])}: 평상시 기준보다 작고 {eased_std or "지진 시"} 기준보다는 큽니다. 어떤 경우의 계산인지 확인하십시오.'
    return [(title, f"{len(facts)}곳 가운데 가장 작은 값 {low:g} — {_locs([l for f, l in facts if f['fs'] == low])}", std, SEE if bad else INFO if unsure else OK, note)]


# 구조물별 기준안전율 표: 검토 항목 이름 뒤의 두 숫자가 평상시·지진 시
WALLS = [('콘크리트옹벽', r'(?:콘크리트|역T형|L형|L자형|중력식|반중력식|캔틸레버식?|부벽식)옹벽', 'KDS118005'), ('돌망태옹벽', r'(?:돌망태|개비온)옹벽', 'KDS118015'),
         ('보강토옹벽', r'보강토옹벽', 'KDS118010'), ('돌(블록)쌓기옹벽', r'(?:돌|블록|\(블록\)|석축)쌓기옹벽', 'KDS118025')]
_WALL_KINDS = {'활동': r'(?:저면 ?)?활 ?동(?:\(sliding\))?', '전도': r'전 ?도(?:\(overturning\))?', '지지력': r'지 ?지 ?력(?:\([^)]*\))?', '전체안정': r'전체 ?(?:및 복합 ?)?안정성(?:\([^)]*\))?'}


def _walls(flat):
    return {n for n, pat, _ in WALLS if re.search(pat, flat, re.I)}


def wall_context(pages):
    """쪽마다 어느 옹벽의 계산인지. 옹벽 이름이 하나만 나온 쪽이 있으면 그 뒤 15쪽까지 같은 옹벽으로 본다. -> [이름 또는 '']"""
    out, now, left, name = [], '', 0, None
    for p in pages:
        if p['file'] != name:
            now, name = '', p['file']
        found = _walls(_flat(' '.join(p['lines'])))
        if len(found) == 1:
            now, left = next(iter(found)), 15
        elif found:
            now = ''
        elif any(len(_flat(x)) < 30 and re.match(r'(?:제?\d+[장절]?|[가-하])?[.)\d\s]*\S{0,12}(?:방파제|이안제|비탈면|사면|앵커|네일|교량|암거|맨홀|안벽|물양장|가시설|흙막이|파라펫)\S{0,6}\s*(?:안정|설계|검토|계산|구조)', x) for x in p['lines']):
            now, left = '', 0                                       # 다른 구조물의 제목이 나오면 옹벽 계산은 끝난 것으로 본다
        elif left:
            left -= 1
        out.append(now if left else '')
    return out


def wall_rows(pages, port=False):
    ctx, rows, missed, lost = wall_context(pages), [], [], []
    names = _walls(_flat(' '.join(x for p in pages for x in p['lines'])))
    for name, _, code in WALLS:
        mine = [(f, _loc(p)) for p, c in zip(pages, ctx) if c == name for f in _facts(p) if f['kind'] in _WALL_KINDS]
        for kind, pat in _WALL_KINDS.items():
            fs = [x for x in mine if x[0]['kind'] == kind]
            if not fs:
                continue
            q = _quote(code, rf'(?:^|\| ?|율 )(?:외적 ?안정 \| )?{pat} \| ({_N})(?: ?/ ?{_N}\*?)? \| ({_N})')
            if q:
                got = safety_rows(fs, f"{name} {'전체 안정' if kind == '전체안정' else kind} 안전율", float(q[1][1]), f'평상시 {float(q[1][1]):g} 이상, 지진 시 {float(q[1][2]):g} 이상 ({_cite(code, q[0])})', float(q[1][2]))
                if port and got[0][3] == SEE and all(f['allow'] is not None and f['allow'] <= f['fs'] for f, _ in fs):
                    got = [got[0][:3] + (INFO, got[0][4] + ' 항만 구조물로 보고 항만 기준의 안전율을 쓴 것일 수 있습니다.')]
                rows += got
            else:
                missed.append(f'{name} {kind} 안전율')
    if len(names) > 1:
        lost = [p for p, c in zip(pages, ctx) if not c and any(f['kind'] in ('활동', '전도') for f in _facts(p))]
        if lost:
            missed.append(f'어느 옹벽의 계산인지 정하지 못한 안전율({_locs([_loc(p) for p in lost])})')
    return rows, missed


def slope_rows(pages):
    """비탈면(사면) 안정해석 안전율과 비탈면 경사."""
    rows, missed = [], []
    groups = {}
    for p in pages:
        flat = _flat(' '.join(p['lines']))
        cut, fill = bool(re.search(r'깎기|절토|절취', flat)), bool(re.search(r'쌓기(?!옹벽)|성토', flat))
        for f in _facts(p):
            if f['kind'] in ('사면', '전체안정') and not _walls(flat) and re.search('비탈면|사면(?!석)|깎기|쌓기|절토|성토', flat) and not re.search('방파제|이안제|안벽|물양장', flat):
                groups.setdefault('깎기' if cut and not fill else '쌓기' if fill and not cut else '', []).append((f, _loc(p)))
    table = {'깎기': ('4\\.3-3', '깎기'), '쌓기': ('4\\.3-1', '쌓기')}
    std = {}
    for k, (no, _) in table.items() if groups else ():
        q = _quote('KDS117005', rf'표 {no}.{{0,60}}?건기 \| ({_N}).{{0,40}}?우기 \| ({_N})')
        if q:
            std[k] = (float(q[1][1]), float(q[1][2]), _cite('KDS117005', q[0]))
    if groups and len(std) < 2:
        missed.append('비탈면 안전율')
    elif groups:
        for g, fs in groups.items():
            use = [std[g]] if g else list(std.values())
            dry, wet = max(x[0] for x in use), min(x[1] for x in use)
            text = f"건기 {dry:g} 이상, 우기 {' 또는 '.join(sorted({f'{x[1]:g}' for x in use}))} 이상 ({', '.join(x[2] for x in use)})"
            quake = [x for x in fs if x[0]['state'] in ('지진', '단기')]
            fs = [x for x in fs if x not in quake]
            fs = [(dict(f, state='평상시' if f['state'] == '건기' else '지진' if f['state'] == '우기' else ''), l) for f, l in fs]        # 우기 값은 낮은 기준과 견준다
            rows += safety_rows(fs, f"비탈면 안전율{f'({g})' if g else ''}", dry, text, wet, '우기')
            if quake:
                missed.append(f'비탈면의 지진 시·단기 안전율({_locs([l for _, l in quake])})은 조건이 따로 있어 원문을 직접 확인')
    # 경사
    grades = {}
    for p in pages:
        for line in p['lines']:
            f = _flat(line)
            soils = {'풍화암' if w in ('풍화암', '리핑암') else '토사' if w == '토사' else '쌓기' for w in re.findall(r'풍화암|리핑암|토사|쌓기|성토', f)}
            found = re.findall(rf'1:({_N})(?!\d|:)', f)
            found = [x for x in found if float(x) <= 3]            # 그보다 완만한 것은 층따기·배수 물매 같은 다른 경사
            if len(soils) == 1 and found and re.search(r'경사|비탈|깎기|절토|쌓기|성토|기울기|구배', f) and not re.search(r'이상|이하|표준|기준|옹벽|배합|모르[타터]|시멘트|준설|축척', f):
                grades.setdefault(soils.pop(), []).append((min(map(float, found)), _loc(p)))
    pats = {'풍화암': (rf'표 4\.1-3.*?풍화암 \| - \| 1:({_N})', '깎기 풍화암'), '토사': (rf'표 4\.1-3.*?밀실한 것 \| 5 이하 \| 1:({_N})', '깎기 토사(가장 급한 값)'), '쌓기': (rf'표 4\.1-1.*?0～5 \| 1:({_N})', '쌓기(가장 급한 값)')}
    for soil, vs in grades.items():
        q = _quote('KDS117005', pats[soil][0])
        if not q:
            missed.append('비탈면 경사')
            continue
        need, steep = float(q[1][1]), min(v for v, _ in vs)
        rows.append((f'비탈면 경사({pats[soil][1].split("(")[0]})', f'가장 급한 값 1:{steep:g} — {_locs([l for v, l in vs if v == steep])}', f"표준경사 1:{need:g} ({_cite('KDS117005', q[0])}, {pats[soil][1]})", SEE if steep < need else OK,
                     '표준경사보다 급합니다. 안정해석으로 정한 경사이면 써도 됩니다. 안정해석 결과가 있는지 확인하십시오.' if steep < need else '표준경사는 흙의 종류와 높이에 따라 더 완만해질 수 있습니다.'))
    return rows, missed


def anchor_rows(pages):
    """앵커·네일·록볼트의 인발·인장·전단 안전율."""
    rows, missed, got = [], [], {}
    for p in pages:
        flat = _flat(' '.join(p['lines']))
        kinds = {n for n, pat in (('네일', '네일'), ('록볼트', '록볼트|락볼트|rockbolt'), ('앵커', '앵커|앙카|anchor')) if re.search(pat, flat, re.I)}
        for f in _facts(p):
            if len(kinds) == 1 and f['kind'] in ('인발', '인장', '전단'):
                k = next(iter(kinds))
                use = '' if k != '앵커' else '가설' if re.search('가설앵커|임시앵커|제거식', flat) and '영구앵커' not in flat else '영구' if '영구앵커' in flat and '가설앵커' not in flat else '?'
                got.setdefault((k, '인발' if f['kind'] == '인발' else '인장·전단', use), []).append((f, _loc(p)))
    pats = {('네일', '인발'): ('KDS117015', rf'네일의 극한인발력 \| 평상 ?시 \| ({_N}) \| 지진 ?시 \| ({_N})'), ('네일', '인장·전단'): ('KDS117015', rf'네일의 인장 및 전단 \| 평상 ?시 \| ({_N}) \| 지진 ?시 \| ({_N})'),
            ('록볼트', '인장·전단'): ('KDS117015', rf'보강재의 인장강도 \| 평상 ?시 \| ({_N}) \| 지진 ?시 \| ({_N})'),
            ('앵커', '인발'): ('KDS116000', rf'가설앵커 \| 2년 미만 \| ({_N}) \| 영구앵커 \| 평상시 \| 2년 이상 \| ({_N}) \| 지진시 \| 2년 이상 \| ({_N})')}
    for (k, kind, use), fs in got.items():
        if (k, kind) not in pats:
            missed.append(f'{k} {kind} 안전율(기준 표에 같은 항목이 없음)')
            continue
        code, pat = pats[(k, kind)]
        q = _quote(code, pat)
        if not q:
            missed.append(f'{k} {kind} 안전율')
        elif k == '앵커':
            temp, perm, quake = (float(q[1][i]) for i in (1, 2, 3))
            std = f'영구 {perm:g} 이상(지진 시 {quake:g}~), 가설 {temp:g} 이상 ({_cite(code, q[0])})'
            rows += safety_rows(fs, f"{'가설 ' if use == '가설' else '영구 ' if use == '영구' else ''}앵커 인발 안전율", temp if use == '가설' else perm, std, None if use == '가설' else quake if use == '영구' else temp, '' if use == '영구' else '가설앵커')
        else:
            rows += safety_rows(fs, f'{k} {kind} 안전율', float(q[1][1]), f'평상시 {float(q[1][1]):g} 이상, 지진 시 {float(q[1][2]):g} 이상 ({_cite(code, q[0])})', float(q[1][2]))
    return rows, missed


def covers(pages):
    """-> [(mm, 수중에서 치는지, 줄, 위치)] 피복두께로 적힌 값. 허용오차·간격재 줄은 뺀다."""
    out = []
    for p in pages:
        near = 0                                                  # '피복두께 (mm)' 머리글 아래 몇 줄
        for line in p['lines']:
            f = _flat(line)
            if re.search(r'오차|간격재|스페이서|규정하는|아스팔트|토피', f):
                near = 0
                continue
            m = re.search(rf'피복(?:두께)?[^\d]{{0,20}}?({_N})(mm|㎜|cm|㎝)', f, re.I) if '피복' in f and '피복석' not in f else None
            v = None
            if m:
                v = float(m[1]) * (10 if m[2].lower() in ('cm', '㎝') else 1)
            elif re.search(r'피복두께\((?:mm|㎜)\)', f, re.I):
                near = 5
                continue
            elif near:
                near -= 1
                m = re.search(r'(?:콘크리트|치기|부재|벽|슬래브|기초|기둥|보)\D{0,12}(\d{2,3})(?:\D|$)', f)
                v = float(m[1]) if m else None
            if v and 10 <= v <= 200:
                out.append((v, bool(re.search('수중', f)), f, _loc(p)))
    return out


def cover_rows(pages, port):
    got = covers(pages)
    if not got:
        return [], []
    rows = []
    if port:
        q = _quote('KDS641020', rf'ES1, ES2 \| ({_N})mm.*?ES3 \| ({_N})mm.*?ES4 \| ({_N})mm')
        q2 = _quote('KDS641020', rf'프리캐스트 콘크리트 그 외 부재 \| ({_N})mm')
        if not q or not q2:
            return [], ['피복두께']
        lo, mid, hi, pre = float(q[1][1]), float(q[1][2]), float(q[1][3]), float(q2[1][1])
        std = f"현장치기: 바닷바람 {lo:g}, 늘 잠김 {mid:g}, 물이 드나드는 곳 {hi:g}mm 이상, 공장제작 {pre:g}mm 이상 ({_cite('KDS641020', q[0])} 해설 표)"
    else:
        q = _quote('KDS142050', rf'D19 이상의 철근 ({_N})mm')
        q2, q3 = _quote('KDS142050', rf'D16 이하의 철근, 지름 16mm 이하의 철선 ({_N})mm'), _quote('KDS142050', rf'영구히 흙에 묻혀 있는 콘크리트 ({_N})mm')
        if not (q and q2 and q3):
            return [], ['피복두께']
        lo, mid, hi, pre = float(q2[1][1]), float(q[1][1]), float(q3[1][1]), None
        std = f"흙에 접하거나 옥외: D16 이하 {lo:g}, D19 이상 {mid:g}mm 이상, 흙에 묻힘 {hi:g}mm 이상 ({_cite('KDS142050', q[0])})"
    by = {}
    for v, _, f, l in got:
        by.setdefault((v, bool(pre and re.search('프리캐스트|공장제작|PC', f))), []).append(l)
    for (v, factory), ls in sorted(by.items()):
        floor, top = (pre, pre) if factory else (lo, hi)
        r = SEE if v < floor else OK if v >= top else INFO
        rows.append((f"철근 피복두께{'(공장제작)' if factory else ''}", f'{v:g}mm — {_locs(ls)}', std, r,
                     '' if r == OK else '표의 가장 작은 값보다도 작습니다. 건물 안쪽 부재처럼 더 작은 값이 허용되는 경우인지 확인하십시오.' if r == SEE and not port else
                     '표의 가장 작은 값보다도 작습니다. 바닷물이나 바닷바람을 받는 부재인지 확인하십시오.' if r == SEE else '놓이는 환경과 철근 지름에 따라 맞을 수도, 모자랄 수도 있습니다. 부재의 위치를 확인하십시오.'))
    return rows, []


_Q = r'(\d*\.\d+)(?:㎥|m3|m³)?(?:/(?:sec|s|m|㎧)(?:[/·ㆍ․.]?(?:sec|s|m))?)?'


def overtopping_rows(pages):
    """월파량: 검토에 쓴 허용값이 기준 표에 있는 값인지, '이내·만족'이라고 적은 값이 같은 쪽의 허용값보다 큰지."""
    allow, wrong = {}, []
    for p in pages:
        here, judged = set(), []
        for line in p['lines']:
            f = _flat(line)
            for m in re.finditer(rf'허용월파량(?:설계)?(?:기준)?(?:은|:)?\(?{_Q}', f):
                here.add(float(m[1]))
            m = re.search(rf'허용월파량[^\d]*(?:\([^)]*\))?[^\d.]*(?:KDS[\d]+\))?[^\d]*{_Q}(?:\(?(?:m3|㎥|m³)|$)', f)
            if m and '이내)' not in f and '초과)' not in f:
                here.add(float(m[1]))
            for m in re.finditer(r'(?<![\d.])(\d*\.\d+)\s*\(\s*(?:허용\s*월파량)?\s*(이내|만족|초과)\s*\)', line):
                judged.append((float(m[1]), m[2]))
            m = re.search(rf'허용월파(만족|초과)\((\d*\.\d+)\)[<>＜＞](\d*\.\d+)', f)
            if m:
                here.add(float(m[2]))
                judged.append((float(m[3]), m[1]))
        here = {v for v in here if 0 < v <= 0.2}
        for v in here:
            allow.setdefault(v, []).append(_loc(p))
        if len(here) == 1:
            a = next(iter(here))
            wrong += [(v, w, a, _loc(p)) for v, w in judged if (v > a if w != '초과' else v <= a)]
    if not allow:
        return [], []
    q1 = _quote('KDS641010', r'배후지의 중요도를 고려한 허용월파량')
    vals = None
    try:
        text = ' '.join(t + ' ' + b for t, b in kcsc_live._document('KDS641010')['clauses'])
        vals = re.search(rf'배후지의 중요도를 고려한 허용월파량.{{0,260}}?({_N}) 정도.{{0,120}}?({_N}) 정도.{{0,60}}?기타 지역 \| ({_N})[〜~～∼]({_N})', text)
    except Exception as e:
        print(f'[standard_check] 월파량 표: {type(e).__name__}')
    rows = []
    if vals and q1:
        a, b, c, d = map(float, vals.groups())
        std = f"민가·공공시설 밀집 {a:g} 정도, 그 밖의 중요한 지역 {b:g} 정도, 기타 {c:g}~{d:g}㎥/m·s ({_cite('KDS641010', q1[0])} 참고 표)"
        for v, ls in sorted(allow.items()):
            known = v in (a, b) or c <= v <= d
            rows.append(('검토에 쓴 허용월파량', f'{v:g} — {_locs(ls)}', std, INFO if known else SEE, '표에 있는 값입니다. 뒤쪽 땅의 쓰임새에 맞는 값을 골랐는지 확인하십시오.' if known else '표에 없는 값입니다. 근거를 확인하십시오.'))
    for v, w, a, l in wrong:
        rows.append(('월파량 판정', f"{v:g} 을(를) '{w}'(으)로 적음 — {_locs([l])}", f'같은 쪽에 적힌 허용값 {a:g}', SEE, f"{v:g} 은(는) {a:g} 보다 {'큽니다' if v > a else '크지 않습니다'}. 판정이나 숫자 가운데 하나가 틀렸는지 확인하십시오."))
    return rows, [] if vals and q1 else ['허용월파량']


def port_rows(pages, other_text=''):
    rows, missed = [], []
    flat = re.sub(r'\s+', '', ' '.join(x for p in pages for x in p['lines']) + ' ' + (other_text or ''))
    # 1) 마찰계수
    pairs, used = frictions(pages)
    q1, q2 = _quote('KDS641010', rf'콘크리트와 사석 \| ({_N})'), _quote('KDS641010', rf'마찰증대용 매트와 사석 \| ({_N})')
    if pairs or used:
        if q1 and q2:
            base, mat = float(q1[1][1]), float(q2[1][1])
            std = f"콘크리트와 사석 {base:g}, 마찰증대용 매트와 사석 {mat:g} ({_cite('KDS641010', q1[0])})"
            q3 = _quote('KDS641010', rf'콘크리트와 콘크리트 \| ({_N})')
            for v, ls in sorted(pairs.get('콘크리트와 사석', {}).items()):
                rows.append(('마찰계수(콘크리트와 사석)', f'{v:g} — {_locs(ls)}', std, OK if v == base else SEE, ''))
            for v in sorted({u[0] for u in used}):
                ls = [u[2] for u in used if u[0] == v]
                if v == base:
                    rows.append(('활동 계산에 쓴 마찰계수', f'{v:g} — {_locs(ls)}', std, OK, ''))
                elif v == mat:
                    has = re.search(r'마찰증대|마찰매트|아스팔트매트|고무매트', flat)
                    rows.append(('활동 계산에 쓴 마찰계수', f'{v:g} — {_locs(ls)}', std, INFO if has else SEE,
                                 '매트를 깔았을 때의 값입니다. ' + ('서류에 마찰증대용 매트가 나옵니다. 계산한 구조물에 실제로 까는지 확인하십시오.' if has else
                                                          '올린 서류에서 프로그램이 읽은 글자에서는 마찰증대용 매트를 찾지 못했습니다. 도면·수량산출서·내역서에 매트가 있는지 확인하십시오. 바다 바닥에 까는 저면매트와는 다른 것입니다.')))
                elif q3 and v == float(q3[1][1]):
                    rows.append(('활동 계산에 쓴 마찰계수', f'{v:g} — {_locs(ls)}', f"콘크리트와 콘크리트 {v:g} ({_cite('KDS641010', q3[0])})", INFO, '콘크리트끼리 닿는 면이면 같은 값입니다. 닿는 재료를 확인하십시오.'))
                else:
                    rows.append(('활동 계산에 쓴 마찰계수', f'{v:g} — {_locs(ls)}', std, SEE, '접촉하는 재료가 무엇인지 확인하십시오.'))
        else:
            missed.append('마찰계수')
    # 2) 방파제 활동·전도 안전율(옹벽 계산은 wall_rows 에서 본다)
    if '방파제' in flat:
        ctx = wall_context(pages)
        for kind, pat in (('활동', rf'활동에 대한 안전율은 설계파압 작용시를 기준으로 ({_N}) 이상'), ('전도', rf'전도에 대한 안전율은 파압에 대하여 ({_N}) 이상')):
            facts = [(f, _loc(p)) for p, c in zip(pages, ctx) if not c for f in _facts(p) if f['kind'] == kind]
            if facts:
                q = _quote('KDS644520', pat)
                quake = _quote('KDS644520', rf'전도에 대한 안전율은 파압에 대하여 {_N} 이상, 지진에 대하여 ({_N}) 이상') if kind == '전도' else None
                if q:
                    need = float(q[1][1])
                    rows += safety_rows(facts, f'{kind} 안전율', need, f"파압 작용 시 {need:g} 이상{f', 지진 시 {float(quake[1][1]):g} 이상' if quake else ''} ({_cite('KDS644520', q[0])}, 방파제 직립부)", float(quake[1][1]) if quake else None)
                else:
                    missed.append(f'{kind} 안전율')
        facts = [(f, _loc(p)) for p, c in zip(pages, ctx) if not c and re.search('방파제|이안제|호안|제체|원호활동', _flat(' '.join(p['lines']))) for f in _facts(p) if f['kind'] == '사면' and f['state'] != '지진']
        if facts:
            q = _quote('KDS644520', rf'설계파압 작용 시 원호활동 ({_N})')
            if q:
                rows += safety_rows(facts, '원호활동 안전율', float(q[1][1]), f"파압 작용 시 {float(q[1][1]):g} 이상 ({_cite('KDS644520', q[0])}, 방파제)")
            else:
                missed.append('원호활동 안전율')
    # 3) 안정계산에 쓴 조위
    levels = []
    for p in pages:
        for i, line in enumerate(p['lines']):
            m = re.search(r'(설계고조위|설계조위|약최고고조위)[^\d+]{0,25}D\.?L\.?\s*\(?\+?\)?\s*(' + _N + ')', re.sub(r'(?<=[가-힣])\s+(?=[가-힣])', '', line))
            if m:
                levels.append((m[1], float(m[2]), bool(re.search(r'구조물\s*안정|안정\s*(?:계산|검토)', line)), _loc(p)))
    top = max((v for _, v, _, _ in levels), default=0)
    for name, v in sorted({(n, v) for n, v, stable, _ in levels if stable and v < top}):
        q = _quote('KDS644520', r'파력계산에 사용할 조위는 (구조물이 가장 불안정하게 되는 조위)로 한다')
        if q:
            rows.append(('안정계산에 쓴 조위', f"{name} +{v:g}m (서류에 적힌 가장 높은 조위는 +{top:g}m) — {_locs([l for n, w, s, l in levels if s and w == v])}", f"{q[1][1]} ({_cite('KDS644520', q[0])})", SEE,
                         '낮은 조위가 더 불안정한 경우도 있습니다. 어느 조위에서 가장 불안정한지 비교한 계산이 있는지 확인하십시오.'))
    # 4) 소파블록의 콘크리트 강도. 철근이 있을 때와 없을 때 기준이 다르다
    name = r'(?:T\.?\s?T\.?\s?P\.?|테트라포드|소파\s?블[록럭])'
    specs, steel = {}, False
    for p in pages + [dict(file='', loc='', lines=(other_text or '').split('\n'))]:
        for line in p['lines']:
            if re.search(name, line, re.I):
                steel |= bool(re.search(rf'{name}[^,/|]{{0,8}}철근\s*(?:가공|조립|배근|배치|보강|콘크리트)|철근[이을]?\s*(?:배근|배치|보강|삽입)[^,/|]{{0,8}}{name}', line, re.I))
                for m in re.finditer(r'(?<![\d-])\d{2}\s*-\s*(\d{2})\s*-\s*\d{2,3}(?![\d-])|(?<!\d)(\d{2})\s*MPa', line) if p['file'] else ():
                    specs.setdefault(int(m[1] or m[2]), []).append(_loc(p))
    if specs:
        q = _quote('KDS641020', rf'ES3 \|[^|]*\| ({_N}) \|[^|]*철근이 배근된 소파블록')
        if q:
            need = int(float(q[1][1]))
            for v, ls in sorted(specs.items()):
                rows.append(('소파블록 콘크리트 강도', f'{v}MPa — {_locs(ls)}', f"철근이 배근된 소파블록 {need}MPa 이상 ({_cite('KDS641020', q[0])} 해설 표의 예시, 늘 바닷물에 잠기는 경우)", OK if v >= need else SEE if steel else INFO,
                             '' if v >= need else '철근이 없는 소파블록에는 이 값이 아니라 다른 등급의 값이 적용됩니다. ' + ('서류에 소파블록의 철근이 나옵니다. ' if steel else '') + '블록에 철근이 들어가는지 도면에서 확인하십시오.'))
        else:
            missed.append('소파블록 콘크리트 강도')
    return rows, missed


# ------------------------------------------------------------------ 옛 기준·옛 이름
OLD_AGENCY = ('건설교통부', '국토해양부', '농림수산식품부', '행정자치부', '안전행정부', '국민안전처', '소방방재청', '지식경제부', '산업자원부', '정보통신부')
OLD_SPEC = re.compile(r'(콘크리트|도로공사|하천공사|항만공사|터널|건설공사\s*비탈면|토목공사)\s*(?:표준\s*일반|표준)\s*시방서')
_CITE = re.compile(r'(?<![A-Za-z])(KDS|KCS|KPCS)[\s\-_]*(\d{2})[\s\-.]{0,2}(\d{2})[\s\-.]{0,2}(\d{2})(?!\d)(?:\s*[^\d\s]{0,12}?\s*[:(]\s*((?:19|20)\d{2})(?!\d))?', re.I)


def old_items(pages, names):
    """-> {'missing': {번호: 위치}, 'older': {(번호, 적힌 판, 지금 판): 위치}, 'agency': …, 'spec': …}. names 가 없으면 번호는 보지 않는다."""
    r = {'missing': {}, 'older': {}, 'agency': {}, 'spec': {}}
    for p in pages:
        for line in p['lines']:
            for m in _CITE.finditer(line) if names else ():
                code = m[1].upper() + m[2] + m[3] + m[4]
                if code not in names:
                    if m[4] != '00':                                 # '64 10 00' 같은 묶음 번호는 목록에 없어도 틀린 것이 아니다
                        r['missing'].setdefault(kcsc_live.label(code), []).append(_loc(p))
                elif m[5]:
                    now = str(names[code][1])[:4]
                    if now.isdigit() and int(m[5]) < int(now):
                        r['older'].setdefault((f'{kcsc_live.label(code)} {names[code][0]}', m[5], now), []).append(_loc(p))
            flat = re.sub(r'\s+', '', line)
            for w in OLD_AGENCY:
                if w in flat:
                    r['agency'].setdefault(w, []).append(_loc(p))
            for m in OLD_SPEC.finditer(line):
                r['spec'].setdefault(re.sub(r'\s+', '', m[0]), []).append(_loc(p))
    return r


# ------------------------------------------------------------------ 보고서
def _cell(s):
    return re.sub(r'\s+', ' ', str(s)).replace('|', '/')



# ------------------------------------------------------------------ AI 의견과 어긋난 곳
_TOPICS = (('마찰계수', '마찰계수'), ('조위', '조위'), ('월파량', '월파'), ('피복두께', '피복'), ('소파블록', r'소파|T\.?T\.?P|테트라포드'), ('경사', '경사'))


def _numbers(text):
    """글에 적힌 값. 기준 번호·조항 번호(4.4.1)·쪽 번호는 뺀다."""
    text = re.sub(r'(?:KDS|KCS|KPCS)[\s\d]+(?::\d{4})?|\d+(?:\.\d+){2,}|(?:표\s*)?\d+(?:\.\d+)?-\d+|\d+\s*쪽|\d+\.\s', ' ', text)
    return {float(x) for x in re.findall(r'\d+(?:\.\d+)?', text)}


def _praised(text):
    """AI 의견에서 🟢로 적은 항목들. 제목에 🟢가 있으면 다음 제목까지, 아니면 그 줄만."""
    out, on, level = [], False, 0
    for line in text.split('\n'):
        h = re.match(r'\s*(#+)\s', line)
        if h or re.match(r'\s*\**\s*[🔴🟡🟢💡]\s*\**\s*\[', line):
            depth = len(h[1]) if h else 9
            if '🟢' in line:
                on, level = True, depth
                out.append('')
            elif on and (depth <= level or re.search('[🔴🟡💡]', line)):
                on = False
            elif on:
                out.append(line)
            continue
        if on:
            if re.match(r'(?:[-*]|\d+[.)])\s', line) or line.lstrip().startswith('|'):
                out.append(line)
            elif out:
                out[-1] += '\n' + line
        elif '🟢' in line:
            out.append(line)
    return [x for x in out if x.strip() and ('🟢' in x or not re.search('[🔴🟡]', x))]             # 🟢 제목 아래라도 🟡로 적은 항목은 뺀다


def conflicts(markdown, ai_text):
    """대조표가 '확인 필요'라고 한 것을 AI 의견이 🟢(적정)로 적은 항목 이름들.
    같은 주제이고, 같은 값이 적혀 있거나 값이 아예 없을 때만 어긋난 것으로 본다(값이 다르면 다른 구조물일 수 있다)."""
    items, found = _praised(ai_text or ''), []
    for line in (markdown or '').split('\n'):
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) != 5 or cells[3] != SEE:
            continue
        title, nums = cells[0], re.findall(r'\d+(?:\.\d+)?', cells[1].split(' — ')[0].split('(')[0])
        topic = next((pat for key, pat in _TOPICS if key in title), None)
        kind = re.search(r'(\S+)\s*안전율', title)
        for item in items:
            flat = _flat(item)
            if topic:
                hit = re.search(topic, flat, re.I)
            else:
                hit = kind and '안전율' in flat and _flat(kind[1]) in flat
            got = _numbers(item)
            if hit and nums and (not got or float(nums[-1]) in got):
                found.append(title)
                break
    return list(dict.fromkeys(found))


def analyze(docs, names=None, project_name='', other_text='', progress=None, ask_image=None, store=None, finds=None):
    """docs: [{'path','name'}] 보고서·계산서·시방서. names: 국가건설기준 목록(없으면 번호 확인을 건너뛴다). store: 앞에서 이미 옮겨 적은 그림(image_tables.read). -> 마크다운(볼 것이 없으면 '')"""
    end, pages, notes, pictures = time.time() + MAX_SECONDS, [], [], []
    for i, d in enumerate(docs, 1):
        if progress:
            progress(f"기준값과 설계값을 맞춰 보는 중입니다 ({i}/{len(docs)}) - {d['name']}")
        try:
            got, whole, pics = read(d['path'], d['name'], end)
            pages += got
            pictures += pics
            if not whole:
                notes.append(f"{d['name']}: 시간이 모자라 {len(got)}쪽까지만 보았습니다")
        except Exception as e:
            print(f'[standard_check] {type(e).__name__}')
            notes.append(f"{d['name']}: 읽지 못했습니다")
    if pictures:
        store = {} if store is None else store
        fresh = [t for t in pictures if (t[0], t[1]) not in store]
        total, pictures = len(pictures), [t for t in pictures if (t[0], t[1]) in store] + fresh[:max(image_tables.RESERVE, image_tables.MAX_IMAGES - len(store))]
        done, lost, why = image_tables.read(pictures, time.time() + IMAGE_SECONDS, ask_image,
                                            (lambda n, t: progress(f'그림으로 된 표를 AI가 옮겨 적는 중입니다 ({n}/{t})')) if progress else None, store=store)
        pages += [_page(n, l, _grid_rows([x if isinstance(x, str) else [(i, 1, c) for i, c in enumerate(x)] for x in items]), 45) for n, l, items in done]
        lost += total - len(pictures)
        if done:
            notes.append(f'위치에 "(그림)"이라고 적힌 값 {len(done)}곳은 AI가 그림에서 옮겨 적었습니다. 두 번 읽어 같은 숫자만 썼지만 원본과 맞춰 보십시오')
        if lost:
            notes.append(f'그림으로 된 {lost}곳은 읽지 못했습니다' + (f'({why})' if why else '(한 번에 읽는 수나 시간을 넘었습니다)'))
    if not any(p['lines'] for p in pages):
        return '\n'.join(f'- ⚠️ {n}.' for n in notes)
    text = ' '.join(x for p in pages for x in p['lines'])
    port = bool(port_standards.index()) and kcsc_live.is_port(text, project_name)
    rows, missed = port_rows(pages, other_text) if port else ([], [])
    for r, m in (overtopping_rows(pages) if port else ([], []), cover_rows(pages, port), wall_rows(pages, port), slope_rows(pages), anchor_rows(pages)):
        rows += r
        missed += m
    old = old_items(pages, names)
    if missed:
        notes.append('대조하지 못한 항목: ' + ', '.join(dict.fromkeys(missed)))
    if not names:
        notes.append('국가건설기준 목록을 받지 못해 기준 번호와 판은 확인하지 않았습니다')
    import findings
    for r in rows:
        if r[3] == SEE:
            findings.add(finds, '📏', '기준값과 설계값', text=r[0], where=r[1])
    for k, kind in (('missing', '지금 없는 기준 번호'), ('older', '옛 판 기준을 인용'), ('agency', '옛 기관 이름'), ('spec', '옛 시방서 이름')):
        first = next(iter(old[k]), '')
        findings.add(finds, '📏', kind, len(old[k]), first if isinstance(first, str) else first[0])
    L = []
    if rows:
        L += ['### 기준값과 설계값', '', '| 항목 | 서류에 적힌 값과 위치 | 기준 원문의 값 | 결과 | 확인할 것 |', '|---|---|---|---|---|']
        L += ['| ' + ' | '.join(_cell(c) for c in r) + ' |' for r in sorted(rows, key=lambda r: (SEE, INFO, OK).index(r[3]))]
        L += ['', '"확인 필요"는 위반이라는 뜻이 아닙니다. 기준마다 적용 조건이 있고, 이미 시행 중인 설계는 종전 기준을 쓸 수 있는 경우도 있습니다. **표에 없는 항목은 대조하지 않은 것**입니다.', '']
    if any(old.values()):
        L += ['### 옛 기준과 옛 이름', '', '| 구분 | 서류에 적힌 것 | 위치 |', '|---|---|---|']
        L += [f'| 지금 목록에 없는 기준 번호 | {_cell(k)} | {_cell(_locs(v))} |' for k, v in sorted(old['missing'].items())]
        L += [f'| 옛 판을 인용 | {_cell(k)}: {a}년 판 (지금은 {b}년 판) | {_cell(_locs(v))} |' for (k, a, b), v in sorted(old['older'].items())]
        L += [f'| 옛 기관 이름 | {k} | {_cell(_locs(v))} |' for k, v in old['agency'].items()]
        L += [f'| 옛 시방서 이름 | {_cell(k)} (지금은 KCS 번호로 관리) | {_cell(_locs(v))} |' for k, v in old['spec'].items()]
        L += ['', '참고문헌의 발행처나 연혁으로 적은 옛 이름은 그대로 두어도 됩니다. 옛 판과 지금 판의 내용이 실제로 다른지는 확인하지 않았습니다.', '']
    if not L:
        return ''
    return '\n'.join(L + [f'- ⚠️ {n}.' for n in notes]).rstrip()
