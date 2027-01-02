"""횡단면도(DXF)의 측점별 면적표 <-> 물량산출서의 측점별 단면적(입적표) 대조 + 입적표 검산.

AI 를 쓰지 않는다. 도면에서는 'NO.3+12.50  40.00  25.00 …' 처럼 측점 이름 뒤에 숫자가 늘어선 줄을,
산출서에서는 '측점 · 거리 · A(㎡) · V(㎥) …' 머리글이 있는 표를 읽는다.
칸 수와 측점이 같은 줄끼리만 비교하고, 어느 쪽이 맞는지는 판정하지 않는다.
[한계] 도면의 표와 산출서가 똑같이 틀린 값은 대조로는 찾지 못한다. 그래서 station_shapes 가 그림의 면적을 직접
재서 견주고, 재지 못한 칸은 숫자 한 자리만 바꾸면 옆 측점과 거의 같아지는 값을 '오타 의심'으로 알린다."""
import os
import re

import drawing_specs as ds

MIN_ROWS = 3
MIN_VALUES = 2
MAX_DRAW_ROWS = 3000
MAX_TABLES = 40
MAX_SHOWN = 30
SAME = 0.0101                       # 도면은 소수 둘째 자리까지 적는다
KEY_TOL = 0.011                     # 산출서 측점은 소수 셋째 자리까지 적기도 한다(7.504 <-> 7.50)
_LABEL = re.compile(r"^(?:NO|STA)\s*\.?\s*(\d+)\s*('?)\s*(?:([+-])\s*(\d+(?:\.\d+)?))?\s*\(?(전|후)?\)?$", re.I)
_PLAIN = re.compile(r"^(?:NO\.?|STA\.?)?(\d+)('?)(?:([+-])(\d+(?:\.\d+)?))?\(?(전|후)?\)?$", re.I)
_VALUE = re.compile(r'^(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$')
_DASH = {'-', '–', '—', '－'}
_AREA = re.compile(r'^(?:A(?:\((?:㎡|m2|m²)\))?|(?:단)?면적(?:\((?:㎡|m2|m²|A)\))?)$', re.I)
_LENGTH = re.compile(r'^(?:L(?:\(m\))?|길이(?:\(m\))?)$', re.I)
_VOLUME = re.compile(r'^(?:V(?:\((?:㎥|m3|m³)\))?|체적(?:\((?:㎥|m3|m³|V)\))?|입적(?:\((?:㎥|m3|m³)\))?)$', re.I)


def _flat(s):
    return re.sub(r'\s+', '', str(s))


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _key(m):
    off = float(m.group(4) or 0) * (-1 if m.group(3) == '-' else 1)
    return int(m.group(1)), off, m.group(5) or '', bool(m.group(2))


def _name(k):
    return f"NO.{k[0]}{chr(39) if k[3] else ''}{f'{k[1]:+.2f}' if k[1] else ''}{f'({k[2]})' if k[2] else ''}"


def extract(texts):
    return read(texts)[0]


def read(texts):
    """도면 글자 -> (면적표 줄 [{'key','x','values'}], 단면 제목 [{'key','x','y','h'}]). 같은 높이의 글자를 왼쪽부터 읽어, 측점 이름 바로 뒤에 이어지는 숫자·줄표(-)를 모은다."""
    labels = []
    cells = []
    for t in texts:
        s = str(t['text']).strip()
        m = _LABEL.match(s)
        if m:
            labels.append((t, _key(m)))
        elif s in _DASH:
            cells.append((t, 0.0))
        elif _VALUE.match(s):
            cells.append((t, float(s.replace(',', ''))))
    if len(labels) < MIN_ROWS:
        return [], []
    items = sorted([(t['y'], t['x'], t.get('h') or 1.0, k, None) for t, k in labels] + [(t['y'], t['x'], t.get('h') or 1.0, None, v) for t, v in cells], key=lambda i: -i[0])
    lines = []
    for it in items:
        if lines and any(abs(o[1] - it[1]) < 0.3 * it[2] and abs(o[0] - it[0]) < 0.3 * it[2] and o[3:] == it[3:] for o in lines[-1]):
            continue                                                   # 같은 글자가 같은 자리에 두 번 놓인 것
        if lines and abs(lines[-1][0][0] - it[0]) <= 0.4 * max(lines[-1][0][2], it[2]):
            lines[-1].append(it)
        else:
            lines.append([it])
    out = []
    for line in lines:
        cur = None
        for it in sorted(line, key=lambda i: i[1]):
            if it[3] is not None:
                cur = {'key': it[3], 'x': it[1], 'y': it[0], 'h': it[2], 'values': []}
                out.append(cur)
            elif cur is not None:
                cur['values'].append(it[4])
    titles = [{k: r[k] for k in ('key', 'x', 'y', 'h')} for r in out if len(r['values']) < MIN_VALUES]
    out = [{'key': r['key'], 'x': r['x'], 'values': r['values']} for r in out if len(r['values']) >= MIN_VALUES]
    sizes = {}
    for r in out:
        sizes[len(r['values'])] = sizes.get(len(r['values']), 0) + 1
    return [r for r in out if sizes[len(r['values'])] >= MIN_ROWS][:MAX_DRAW_ROWS], titles


def _header(rows, i):
    """rows[i] 가 '측점 … 거리' 머리글이면 (거리 열, [(단면 열, 물량 열, 공종 이름)], 자료 시작 위치)."""
    cells = rows[i][1]
    flat = {c: _flat(v) for c, v in cells.items() if isinstance(v, str)}
    st = next((c for c, v in flat.items() if v.startswith('측점')), None)
    dist = next((c for c, v in flat.items() if v.startswith('거리') and (st is None or c > st)), None)
    if dist is None or dist < 2 or (st is None and not any(isinstance(v, str) and c > dist for c, v in cells.items())):
        return None                                                    # '측점' 글자가 다른 제목으로 덮인 표도 있어, 거리와 아래 A·V 머리글이 있으면 읽는다
    for j in range(i, min(i + 5, len(rows))):
        sub = {c: _flat(v) for c, v in rows[j][1].items() if isinstance(v, str) and c > dist}
        cols = sorted(sub)
        pairs = [(a, b) for a, b in zip(cols, cols[1:]) if (_AREA.match(sub[a]) and _VOLUME.match(sub[b])) or (_LENGTH.match(sub[a]) and _AREA.match(sub[b]))]
        kinds = [bool(_AREA.match(sub[a])) for a, _ in pairs]
        if pairs:
            names = {c: v for c, v in cells.items() if isinstance(v, str) and c > dist} if j > i else {}
            return dist, [(a, b, re.sub(r'\s+', ' ', names.get(a) or '').strip()) for a, b in pairs], j + 1, kinds, _full_names(rows[i:j], dist, pairs)
    return None


def _full_names(head, dist, pairs):
    """여러 줄·병합 머리글('흙깎기(중형)' 아래 '토사|리핑암')을 이어 붙인 공종 이름."""
    out = [''] * len(pairs)
    for _rn, cells in head:
        cur, seen = '', {c: v for c, v in cells.items() if isinstance(v, str) and c > dist}
        for n, (a, _b) in enumerate(pairs):
            prev = pairs[n - 1][0] if n else dist
            hit = [c for c in seen if prev < c <= a]
            cur = _flat(seen[max(hit)]) if hit else cur
            out[n] = f'{out[n]} {cur}'.strip()
    return out


def _station(cells, dist, first):
    parts = []
    for c in sorted(cells):
        v = cells[c]
        if c >= first or c == dist or v in (None, ''):
            continue
        if _is_num(v) and parts and parts[-1][-1:].isdigit():             # '1 | 7.5' 처럼 + 가 빠진 줄
            parts.append('+')
        parts.append(f'{v:g}' if _is_num(v) and float(v).is_integer() else f'{v:.3f}' if _is_num(v) else _flat(v))
    m = _PLAIN.match(re.sub(r'[+-](?=\(|전|후|$)', '', ''.join(parts)))        # '1 | + | (전)' 처럼 더할 거리가 빈 줄
    return _key(m) if m else None


def tables(rows):
    """시트의 줄 -> 입적표 목록 [{'names','rows':[{'row','key','dist','a','v'}],'total'}]. 산출서에 구간별 표가 이어 붙어 있으면 따로 나눈다."""
    out = []
    i = 0
    while i < len(rows):
        h = _header(rows, i)
        if not h:
            i += 1
            continue
        dist, pairs, i, kinds, full = h
        tb = {'names': [p[2] for p in pairs], 'full': full, 'is_area': kinds, 'rows': [], 'total': None, 'total_row': None, 'skipped': []}
        broken = False
        while i < len(rows) and not _header(rows, i):
            rn, cells = rows[i]
            i += 1
            first = next((_flat(v) for _, v in sorted(cells.items()) if v not in (None, '')), '')
            if re.match(r'^(합|총|소)?계$', first):
                tb['total'], tb['total_row'] = [float(cells[b]) if _is_num(cells.get(b)) else None for _, b, _n in pairs], rn
                break
            key = _station(cells, dist, pairs[0][0])
            has = _is_num(cells.get(dist)) or any(_is_num(cells.get(x)) for a, b, _n in pairs for x in (a, b))
            if key is None or not has:
                if key is None and has:                    # 값은 있는데 측점을 못 읽은 줄: 이 줄과 이어지는 검산은 하지 않는다
                    tb['skipped'].append(rn)
                    broken = True
                continue
            num = lambda c: float(cells[c]) if _is_num(cells.get(c)) else 0.0
            tb['rows'].append({'row': rn, 'key': key, 'dist': num(dist), 'a': [num(a) for a, _, _n in pairs], 'v': [num(b) for _, b, _n in pairs], 'broken': broken})
            broken = False
        if len(tb['rows']) >= MIN_ROWS:
            out.append(tb)
    return out


def _digits(s):
    return [s[:i] + d + s[i + 1:] for i, c in enumerate(s) if c.isdigit() for d in '0123456789' if d != c]


def suspects(tb):
    """숫자 한 자리만 바꾸면 옆 측점 값과 거의 같아지는 값. 같은 측점의 다른 공종도 같이 크게 변했으면 단면이 실제로 바뀐 것이라 뺀다."""
    rs, out = tb['rows'], []
    for i, r in enumerate(rs):
        near = [rs[j] for j in (i - 1, i + 1) if 0 <= j < len(rs)]
        if len(near) < 2 or r['broken'] or near[1]['broken']:
            continue
        for k, v in enumerate(r['a']):
            if v < 1 or any(n['a'][k] <= 0 or abs(v - n['a'][k]) < 0.06 * v for n in near):
                continue
            for n in near:
                w = n['a'][k]
                others = [abs(x - y) <= 0.05 * max(x, y) for j, (x, y) in enumerate(zip(r['a'], n['a'])) if j != k and max(x, y) > 0]
                if not others or sum(others) < 0.75 * len(others):
                    continue
                best = min((float(s) for s in _digits(f'{v:.2f}')), key=lambda x: abs(x - w))
                if abs(best - w) <= 0.0015 * w:
                    prev = rs[i - 1]
                    vol = abs(v - best) / 2 * (r['dist'] + rs[i + 1]['dist'])
                    out.append({'row': r['row'], 'key': r['key'], 'col': k, 'value': v, 'guess': best, 'near': (prev['a'][k], rs[i + 1]['a'][k]), 'volume': vol})
                    break
    return out


def recheck(tb):
    """평균단면 × 거리, 합계, 측점과 거리의 관계를 다시 계산해 다른 곳을 모은다."""
    vol, dist = [], []
    rs = tb['rows']
    steps = {}
    for p, r in zip(rs, rs[1:]):
        if r['broken']:
            continue
        for k, (a, b) in enumerate(zip(p['a'], r['a'])):
            w = (a + b) / 2 * r['dist']
            if abs(w - r['v'][k]) > max(0.06, 0.002 * w):
                vol.append({'row': r['row'], 'key': r['key'], 'col': k, 'shown': r['v'][k], 'calc': w})
        n = r['key'][0] - p['key'][0]
        if p['key'][3] == r['key'][3] and n >= 0:
            rest = r['dist'] - (r['key'][1] - p['key'][1])
            if n == 0:
                if abs(rest) > 0.02:
                    dist.append({'row': r['row'], 'from': p['key'], 'to': r['key'], 'shown': r['dist'], 'calc': r['key'][1] - p['key'][1]})
            else:
                steps.setdefault(round(rest / n, 1), []).append((p, r, n))
    if steps:
        base = max(steps, key=lambda s: len(steps[s]))                      # 측점 간격(20m 등)은 표에서 가장 많이 나온 값으로 본다
        if len(steps[base]) >= 3 and base > 0:
            for s, xs in steps.items():
                if abs(s - base) > 0.11:
                    dist += [{'row': r['row'], 'from': p['key'], 'to': r['key'], 'shown': r['dist'], 'calc': base * n + r['key'][1] - p['key'][1]} for p, r, n in xs]
    total = []
    for k, t in enumerate((not tb['skipped'] and tb['total']) or []):
        s = sum(r['v'][k] for r in rs)
        if t is not None and abs(t - s) > max(0.11, 0.001 * s):
            total.append({'row': tb['total_row'], 'col': k, 'shown': t, 'calc': s})
    return vol, dist, total


def _pair(tb, drawn, used):
    """산출서 줄마다 칸 수·측점이 같은 도면 줄 중 값이 가장 많이 같은 것을 고른다(A·B 구간처럼 같은 측점이 둘일 수 있다)."""
    got = []
    n = len(tb['names'])
    index = {}
    for i, d in enumerate(drawn):
        if i not in used and len(d['values']) == n:
            index.setdefault((d['key'][0], d['key'][2]), []).append((i, d))
    for r in tb['rows']:
        best = None
        for i, d in index.get((r['key'][0], r['key'][2]), ()):
            k = d['key']
            if abs(k[1] - r['key'][1]) > KEY_TOL or (r['key'][3] and not k[3]):
                continue
            same = sum(abs(a - b) <= SAME for a, b in zip(r['a'], d['values']))
            if best is None or same > best[0]:
                best = (same, i)
        if best:
            got.append((r, best[1]))
    return got


def _groups(tb):
    """도형 하나로 그려지는 공종 묶음 후보. 수중·수상으로 나눠 적은 같은 이름의 공종은 그림에서는 한 덩어리다."""
    base = [re.sub(r'^[\d.\s①-⑳]+', '', n) for n in tb['names']]
    ks = [k for k, a in enumerate(tb['is_area']) if a]
    out = [(k,) for k in ks] + [(a, b) for a, b in zip(ks, ks[1:]) if base[a] and base[a] == base[b]]
    for n in sorted({base[k] for k in ks if base[k]}):
        g = tuple(k for k in ks if base[k] == n)
        if len(g) > 2:
            out.append(g)
    return out


def shapes(tb, pairs, drawn):
    """도면에 그려진 단면의 면적(faces) <-> 산출서 값. 같은 공종이 다른 측점 대부분에서 그림과 맞을 때만 안 맞는 한두 곳을 알린다."""
    import station_shapes as ss
    rows = [(r, drawn[i]['faces']) for r, i in pairs if drawn[i].get('faces')]
    if len(rows) < ss.MIN_PAIRS:
        return None
    res = {'cells': 0, 'same': 0, 'groups': [], 'diff': [], 'unread': []}
    tried = []
    for g in _groups(tb):
        val = [(r, f, sum(r['a'][k] for k in g)) for r, f in rows]
        val = [(r, f, v, ss.combos(f, v)) for r, f, v in val if v >= 1 and (len(g) == 1 or sum(r['a'][k] > 0 for k in g) >= 1)]
        good = [x for x in val if x[3]]
        if len(val) >= ss.MIN_PAIRS and len(good) >= 0.8 * len(val) and ss.luck([(f, v) for _r, f, v, _h in val]) <= 0.2:
            tried.append((len(good) / len(val), g, val, good))
    taken = set()
    for _rate, g, val, good in sorted(tried, key=lambda t: (-t[0], len(t[1]), t[1])):
        if taken & set(g):
            continue
        taken |= set(g)
        res['groups'].append(g)
        res['cells'] += len(val)
        res['same'] += len(good)
        most = max(x[3][0] for x in good)
        by_row = {r['row']: j for j, r in enumerate(tb['rows'])}
        for r, f, v, hit in val:
            if hit:
                continue
            j = by_row[r['row']]
            near = [sum(tb['rows'][m]['a'][k] for k in g) for m in (j - 1, j + 1) if 0 <= m < len(tb['rows'])]
            near = [x for x in near if x > 0]
            got = ss.nearest(f, near, most) if near else None
            if got is None or abs(got - v) <= max(0.3, 0.01 * v):
                res['unread'].append({'row': r['row'], 'key': r['key'], 'cols': g})
                continue
            d = [r['dist']] + ([tb['rows'][j + 1]['dist']] if j + 1 < len(tb['rows']) else [])
            res['diff'].append({'row': r['row'], 'key': r['key'], 'cols': g, 'value': v, 'measured': got, 'volume': (v - got) / 2 * sum(d)})
    return res if res['groups'] else None


def compare(drawings, quantity_inputs):
    """drawings: [{'file','rows': extract() 결과}] -> {'tables','notes','unmatched'} 또는 None(도면에 면적표가 없거나 산출서에 입적표가 없음)"""
    import estimate_check as ec
    drawn = [dict(r, file=d['file']) for d in drawings for r in d['rows']]
    if not drawn:
        return None
    notes, found = [], []
    for p in quantity_inputs:
        path = p['path'] if isinstance(p, dict) else p
        fname = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(path))
        if not fname.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            for sheet, rows, cut in ec.iter_grid(path):
                tbs = tables(rows)
                if tbs and isinstance(p, dict):
                    p.setdefault('used', {}).setdefault(sheet, '횡단면도 면적 대조')       # read_scope
                if cut and tbs:
                    notes.append(f'물량산출서 "{fname}" 시트 "{sheet.strip()}": 줄이 너무 많아 앞부분만 읽었습니다(뒤쪽 측점은 비교에서 빠졌습니다).')
                for tb in tbs:
                    found.append(dict(tb, file=fname, sheet=sheet.strip()))
        except Exception as e:
            notes.append(f'물량산출서 "{fname}": 측점별 단면적을 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    if len(found) > MAX_TABLES:
        notes.append(f'측점별 단면적 표가 {len(found)}개라 앞의 {MAX_TABLES}개만 봤습니다.')
        found = found[:MAX_TABLES]
    used, out = set(), []
    for tb in found:
        pairs = _pair(tb, drawn, used)
        pos = [(r, i, k) for r, i in pairs for k in range(len(tb['names'])) if r['a'][k] or drawn[i]['values'][k]]
        diff = [(r, i, k) for r, i, k in pos if abs(r['a'][k] - drawn[i]['values'][k]) > SAME]
        ok = len(pairs) >= MIN_ROWS and pos and len(diff) <= 0.5 * len(pos)            # 절반 넘게 다르면 다른 표를 잘못 짝지은 것으로 본다
        vol, dist, total = recheck(tb)
        e = {'file': tb['file'], 'sheet': tb['sheet'], 'names': tb['names'], 'rows': len(tb['rows']), 'volume': vol, 'distance': dist, 'total': total, 'suspects': suspects(tb), 'skipped': tb['skipped'], 'paired': None}
        if ok:
            used |= {i for _, i in pairs}
            hit = {id(r) for r, _ in pairs}
            files = sorted({drawn[i]['file'] for _, i in pairs})
            e['slow'] = any(d.get('slow') for d in drawings if d['file'] in files)
            e['paired'] = {'files': files, 'rows': len(pairs), 'cells': len(pos),
                           'diff': [{'row': r['row'], 'key': r['key'], 'col': k, 'sheet': r['a'][k], 'drawing': drawn[i]['values'][k]} for r, i, k in diff],
                           'missing': [_name(r['key']) for r in tb['rows'] if id(r) not in hit and any(r['a'])]}
            try:
                e['shapes'] = shapes(tb, pairs, drawn)
            except Exception as x:
                e['shapes'] = None
                notes.append(f'물량산출서 "{tb["file"]}": 도면 그림의 면적과 견주는 중 오류가 나 건너뛰었습니다({type(x).__name__}).')
        z = e.get('shapes')
        if z:                                                          # 그림으로 확인한 칸(같음 또는 다름)은 오타 의심을 따로 내지 않는다
            unread = {(u['row'], k) for u in z['unread'] for k in u['cols']}
            seen = {k for g in z['groups'] for k in g}
            e['suspects'] = [s for s in e['suspects'] if s['col'] not in seen or (s['row'], s['col']) in unread]
        out.append(e)
    if not out and not notes:
        return None
    left = {}
    for i, d in enumerate(drawn):
        if i not in used and any(d['values']):
            left.setdefault(d['file'], []).append(_name(d['key']))
    return {'tables': out, 'notes': notes, 'unmatched': left}


def _col(names, k):
    return names[k] or f'{k + 1}번째 공종'


def markdown(res):
    if not res:
        return ''
    c = ds._cell
    L = ['**⑩ 횡단면도 측점별 면적표 ↔ 물량산출서 단면적** (DXF·엑셀의 숫자를 프로그램이 읽어 비교하고 다시 계산함. 어느 쪽이 맞는지는 판정하지 않음)']
    L += ['- ⚠️ ' + c(n) for n in res['notes']]
    diff, calc, sus, alone, shp = [], [], [], [], []
    group = lambda t, g: c(' + '.join(_col(t['names'], k) for k in g))
    for t in res['tables']:
        at = f'{c(t["file"])} / {c(t["sheet"])}'
        p = t['paired']
        if p:
            miss = f', 도면에서 못 찾은 측점 {len(p["missing"])}곳({", ".join(p["missing"][:5])}{" 등" if len(p["missing"]) > 5 else ""})' if p['missing'] else ''
            L.append(f'- {at}: 도면 {c(", ".join(p["files"]))}와 측점 {p["rows"]}곳·{p["cells"]}칸 비교, ' + (f'**다름 {len(p["diff"])}칸(확인 필요)**' if p['diff'] else '모두 같음') + miss)
            diff += [f'| {at} {d["row"]}행 | {_name(d["key"])} | {c(_col(t["names"], d["col"]))} | {d["drawing"]:,.2f} | {d["sheet"]:,.2f} |' for d in p['diff']]
            z = t.get('shapes')
            if z:
                un = f', 면이 닫혀 있지 않아 재지 못함 {len(z["unread"])}곳({", ".join(_name(u["key"]) for u in z["unread"][:4])}{" 등" if len(z["unread"]) > 4 else ""})' if z['unread'] else ''
                L.append(f'  - 📐 도면에 그려진 그림의 면적을 직접 잼: {z["cells"]}곳 중 {z["same"]}곳이 산출서와 같음' + (f', **다름 {len(z["diff"])}곳(확인 필요)**' if z['diff'] else '') + un + f'. 잰 공종: {"; ".join(group(t, g) for g in sorted(z["groups"]))}')
                shp += [f'| {at} {d["row"]}행 | {_name(d["key"])} | {group(t, d["cols"])} | {d["value"]:,.2f} | **{d["measured"]:,.2f}** | {d["volume"]:+,.1f} |' for d in z['diff']]
            elif t.get('slow'):
                L.append('  - ⚠️ 도면이 복잡해 정해 둔 시간 안에 그림의 면적을 재지 못했습니다(도면이 틀렸다는 뜻이 아닙니다). 표의 숫자만 비교했습니다. 횡단면도를 나눠 저장해 올리면 잴 수 있습니다.')
            else:
                L.append('  - 도면에 그려진 그림의 면적은 재지 못했습니다(선이 닫혀 있지 않거나 표와 맞는 도형을 찾지 못함). 표의 숫자만 비교했습니다.')
        else:
            alone.append(f'{at}({t["rows"]}곳)')
        if t['skipped']:
            L.append(f'  - 측점을 읽지 못한 줄 {len(t["skipped"])}개({", ".join(str(x) for x in t["skipped"][:5])}행)와 이어지는 검산·합계 확인은 하지 않았습니다.')
        calc += [f'| {at} {v["row"]}행 | {_name(v["key"])} {c(_col(t["names"], v["col"]))} 평균단면×거리 | {v["shown"]:,.2f} | {v["calc"]:,.2f} |' for v in t['volume']]
        calc += [f'| {at} {v["row"]}행 | {_name(v["from"])} → {_name(v["to"])} 거리 | {v["shown"]:,.2f} | {v["calc"]:,.2f} |' for v in t['distance']]
        calc += [f'| {at} {v["row"]}행 | {c(_col(t["names"], v["col"]))} 합계 | {v["shown"]:,.2f} | {v["calc"]:,.2f} |' for v in t['total']]
        sus += [f'| {at} {s["row"]}행 | {_name(s["key"])} {c(_col(t["names"], s["col"]))} | {s["value"]:,.2f} | {s["near"][0]:,.2f} / {s["near"][1]:,.2f} | {s["guess"]:,.2f} | {s["volume"]:,.1f} |' for s in t['suspects']]
    if alone:
        L.append(f'- 맞는 도면 면적표를 찾지 못해 검산만 한 표 {len(alone)}개: ' + ', '.join(alone[:10]) + (' 등' if len(alone) > 10 else ''))
    if not (diff or calc or sus or shp):
        L.append('- 다시 계산한 체적·거리·합계에서 다른 곳을 찾지 못했습니다.')
    for f, ks in res['unmatched'].items():
        L.append(f'- 도면 {c(f)}: 산출서에서 짝을 찾지 못한 측점 {len(ks)}곳({", ".join(ks[:5])}{" 등" if len(ks) > 5 else ""})')
    for title, head, rows in (('**도면에 그려진 그림의 면적과 적힌 값이 다른 곳** (같은 공종이 다른 측점에서는 맞는데 여기만 다름. 도면에서 다시 재서 확인하세요):',
                               ('위치', '측점', '공종', '적힌 값(㎡)', '그림을 잰 값(㎡)', '물량 차이(어림)'), shp),
                              ('도면과 산출서의 값이 다른 곳:', ('위치', '측점', '공종', '도면', '산출서'), diff),
                              ('다시 계산하면 다른 곳:', ('위치', '항목', '적힌 값', '다시 계산'), calc),
                              ('숫자 한 자리 오타가 의심되는 곳(도면과 산출서가 똑같이 틀렸을 수 있으니 **도면에서 면적을 직접 재서 확인**하세요. 실제로 단면이 바뀐 곳일 수도 있습니다):',
                               ('위치', '측점·공종', '적힌 값', '앞 / 뒤 측점', '한 자리 바꾸면', '물량 차이(어림)'), sus)):
        if rows:
            L += ['', title, '', '| ' + ' | '.join(head) + ' |', '|' + '---|' * len(head)] + rows[:MAX_SHOWN]
            if len(rows) > MAX_SHOWN:
                L.append(f'\n(앞의 {MAX_SHOWN}개만 표시, {len(rows) - MAX_SHOWN}개 더 있음)')
    return '\n'.join(L) if len(L) > 1 else ''
