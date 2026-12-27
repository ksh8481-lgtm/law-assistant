"""횡단면도(DXF)의 측점마다 따로 그려진 작은 수량표 <-> 물량산출서의 측점별 단면적(토적계산서) 대조. AI 를 쓰지 않는다.

[읽는 표] '0+20.00' 같은 측점 글자 아래에 공종 이름과 값이 같은 배치로 되풀이되는 표. 공종 이름은 세로쓰기·병합이 많아 읽지 않는다.
[짝짓기] 표 안의 같은 자리에 있는 값들을 산출서의 단면적 열과 견줘, 대부분 측점에서 값이 같은 자리 하나를 그 공종의 칸으로 본다.
[판정] 그렇게 정해진 칸에서 값이 다른 측점만 '확인 필요'로 알린다. 어느 쪽이 맞는지는 정하지 않는다."""
import re

import drawing_specs as ds
import station_areas as sa

MIN_CARDS = 4                       # 같은 배치의 표가 이만큼은 있어야 한다
MIN_HITS = 3                        # 0 이 아닌 값이 이만큼은 같아야 그 공종의 칸으로 본다
MIN_RATE = 0.7
MAX_CARDS = 300
MAX_CELLS = 60000
REACH_X, REACH_UP, REACH_DOWN = 24, 2, 40       # 측점 글자에서 값까지의 거리 한도(글자 높이의 배수)
MAX_SHOWN = 30
_TITLE = re.compile(r'^(?:(?:NO|STA)\s*\.?\s*)?(\d+)\s*\+\s*(\d+(?:\.\d+)?)$', re.I)


def read(texts):
    """도면 글자 -> [{'key': (번호, 더한 거리), 'cells': {(칸, 줄): 값}}]. 표마다 배치가 같은 자리만 남긴다."""
    titles, nums = [], []
    for t in texts:
        s = str(t['text']).strip()
        m = _TITLE.match(s)
        if m:
            titles.append((t['x'], t['y'], t.get('h') or 1.0, (int(m.group(1)), float(m.group(2)))))
        elif s in sa._DASH:
            nums.append((t['x'], t['y'], t.get('w') or 0.0, None))              # '-' = 값 없음(0)
        elif sa._VALUE.match(s):
            nums.append((t['x'], t['y'], t.get('w') or 0.0, float(s.replace(',', ''))))
    if not MIN_CARDS <= len(titles) <= MAX_CARDS or len(nums) > MAX_CELLS:
        return []
    raw = [[] for _ in titles]
    for x, y, w, v in nums:
        best = None
        for i, (tx, ty, h, _k) in enumerate(titles):
            dx, dy = (x + w / 2 - tx) / h, (y - ty) / h
            if -REACH_DOWN < dy < REACH_UP and abs(dx) < REACH_X and (best is None or dx * dx + dy * dy < best[0]):
                best = (dx * dx + dy * dy, i, dx, dy)
        if best:
            raw[best[1]].append((best[2], best[3], v))
    rows = _bands([c[1] for r in raw for c in r], 0.6)
    cols = _bands([c[0] for r in raw for c in r if c[2] is not None], 1.0)      # '-' 는 폭이 좁아 가운데가 어긋나므로 숫자로 칸을 정한 뒤 가장 가까운 칸에 넣는다
    if not cols:
        return []
    cards = []
    for (_x, _y, _h, key), r in zip(titles, raw):
        cells = {}
        for dx, dy, v in r:
            k = (_nearest(cols, dx) if v is None else _band(cols, dx), _band(rows, dy))
            if k[0] is None:
                continue
            v = v or 0.0
            if k in cells and cells[k] != v:
                cells[k] = None                                       # 한 자리에 다른 값이 둘이면 표의 칸이 아니다
            else:
                cells.setdefault(k, v)
        cards.append({'key': key, 'cells': cells})
    seen = {}
    for c in cards:
        for k in c['cells']:
            seen[k] = seen.get(k, 0) + 1
    keep = {k for k, n in seen.items() if n >= max(MIN_CARDS, 0.7 * len(cards))}
    cards = [{'key': c['key'], 'cells': {k: v for k, v in c['cells'].items() if k in keep and v is not None}} for c in cards]
    cards = [c for c in cards if len(c['cells']) >= 2]
    return cards if len(cards) >= MIN_CARDS else []


def _bands(values, gap):
    """가까운 값끼리 묶은 구간의 [(시작, 끝)]"""
    out = []
    for v in sorted(values):
        if out and v - out[-1][1] <= gap and v - out[-1][0] <= 3 * gap:
            out[-1][1] = v
        else:
            out.append([v, v])
    return out


def _band(bands, v):
    lo, hi = 0, len(bands) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if v > bands[mid][1]:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _nearest(bands, v, limit=2.0):
    near = sorted((max(a - v, v - b, 0), i) for i, (a, b) in enumerate(bands))[:2]
    if near[0][0] > limit or (len(near) > 1 and near[1][0] - near[0][0] < 0.3):       # 두 칸의 가운데쯤이면 어느 칸인지 정하지 않는다
        return None
    return near[0][1]


def _match_table(tb, cards):
    """산출서 표 하나 <-> 도면 표들. -> {'cols': {열: 칸}, 'cells', 'diff', 'rows'} 또는 None"""
    cand = []
    for r in tb['rows']:
        cs = [c for c in cards if r['key'][0] == c['key'][0] and abs(r['key'][1] - c['key'][1]) <= sa.KEY_TOL and not r['key'][2] and not r['key'][3]]
        if cs:
            cand.append((r, cs))
    if len(cand) < MIN_HITS:
        return None
    slots = sorted({k for _r, cs in cand for c in cs for k in c['cells']})
    same = lambda a, b: b is not None and abs(a - b) <= sa.SAME

    def pick(rows):
        """열마다 값이 가장 많이 맞는 자리. 맞는 자리가 둘 이상이면 정하지 않는다."""
        out = {}
        for k in range(len(tb['names'])):
            score = []
            for s in slots:
                pos = hit = 0
                kinds = set()
                for r, cs in rows:
                    a, bs = r['a'][k], [c['cells'][s] for c in cs if s in c['cells']]
                    ok = any(same(a, b) for b in bs)
                    if a or not ok:
                        pos += 1
                    if a and ok:
                        hit += 1
                        kinds.add(a)
                if hit >= MIN_HITS and len(kinds) >= MIN_HITS and hit >= MIN_RATE * pos:
                    score.append((hit / pos, hit, s))
            score.sort(reverse=True)
            if score and (len(score) == 1 or score[0][:2] > score[1][:2]):
                out[k] = score[0][2]
        return out
    cols = pick(cand)
    if not cols:
        return None
    # 같은 측점 이름의 표가 둘이면(본선·측면부) 정해진 칸이 더 많이 맞는 쪽만 남기고 다시 정한다
    chosen = [(r, [max(cs, key=lambda c: sum(1 for k, s in cols.items() if same(r['a'][k], c['cells'].get(s))))]) for r, cs in cand]
    cols = pick(chosen)
    if not cols:
        return None
    diff, cells = [], 0
    at = {id(r): i for i, r in enumerate(tb['rows'])}
    for r, (c,) in chosen:
        for k, s in cols.items():
            if s not in c['cells']:
                continue
            a, b = r['a'][k], c['cells'][s]
            cells += 1
            if not same(a, b):
                i = at[id(r)]
                near = (r['dist'] if i else 0) + (tb['rows'][i + 1]['dist'] if i + 1 < len(tb['rows']) else 0)
                diff.append({'row': r['row'], 'key': r['key'], 'col': k, 'sheet': a, 'drawing': b, 'volume': (b - a) / 2 * near})
    return {'cols': cols, 'cells': cells, 'rows': len(chosen), 'diff': diff}


def compare(drawings, quantity_inputs):
    """drawings: [{'file','cards': read() 결과}] -> {'tables','notes'} 또는 None"""
    import estimate_check as ec
    drawings = [d for d in drawings if d.get('cards')]
    if not drawings:
        return None
    out, notes = [], []
    for p in quantity_inputs:
        path = p['path'] if isinstance(p, dict) else p
        fname = (p.get('name') if isinstance(p, dict) else None) or str(path).replace('\\', '/').split('/')[-1]
        if not fname.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            for sheet, rows, _cut in ec.iter_grid(path):
                for tb in sa.tables(rows)[:sa.MAX_TABLES]:
                    got = [(m, d['file']) for d in drawings for m in [_match_table(tb, d['cards'])] if m]
                    if got:
                        m, f = max(got, key=lambda g: (len(g[0]['cols']), g[0]['cells'] - len(g[0]['diff'])))
                        used = [k for k in range(len(tb['names'])) if any(r['a'][k] for r in tb['rows'])]
                        out.append(dict(m, file=fname, sheet=sheet.strip(), drawing=f, names=tb['full'], unread=[k for k in used if k not in m['cols']]))
        except Exception as e:
            notes.append(f'물량산출서 "{fname}": 측점별 표와 견주는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    return {'tables': out, 'notes': notes} if out or notes else None


def markdown(res):
    if not res:
        return ''
    c = ds._cell
    L = ['**⑪ 횡단면도 측점마다 적힌 수량표 ↔ 물량산출서 단면적** (DXF·엑셀의 숫자를 프로그램이 읽어 비교함. 어느 쪽이 맞는지는 판정하지 않음)']
    L += ['- ⚠️ ' + c(n) for n in res['notes']]
    name = lambda t, k: c(t['names'][k] or f'{k + 1}번째 공종')
    rows = []
    for t in res['tables']:
        L.append(f'- {c(t["file"])} / {c(t["sheet"])}: 도면 {c(t["drawing"])}와 측점 {t["rows"]}곳·공종 {len(t["cols"])}개·{t["cells"]}칸 비교, '
                 + (f'**다름 {len(t["diff"])}칸(확인 필요)**' if t['diff'] else '모두 같음')
                 + (f'. 도면에서 자리를 정하지 못해 비교하지 않은 공종: {", ".join(name(t, k) for k in t["unread"])}' if t['unread'] else ''))
        rows += [f'| {c(t["file"])} / {c(t["sheet"])} {d["row"]}행 | {d["key"][0]}+{d["key"][1]:.2f} | {name(t, d["col"])} | {d["drawing"]:,.2f} | {d["sheet"]:,.2f} | {d["volume"]:+,.1f} |' for d in t['diff']]
    if rows:
        L += ['', '도면과 산출서의 값이 다른 곳(물량 차이는 앞뒤 측점 거리로 어림한 값이며, +는 도면대로 하면 늘어난다는 뜻입니다):', '',
              '| 위치 | 측점 | 공종 | 도면 | 산출서 | 물량 차이(어림) |', '|---|---|---|---|---|---|'] + rows[:MAX_SHOWN]
        if len(rows) > MAX_SHOWN:
            L.append(f'\n(앞의 {MAX_SHOWN}개만 표시, {len(rows) - MAX_SHOWN}개 더 있음)')
    return '\n'.join(L)
