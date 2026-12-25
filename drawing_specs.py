"""DXF 도면에 글자로 적힌 '규격, L=…m'(배수시설 연장)과 천공 지름을 도면끼리, 물량산출서·내역서와 대조한다. AI 를 쓰지 않는다.

[하는 일]
1. 연장: '(400x400, L=30.5m)'·'0.60X0.50, L=12.0m'·'L=25.0m' 표기를 옆 글자의 이름(U형 측구 설치)으로 묶어 도면마다 합한다.
   도면끼리 규격·연장이 다른지 보고, 규격이 있으면 물량산출서에서 같은 규격·같은 이름 줄의 수량 합계와 비교한다.
2. 천공 지름: '천공(Ø75)', '락볼트 천공 D=50mm', '천공경 45mm' 를 모아 서로 다르면 알린다.
[한계] 선 길이를 재지 않는다(적힌 글자만). 한 도면에 같은 구간이 두 번 적혀 있으면 두 번 더해진다. 결과는 '확인 필요'이며 어느 쪽이 맞는지 판정하지 않는다.
"""
import bisect
import os
import re

MAX_LABELS = 2000
MAX_ROWS_SHOWN = 30
MAX_COMPARISONS = 5_000_000                                       # 글자가 한 줄에 몰린 도면에서 이름 찾기가 끝없이 늘지 않게(2초 안팎)
_NUM = r'\d+(?:\.\d+)?'
_SIDE = rf'(?:\d{{1,3}}(?:,\d{{3}})+|{_NUM})'                            # 1,000 처럼 천 단위 쉼표가 있는 치수도 한 숫자로 읽는다
_SIZE = re.compile(rf'(?<![\d.x])(?<!\d,)({_SIDE})x({_SIDE})(?!x?[\d.]|,\d{{3}})')
_LEN = re.compile(rf'^\(?\s*(?:({_SIDE}\s*[xX×*]\s*{_SIDE})\s*,?\s*)?L\s*=\s*([\d,]+(?:\.\d+)?)\s*m\s*\)?$', re.I)
# '천공(Ø75)', '천공 D=50mm', '천공D50'. 사이에 '철근'이 끼면('천공 후 철근 D25') 철근 지름이므로 읽지 않는다
_DRILL_DIA = re.compile(rf'천공(?!심도|깊이|간격)(?:D|[^0-9철]{{0,8}}?(?:[ØøΦφ⌀∅]=?|D=))({_NUM})', re.I)
_DRILL_NAMED = re.compile(rf'천공(?:경|지름|직경|구경)[^0-9]{{0,4}}({_NUM})')
_DROP = re.compile(r'설치|신설|계획|구간|시공')
# 도면과 산출서에서 부르는 이름이 다른 배수시설(규격까지 같을 때만 쓴다)
_SAME_KIND = (('u형측구', '벤치플륨관'), ('u형측구', '플륨관'), ('u형측구', 'u형수로'))


def size_key(text):
    """'0.60X0.50'·'600x500'·'400 x 400' -> (600, 500). 10 미만이면 미터로 보고 mm 로 바꾼다."""
    m = _SIZE.search(re.sub(r'\s*[xX×*]\s*', 'x', str(text or '')))
    if not m:
        return None
    a, b = (float(v.replace(',', '')) for v in m.groups())
    if a < 10 and b < 10:
        a, b = a * 1000, b * 1000
    return (round(a), round(b))


def name_key(text):
    t = re.sub(r'\([^)]*\)', '', str(text or ''))
    return _DROP.sub('', re.sub(r'[^0-9a-z가-힣]', '', t.lower()))


def extract(texts):
    """dxf_tables 의 글자 목록 -> {'lengths': [{'name','size','len'}], 'drill': [지름], 'over': 상한 초과 수}"""
    lengths, drill, over, budget = [], [], 0, MAX_COMPARISONS
    named = [t for t in texts if re.search(r'[가-힣]{2}', t['text']) and len(t['text']) <= 25 and not re.search(r'L\s*=|[.다]$', t['text'])]
    named.sort(key=lambda u: u['y'])                                  # 큰 도면에서 표기마다 모든 글자를 보지 않도록 높이로 좁힌다
    ys = [u['y'] for u in named]
    for t in texts:
        s = t['text'].strip()
        flat = re.sub(r'\s+', '', s)
        if '천공' in flat:
            m = _DRILL_DIA.search(flat)
            if m and 20 <= float(m.group(1)) <= 1000:
                drill.append(float(m.group(1)))
        m = _LEN.match(s)
        if not m:
            continue
        if len(lengths) >= MAX_LABELS:
            over += 1
            continue
        best = None
        lo, hi = bisect.bisect_left(ys, t['y'] - t['h'] * 3), bisect.bisect_right(ys, t['y'] + t['h'] * 3)
        budget -= hi - lo
        if budget < 0:
            over += 1
            continue
        for u in named[lo:hi]:                                               # 바로 위·옆 글자(세로 3줄, 가로는 두 글자 폭의 절반 + 3글자 안)
            dy, dx = abs(u['y'] - t['y']), abs(u['x'] - t['x'])
            if dy <= t['h'] * 3 and dx <= (u['w'] + t['w']) / 2 + t['h'] * 3:
                d = dy * dy + dx * dx
                if best is None or d < best[0]:
                    best = (d, u['text'].strip())
        lengths.append({'name': best[1] if best else '', 'size': size_key(m.group(1)) if m.group(1) else None, 'len': float(m.group(2).replace(',', ''))})
    names = {}
    for x in lengths:                                                 # 이름 없이 규격만 적힌 표기: 같은 도면에서 그 규격의 이름이 하나뿐이면 그 이름
        if x['name'] and x['size']:
            names.setdefault(x['size'], {})[name_key(x['name'])] = x['name']
    for x in lengths:
        if not x['name'] and x['size'] and len(names.get(x['size'], {})) == 1:
            x['name'] = next(iter(names[x['size']].values()))
    return {'lengths': lengths, 'drill': sorted(set(drill)), 'over': over}


_STATE = re.compile(r'철거|해체|기존|이설|보수')
_GRADE = re.compile(r'\d+종?$')                                        # '벤치플륨관3종'의 등급


def _same_kind(a, b):
    if not a or not b:
        return False
    if set(_STATE.findall(a)) != set(_STATE.findall(b)):                 # '측구'와 '측구 철거', '기존 측구'
        return False
    a, b = (_GRADE.sub('', v) for v in (a, b))
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 2 and long_.endswith(short):                      # 우리말 시설 이름은 뒤쪽이 무엇인지를 정한다: 'U형 측구'는 측구지만 '도수로 거푸집'은 도수로가 아니다
        return True
    return any((a.endswith(p) and b.endswith(q)) or (b.endswith(p) and a.endswith(q)) for p, q in _SAME_KIND)


def _close(a, b):
    return abs(a - b) <= max(0.05, 0.01 * max(abs(a), abs(b)))


def _rows(path):
    import estimate_check as ec
    for sheet, rows, _cut in ec.iter_grid(path):
        for rn, cells in rows:
            yield sheet.strip(), rn, [cells[c] for c in sorted(cells) if cells[c] not in (None, '')]


def scan_workbooks(inputs, label, wanted):
    """엑셀에서 (1) 도면 규격과 같은 크기가 적힌 줄의 이름·수량, (2) 천공 지름을 모은다. wanted: 찾을 규격 집합."""
    import estimate_check as ec
    qty, drill, failed = [], [], []
    for p in inputs:
        path = p['path'] if isinstance(p, dict) else p
        name = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(path))
        if not name.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            for sheet, rn, cells in _rows(path):
                if label == '내역서' and ec._is_unit_cost_sheet(sheet):
                    continue
                unit_sheet = '단위수량' in re.sub(r'\s+', '', sheet)      # 1m·1개소당 수량이라 연장과 비교하지 않는다(천공 지름은 읽는다)
                strs = [(i, c) for i, c in enumerate(cells) if isinstance(c, str)]
                line = re.sub(r'\s+', '', ' '.join(str(c) for c in cells))
                if '천공' in line:
                    m = _DRILL_NAMED.search(line) or _DRILL_DIA.search(line)
                    if m and 20 <= float(m.group(1)) <= 1000:
                        drill.append({'dia': float(m.group(1)), 'where': f'{label} {sheet} {rn}행'})
                if not wanted or unit_sheet:
                    continue
                for i, c in strs:
                    size = size_key(c)
                    if size not in wanted:
                        continue
                    nm = next((x for j, x in strs if j < i and re.search(r'[가-힣]{2}', x)), c)
                    unit = next((x.strip().lower() for j, x in strs if j > i and len(x.strip()) <= 3), '')
                    val = next((x for x in cells[i + 1:] if isinstance(x, (int, float)) and not isinstance(x, bool)), None)
                    if val is not None and unit in ('', 'm'):                       # 본·개소·㎥ 수량은 연장이 아니다
                        qty.append({'name': nm, 'size': size, 'qty': float(val), 'unit': unit, 'sheet': f'{name} / {sheet}', 'row': rn})
                    break
        except Exception as e:
            failed.append(f'{label} "{name}": 도면 표기와 대조하려고 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    return qty, drill, failed


def compare(drawings, quantity_inputs, estimate_inputs):
    """drawings: [{'file', 'specs': extract() 결과}]. 돌려주는 값: {'lengths', 'conflicts', 'drill', 'notes'} 또는 볼 것이 없으면 None."""
    groups = {}
    notes = []
    for d in drawings:
        sp = d['specs']
        if sp.get('over'):
            notes.append(f'도면 "{d["file"]}": 연장 표기가 너무 많아 {sp["over"]}개는 보지 않았습니다.')
        for x in sp['lengths']:
            k = name_key(x['name'])
            if len(k) < 2:
                continue
            g = groups.setdefault((d['file'], k, x['size']), {'file': d['file'], 'key': k, 'name': _DROP.sub('', x['name']).strip() or x['name'], 'size': x['size'], 'parts': []})
            g['parts'].append(x['len'])
    for k in sorted(groups, key=lambda k: len(k[1])):                 # 같은 도면·같은 규격에서 '수로'와 '도수로'처럼 한 이름이 다른 이름에 들어 있으면 같은 시설로 합친다(긴 이름이 하나뿐일 때만)
        longer = [j for j in groups if j != k and j[0] == k[0] and j[2] == k[2] and k[2] and _same_kind(k[1], j[1])]
        if len(longer) == 1:
            groups[longer[0]]['parts'] += groups.pop(k)['parts']
    groups = list(groups.values())
    for g in groups:
        g['total'] = round(sum(g['parts']), 3)
    draw_drill = [{'dia': v, 'where': f'도면 {d["file"]}'} for d in drawings for v in d['specs']['drill']]
    if not groups and not draw_drill:
        return None
    wanted = {g['size'] for g in groups if g['size']}
    qty, q_drill, f1 = scan_workbooks(quantity_inputs, '물량산출서', wanted)
    _q, e_drill, f2 = scan_workbooks(estimate_inputs, '내역서', set())
    notes += f1 + f2
    lengths = []
    for g in groups:
        if not g['size']:
            continue
        sheets = {}
        for r in qty:
            if r['size'] == g['size'] and _same_kind(g['key'], name_key(r['name'])):
                sheets.setdefault(r['sheet'], []).append(r)
        cand = [{'sheet': s, 'total': round(sum(r['qty'] for r in rs), 3), 'rows': [r['row'] for r in rs], 'name': rs[0]['name']} for s, rs in sheets.items()]
        hit = next((c for c in cand if _close(c['total'], g['total'])), None)
        differ = [c for c in cand if c is not hit and not _close(c['total'], g['total'])] if hit else []
        lengths.append({**g, 'others': differ, 'verdict': '산출서 시트마다 다름(확인 필요)' if differ else '일치' if hit else '다름(확인 필요)' if cand else '산출서에서 못 찾음', 'match': hit or (min(cand, key=lambda c: abs(c['total'] - g['total'])) if cand else None)})
    conflicts = []
    by_name = {}
    for g in groups:
        by_name.setdefault(g['key'], []).append(g)
    for gs in by_name.values():
        if len({g['file'] for g in gs}) < 2:
            continue
        sizes = {g['size'] for g in gs if g['size']}
        totals = {}
        for g in gs:
            totals[g['file']] = totals.get(g['file'], 0) + g['total']
        vals = list(totals.values())
        if len(sizes) > 1 or not all(_close(vals[0], v) for v in vals[1:]):
            conflicts.append(gs)
    drill = draw_drill + q_drill + e_drill
    return {'lengths': lengths, 'conflicts': conflicts, 'drill': drill if draw_drill and len({x['dia'] for x in drill}) > 1 else [], 'drill_same': bool(draw_drill and len(drill) > len(draw_drill) and len({x['dia'] for x in drill}) == 1), 'notes': notes}


def _size(s):
    return f'{s[0]:g}x{s[1]:g}' if s else '규격 표기 없음'


def _cell(s):
    return re.sub(r'\s+', ' ', str(s)).replace('|', '/').strip()


def markdown(res):
    if not res:
        return ''
    L = ['**⑦ 도면에 적힌 연장·천공 지름 대조** (DXF 글자를 프로그램이 그대로 읽음. 어느 쪽이 맞는지는 판정하지 않음)']
    L += ['- ⚠️ ' + _cell(n) for n in res['notes']]
    if res['drill']:
        seen = []
        for x in res['drill']:
            t = f'{x["dia"]:g}mm ({_cell(x["where"])})'
            if t not in seen:
                seen.append(t)
        L.append('- 🔎 **천공 지름이 서로 다릅니다(확인 필요, 서로 다른 천공 작업일 수 있음):** ' + ' · '.join(seen[:12]) + (f' 외 {len(seen) - 12}곳' if len(seen) > 12 else ''))
    elif res['drill_same']:
        L.append('- 천공 지름 표기는 도면과 서류가 같습니다.')
    if res['conflicts']:
        L += ['', '같은 시설인데 도면끼리 규격이나 연장이 다른 것(도면마다 보여 주는 구간이 다를 수 있음):', '', '| 시설 | 도면별 표기 |', '|---|---|']
        for gs in res['conflicts'][:MAX_ROWS_SHOWN]:
            L.append(f'| {_cell(gs[0]["name"])} | ' + ' / '.join(f'{_cell(g["file"])}: {_size(g["size"])}, {g["total"]:g}m' for g in gs) + ' |')
    if res['lengths']:
        rows = sorted(res['lengths'], key=lambda x: x['verdict'] == '일치')
        L += ['', '도면 연장 ↔ 물량산출서:', '', '| 도면 | 시설(규격) | 도면 연장(m) | 물량산출서(m) | 판정 |', '|---|---|---|---|---|']
        for x in rows[:MAX_ROWS_SHOWN]:
            parts = (' = ' + ' + '.join(f'{v:g}' for v in x['parts'][:8]) + (' + …' if len(x['parts']) > 8 else '')) if len(x['parts']) > 1 else ''
            m = x['match']
            src = f'{m["total"]:g} ({_cell(m["name"])}, {_cell(m["sheet"])} {", ".join(str(r) for r in m["rows"][:4])}행)' if m else '-'
            src += ''.join(f' / 다른 시트 {c["total"]:g} ({_cell(c["sheet"])} {c["rows"][0]}행)' for c in x['others'][:3])
            L.append(f'| {_cell(x["file"])} | {_cell(x["name"])} ({_size(x["size"])}) | {x["total"]:g}{parts} | {src} | {x["verdict"]} |')
        if len(rows) > MAX_ROWS_SHOWN:
            L.append(f'\n(앞의 {MAX_ROWS_SHOWN}개만 표시, {len(rows) - MAX_ROWS_SHOWN}개 더 있음)')
    return '\n'.join(L) if len(L) > 1 else ''
