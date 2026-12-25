"""상세도의 '1m당·개당' 재료표(규격마다 콘크리트·거푸집·터파기 …)를 물량산출서의 단위수량과 대조한다. DXF 만, AI 를 쓰지 않는다.

[읽는 표] 머리글에 '도 수 로( M 당 )'처럼 시설 이름과 기준이 있고, 그 아래 공종 이름이 열로 놓이고, 왼쪽에 규격(600x500)이 있는 표.
[산출서] 공종이 열로 놓이고 한 줄에 시설 이름·규격·수량·단위수량이, 바로 아랫줄에 '단위수량 x 수량'이 있는 시트. 아랫줄과 곱셈이 맞는 줄만 단위수량으로 믿는다.
[판정] 같은 시설·같은 규격의 도면 줄 가운데 가장 많이 맞는 줄과 비교한다. 다른 값은 '확인 필요'이며 어느 쪽이 맞는지 정하지 않는다.
"""
import os
import re

import drawing_specs as ds

ITEMS = ('콘크리트', '거푸집', '터파기', '되메우기', '철근')
MAX_LINES = 3000
MAX_COMPARED = 2000                                                 # 비교할 산출서 줄 수 상한
MAX_ROWS_SHOWN = 30
_BASIS = re.compile(r'^(.*?)\(?(1?m|1?개|1?개소|1?본|1?ea)당\)?$', re.I)
_NUM = re.compile(r'^(\()?(-?[\d,]+(?:\.\d+)?)(\))?$')
_SLOPE = re.compile(r'1:(\d+(?:\.\d+)?)')


def _flat(s):
    return re.sub(r'\s+', '', str(s or ''))


def _item(cell):
    t = _flat(cell)
    return next((k for k in ITEMS if t.startswith(k)), None)


def _unit(text):
    t = _flat(text).lower().replace('³', '3').replace('²', '2').replace('㎥', 'm3').replace('㎡', 'm2').replace('㎏', 'kg')
    for u, rx in (('kg', r'kg'), ('ton', r'ton|톤'), ('m3', r'm3'), ('m2', r'm2')):
        if re.search(rx, t):
            return u
    return ''


def _number(cell):
    """'0.310' -> (0.31, False), '(0.450)' -> (0.45, True: 괄호 안의 값)"""
    m = _NUM.match(_flat(cell))
    if not m or bool(m.group(1)) != bool(m.group(3)):
        return None
    try:
        return float(m.group(2).replace(',', '')), bool(m.group(1))
    except ValueError:
        return None


def _segments(items, heads):
    """공종 열들을 머리글(시설) 개수만큼 이어진 구간으로 나눈다. 구간마다 자기 머리글 칸이 들어 있고 같은 공종이 두 번 나오지 않아야 한다.
    나누는 방법이 하나로 정해지지 않으면 None(머리글이 어느 열까지인지 모르는 표는 읽지 않는다)."""
    if len(heads) > 6:
        return None
    cols = sorted(items)
    found = []

    def go(k, start, acc):
        if len(found) > 200:
            return
        if k == len(heads):
            if start == len(cols):
                found.append(acc)
            return
        for end in range(start + 1, len(cols) + 1):
            seg = cols[start:end]
            names = [items[c] for c in seg]
            if len(set(names)) < len(names):
                break
            if seg[0] <= heads[k] <= seg[-1]:
                go(k + 1, end, acc + [seg])
    go(0, 0, [])
    if len(found) > 1:                                                # 시설마다 첫 공종이 같은 나눔(콘크리트·거푸집… | 콘크리트·거푸집…)이 하나뿐이면 그것
        found = [f for f in found if len({items[seg[0]] for seg in f}) == 1]
    return found[0] if len(found) == 1 else None


def extract(tables):
    """dxf_tables 가 읽은 표 -> [{'name','basis','size','slope','paren','values': {공종: (값, 단위)}}]"""
    out = []
    for t in tables:
        rows = [t.get('columns') or []] + list(t.get('rows') or [])
        n = max(len(r) for r in rows)
        if not 3 <= n <= 60:
            continue
        rows = [list(r) + [''] * (n - len(r)) for r in rows]
        first = next((i for i, r in enumerate(rows) if ds.size_key(r[0]) and sum(1 for c in r if _number(c)) >= 1), None)
        if first is None or first < 2:
            continue
        head = rows[:first]
        gi, groups = next(((i, g) for i, r in enumerate(head) for g in [{c: _BASIS.match(_flat(v)) for c, v in enumerate(r) if _BASIS.match(_flat(v))}] if g), (None, None))
        if gi is None:
            continue
        items = next((it for r in head[gi + 1:] for it in [{c: _item(v) for c, v in enumerate(r) if _item(v)}] if len(it) >= 2), None)
        if not items:
            continue
        segs = _segments(items, sorted(groups))
        if not segs:
            continue
        units = {c: _unit(' '.join(r[c] for r in head[gi + 1:])) for c in items}
        blocks = []
        for r in rows[first:]:
            size = ds.size_key(r[0])
            if size:
                blocks.append((size, []))
            elif _flat(r[0]):
                break                                                  # 규격이 아닌 글자(주석·계): 표의 끝으로 본다
            blocks[-1][1].append(r)
        for c0, seg in zip(sorted(groups), segs):
            name, basis = groups[c0].group(1), groups[c0].group(2)
            if len(ds.name_key(name)) < 2:
                continue
            for size, rs in blocks:
                lines = []
                for r in rs:
                    vals = {c: _number(r[c]) for c in seg}
                    vals = {c: v for c, v in vals.items() if v}
                    if not vals:
                        continue
                    sl = next((m.group(1) for v in r for m in [_SLOPE.search(_flat(v))] if m), '')
                    lines.append({'name': name, 'basis': basis, 'size': size, 'slope': sl, 'paren': all(p for _, p in vals.values()), 'values': {items[c]: (v[0], units[c]) for c, v in vals.items()}})
                if len(lines) < len(rs):                               # 경사마다 값이 있는 것이 아니면(여러 줄에 걸친 칸) 옆에 있는 경사는 그 값의 경사가 아니다
                    for x in lines:
                        x['slope'] = ''
                out += lines
        if len(out) > MAX_LINES:
            return out[:MAX_LINES]
    return out


def _fill_right(cells, last):
    out, cur = {}, ''
    for c in range(min(cells, default=0), last + 1):
        v = cells.get(c)
        cur = v if v not in (None, '') else cur
        out[c] = cur
    return out


def _is_total(unit_row, total_row, cols, qty):
    ok = bad = 0
    for c in cols:
        a, b = unit_row.get(c), total_row.get(c)
        if isinstance(a, (int, float)) and a:
            if isinstance(b, (int, float)) and abs(a * qty - b) <= max(0.02, abs(b) * 0.01):
                ok += 1
            else:
                bad += 1
    return ok >= 1 and bad == 0


def takeoff_units(rows):
    """[(줄 번호, {열: 값})] -> [{'name','size','slope','qty','row','values': {공종: (값, 단위)}}]"""
    out, items, units = [], {}, {}
    for i, (rn, cells) in enumerate(rows):
        strs = {c: v for c, v in cells.items() if isinstance(v, str)}
        found = {c: _item(v) for c, v in strs.items() if _item(v)}
        if len(set(found.values())) >= 2:                              # 공종 이름 줄(합쳐진 칸은 왼쪽 칸에만 글자가 있어 오른쪽으로 채운다)
            last = max(max(r[1], default=0) for r in rows[i:i + 6] if r[1])
            items = {c: _item(v) for c, v in _fill_right({c: v for c, v in cells.items() if c >= min(found)}, last).items()}
            items = {c: k for c, k in items.items() if k}
            units = {}
            continue
        if not items:
            continue
        us = {c: _unit(v) for c, v in strs.items() if c in items and _unit(v)}
        if len(us) >= 2 and not units:
            units = us
            continue
        size = next((ds.size_key(v) for c, v in sorted(strs.items()) if c < min(items) and ds.size_key(v)), None)
        name = next((v for c, v in sorted(strs.items()) if c < min(items) and re.search(r'[가-힣]{2}', v)), None)
        qty = next((v for c, v in sorted(cells.items(), reverse=True) if c < min(items) and isinstance(v, (int, float)) and not isinstance(v, bool)), None)
        if not size or not name or not qty or qty < 0 or i + 1 >= len(rows):
            continue
        cols = [c for c in items if isinstance(cells.get(c), (int, float))]
        nxt = rows[i + 1][1]
        if any(isinstance(v, str) and c < min(items) for c, v in nxt.items()) or not _is_total(cells, nxt, cols, qty):
            continue
        vals = {}
        for c in cols:
            if cells[c]:
                vals.setdefault(items[c], []).append((float(cells[c]), units.get(c, '')))
        for c in cols:                                                 # 0 은 '값 없음'이 아니다. 같은 공종의 다른 칸(배합·토질)에 값이 있으면 그 값을 쓴다
            vals.setdefault(items[c], [(0.0, units.get(c, ''))])
        m = _SLOPE.search(_flat(name))
        out.append({'name': name, 'size': size, 'slope': m.group(1) if m else '', 'qty': float(qty), 'row': rn,
                    'values': {k: v[0] for k, v in vals.items() if len(v) == 1}, 'several': [k for k, v in vals.items() if len(v) > 1]})
    return out


def _same(draw, take):
    """산출서 값이 도면 값을 자릿수만 줄여 적은 것인가(1.106 -> 1.11, 20.4kg -> 0.0204ton). 비교할 수 없는 단위면 None."""
    (d, du), (t, tu) = draw, take
    if du != tu and du and tu:
        if {du, tu} != {'kg', 'ton'}:
            return None
        d = d / 1000 if du == 'kg' else d * 1000
    if abs(d - t) <= abs(d) * 0.001 + 1e-9:
        return True
    dec = len(f'{t:.6f}'.rstrip('0').split('.')[1])
    return abs(d - t) <= 0.5 * 10 ** -dec + 1e-9 and abs(d - t) <= abs(d) * 0.02


def _in_unit(draw, unit):
    d, du = draw
    return d / 1000 if (du, unit) == ('kg', 'ton') else d * 1000 if (du, unit) == ('ton', 'kg') else d


def compare(drawings, quantity_inputs):
    """drawings: [{'file','lines': extract() 결과}] -> {'rows': [...], 'notes': [...]} 또는 None"""
    import estimate_check as ec
    lines = [dict(x, file=d['file']) for d in drawings for x in d['lines']]
    if not lines:
        return None
    res, notes, kin_of, compared = [], [], {}, 0
    for p in quantity_inputs:
        path = p['path'] if isinstance(p, dict) else p
        fname = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(path))
        if not fname.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            for sheet, rows, _cut in ec.iter_grid(path):
                for u in takeoff_units(list(rows)):
                    key = ds.name_key(u['name'])
                    if key not in kin_of:
                        kin_of[key] = [x for x in lines if ds._same_kind(ds.name_key(x['name']), key)]
                    kin = kin_of[key]
                    cand = [x for x in kin if x['size'] == u['size']]
                    if u['slope'] and any(x['slope'] for x in cand):
                        cand = [x for x in cand if x['slope'] == u['slope']]
                    if not cand:
                        continue
                    compared += 1
                    if compared > MAX_COMPARED:
                        continue

                    def score(x):
                        both = [k for k in u['values'] if k in x['values'] and _same(x['values'][k], u['values'][k]) is not None]
                        hit = sum(1 for k in both if _same(x['values'][k], u['values'][k]))
                        off = sum(min(1.0, abs(_in_unit(x['values'][k], u['values'][k][1]) - u['values'][k][0]) / (abs(u['values'][k][0]) or 1)) for k in both)
                        return hit, -off
                    ranked = sorted(cand, key=score, reverse=True)
                    best = ranked[0]
                    unsure = any(score(x) == score(best) and x['values'] != best['values'] for x in ranked[1:])
                    diffs, same = [], []
                    for k, dv in best['values'].items():
                        if k in u['several']:
                            continue
                        tv = u['values'].get(k)
                        if tv is None:
                            diffs.append({'item': k, 'draw': dv, 'take': None, 'also': ''})
                            continue
                        eq = _same(dv, tv)
                        if eq is None:
                            continue
                        if eq:
                            same.append(k if bool(dv[1]) == bool(tv[1]) else f'{k}(한쪽에 단위 표기 없음)')
                            continue
                        other = next((x for x in kin if x is not best and k in x['values'] and x['file'] == best['file'] and _same(x['values'][k], tv)), None)
                        diffs.append({'item': k, 'draw': dv, 'take': tv, 'also': f'{ds._size(other["size"])}{" 괄호" if other["paren"] else ""}' if other else ''})
                    res.append({'file': best['file'], 'line': best, 'take': u, 'where': f'{fname} / {sheet.strip()} {u["row"]}행', 'diffs': diffs, 'same': same, 'unsure': unsure or not same})
        except Exception as e:
            notes.append(f'물량산출서 "{fname}": 단위수량을 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    if compared > MAX_COMPARED:
        notes.append(f'맞춰 볼 산출서 줄이 너무 많아 앞의 {MAX_COMPARED}개만 비교했습니다({compared - MAX_COMPARED}개는 비교하지 않음).')
    return {'rows': res, 'notes': notes}


def _val(v):
    return f'{v[0]:g}{v[1]}' if v else '값 없음'


def markdown(res):
    if not res or not (res['rows'] or res['notes']):
        return ''
    cell = ds._cell
    L = ['**⑧ 상세도 1m당·개당 재료표 ↔ 물량산출서 단위수량** (DXF 표를 프로그램이 읽음. 어느 쪽이 맞는지는 판정하지 않음)']
    L += ['- ⚠️ ' + cell(n) for n in res['notes']]
    bad = [(r, d) for r in res['rows'] for d in r['diffs']]
    good = [r for r in res['rows'] if not r['diffs']]
    L.append(f'- 맞춰 본 줄 {len(res["rows"])}개 · 모두 같음 {len(good)}개 · 다른 값 {len(bad)}개(확인 필요)')
    if bad:
        L += ['', '| 시설(규격) | 공종 | 도면 | 산출서 | 전체 수량으로 치면 | 참고 | 위치 |', '|---|---|---|---|---|---|---|']
        for r, d in bad[:MAX_ROWS_SHOWN]:
            x, u = r['line'], r['take']
            total = ''
            if d['take']:
                gap = (d['take'][0] - _in_unit(d['draw'], d['take'][1])) * u['qty']
                total = f'산출서가 {abs(gap):.3g}{d["take"][1]} {"많음" if gap > 0 else "적음"} (x {u["qty"]:g})'
            ref = [f'산출서 값은 같은 도면의 {d["also"]} 값과 같음'] if d['also'] else []
            if r['unsure']:
                ref.append('도면의 어느 줄을 쓴 것인지 분명하지 않음')
            L.append(f'| {cell(u["name"])} ({ds._size(u["size"])}) | {d["item"]} | {_val(d["draw"])}{" (괄호 값)" if x["paren"] else ""} | {_val(d["take"])} | {total} | {cell("; ".join(ref))} | 도면 {cell(r["file"])} / {cell(r["where"])} |')
        if len(bad) > MAX_ROWS_SHOWN:
            L.append(f'\n(앞의 {MAX_ROWS_SHOWN}개만 표시, {len(bad) - MAX_ROWS_SHOWN}개 더 있음)')
    if good:
        L += ['', '같은 줄: ' + ', '.join(f'{cell(r["take"]["name"])} {ds._size(r["take"]["size"])}({"·".join(r["same"])})' for r in good[:MAX_ROWS_SHOWN])]
    return '\n'.join(L)
