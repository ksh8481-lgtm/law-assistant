"""기준값 ↔ 설계값 나란히 보기, 옛 기준·옛 기관 이름 찾기. AI 를 쓰지 않는다.

- 기준값은 코드에 적어 두지 않고 기준 원문에서 그때 읽는다. 원문에서 못 읽으면 그 항목은 대조하지 않고 밝힌다.
- 기준마다 적용 조건이 있어 '위반'이라고 하지 않는다. 값과 위치를 나란히 보이고, 다르면 '확인 필요'라고만 한다.
- 표는 글자 순서가 뒤섞여 나오므로 PDF 는 글자 위치로 줄과 칸을 맞춘다. 짝이 분명하지 않으면 버린다.
"""
import re
import time

import kcsc_live
import port_standards

MAX_SECONDS = 90
MAX_LOCS = 6
_N = r'\d+(?:\.\d+)?'
_NUMBER = re.compile(rf'^{_N}$')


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


def read(path, name, deadline=None):
    """-> ([{'file','loc','rows','lines'}], 다 읽었는지). PDF 가 아니면 rows 는 비어 있다."""
    if not path.lower().endswith('.pdf'):
        import doc_consistency
        return [dict(file=name, loc=s['loc'], rows=[], lines=[x for x in (re.sub(r'\s+', ' ', q).strip() for q in s['text'].split('\n')) if x])
                for s in doc_consistency.sections(path, name)], True
    import pymupdf
    out = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            if deadline and time.time() > deadline:
                return out, False
            rows = page_rows(page.get_text('words', flags=pymupdf.TEXTFLAGS_WORDS & ~pymupdf.TEXT_PRESERVE_IMAGES))
            p = dict(file=name, loc=f'{i + 1}쪽', rows=rows, lines=[' '.join(t for _, _, t in r) for r in rows])
            p['rows'], p['columns'] = [], _columns(p)               # 글자 위치는 표를 읽고 바로 버린다(메모리)
            out.append(p)
            page = None
            if i % 10 == 9:
                pymupdf.TOOLS.store_shrink(100)                    # PDF 가 쥐고 있는 그림·글꼴을 놓는다
    return out, True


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
        for v, fs, _, _ in _columns(p):
            if v is not None and 0.05 <= v <= 1.5:
                used.append((v, fs, _loc(p)))
    return pairs, used


def _columns(p):
    """머리글에 μ·Fs 칸이 있는 표에서 바로 아래 값 -> [(μ, Fs, 검토 이름, 서류가 적은 허용값)]"""
    if 'columns' in p:
        return p['columns']
    out, kind = [], ''
    for i, row in enumerate(p['rows']):
        line = re.sub(r'\s+', '', p['lines'][i])
        m = re.search(r'(직선|원호|사면|평면)?(활동|전도|지지력|침하)(?:에대한)?(?:안정)?(?:검토|계산)', line)
        if m:                                                      # 직선활동·원호활동은 기준값이 다른 검토다
            kind = m[2] if not m[1] and m[2] in ('활동', '전도') else ''
        heads = {}
        for j, (a, b, t) in enumerate(row):
            if re.fullmatch(r'[μµ]', t):
                heads.setdefault('μ', (a + b) / 2)
            elif re.fullmatch(r'허용안전율|기준안전율', t) or t == '안전율' and j and row[j - 1][2] in ('허용', '기준'):
                heads.setdefault('허용', (a + b) / 2)              # 계산한 안전율이 아니라 서류가 정한 기준
            elif re.fullmatch(r'F\.?[sS]\.?|S\.?F\.?|안전율', t):
                heads.setdefault('Fs', (a + b) / 2)
        if 'Fs' not in heads or len(row) < 4 or i + 1 >= len(p['rows']):
            continue
        got = {}
        for h, x in heads.items():
            near = [(abs((a + b) / 2 - x), t) for a, b, t in p['rows'][i + 1] if _NUMBER.match(t)]
            if near and min(near)[0] < 25:
                got[h] = float(min(near)[1])
        if 'Fs' in got:
            out.append((got.get('μ'), got['Fs'], '활동' if 'μ' in got else kind, got.get('허용')))
    return out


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
    # 2) 방파제 활동·전도 안전율
    if '방파제' in flat:
        for kind, pat in (('활동', rf'활동에 대한 안전율은 설계파압 작용시를 기준으로 ({_N}) 이상'), ('전도', rf'전도에 대한 안전율은 파압에 대하여 ({_N}) 이상')):
            if any(k == kind for p in pages for _, _, k, _ in _columns(p)):
                q = _quote('KDS644520', pat)
                if q:
                    rows += safety_rows(pages, kind, float(q[1][1]), f"파압 작용 시 {float(q[1][1]):g} 이상 ({_cite('KDS644520', q[0])}, 방파제 직립부)")
                else:
                    missed.append(f'{kind} 안전율')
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


def safety_rows(pages, kind, need, std):
    """계산한 안전율 가운데 기준보다 작은 것. 서류가 더 낮은 허용값(지진 시 등)을 함께 적은 칸은 따로 센다."""
    mine = [(f, allow, _loc(p)) for p in pages for _, f, k, allow in _columns(p) if k == kind]
    if not mine:
        return []
    low = min(f for f, _, _ in mine)
    bad = [m for m in mine if m[0] < need]
    eased = [m for m in bad if m[1] is not None and m[1] <= m[0]]
    note = ''
    if bad:
        note = f'기준보다 작은 곳: {_locs([l for _, _, l in bad])}. 지진 시이거나 다른 구조물이면 기준값이 다를 수 있습니다.'
        if len(eased) == len(bad):
            note += ' 서류에는 더 낮은 허용값이 적혀 있습니다. 그 허용값이 맞는 경우인지 확인하십시오.'
    return [(f'{kind} 안전율', f'{len(mine)}곳 가운데 가장 작은 값 {low:g} — {_locs([l for f, _, l in mine if f == low])}', std, SEE if bad else OK, note)]


WALLS = [('콘크리트옹벽', r'(?:콘크리트|역\s*T\s*형|L\s*형|중력식|반중력식)\s*옹벽', 'KDS118005', rf'활동\(sliding\) \| ({_N}).{{0,40}}?전도\(overturning\) \| ({_N})'),
         ('돌망태옹벽', r'(?:돌망태|개비온)\s*옹벽', 'KDS118015', rf'활 ?동 \| ({_N}).{{0,30}}?전 ?도 \| ({_N})')]


def wall_rows(pages):
    """옹벽 종류가 하나로 분명할 때만 평상시 활동·전도 안전율을 견준다."""
    text = ' '.join(x for p in pages for x in p['lines'])
    kinds = [w for w in WALLS if re.search(w[1], text, re.I)]
    if len(kinds) != 1 or re.search(r'보강토\s*옹벽|(?:돌|블록)\s*쌓기\s*옹벽', text):
        return [], []
    name, _, code, pat = kinds[0]
    if not any(k for p in pages for _, _, k, _ in _columns(p)):
        return [], []
    q = _quote(code, pat)
    if not q:
        return [], [f'{name} 안전율']
    rows = []
    for kind, need in (('활동', float(q[1][1])), ('전도', float(q[1][2]))):
        rows += safety_rows(pages, kind, need, f'평상시 {need:g} 이상 ({_cite(code, q[0])}, {name})')
    return rows, []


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


def analyze(docs, names=None, project_name='', other_text='', progress=None):
    """docs: [{'path','name'}] 보고서·계산서·시방서. names: 국가건설기준 목록(없으면 번호 확인을 건너뛴다). -> 마크다운(볼 것이 없으면 '')"""
    end, pages, notes = time.time() + MAX_SECONDS, [], []
    for i, d in enumerate(docs, 1):
        if progress:
            progress(f"기준값과 설계값을 맞춰 보는 중입니다 ({i}/{len(docs)}) - {d['name']}")
        try:
            got, whole = read(d['path'], d['name'], end)
            pages += got
            if not whole:
                notes.append(f"{d['name']}: 시간이 모자라 {len(got)}쪽까지만 보았습니다")
        except Exception as e:
            print(f'[standard_check] {type(e).__name__}')
            notes.append(f"{d['name']}: 읽지 못했습니다")
    if not any(p['lines'] for p in pages):
        return ''
    text = ' '.join(x for p in pages for x in p['lines'])
    port = bool(port_standards.index()) and kcsc_live.is_port(text, project_name)
    rows, missed = port_rows(pages, other_text) if port else wall_rows(pages)
    old = old_items(pages, names)
    if missed:
        notes.append('기준 원문에서 값을 읽지 못해 대조하지 않은 항목: ' + ', '.join(missed))
    if not names:
        notes.append('국가건설기준 목록을 받지 못해 기준 번호와 판은 확인하지 않았습니다')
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
