"""평면도의 '수량집계표'(공종·규격·단위·수량)를 읽어 (1) 같은 항목이 도면끼리 같은지, (2) 물량산출서 위치조서의 '합계'와 같은지 대조한다.

[왜] 구조물 상세도의 재료표는 개소당·m당 수량이고(drawing_tables), 평면도 한쪽의 '수량집계표'는 사업 전체 총수량(측구 연장, 개소 수, 포장 면적 등)이다.
평면도의 선은 개략도(심볼) 수준이라 선 길이로 물량을 재지 않는다(실제 도면: 측구 선 합 38 대 표 306m). 도면에 적힌 표를 읽어 숫자끼리 맞춘다.
[원칙] 계산·대조는 프로그램이 한다. 항목 이름이 애매해 짝이 하나로 정해지지 않으면 대조하지 않고 '확인 불가'로 둔다(틀린 지적이 가장 해롭다).
"""
import re

import drawing_tables as dt

QTY_TOL = 0.0005           # 최소 허용(부동소수 오차). 실제 허용은 도면에 적힌 자릿수의 반올림 범위다(_tol)
_PLAN_TITLE = re.compile(r'평면도')


def _n(s):
    return re.sub(r'\s+', '', str(s if s is not None else ''))


def is_plan_title(title):
    return bool(_PLAN_TITLE.search(_n(title)))


# ------------------------------------------------------------------ 도면의 수량집계표
def read_plan_items(tables):
    """도면 표 목록(dict: columns, rows) -> [{'group','name','spec','unit','qty','raw','where'}].
    머리줄에 공종·규격·단위·수량 열이 있는 표만 읽는다. 열 묶음이 옆으로 여러 번 반복되는 넓은 표(3단)도 묶음마다 읽는다.
    공종 칸이 비어 있으면 같은 묶음의 윗줄 공종을 잇는다(병합 칸). 수량이 없는 줄('배수공' 같은 소제목)은 그룹 이름으로만 쓴다."""
    items = []
    for t in tables or []:
        cols = [_n(c) for c in (t.get('columns') or [])]
        body = list(t.get('rows') or [])
        if '공종' not in cols:                                           # 제목 줄('▣ 수량집계표')이 첫 줄이면 그 아래 머리줄을 찾는다
            for hi, row in enumerate(body[:4]):
                names = [_n(c) for c in row]
                if all(k in names for k in ('공종', '규격', '단위', '수량')):
                    cols, body = names, body[hi + 1:]
                    break
        starts = [i for i, c in enumerate(cols) if c == '공종']
        for k, i0 in enumerate(starts):
            end = starts[k + 1] if k + 1 < len(starts) else len(cols)
            idx = {}
            for key in ('규격', '단위', '수량'):
                j = next((j for j in range(i0 + 1, end) if cols[j] == key), None)
                if j is None:
                    break
                idx[key] = j
            if len(idx) < 3:
                continue
            name, group = '', ''
            for ri, row in enumerate(body):
                def cell(j):
                    return str(row[j]).strip() if j < len(row) and row[j] is not None else ''
                nm, spec, unit, raw = cell(i0), cell(idx['규격']), cell(idx['단위']), cell(idx['수량'])
                qty = dt.parse_number(raw) if raw else None
                if nm:
                    name = nm
                if qty is None:
                    if nm and not spec and not unit:
                        group = nm
                    continue
                if not name:
                    continue
                items.append({'group': group, 'name': name, 'spec': spec, 'unit': unit, 'qty': qty, 'raw': raw, 'where': f'{t.get("name") or "수량집계표"} {ri + 1}번째 줄'})
    return items


# ------------------------------------------------------------------ PDF(AI 판독): 두 번 읽어 같은 항목만 확정
def _same_item(x, y):
    if abs(x['qty'] - y['qty']) > 1e-9 or unit_class(x['unit']) != unit_class(y['unit']):
        return False
    sx, sy = re.sub(r'^d(?=\d)', '', _norm_text(x['spec'])), re.sub(r'^d(?=\d)', '', _norm_text(y['spec']))
    if sx != sy:
        return False
    return _norm_text(x['name']) == _norm_text(y['name'])                              # 이름·규격·단위·수량이 모두 같아야 확정(비슷한 이름은 같다고 보지 않는다)


def confirm_items(ia, ib):
    """AI 가 같은 쪽을 두 번 읽은 항목 목록(ia, ib). 이름·규격·단위·수량이 두 번 모두 같은 항목만 확정한다. 반환: (확정 항목, 불확실 [{'a','b','why'}]).
    ib 가 None(두 번째 읽기 실패)이면 모두 불확실이다."""
    if ib is None:
        return [], [{'a': it, 'b': None, 'why': '두 번째 읽기에 실패'} for it in ia]
    used, confirmed, unsure = set(), [], []
    left = []
    for it in ia:
        j = next((j for j, jt in enumerate(ib) if j not in used and _same_item(it, jt)), None)
        if j is None:
            left.append(it)
        else:
            used.add(j)
            confirmed.append(it)
    for it in left:                                                       # 같은 줄로 보이는데 값이 다른 것(이름·규격이 같고 수량·단위가 다름)을 짝지어 보여 준다
        j = next((j for j, jt in enumerate(ib) if j not in used
                  and _norm_text(it['name']) == _norm_text(jt['name'])
                  and re.sub(r'^d(?=\d)', '', _norm_text(it['spec'])) == re.sub(r'^d(?=\d)', '', _norm_text(jt['spec']))), None)
        if j is None:
            unsure.append({'a': it, 'b': None, 'why': '두 번째 읽기에서 같은 항목이 나오지 않음'})
        else:
            used.add(j)
            unsure.append({'a': it, 'b': ib[j], 'why': '두 번 읽은 값이 다름'})
    for j, jt in enumerate(ib):
        if j not in used:
            unsure.append({'a': None, 'b': jt, 'why': '첫 번째 읽기에서 같은 항목이 나오지 않음'})
    return confirmed, unsure


# ------------------------------------------------------------------ 이름·규격 비교
def _canon_numbers(s):
    def f(m):
        v = float(m.group(0))
        return ('%f' % v).rstrip('0').rstrip('.')
    return re.sub(r'\d+(?:\.\d+)?', f, s)


def _norm_text(s):
    """공백·괄호·쉼표를 없애고 소문자로. 규격 앞 글자(Ø·φ)를 떼고 숫자 표기(1.0 = 1)를 맞춘다."""
    t = re.sub(r'[\s()\[\],·:;]+', '', str(s if s is not None else '')).lower()
    t = re.sub(r'[ø⌀φΦ]', '', t).replace('룸', '륨')          # AI 가 '플륨관'을 '플룸관'으로 읽는 흔한 오독을 같은 글자로 본다
    return _canon_numbers(t)


def _name_parts(name):
    """'횡배수관(PE다중벽관)' -> ['횡배수관', 'pe다중벽관']"""
    parts = [p for p in re.split(r'[()\[\]]', str(name or '')) if _n(p)]
    return [_norm_text(p) for p in parts]


def _spec_in(spec, label):
    """규격(예: 'D500', '400C', 'TYPE-A', '0.5x0.5')이 라벨 안에 경계가 맞게 들어 있는가."""
    s = _norm_text(spec)
    s = re.sub(r'^d(?=\d)', '', s)
    if not s:
        return True
    typed = re.fullmatch(r'type([a-z]+)', s.replace('-', ''))
    if typed:                                                                          # TYPE-A 가 TYPE-AB 에 맞지 않게 유형 글자 전체를 비교한다(공백을 지우기 전 라벨에서)
        return typed.group(1) in re.findall(r'type[\s\-_]*([a-z]+)(?![a-z\d])', str(label or '').lower())
    lab = re.sub(r'(?<![a-z])d(?=\d)', '', _norm_text(label))
    lab = lab.replace('-', '')
    s = s.replace('-', '')
    behind = r'(?<![\d.])' if re.fullmatch(r'[\d.]+', s) else r'(?<![\d.a-z])'        # 숫자뿐인 규격('500')은 앞의 단위 글자('(M) Ø500' -> 'm500')를 허용
    return re.search(behind + re.escape(s) + r'(?![\d.])', lab) is not None


def _decimals(raw):
    m = re.search(r'\.(\d+)', str(raw or ''))
    return len(m.group(1)) if m else 0


def _tol(raw):
    """도면에 적힌 자릿수의 반올림 범위: '5' 는 +-0.5, '174.2' 는 +-0.05 (산출서의 174.19 와 같다고 본다)."""
    return 0.5 * 10 ** -_decimals(raw) + QTY_TOL


def unit_class(u):
    n = re.sub(r'[\s.^]', '', str(u or '')).lower().replace('²', '2').replace('³', '3').replace('㎡', 'm2').replace('㎥', 'm3')
    if n in ('m', '미터'):
        return 'len'
    if n in ('m2', 'ㅡ2'):
        return 'area'
    if n == 'm3':
        return 'vol'
    if n in ('ea', '개', '개소', '조', '본', '식', '경간', '곳'):
        return 'count'
    if n in ('ton', 't', '톤', 'kg'):
        return 'mass'
    return ''


def _label_unit(strings):
    """머리글자에 '(M)', '(EA)' 처럼 단위가 괄호로 적혀 있으면 그 단위 분류(둘 이상 다르면 모름)."""
    got = {unit_class(m.group(1)) for st in strings for m in re.finditer(r'\(\s*([^()\s]{1,3})\s*\)', str(st))}
    got.discard('')
    return got.pop() if len(got) == 1 else ''


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ------------------------------------------------------------------ 물량산출서 위치조서의 합계
def read_location_totals(sheet_name, rows):
    """'… 위치조서'·'… 조서' 시트의 합계 줄에서 열마다 (라벨, 합계) 를 읽는다. rows: [(줄번호, {열번호: 값})].
    라벨 = 시트 이름 + 그 열의 머리글자(왼쪽 칸이 병합된 머리글자도 이어 받음). 합계 줄·머리글자를 찾지 못하면 빈 목록."""
    data = [(rn, r) for rn, r in rows if isinstance(r, dict)]
    first = None
    for i, (rn, r) in enumerate(data):
        if any(c <= 3 and ((_is_num(v) and v == int(v)) or (isinstance(v, str) and re.fullmatch(r'\d+라인', _n(v)))) for c, v in r.items() if c is not None):
            first = i
            break
    if first is None:
        return []
    found = []
    for i in range(first, len(data)):
        r = data[i][1]
        names = [_n(v) for c, v in r.items() if c <= 3 and isinstance(v, str)]
        got = 3 if '합계' in names else 2 if '소계' in names else 1 if '계' in names else 0
        if got and any(c > 3 and _is_num(v) for c, v in r.items()):
            found.append((got, i))
    if not found:
        return []
    best = max(g for g, _ in found)
    rows_best = [i for g, i in found if g == best]
    if len(rows_best) > 1:                                              # 같은 등급의 합계 줄이 여럿(한 시트에 표가 둘 이상 등): 어느 것이 맞는지 정할 수 없다
        return []
    total = rows_best[0]
    title = ' '.join(v for _, hr in data[:first] for c, v in hr.items() if c <= 3 and isinstance(v, str) and '조서' in _n(v))
    head = data[:first]
    out = []
    for c, v in data[total][1].items():
        if c <= 3 or not _is_num(v):
            continue
        texts, own_above = [], False
        for _, hr in head:
            if isinstance(hr.get(c), str) and _n(hr[c]):
                texts.append(hr[c])
                own_above = True
            elif not own_above:                                        # 왼쪽 칸에서 이어지는 병합 머리글자(이 열에 위쪽 머리글자가 이미 있으면 잇지 않는다)
                left = [cc for cc, vv in hr.items() if cc is not None and 3 < cc < c and isinstance(vv, str) and _n(vv)]
                if left and c - max(left) <= 3:
                    texts.append(hr[max(left)])
        strings = [str(sheet_name).strip(), title] + texts
        out.append({'sheet': str(sheet_name).strip(), 'header': ' '.join(texts), 'label': f'{sheet_name} {title} {" ".join(texts)}', 'qty': float(v),
                    'strings': strings, 'unit': _label_unit(texts)})
    return out


def _part_in(part, strings):
    """이름 조각이 라벨 글자 중 하나에서 '말의 시작'으로 나오는가(시작이거나 앞이 한글·숫자가 아닌 글자). '측구'가 '산마루측구' 안에서 맞는 것을 막는다."""
    for st in strings:
        t = re.sub(r'\s+', '', str(st)).lower()
        t = _canon_numbers(re.sub(r'[ø⌀φΦ]', '', t))
        for m in re.finditer(re.escape(part), t):
            if m.start() == 0 or not re.match(r'[0-9a-z가-힣]', t[m.start() - 1]):
                return True
    return False


NOT_FOUND = '같은 항목을 찾지 못함'


def find_location(item, totals):
    """도면 항목 -> 위치조서 합계 하나(정해지지 않으면 (None, 이유))."""
    parts = _name_parts(item['name'])
    if not parts:
        return None, '이름이 없음'
    got = _find_location(item, parts, totals, False)
    if got[0] is None and got[1] == NOT_FOUND and len(parts) == 1 and parts[0].endswith('이설') and len(parts[0]) > 2:
        alt = _find_location(item, [parts[0][:-2]], totals, True)                  # '안내표지판이설' <-> 이설 위치조서(각종이설)의 '안내표지판' 열
        if alt[0] is not None or alt[1] != NOT_FOUND:
            return alt
    return got


def _find_location(item, parts, totals, need_move):
    """need_move: 시트 이름·제목에 '이설'이 있는 위치조서만 본다(이름 끝의 '이설'을 떼고 찾을 때)."""
    cands, unit_mismatch = [], 0
    uc = unit_class(item.get('unit'))
    for t in totals:
        strings = t.get('strings') or [t['label']]
        if need_move and not any('이설' in re.sub(r'\s+', '', str(x)) for x in strings[:2]):
            continue
        if all(_part_in(p, strings) for p in parts) and _spec_in(item['spec'], t['label']):
            if uc and t.get('unit') and t['unit'] != uc:                    # 단위가 다르면(예: 도면 ㎡, 위치조서 열 (M)) 같은 항목으로 보지 않는다
                unit_mismatch += 1
                continue
            cands.append(t)
    count = uc == 'count'
    for pick in (lambda t: _norm_text(t['header']) == ''.join(parts) and not _n(item['spec']),   # 머리글자가 공종 이름과 같은 열
                 lambda t: count and '수량' in _n(t['header']),                                    # 개수 항목이면 '수량' 열(개소 합계)
                 lambda t: count and '합계' in _n(t['header'])):                                   # 개수 항목이면 '합계' 열
        if len(cands) > 1:
            one = [t for t in cands if pick(t)]
            if len(one) == 1:
                cands = one
    if not cands:
        return None, ('이름은 같은 열이 있으나 단위가 달라 대조하지 않음' if unit_mismatch else NOT_FOUND)
    if len(cands) > 1:
        return None, '비슷한 열이 여럿이라 하나로 정할 수 없음'
    return cands[0], ''


# ------------------------------------------------------------------ 대조
def _key(it):
    return (_norm_text(it['name']), _norm_text(re.sub(r'^[dD](?=\d)', '', str(it['spec']))), unit_class(it.get('unit')))


def _row_sum(rows):
    """같은 항목의 서로 다른 줄들 -> {'qty','tol','parts'}. 줄이 둘 이상이고 모두 줄 위치가 적혀 있고 **같은 표**에서 나온 때만(다른 표의 줄이나 위치를 모르는 줄은 합치지 않는다)."""
    if len(rows) < 2:
        return None
    wheres = [w for w, _ in rows]
    tables = {re.sub(r'\s*\d+번째 줄$', '', w) for w in wheres}
    if not all(wheres) or len(tables) != 1:
        return None
    its = list(rows.values())
    return {'qty': sum(i['qty'] for i in its), 'tol': sum(_tol(i['raw']) for i in its), 'parts': [i['raw'] for i in its]}


def compare(plan_pages, location_totals):
    """plan_pages: [{'file','title','items'}]. 반환: {'items': [행...], 'cross': [도면끼리 다른 항목...], 'unmatched': [...]}"""
    rows, unmatched = [], []
    by_key = {}
    for pg in plan_pages:
        for it in pg['items']:
            by_key.setdefault(_key(it), []).append((pg, it))
    page_rows = {}                                                     # 같은 도면 쪽의 수량집계표에 같은 항목이 여러 줄이면(예: 백색실선 539 + 277) 줄 합계도 위치조서 합계와 맞춰 본다
    for pg in plan_pages:
        for it in pg['items']:
            page_rows.setdefault((pg['file'], pg['title'], _key(it)), {})[(str(it.get('where') or ''), it['raw'])] = it     # 위치(표·줄)와 값이 같은 줄은 같은 줄을 두 번 읽은 것이므로 한 번만 센다
    seen = set()
    for pg in plan_pages:
        for it in pg['items']:
            loc, why = find_location(it, location_totals) if location_totals else (None, '물량산출서에 위치조서 시트가 없음')
            others = [(p2, i2) for p2, i2 in by_key[_key(it)] if i2 is not it and (p2['file'], p2['title']) != (pg['file'], pg['title'])]
            row = {'file': pg['file'], 'title': pg['title'], 'name': it['name'], 'spec': it['spec'], 'unit': it['unit'], 'qty': it['qty'], 'raw': it['raw'],
                   'location': None, 'other_drawings': [], 'verdict': '', 'note': ''}
            if loc is not None:
                row['location'] = {'sheet': loc['sheet'], 'header': loc['header'], 'qty': loc['qty']}
                row['verdict'] = '일치' if abs(loc['qty'] - it['qty']) <= _tol(it['raw']) else '다름'
                if row['verdict'] == '다름':
                    ps = _row_sum(page_rows[(pg['file'], pg['title'], _key(it))])
                    if ps and abs(loc['qty'] - ps['qty']) <= ps['tol']:
                        row['verdict'] = '일치'                                  # 한 줄씩은 다르지만 같은 표의 같은 이름 줄들의 합계가 위치조서 합계와 같다
                        row['sum_of'] = {'parts': ps['parts'], 'qty': ps['qty']}
            else:
                row['note'] = why
                unmatched.append(row)
            for p2, i2 in others:
                row['other_drawings'].append({'file': p2['file'], 'title': p2['title'], 'qty': i2['qty'], 'raw': i2['raw'], 'same': abs(i2['qty'] - it['qty']) <= max(_tol(it['raw']), _tol(i2['raw']))})
            k = (pg['file'], pg['title'], _key(it), it['qty'])
            if k in seen:
                continue
            seen.add(k)
            rows.append(row)
    cross, seen_k = [], set()
    for r in rows:                                                     # 같은 항목이 두 도면에서 다르면 한 건으로 센다
        if any(not o['same'] for o in r['other_drawings']):
            k = (_norm_text(r['name']), _norm_text(re.sub(r'^[dD](?=\d)', '', str(r['spec']))), unit_class(r['unit']))
            if k not in seen_k:
                seen_k.add(k)
                cross.append(r)
    return {'items': rows, 'cross': cross, 'unmatched': [r for r in rows if r['location'] is None], 'labels': compare_labels(plan_pages)}


# ------------------------------------------------------------------ 평면도 안 길이 표기(L=…m) 합계 <-> 수량집계표
def compare_labels(plan_pages):
    """DXF 평면도 글자 'L=…m'(이름 글자 바로 옆에 있는 것만)을 이름별로 합해 같은 평면도 파일의 수량집계표와 맞춘다. 반환: [{'file','items','table','labels','n','verdict','note'}].
    표기가 이름 없이 떨어져 있으면(unpaired) 어느 구조물의 것인지 알 수 없어 합계에 넣지 않으므로, 표기 합계가 수량집계표보다 **작은** 것은 판정하지 않고 보이기만 한다.
    '큼'(표기 합계 > 표)만 확인이 필요한 차이로 본다. 같은 이름·규격이 수량집계표에 두 번 이상 나오면(여러 쪽·여러 묶음) 어느 쪽 것인지 정할 수 없어 대조하지 않는다."""
    out = []
    by_file = {}
    for pg in plan_pages:
        d = by_file.setdefault(pg['file'], {'items': [], 'labels': None})
        d['items'] += [it for it in pg['items'] if unit_class(it.get('unit')) == 'len']
        if pg.get('labels') and not d['labels']:
            d['labels'] = pg['labels']
    for file, d in by_file.items():
        lab = d['labels']
        if not lab or not lab.get('pairs'):
            continue
        keys = {}
        for it in d['items']:
            keys.setdefault((_norm_text(it['name']), _norm_text(re.sub(r'^[dD](?=\d)', '', str(it['spec'])))), []).append(it)
        dup = {k for k, v in keys.items() if len(v) > 1}
        groups = {}                                               # 같은 수량집계표 항목 묶음에 연결되는 표기들을 합친다
        for p in lab['pairs']:
            label = _norm_text(p['name'])
            digits = bool(re.search(r'\d', re.sub(r'[ø⌀φΦ]', '', p['name'])))
            hit = []
            for it in d['items']:
                parts = [x for x in _name_parts(it['name']) if len(x) >= 2]
                if not parts or not any(_part_in(x, [label]) for x in parts):
                    continue
                if digits and _n(it['spec']) and not _spec_in(it['spec'], p['name']):
                    continue
                if digits and not _n(it['spec']):
                    pass
                hit.append(it)
            if not hit:
                continue
            g = groups.setdefault(tuple(id(x) for x in hit), {'items': hit, 'labels': [], 'names': set()})
            g['labels'].append(p['len'])
            g['names'].add(p['name'])
        for g in groups.values():
            its = g['items']
            if any((_norm_text(i['name']), _norm_text(re.sub(r'^[dD](?=\d)', '', str(i['spec'])))) in dup for i in its):
                out.append({'file': file, 'items': [_item_label(i) for i in its], 'table': None, 'labels': round(sum(g['labels']), 4), 'n': len(g['labels']), 'verdict': '', 'note': '같은 이름·규격이 수량집계표에 여러 번 나와 어느 것과 맞출지 정할 수 없음'})
                continue
            table = sum(i['qty'] for i in its)
            tot = round(sum(g['labels']), 4)
            tol = max(sum(_tol(i['raw']) for i in its), 0.05 * len(g['labels']))            # 항목마다의 반올림 오차를 모두 더한 범위(표기도 소수 첫째 자리까지)
            verdict = '같음' if abs(tot - table) <= tol else '큼' if tot > table else '작음'
            note = {'같음': '', '큼': '도면에 그려진 길이 표기 합계가 수량집계표보다 큼(원본 확인 필요)',
                    '작음': '표기 합계가 더 작지만 이름 옆에 없는 표기(%d개)가 있을 수 있어 판정하지 않음' % lab.get('unpaired', 0)}[verdict]
            if lab.get('over'):                                    # 표기가 상한을 넘어 일부가 빠졌으면 합계가 불완전하다
                verdict, note = '', f'표기가 너무 많아({lab["over"]}개를 읽지 않음) 합계가 불완전해 판정하지 않음'
            out.append({'file': file, 'items': [_item_label(i) for i in its], 'table': table, 'labels': tot, 'n': len(g['labels']), 'verdict': verdict, 'note': note})
    return out


def _item_label(it):
    return (str(it['name']) + ' ' + str(it['spec'])).strip()
