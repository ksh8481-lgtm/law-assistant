"""물량산출서의 '펼친 집계표'(공종 세부를 열로 나눈 서식) 검산.

금천지구 서식(quantity_summary.py)은 유형마다 (단위당 수량, 계) 두 칸이다. 사항지구처럼 공종 세부(토공·깨기·배수공·부대공 ...)를
열로 펼치고 맨 끝에 계·할증률·합계를 둔 서식은 읽지 못해 집계표 전체가 빠졌다. 여기서는 프로그램이 다음 셋만 계산한다(AI 없음).
  1) 같은 줄 합계: 구분 칸들의 합 = 계
  2) 할증: 합계(또는 할증수량) = 계 x (1+할증률)  (올림·반올림 허용)
  3) 시트 간 이월: 칸 머리글이 다른 집계 시트의 공종 이름(예: 배수공)이면, 그 칸의 값 = 그 시트의 같은 항목 수량
결과는 숫자가 어긋난다는 사실과 위치만 낸다(원인은 추측하지 않는다). 읽지 못한 서식은 읽지 못했다고 밝힌다.
"""
import math
import re

import estimate_check as ec

TOL_ABS = 0.0051            # 소수 둘째 자리 반올림 차이
TOL_REL = 5e-5
SPECIAL = {'계': 'total', '합계': 'grand', '수량': 'qty', '할증률': 'rate', '할증': 'rate', '할증량': 'extra', '할증수량': 'extra', '비고': 'note'}
META = {'공종', '규격', '구분', '단위', '품명', '명칭'}
STRIP_WORDS = ('수량집계표', '수량집계', '자재집계표', '자재집계', '집계표', '집계')
BAND_MAX = 3


def _n(s):
    return re.sub(r'\s+', '', str(s or ''))


def _unit(u):
    return ec.norm_text(u)


def _lab(s):
    """머리글 글자: 공백과 괄호 안 글자('할증률(%)' -> '할증률', '(A+B)' -> '')를 없앤다."""
    return re.sub(r'[(（][^)）]*[)）]', '', _n(s))


def _close(a, b, extra=0.0):
    return abs(a - b) <= max(TOL_ABS + extra, TOL_REL * max(abs(a), abs(b)))


def sheet_kind(sheet):
    return '자재' if '자재' in sheet else '수량'


def sheet_base(sheet):
    t = _n(sheet)
    for w in STRIP_WORDS:
        t = t.replace(w, '')
    return t


def parse_sheet(rows):
    """시트 한 장 -> {'items': [...], 'part_labels': [...], 'has_total': bool} 또는 None(머리글을 못 찾음).
    item = {'row','name','spec','unit','key','parts':{칸 이름: 값},'total','qty','rate','extra','grand','subtotal'}"""
    hi = unit_h = None
    for i, (_rn, cells) in enumerate(rows[:8]):
        labs = {_lab(v): c for c, v in cells.items() if isinstance(v, str)}
        if '공종' in labs and '단위' in labs:
            hi, unit_h = i, labs['단위']
            break
    if hi is None:
        return None
    band = [hi]
    for j in range(hi + 1, min(hi + 1 + BAND_MAX, len(rows))):
        cells = rows[j][1]
        strs = [c for c, v in cells.items() if isinstance(v, str)]
        # 머리글 아래 보조 줄은 구분 칸 위치(단위 열보다 오른쪽)에만 글자가 있다. 왼쪽(공종·규격·단위 열)에 글자가 있으면 소제목·데이터 줄이다.
        if any(isinstance(v, float) for v in cells.values()) or not strs or min(strs) <= unit_h or rows[j][0] > rows[band[-1]][0] + 1:
            break
        band.append(j)
    seg = {}
    for b in band:
        for c, v in rows[b][1].items():
            if isinstance(v, str) and _lab(v):
                seg.setdefault(c, []).append(_lab(v))
    cols = {}                                           # 열 -> 의미
    name_c = spec_c = unit_c = None
    for c, parts in seg.items():
        for lab in parts:
            if lab == '공종' and name_c is None:
                name_c = c
            elif lab == '규격' and spec_c is None:
                spec_c = c
            elif lab == '단위' and unit_c is None:
                unit_c = c
    if name_c is None or unit_c is None:
        return None
    special_cols = [c for c, parts in seg.items() if c > unit_c and parts[-1] in SPECIAL and SPECIAL[parts[-1]] != 'note']
    first_special = min(special_cols) if special_cols else None
    for c, parts in seg.items():
        if c <= unit_c:
            continue
        last = parts[-1]
        if last in SPECIAL:
            cols[c] = SPECIAL[last]
        elif last in META:
            continue
        elif first_special is None or c < first_special:         # 계·합계·수량·할증 칸보다 왼쪽의 칸만 구분 칸이다(오른쪽의 낯선 숫자 열은 합산하지 않는다)
            cols[c] = ('part', last)
    names = [v[1] for v in cols.values() if isinstance(v, tuple)]
    for c, v in list(cols.items()):                             # 2단 머리글(좌안/토공, 우안/토공)처럼 끝 이름이 같은 칸은 전체 경로로 구별한다(서로 덮어쓰지 않도록)
        if isinstance(v, tuple) and names.count(v[1]) > 1:
            cols[c] = ('part', '/'.join(seg[c]))
    names = [v[1] for v in cols.values() if isinstance(v, tuple)]
    for c, v in list(cols.items()):                             # 합친 머리글이라 경로까지 같으면 열 번호를 붙인다
        if isinstance(v, tuple) and names.count(v[1]) > 1:
            cols[c] = ('part', f'{v[1]}#{c}')
    pairs = _unit_pairs(rows[band[-1] + 1:], cols, (name_c, spec_c, unit_c), set(seg))
    items, cur_name = [], ''
    for rn, cells in rows[band[-1] + 1:]:
        name = cells.get(name_c)
        name_is_total = isinstance(name, str) and bool(ec.TOTAL_ROW_RE.search(_n(name)))
        if isinstance(name, str) and name.strip() and not name_is_total:
            cur_name = name                                  # '소계' 줄이 아래 줄들의 공종 이름을 덮어쓰지 않는다
        spec = cells.get(spec_c) if spec_c is not None else ''
        spec = spec.strip() if isinstance(spec, str) else (f'{spec:g}' if isinstance(spec, float) else '')       # 숫자로 적은 규격(관경 300 등)도 규격이다
        if not any(isinstance(cells.get(c), float) for c in cols):
            continue
        it = {'row': rn, 'name': cur_name, 'spec': spec, 'unit': str(cells.get(unit_c) or '').strip(), 'parts': {}, 'total': None, 'qty': None,
              'rate': None, 'extra': None, 'grand': None, 'units': []}
        it['key'] = (_n(ec.strip_numbering(cur_name)), _n(spec))
        it['subtotal'] = bool(ec.TOTAL_ROW_RE.search(_n(spec))) or name_is_total
        for c, kind in cols.items():
            v = cells.get(c)
            if c in pairs:                                       # '1m당 수량 | 수량' 두 칸: 합산하는 것은 오른쪽의 수량이다
                w = cells.get(c + 1)
                if isinstance(v, float) and isinstance(w, float):
                    it['units'].append((kind[1], v, pairs[c], w))
                v = w
            if not isinstance(v, float):
                continue
            if isinstance(kind, tuple):
                it['parts'][kind[1]] = v
            elif kind != 'note':
                it[kind] = v
        items.append(it)
    part_labels = [k[1] for k in cols.values() if isinstance(k, tuple)]
    kinds = set(k for k in cols.values() if not isinstance(k, tuple))
    if not items or not (part_labels or 'rate' in kinds or 'qty' in kinds or 'total' in kinds or 'grand' in kinds):
        return None
    return {'items': items, 'part_labels': part_labels, 'kinds': kinds}


def _unit_pairs(rows, cols, left, headed):
    """유형마다 '단위당 수량 | 수량' 두 칸이고 머리글 바로 아래 줄에 연장·개소가 적힌 서식이면 {단위당 칸: 연장}.
    두 칸이 다 있는 곳의 60% 이상에서 단위당 x 연장 = 수량일 때만 그 서식으로 본다."""
    base = {}
    for _rn, cells in rows[:3]:
        if any(cells.get(c) not in (None, '') for c in left if c is not None):
            break
        base.update({c: v for c, v in cells.items() if isinstance(v, float) and v > 0 and isinstance(cols.get(c), tuple) and c + 1 not in headed})
    ok = n = 0
    for _rn, cells in rows:
        for c, b in base.items():
            u, w = cells.get(c), cells.get(c + 1)
            if isinstance(u, float) and isinstance(w, float) and w:
                n += 1
                ok += _product_ok(u, b, w)
    return base if n and ok >= 0.6 * n else {}


def _product_ok(u, b, w):
    return _close(u * b, w, 0.0006) or _ceil_ok(w, u * b)


def _base_qty(it, sh):
    """이 항목의 할증 전 수량(시트 간 대조·할증 검산의 기준)."""
    if it['qty'] is not None:
        return it['qty']
    if it['total'] is not None:
        return it['total']
    if it['parts'] and ('rate' in sh['kinds'] or 'extra' in sh['kinds'] or 'grand' in sh['kinds']):
        return sum(it['parts'].values())
    return it['grand']


def _ceil_ok(a, computed):
    """정수로 올림·반올림해 적는 단위(포대·EA 등)면 허용한다. 계산값이 1 미만이면 허용하지 않는다(ton 0.515 를 1.0 으로 적은 오기입을 놓치지 않으려고)."""
    if not (math.isfinite(a) and math.isfinite(computed)) or computed < 1:
        return False
    computed = round(computed, 9)                            # 107.00000000000001 같은 부동소수점 찌꺼기 제거
    return abs(a - round(a)) < 1e-9 and (computed <= a < computed + 1 or math.floor(computed + 0.5) == a)


def _fits(v, expected):
    return _close(v, expected, 0.0006) or _ceil_ok(v, expected)


def check_sheet(sheet, sh):
    """같은 줄 합계와 할증 검산. -> (지적 목록, 검산한 칸 수)"""
    findings, checked = [], 0
    kinds = sh['kinds']
    for it in sh['items']:
        if it['subtotal']:
            continue
        total = it['total']
        if total is None and it['grand'] is not None and not ({'rate', 'extra', 'qty'} & kinds):
            total = it['grand']                            # '계' 열 없이 '합계'만 있는 서식(칸 합 = 합계)
        if total is not None and it['parts']:
            checked += 1
            s = sum(it['parts'].values())
            if not _close(s, total, 0.005 * max(0, len(it['parts']) - 1)):
                findings.append({'kind': '칸 합계 불일치', 'sheet': sheet, 'row': it['row'], 'name': it['name'], 'spec': it['spec'],
                                 'detail': f'칸 {len(it["parts"])}개의 합 {ec.fmt(s)} / 기재 계 {ec.fmt(total)} (차이 {ec.fmt(total - s)})'})
        for label, u, b, w in it['units']:
            checked += 1
            if not _product_ok(u, b, w):
                findings.append({'kind': '단위수량 계산 불일치', 'sheet': sheet, 'row': it['row'], 'name': it['name'], 'spec': it['spec'],
                                 'detail': f'"{label}" {ec.fmt(u)} x {ec.fmt(b)} = {ec.fmt(u * b)} / 기재 {ec.fmt(w)}'})
        base = _base_qty(it, sh)
        if base is not None and it['rate'] is not None:
            raw = it['rate']
            rates = [raw] if raw < 0.5 else ([raw, raw / 100.0] if raw <= 1 else [raw / 100.0])      # 0.5~1 은 소수(50~100%)인지 %숫자(0.5~1%)인지 알 수 없어 둘 다 허용
            for label, v in (('합계', it['grand']), ('할증수량', it['extra'])):
                if v is None:
                    continue
                checked += 1
                ok = False
                for rate in rates:
                    after, only = base * (1 + rate), base * rate
                    if _fits(v, after) or (label == '할증수량' and _fits(v, only)):       # 할증수량 칸은 할증된 양(기준 x 할증률)일 수도, 할증 후 양일 수도 있다
                        ok = True
                    if label == '합계' and it['extra'] is not None and _close(v, base + it['extra'], 0.0006):
                        ok = True                          # 합계 = 계 + 기재한 할증량(할증량을 올림해 적은 경우 포함)
                if not ok:
                    rate = rates[0]
                    findings.append({'kind': '할증 계산 불일치', 'sheet': sheet, 'row': it['row'], 'name': it['name'], 'spec': it['spec'],
                                     'detail': f'{ec.fmt(base)} x (1+{rate:g}) = {ec.fmt(base * (1 + rate))} / 기재 {label} {ec.fmt(v)}'})
    return findings, checked


def check_carryover(sheets):
    """칸 머리글이 다른 집계 시트의 공종 이름이면 그 시트의 같은 항목 수량과 대조한다.
    sheets = [{'file','sheet','parsed'}]. -> (지적, 대조한 칸 수, 대응 항목을 못 찾은 칸 목록)"""
    guests = {}
    for s in sheets:
        k = (sheet_base(s['sheet']), sheet_kind(s['sheet']))
        if k[0]:
            guests.setdefault(k, []).append(s)
    findings, compared, missing = [], 0, []
    for host in sheets:
        kind = sheet_kind(host['sheet'])
        for label in host['parsed']['part_labels']:
            g = guests.get((label, kind))
            if g and len(g) > 1:
                g = [x for x in g if x['file'] == host['file']]      # 같은 이름의 시트가 여러 파일에 있으면 같은 파일의 것만 짝으로 본다
            if not g or len(g) != 1 or g[0] is host:
                continue                                    # 짝이 없거나 모호하면 대조하지 않는다
            gs = g[0]
            gmap = {}
            for it in gs['parsed']['items']:
                if not it['subtotal']:
                    gmap.setdefault(it['key'], []).append(it)
            host_keys = {}
            for it in host['parsed']['items']:
                if not it['subtotal']:
                    host_keys[it['key']] = host_keys.get(it['key'], 0) + 1
            for it in host['parsed']['items']:
                v = it['parts'].get(label)
                if v is None or it['subtotal'] or host_keys.get(it['key'], 0) > 1:
                    continue                                 # 같은 이름·규격 줄이 여러 개(구간별 등)면 어느 줄이 짝인지 알 수 없다
                cand = gmap.get(it['key'])
                if not cand or len(cand) != 1:
                    if v != 0 and not cand:
                        missing.append({'sheet': host['sheet'], 'row': it['row'], 'name': it['name'], 'spec': it['spec'], 'label': label, 'value': v, 'guest': gs['sheet']})
                    continue
                gv = _base_qty(cand[0], gs['parsed'])
                if gv is None or (_unit(it['unit']) and _unit(cand[0]['unit']) and _unit(it['unit']) != _unit(cand[0]['unit'])):
                    continue                                 # 단위가 다르면(ton / kg) 같은 수량이 아니다
                compared += 1
                if not _close(v, gv):
                    findings.append({'kind': '시트 간 수량 불일치', 'sheet': host['sheet'], 'row': it['row'], 'name': it['name'], 'spec': it['spec'],
                                     'detail': f'"{label}" 칸 {ec.fmt(v)} / {gs["sheet"]} {cand[0]["row"]}행 {ec.fmt(gv)} (차이 {ec.fmt(v - gv)})' + (f' [{gs["file"]}]' if gs['file'] != host['file'] else '')})
    return findings, compared, missing


def analyze(grids):
    """grids = [(파일 이름, ec.read_grid 결과)] -> 결과 dict(없으면 None)."""
    sheets, unread, truncated = [], [], []
    for fname, grid in grids:
        for sheet, rows, _trunc in grid:
            if '집계' not in sheet:
                continue
            if _trunc:
                truncated.append(f'{fname} / {sheet}')
            try:
                p = parse_sheet(rows)
            except Exception:
                p = None
            if p is None:
                unread.append(f'{fname} / {sheet}')
                continue
            sheets.append({'file': fname, 'sheet': sheet, 'parsed': p})
    if not sheets:
        return None
    findings, checked = [], 0
    for s in sheets:
        try:
            f, n = check_sheet(s['sheet'], s['parsed'])
        except Exception:                                    # 시트 하나의 이상한 값이 다른 시트의 검산을 막지 않게 한다
            unread.append(f'{s["file"]} / {s["sheet"]} (계산 중 오류)')
            continue
        findings += f
        checked += n
    cf, compared, missing = check_carryover(sheets)
    findings += cf
    return {'sheets': [s['sheet'] for s in sheets], 'where': [(s['file'], s['sheet']) for s in sheets], 'checked': checked, 'carry_compared': compared, 'findings': findings, 'missing': missing, 'unread': unread, 'truncated': truncated}


def markdown(res, limit=ec.LIST_LIMIT):
    if not res:
        return ''
    lines = ['', '**③ 물량산출서 펼친 집계표 검산** (공종 세부를 열로 펼친 서식: 칸 합계·할증·시트 간 이월)']
    lines.append(f'- 읽은 시트 {len(res["sheets"])}개 · 같은 줄 합계·할증 검산 {res["checked"]:,}칸 · 다른 시트와 수량 대조 {res["carry_compared"]:,}칸')
    f = res['findings']
    if not f:
        if res['checked'] or res['carry_compared']:
            lines.append('- 검산·대조한 칸에서 어긋난 곳은 없습니다.')
        else:
            lines.append('- ⚠️ 검산하거나 대조할 수 있는 칸이 없었습니다(계산할 관계가 없는 집계 시트뿐). "이상 없음"이 아니라 "검산 못 함"입니다.')
    else:
        kinds = {}
        for x in f:
            kinds[x['kind']] = kinds.get(x['kind'], 0) + 1
        lines.append('- 발견: ' + ', '.join(f'{k} {v}건' for k, v in kinds.items()))
        lines += ['', '| 구분 | 시트/행 | 항목 | 내용 |', '|---|---|---|---|']
        for x in f[:limit]:
            nm = (x['name'] + (f' ({x["spec"]})' if x['spec'] else '')).strip()
            lines.append(f'| {x["kind"]} | {ec._md_cell(x["sheet"])} {x["row"]}행 | {ec._md_cell(nm)} | {ec._md_cell(x["detail"])} |')
        if len(f) > limit:
            lines.append(f'\n(앞의 {limit}건만 표시, {len(f) - limit}건 더 있음)')
    if res['missing']:
        lines.append(f'- 참고: 다른 시트의 칸인데 그 시트에서 같은 이름의 항목을 찾지 못해 대조하지 못한 칸이 {len(res["missing"])}개 있습니다(이름 표기가 다를 수 있음): '
                     + ', '.join(f'{ec._md_cell(m["sheet"])} {m["row"]}행 {ec._md_cell(m["name"])}[{ec._md_cell(m["label"])}]' for m in res['missing'][:6]) + (' ...' if len(res['missing']) > 6 else ''))
    if res['unread']:
        lines.append('- 서식을 읽지 못해 점검하지 않은 집계 시트: ' + ', '.join(ec._md_cell(u) for u in res['unread'][:6]) + (f' 외 {len(res["unread"]) - 6}개' if len(res['unread']) > 6 else ''))
    if res.get('truncated'):
        lines.append('- ⚠️ 줄이 너무 많아 앞부분만 읽은 시트(뒤쪽 항목은 검산에서 빠졌습니다): ' + ', '.join(ec._md_cell(u) for u in res['truncated'][:6]))
    return '\n'.join(lines)
