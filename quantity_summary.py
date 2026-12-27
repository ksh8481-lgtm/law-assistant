"""물량산출서의 '유형별 집계' 시트(예: 집수정집계)를 읽고, 도면 재료표와 대조할 수 있는 형태로 바꾼다. 코드만 쓴다(AI 없음).

[읽는 서식] 머리줄에 유형 이름(1.0 x 0.8 x 3.2 같은 치수), 그 아래 줄에 유형별 개소 수, 그 아래로 공종·규격·단위와 유형마다 (개소당 수량, 계) 두 칸, 맨 오른쪽 '계'.
[스스로 검증] 개소당 수량 x 개소 수 = 계, 유형별 계의 합 = 맨 오른쪽 '계'. 맞지 않으면 읽은 값을 믿지 않고 알린다.
[한계] 이 서식이 아닌 집계표(유형이 세로로 나열되는 등)는 못 읽고 None 을 돌려준다(이유와 함께). 다른 서식은 같은 틀로 AI 구조화를 붙일 수 있다(아직 안 만들었음).
"""
import re

QTY_TOL_ABS = 0.006          # 시트는 소수 둘째~셋째 자리까지 표시하므로 반올림 차이만 허용
QTY_TOL_REL = 0.002
TYPE_RE = re.compile(r'^\s*\d+(?:\.\d+)?\s*[xX×*]\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?)?\s*$')
NUM_RE = re.compile(r'\d+(?:\.\d+)?')


def norm(s):
    return re.sub(r'\s+', '', str(s or ''))


DIM_RE = re.compile(r'\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?)+')


def type_key(name):
    """'1.0 x 0.8 x 3.2' / '( 1.0 X 0.8 X 3.2 )' / '1번 유형 (1.2x1.2x1.5)' -> 치수 튜플. 'a x b (x c)' 형식의 치수가 없으면 None(이름 속 다른 숫자는 읽지 않는다)."""
    m = DIM_RE.search(str(name or ''))
    if not m:
        return None
    return tuple(float(n) for n in NUM_RE.findall(m.group(0)))


def _close(a, b):
    return abs(a - b) <= max(QTY_TOL_ABS, QTY_TOL_REL * max(abs(a), abs(b)))


def _close_printed(drawn, sheet, text):
    """도면에 적힌 수량(drawn, 원문 text)과 집계 시트 값(sheet)이 같은지. 도면은 값을 소수 몇 자리까지 반올림해 적으므로 **적힌 자릿수의 반올림 범위(반 단위)** 안이면 같은 것으로 본다
    (0.012 로 적혔으면 0.0115~0.0125, 4.60 이면 4.595~4.605). 예전에는 모든 항목에 절대 0.006 을 허용해 철근 0.012 대 0.015(25% 차이)도 일치로 나왔다. 자릿수를 알 수 없으면 3자리로 본다."""
    m = re.search(r'\d+\.(\d+)', str(text or ''))
    d = len(m.group(1)) if m else (0 if re.search(r'\d', str(text or '')) else 3)
    return abs(drawn - sheet) <= 0.5 * 10 ** (-d) + 1e-9


LABEL_WORDS = ('번호', '공종', '규격', '구분', '단위', '계', '합계', '비고', '품명')
MAX_FAIL_RATIO = 0.30        # 읽은 칸 중 자체 산술이 이만큼 넘게 틀리면 서식을 잘못 이해한 것으로 보고 읽지 않는다(오탐 방지)


def is_count_basis(x):
    """수량 기준 값이 정수 개소 수(1, 2, 7 ...)인지. 연장(177.4m, 7.5m)이면 항목이 일부 구간에만 적용될 수 있어 '단위당 x 기준 = 계'가 항상 성립하지는 않는다."""
    return abs(x - round(x)) < 1e-9 and 0 < x <= 200


def _label_columns(rows):
    """'공종·규격(또는 구분)·단위' 라벨이 있는 줄과 열 위치. -> (줄 index, {라벨: 열}) 또는 (None, None)"""
    for i, (rn, cells) in enumerate(rows[:12]):
        found = {}
        for c, v in cells.items():
            if isinstance(v, str):
                t = norm(v)
                for key, words in (('공종', ('공종',)), ('규격', ('규격', '구분')), ('단위', ('단위',)), ('계', ('계', '합계'))):
                    if t in words and key not in found:
                        found[key] = c
        if all(k in found for k in ('공종', '규격', '단위')):
            return i, found
    return None, None


def parse_summary_sheet(rows):
    """유형별 집계 시트를 읽는다. 라벨 줄(공종·규격·단위·계) 아래의 '수치만 있는 한 줄'을 수량 기준 줄(개소 수 또는 연장)로 보고,
    그 열마다 (단위당 수량, 계) 두 칸으로 읽는다. 서식을 확신할 수 없으면 (None, 이유)를 돌려준다."""
    li, label_cols = _label_columns(rows)
    if li is None:
        return None, '공종·규격·단위 라벨이 있는 머리줄을 찾지 못했습니다.'
    unit_col = label_cols['단위']
    sum_col = label_cols.get('계')
    # 수량 기준 줄: 라벨 줄 아래 6줄 안에서 라벨 열이 비어 있고 숫자만 있는 줄
    numeric_rows = []
    for j in range(li + 1, min(li + 7, len(rows))):
        cells = rows[j][1]
        label_filled = any(isinstance(cells.get(label_cols[k]), (str, float)) for k in ('공종', '규격', '단위') if k in label_cols) or isinstance(cells.get(label_cols['공종'] - 1), (str, float))
        nums = {c: v for c, v in cells.items() if isinstance(v, float) and c > unit_col and (sum_col is None or c < sum_col)}
        if nums and not label_filled and not any(isinstance(v, str) for c, v in cells.items() if c > unit_col):
            numeric_rows.append((j, nums))
        elif label_filled and numeric_rows:
            break
    if not numeric_rows:
        return None, '수량 기준(개소 수·연장) 줄을 찾지 못했습니다.'
    def attempt(count_i, nums):
        type_cols = sorted(nums)
        if any(b - a < 2 for a, b in zip(type_cols, type_cols[1:])):
            return None, '유형 열이 (단위당 수량, 계) 두 칸씩 놓여 있지 않습니다.'
        # 유형 이름: 라벨 줄과 수량 기준 줄 사이의 글자(치수가 있으면 우선), 없으면 라벨 줄의 같은 열 글자
        types = []
        for c in type_cols:
            between = ' '.join(re.sub(r'\s+', ' ', str(rows[k][1][c])).strip() for k in range(li + 1, count_i) if isinstance(rows[k][1].get(c), str))
            head = re.sub(r'\s+', ' ', str(rows[li][1].get(c, ''))).strip() if isinstance(rows[li][1].get(c), str) and norm(rows[li][1].get(c)) not in LABEL_WORDS else ''
            if type_key(between):
                name, key = between, type_key(between)
            elif type_key(head):
                name, key = (head + (' ' + between if between else '')).strip(), type_key(head)
            else:
                name, key = (head + ' ' + between).strip() or f'열 {c}', None
            types.append({'name': name, 'key': key, 'count': nums[c], 'col': c})
        names = [t['name'] for t in types]
        if len(set(names)) != len(names):                                       # 같은 이름이 있으면 열 위치로 구분한다
            for t in types:
                t['name'] = f'{t["name"]} (열 {t["col"]})'
        items, findings, cur_kind = [], [], ''
        checked = failed = 0
        for rn, cells in rows[count_i + 1:]:
            spec = str(cells.get(label_cols['규격'], '')).strip()
            kind = str(cells.get(label_cols['공종'], '')).strip()
            unit = str(cells.get(unit_col, '')).strip()
            if kind:
                cur_kind = kind
            if '여기까지' in norm(spec) or '여기까지' in norm(kind):
                break
            is_subtotal = norm(spec) in ('합계', '소계', '계')
            if not is_subtotal and not (spec or kind):
                continue
            per = {}
            for t in types:
                u, tot = cells.get(t['col']), cells.get(t['col'] + 1)
                if isinstance(u, float) or isinstance(tot, float):
                    per[t['name']] = {'unit_qty': u if isinstance(u, float) else None, 'total': tot if isinstance(tot, float) else None}
            if not per:
                continue
            item = {'공종': cur_kind, '규격': spec, '단위': unit, 'per_type': per, 'sum': cells.get(sum_col) if sum_col and isinstance(cells.get(sum_col), float) else None, 'row': rn,
                    'subtotal': is_subtotal}                                        # 합계 행(철근 합계 등)은 내역서 대조용으로만 쓴다
            items.append(item)
            count_of = {t['name']: t['count'] for t in types}
            total_sum = 0.0
            for name, v in per.items():
                if v['unit_qty'] is not None and v['total'] is not None:
                    checked += 1
                    if not _close(v['unit_qty'] * count_of[name], v['total']):
                        failed += 1
                        by_count = is_count_basis(count_of[name])
                        findings.append({'kind': '집계 산술 불일치' if by_count else '집계 산술 차이(참고)',
                                         'detail': f'{cur_kind} {spec} / 유형 {name}: 단위당 {v["unit_qty"]:g} x {count_of[name]:g} = {v["unit_qty"] * count_of[name]:.3f}, 기재 계 {v["total"]:g}'
                                                   + ('' if by_count else ' (연장 기준 시트라 일부 구간에만 적용하는 항목일 수 있음)'), 'where': f'행 {rn}'})
                if v['total'] is not None:
                    total_sum += v['total']
            if item['sum'] is not None and not is_subtotal:
                checked += 1
                if not _close(total_sum, item['sum']):
                    failed += 1
                    findings.append({'kind': '집계 합계 불일치', 'detail': f'{cur_kind} {spec}: 유형별 계의 합 {total_sum:.3f}, 기재 합계 {item["sum"]:g}', 'where': f'행 {rn}'})
        if not items:
            return None, '항목 줄을 찾지 못했습니다.'
        if checked >= 6 and failed >= 3 and failed / checked > MAX_FAIL_RATIO:
            return None, f'자체 산술이 {failed}/{checked}칸에서 맞지 않아 서식을 잘못 이해했을 가능성이 커 읽지 않았습니다.'
        return {'types': types, 'items': items, 'findings': findings, 'has_sum_col': sum_col is not None, 'checked': checked, 'failed': failed}, None
    # 수량 기준 줄 후보가 여럿이면(예: 맨홀집계는 '평균높이' 줄과 '개소 수' 줄이 모두 숫자만 있음) 하나씩 읽어 보고 자체 산술(단위당 x 개소 = 계)이 맞는 후보가 정확히 하나일 때만 쓴다.
    good, why_last = [], None
    for count_i, nums in numeric_rows:
        got, why = attempt(count_i, nums)
        if got is not None:
            good.append(got)
        else:
            why_last = why
    if len(good) == 1 and len(numeric_rows) == 1:
        return good[0], None
    if not good:
        return None, why_last
    clean = [g for g in good if g['failed'] == 0 and g['checked'] >= 1]            # 후보가 여럿이면 산술이 하나도 틀리지 않는 후보만 인정한다(검사할 칸이 적어도 걸러지게)
    if len(clean) == 1:
        return clean[0], None
    return None, '수량 기준 줄이 여러 개이고 어느 것이 맞는지 정할 수 없어 서식을 확신할 수 없습니다.'


# ------------------------------------------------------------------ 위치조서(개소 수의 근거) <-> 집계 시트
def parse_location_totals(rows):
    """위치조서 시트에서 유형별 개소 수 합계('소계' 줄)를 읽는다. -> ({유형 치수 key: (이름, 개소 수)}, 이유 또는 None)"""
    header = None
    for rn, cells in rows:
        tcols = {c: v for c, v in cells.items() if isinstance(v, str) and TYPE_RE.match(v)}
        if len(tcols) >= 2 and (header is None or len(tcols) > len(header)):             # 유형 이름이 가장 많이 늘어선 줄(위쪽에 2~3개짜리 곁줄이 있을 수 있다)
            header = tcols
    if header is None:
        return None, '유형 이름이 있는 머리줄을 찾지 못했습니다.'
    for rn, cells in rows:
        if any(isinstance(v, str) and norm(v) in ('소계', '합계') for v in cells.values()):
            out = {}
            for c, name in header.items():
                v = cells.get(c)
                if isinstance(v, float):
                    out[type_key(name)] = (re.sub(r'\s+', ' ', name).strip(), v)
            if out:
                return out, None
    return None, "'소계' 줄을 찾지 못했습니다."


def check_types_vs_locations(summary, location_totals):
    """집계 시트의 유형·개소 수가 위치조서의 소계와 같은지(유형 이름 오기·개소 수 불일치·한쪽에만 있는 유형)."""
    findings = []
    sum_by_key = {t['key']: t for t in summary['types']}
    for key, (name, cnt) in location_totals.items():
        if cnt == 0:
            continue
        t = sum_by_key.get(key)
        if t is None:
            findings.append({'kind': '집계에 없는 유형', 'detail': f'위치조서에는 {name} 유형이 {cnt:g}개소 있는데 집계 시트에는 같은 치수의 유형이 없습니다.'})
        elif t['count'] != cnt:
            findings.append({'kind': '개소 수 불일치', 'detail': f'{name}: 위치조서 {cnt:g}개소, 집계 시트 {t["count"]:g}개소'})
    loc_keys = {k for k, (_, c) in location_totals.items() if c}
    for t in summary['types']:
        if t['key'] not in loc_keys:
            findings.append({'kind': '조서에 없는 유형', 'detail': f'집계 시트의 유형 {t["name"]}({t["count"]:g}개소)이 위치조서에 없습니다(유형 이름 오기일 수 있음).'})
    return findings


# ------------------------------------------------------------------ 도면 재료표 <-> 집계 시트(유형별 개소당 수량)
# 공종 이름이 도면(재료표)과 물량산출서에서 다른 경우의 대응. 건설 실무에서 같은 것으로 쓰는 말만 둔다(필요하면 늘린다).
KIND_SYNONYMS = {'레미콘': '콘크리트', '레미콘타설': '콘크리트'}


def _kind(s):
    k = norm(s)
    return KIND_SYNONYMS.get(k, k)


def _spec(s):
    """규격 글자를 비교용으로 정리한다: 공백·대소문자·x/× 통일, 숫자 앞의 0 무시(25-18-080 == 25-18-80). 숫자 자체가 다르면(25-16 vs 25-18, 1100 vs 11000) 다른 규격이다."""
    t = norm(s).lower().replace('×', 'x')
    t = re.sub(r'[^0-9a-z가-힣x\-\.]', '', t)
    return re.sub(r'(?<![\d.])0+(?=\d)', '', t)                       # 소수점 뒤의 0 은 지우지 않는다(1.05 와 1.5 는 다른 규격)


def _similar(a, b):
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


def _type_ids(text):
    """유형을 구별하는 식별 글자(TYPE-A, Ø500 등). 'TYPE-A'·'type a'·'TYPEA' 는 같은 것으로 본다."""
    t = norm(text).lower().replace('-', '').replace('_', '')
    return set(re.findall(r'type[a-z0-9]+|[øφ⌀]\d+', t))


def _pair_by_type_name(summaries, text):
    """치수가 없는 유형만 대상으로, 유형 이름(앞의 '1라인'·'2라인' 제외)이 도면 표 제목에 통째로 들어 있으면 짝짓는다. 가장 긴 이름이 하나로 정해질 때만(짧은 이름 '산마루측구'가 긴 이름 '산마루측구뚜껑'을 삼키지 않게)."""
    t_norm = norm(text).lower()
    cands = []
    for s in summaries:
        for t in s['summary']['types']:
            if t['key'] is not None:
                continue
            nm = re.sub(r'^\d+라인', '', norm(t['name'])).lower()
            if len(nm) >= 3 and nm in t_norm:
                cands.append((len(nm), s, t))
    if not cands:
        return None
    best = max(c[0] for c in cands)
    top = [c for c in cands if c[0] == best]
    return (top[0][1], top[0][2], None) if len(top) == 1 else None


def pair_summary_type(summaries, title='', structure='', label=''):
    """도면 재료표 한 개와 짝이 되는 (집계 시트 항목, 유형, 못 짝지은 이유)를 찾는다. summaries 는 [{'sheet','base','summary'}].
    1) 도면 표 제목(label, 없으면 구조물 이름)에 치수가 있으면 **치수가 같은 유형**을 본다. 치수가 같은 유형이 없을 때에 한해, **집계에 치수가 적히지 않은 유형**(예: '산마루측구뚜껑')은
       유형 이름 전체가 표 제목에 들어 있으면 짝짓는다(그 유형은 치수를 비교할 수 없다는 한계가 있음). 치수가 적힌 유형과는 치수가 달라도 이름만으로 짝짓지 않는다.
    2) 치수가 없으면 시트의 구조물 이름(저류조·J형측구 등)이 표 제목·구조물 이름·도면 제목에 들어 있는 시트를 찾고, 그 시트에 유형이 하나뿐이면 그 유형,
       여럿이면 TYPE-A 같은 식별 글자가 하나로 정해질 때만 쓴다. 정하지 못하면 이유를 돌려준다(틀린 짝으로 대조하는 것보다 대조하지 않는 쪽이 낫다)."""
    head = label or structure or ''
    key = type_key(label) or type_key(structure)                                  # 표 제목에 치수가 없으면 쪽 전체의 구조물 치수(집수정 상세도의 '( 1.0 X 0.8 X 4.2 )')를 쓴다
    if key:
        hits = [(s, t) for s in summaries for t in s['summary']['types'] if t['key'] == key]
        if len(hits) > 1:
            named = [h for h in hits if len(h[0]['base']) >= 2 and norm(h[0]['base']).lower() in norm(head + title).lower()]
            if len(named) == 1:
                hits = named
        if len(hits) == 1:
            return hits[0][0], hits[0][1], None
        if hits:
            if len({id(h[0]) for h in hits}) == 1:
                return None, None, f'{hits[0][0]["sheet"].strip()}에 같은 치수의 유형이 {len(hits)}개 있어 어느 것인지 정하지 못했습니다({", ".join(h[1]["name"] for h in hits)}).'
            return None, None, '같은 치수의 유형이 여러 집계 시트에 있어 어느 것인지 정하지 못했습니다.'
        by_name = _pair_by_type_name(summaries, head)                              # 치수가 없는 유형(산마루측구뚜껑 등)은 이름이 도면 표 제목에 들어 있으면 짝짓는다
        if by_name:
            return by_name
        same_kind = [t['name'] for s in summaries for t in s['summary']['types'] if t['key'] is not None and len(t['key']) == len(key)]       # 같은 차원(가로x세로x높이)의 유형만 보여 준다
        shown = ', '.join(same_kind[:8]) + (f' 외 {len(same_kind) - 8}개' if len(same_kind) > 8 else '')
        return None, None, f'집계 시트에 같은 치수 유형({" x ".join(f"{k:g}" for k in key)})이 없습니다. 비슷한 형식의 유형: {shown}'
    by_name = _pair_by_type_name(summaries, head)
    if by_name:
        return by_name
    sheet = None
    for text in (norm(head).lower(), norm(title).lower()):                      # 표 제목·구조물 이름을 먼저, 없으면 도면 제목
        found = [s for s in summaries if len(s['base']) >= 2 and norm(s['base']).lower() in text]
        if found:
            best = max(len(s['base']) for s in found)
            found = [s for s in found if len(s['base']) == best]
            sheet = found[0] if len(found) == 1 else None
            break
    if sheet is None:
        return None, None, '도면의 구조물 이름과 같은 집계 시트를 찾지 못했습니다(이름·치수로 짝지을 수 없음).'
    types = sheet['summary']['types']
    if len(types) == 1:
        return sheet, types[0], None
    ids = _type_ids(head + ' ' + title)
    cand = [t for t in types if _type_ids(t['name']) & ids]
    if len(cand) == 1:
        return sheet, cand[0], None
    # 'TYPE-3(옹벽식)' 처럼 괄호 안의 이름이 표 제목에 있고 그런 유형이 하나뿐이면 그 유형(도면 제목이 아니라 그 표의 제목만 본다)
    cand = [t for t in types if any(w in norm(head) for w in re.findall(r'\(([가-힣]{3,})\)', norm(t['name'])))]
    if len(cand) == 1 and not ids:
        return sheet, cand[0], None
    return None, None, f'{sheet["sheet"].strip()}에 유형이 {len(types)}개라 이 표가 어느 유형인지 정하지 못했습니다(도면에 TYPE-A 같은 구별 글자가 없음).'


def compare_drawing_to_summary(page, summary):
    """도면 한 쪽(drawing_tables.analyze_page 결과)의 재료표(개소당 수량)를 집계 시트의 같은 유형 개소당 수량과 대조한다.
    돌려주는 값: {'type': 집계 유형 이름 또는 None, 'rows': [{'공종','규격','도면','집계','판정'}], 'notes': [...]}"""
    key = type_key(page.get('structure'))
    out = {'type': None, 'rows': [], 'notes': []}
    if key is None:
        out['notes'].append('도면의 구조물 치수를 읽지 못해 집계 유형과 짝지을 수 없습니다.')
        return out
    cand = [t for t in summary['types'] if t['key'] == key]
    if not cand:
        out['notes'].append(f'집계 시트에 같은 치수 유형({" x ".join(f"{k:g}" for k in key)})이 없습니다. 유형: ' + ', '.join(t['name'] for t in summary['types']))
        return out
    return compare_material_to_type(page.get('material') or [], summary, cand[0])


def compare_material_to_type(material, summary, t):
    """재료표 한 개(material: [{'공종','규격','단위','수량',...}])를 집계 시트의 유형 t 의 단위당 수량과 항목별로 대조한다."""
    out = {'type': t['name'], 'rows': [], 'notes': []}
    items = summary['items']
    used = set()
    own = {(_kind(m['공종']), _spec(m['규격'])) for m in material}                 # 도면에 규격까지 똑같은 줄이 따로 있는 집계 항목은 비슷한 다른 규격이 가져가지 못하게 한다
    for m in material:
        kind, spec = _kind(m['공종']), _spec(m['규격'])
        best, best_score = None, 0.0
        if not spec:                                                            # 규격이 없는 항목은 같은 공종의 규격 없는 항목이 하나뿐일 때만 짝짓는다(여럿이면 어느 것인지 알 수 없다)
            same = [idx for idx, it in enumerate(items) if t['name'] in it['per_type'] and idx not in used and not it.get('subtotal') and _kind(it['공종']) == kind and not _spec(it['규격'])]
            if len(same) > 1:
                out['rows'].append({'공종': m['공종'], '규격': m['규격'], '도면': m['수량'], '집계': None, '판정': '짝짓기 모호(규격 없음)'})
                continue
            if len(same) == 1:
                best, best_score = same[0], 1.0
        for idx, it in enumerate(items):
            if best_score >= 1.0:                                               # 이미 확실한 짝이 있을 때만 멈춘다(예전에는 처음 비슷한 항목에서 멈춰, 같은 공종의 H13 다음에 오는 H16 을 '집계에 없음'으로 잘못 냈다)
                break
            if t['name'] not in it['per_type'] or idx in used or it.get('subtotal'):
                continue
            ik, isp = _kind(it['공종']), _spec(it['규격'])
            if ik != kind:
                if not (isp == spec and _similar(ik, kind) >= 0.66):                  # AI 가 글자를 잘못 읽은 경우(거푸집 -> 거부집)는 규격이 같으면 같은 공종으로 본다
                    continue
            if isp != spec and (ik, isp) in own:
                continue
            score = 1.0 if isp == spec else _similar(isp, spec)
            if score > best_score:
                best, best_score = idx, score
        if best is None or best_score < 0.8:
            out['rows'].append({'공종': m['공종'], '규격': m['규격'], '도면': m['수량'], '집계': None, '판정': '집계에 없음'})
            continue
        used.add(best)
        it = items[best]
        q = it['per_type'][t['name']]['unit_qty']
        row = {'공종': m['공종'], '규격': m['규격'], '도면': m['수량'], '집계': q, '집계규격': it['규격'], '단위': m['단위']}
        du, su = unit_class(m['단위']), unit_class(it['단위'])
        if du and su and du != su:                                              # 단위 종류가 다르면(KG 대 TON 등) 수량을 비교하지 않는다
            row['판정'] = '단위 다름'
            row['메모'] = f'도면 단위 {m["단위"]} / 집계 단위 {it["단위"]}'
            out['rows'].append(row)
            continue
        if _kind(it['공종']) != kind:
            row['공종메모'] = f'도면 공종명 {m["공종"]} / 집계 {it["공종"]} (글자 판독 차이로 보고 같은 항목으로 짝지음)'
        if best_score < 1.0:
            row['판정'] = '규격 다름'
            row['메모'] = f'도면 규격 {m["규격"]} / 집계 규격 {it["규격"]}'
        elif m['수량'] is None or q is None:
            row['판정'] = '수량 읽지 못함'
        elif _close_printed(m['수량'], q, m.get('원문수량')):
            row['판정'] = '일치'
        else:
            row['판정'] = '차이'
            row['차이'] = q - m['수량']
        out['rows'].append(row)
    return out


# ------------------------------------------------------------------ 집계 합계 <-> 내역서 수량(정수 올림·반올림 허용)
UNIT_CLASS = {'M3': 'vol', '㎥': 'vol', 'M2': 'area', '㎡': 'area', 'TON': 'weight', '톤': 'weight', 'T': 'weight', 'KG': 'weight_kg', '㎏': 'weight_kg', 'EA': 'count', '조': 'count', '개': 'count', '개소': 'count', '본': 'count', 'M': 'len'}
# 집계의 공종·규격 -> 내역서 품명·규격에 들어 있어야 하는 말(여러 개면 하나만 있어도 됨). 건설 실무에서 같은 것으로 쓰는 말만 둔다.
ITEM_TOKENS = {'콘크리트': ('레미콘', '콘크리트'), '레미콘': ('레미콘', '콘크리트'), '거푸집': None, '철근': ('철근',), '스틸그레이팅': ('스틸그레이팅',), '주철뚜껑': ('주철뚜껑',),
               '맨홀뚜껑': ('맨홀뚜껑', '주철뚜껑'), '터파기': ('터파기',), '되메우기': ('되메우기',), '잔토': ('잔토', '사토')}


def unit_class(u):
    return UNIT_CLASS.get(norm(u).upper().replace('³', '3').replace('²', '2'), None)


def item_tokens(item):
    kind = norm(item['공종'])
    toks = ITEM_TOKENS.get(kind)
    if toks is None and kind == '거푸집':                                      # 거푸집은 규격(유로폼/합판)이 내역서 품명이 된다
        sp = norm(item['규격'])
        toks = ('유로폼',) if '유로폼' in sp else (('합판',) if '합판' in sp else ('거푸집',))
    return toks or ((kind,) if kind else ())


def classify_quantity(summary_qty, bill_qty):
    """집계 합계와 내역서 수량의 관계. (등급, 설명): 0 일치, 1 올림, 2 반올림, 3 버림, 9 차이."""
    if _close(summary_qty, bill_qty):
        return 0, '일치'
    if abs(bill_qty - round(bill_qty)) < 1e-9 and abs(summary_qty - round(summary_qty)) > 1e-9:       # 내역서가 정수 -> 정수 처리(올림 등)를 의심
        import math
        if bill_qty == math.ceil(summary_qty):
            return 1, '일치(올림 처리)'
        if bill_qty == round(summary_qty):
            return 2, '일치(반올림 처리)'
        if bill_qty == math.floor(summary_qty):
            return 3, '일치(버림 처리)'
    return 9, '차이'


def bill_section_rows(table, keyword):
    """내역서 표에서 제목 줄(is_heading)에 keyword 가 들어 있는 공종의 항목 줄들(다음 제목 줄 전까지). 못 찾으면 None."""
    rows, out, on = table['rows'], [], False
    for r in rows:
        if r.get('is_heading'):
            on = keyword in norm(r['name'])
            continue
        if on and not r['is_total']:
            out.append(r)
    return out or None


def compare_summary_to_bill(summary, bill_rows):
    """집계 시트의 항목별 합계(맨 오른쪽 계)를 내역서 줄들과 대조한다. 이름(토큰)·단위 종류가 같은 줄만 후보로 보고,
    수량 관계가 가장 좋은 쌍부터 1:1 로 짝짓는다. 돌려주는 값: [{'공종','규격','집계','내역서','판정','내역서줄'}]"""
    items = [it for it in summary['items'] if it['sum'] is not None]
    pairs = []
    for ii, it in enumerate(items):
        toks = item_tokens(it)
        uc = unit_class(it['단위'])
        for bi, b in enumerate(bill_rows):
            if b['qty'] is None:
                continue
            text = norm(b['name']) + norm(b['spec'])
            if toks and not any(t in text for t in toks):
                continue
            if uc and unit_class(b['unit']) and uc != unit_class(b['unit']):
                continue
            grade, label = classify_quantity(it['sum'], b['qty'])
            pairs.append((grade, abs(b['qty'] - it['sum']), ii, bi, label))
    # 후보가 적은 항목부터 가장 좋은 짝을 배정한다(탐욕 배정이 후보 많은 항목에게 유일한 짝을 빼앗기지 않게)
    cands = {}
    for grade, diff, ii, bi, label in pairs:
        cands.setdefault(ii, []).append((grade, diff, bi, label))
    taken_b, result = set(), {}
    for ii in sorted(cands, key=lambda k: (len(cands[k]), min(c[0] for c in cands[k]), k)):
        free = [c for c in cands[ii] if c[2] not in taken_b]
        if not free:
            continue
        grade, diff, bi, label = min(free)
        taken_b.add(bi)
        result[ii] = (bi, label)
    out = []
    for ii, it in enumerate(items):
        row = {'공종': it['공종'], '규격': it['규격'], '단위': it['단위'], '집계': it['sum']}
        if ii in result:
            bi, label = result[ii]
            b = bill_rows[bi]
            row.update({'내역서': b['qty'], '판정': label, '내역서줄': f'{b["row"]}행 {b["name"]} {b["spec"]}'.strip()})
            if label == '차이':
                row['차이'] = b['qty'] - it['sum']
        else:
            row.update({'내역서': None, '판정': '내역서에서 대응 항목을 찾지 못함', '내역서줄': ''})
        out.append(row)
    return out


def implied_totals(summary):
    """개소당 수량 x 개소 수를 모두 곱해 다시 합한 값(implied)과 시트에 적힌 합계(recorded)를 비교한다. 다르면 시트의 계산 누락을 의미한다.
    합계 행(철근 합계 등)은 같은 공종의 규격별 행(H13, H16)을 합쳐 다시 계산한다."""
    counts = {t['name']: t['count'] for t in summary['types']}
    out, by_kind = [], {}
    for it in summary['items']:
        if it.get('subtotal'):
            continue
        if not all(is_count_basis(counts[n]) for n, v in it['per_type'].items() if v['unit_qty'] is not None):
            continue                                                                  # 연장 기준 시트는 다시 곱해 합하지 않는다(일부 구간 적용 항목이 있을 수 있음)
        if not any(v['unit_qty'] is not None for v in it['per_type'].values()):
            continue                                                                  # 단위당 수량이 하나도 없는 줄(관 EA 수 등 계만 적힌 줄)은 다시 곱할 수 없다(예전에는 0 으로 보고 '다시 계산 0.000' 오탐을 냈다)
        implied = sum((v['unit_qty'] * counts[n]) if v['unit_qty'] is not None else (v['total'] or 0.0) for n, v in it['per_type'].items())
        row = {'공종': it['공종'], '규격': it['규격'], '단위': it['단위'], 'recorded': it['sum'], 'implied': implied}
        out.append(row)
        by_kind.setdefault(norm(it['공종']), []).append(row)
    for it in summary['items']:
        if it.get('subtotal') and by_kind.get(norm(it['공종'])):
            imp = sum(r['implied'] for r in by_kind[norm(it['공종'])])
            out.append({'공종': it['공종'], '규격': '합계', '단위': it['단위'], 'recorded': it['sum'], 'implied': imp})
    for r in out:
        r['diff'] = None if r['recorded'] is None else r['implied'] - r['recorded']
        r['mismatch'] = r['diff'] is not None and not _close(r['implied'], r['recorded'])
    return out

