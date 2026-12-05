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


def type_key(name):
    """'1.0 x 0.8 x 3.2' / '( 1.0 X 0.8 X 3.2 )' / '1.0x0.8x3.2' -> (1.0, 0.8, 3.2). 치수가 없으면 None."""
    nums = NUM_RE.findall(str(name or ''))
    if len(nums) < 2:
        return None
    return tuple(float(n) for n in nums)


def _close(a, b):
    return abs(a - b) <= max(QTY_TOL_ABS, QTY_TOL_REL * max(abs(a), abs(b)))


def parse_summary_sheet(rows):
    """read_grid 의 한 시트 rows([(줄번호, {열: 값})]) -> {'types': [...], 'items': [...], 'findings': [...]} 또는 (None, 이유)."""
    header_i = None
    for i, (rn, cells) in enumerate(rows):
        type_cols = [c for c, v in cells.items() if isinstance(v, str) and TYPE_RE.match(v)]
        if len(type_cols) >= 2:
            header_i = i
            break
    if header_i is None:
        return None, '유형 이름(1.0 x 0.8 x 3.2 같은 치수)이 있는 머리줄을 찾지 못했습니다.'
    rn_h, hcells = rows[header_i]
    type_cols = sorted(c for c, v in hcells.items() if isinstance(v, str) and TYPE_RE.match(v))
    # 개소 수 줄: 바로 아래에서 유형 열에 숫자가 있는 줄
    counts, count_i = {}, None
    for j in range(header_i + 1, min(header_i + 4, len(rows))):
        cells = rows[j][1]
        if all(isinstance(cells.get(c), float) for c in type_cols[:2]):
            counts = {c: cells[c] for c in type_cols if isinstance(cells.get(c), float)}
            count_i = j
            break
    if count_i is None:
        return None, '유형별 개소 수 줄을 찾지 못했습니다.'
    # 공종·규격·단위·계 열 위치는 머리줄 위쪽의 라벨 줄에서
    label_cols = {}
    for k in range(max(0, header_i - 3), header_i + 1):
        for c, v in rows[k][1].items():
            if isinstance(v, str):
                t = norm(v)
                for key, words in (('공종', ('공종',)), ('규격', ('규격',)), ('단위', ('단위',)), ('계', ('계',))):
                    if t in words and key not in label_cols:
                        label_cols[key] = c
    if not all(k in label_cols for k in ('공종', '규격', '단위')):
        return None, '공종·규격·단위 열 머리글을 찾지 못했습니다.'
    sum_col = label_cols.get('계')
    types = [{'name': re.sub(r'\s+', ' ', hcells[c]).strip(), 'key': type_key(hcells[c]), 'count': counts[c], 'col': c} for c in type_cols if c in counts]
    items, findings, cur_kind = [], [], ''
    for rn, cells in rows[count_i + 1:]:
        spec = str(cells.get(label_cols['규격'], '')).strip()
        kind = str(cells.get(label_cols['공종'], '')).strip()
        unit = str(cells.get(label_cols['단위'], '')).strip()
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
        # 스스로 검증
        count_of = {t['name']: t['count'] for t in types}
        total_sum = 0.0
        for name, v in per.items():
            if v['unit_qty'] is not None and v['total'] is not None and not _close(v['unit_qty'] * count_of[name], v['total']):
                findings.append({'kind': '집계 산술 불일치', 'detail': f'{cur_kind} {spec} / 유형 {name}: 개소당 {v["unit_qty"]:g} x {count_of[name]:g}개소 = {v["unit_qty"] * count_of[name]:.3f}, 기재 계 {v["total"]:g}', 'where': f'행 {rn}'})
            if v['total'] is not None:
                total_sum += v['total']
        if item['sum'] is not None and not _close(total_sum, item['sum']):
            findings.append({'kind': '집계 합계 불일치', 'detail': f'{cur_kind} {spec}: 유형별 계의 합 {total_sum:.3f}, 기재 합계 {item["sum"]:g}', 'where': f'행 {rn}'})
    return {'types': types, 'items': items, 'findings': findings, 'has_sum_col': sum_col is not None}, None


# ------------------------------------------------------------------ 위치조서(개소 수의 근거) <-> 집계 시트
def parse_location_totals(rows):
    """위치조서 시트에서 유형별 개소 수 합계('소계' 줄)를 읽는다. -> ({유형 치수 key: (이름, 개소 수)}, 이유 또는 None)"""
    header = None
    for rn, cells in rows:
        tcols = {c: v for c, v in cells.items() if isinstance(v, str) and TYPE_RE.match(v)}
        if len(tcols) >= 2:
            header = tcols
            break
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
    return re.sub(r'\d+', lambda m: str(int(m.group(0))), t)


def _similar(a, b):
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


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
    t = cand[0]
    out['type'] = t['name']
    items = summary['items']
    used = set()
    for m in page.get('material') or []:
        kind, spec, unit = _kind(m['공종']), _spec(m['규격']), norm(m['단위']).upper().replace('³', '3').replace('²', '2')
        best, best_score = None, 0.0
        for idx, it in enumerate(items):
            if t['name'] not in it['per_type'] or idx in used or it.get('subtotal'):
                continue
            ik, isp = _kind(it['공종']), _spec(it['규격'])
            if ik != kind:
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
        if best_score < 1.0:
            row['판정'] = '규격 다름'
            row['메모'] = f'도면 규격 {m["규격"]} / 집계 규격 {it["규격"]}'
        elif m['수량'] is None or q is None:
            row['판정'] = '수량 읽지 못함'
        elif _close(m['수량'], q):
            row['판정'] = '일치'
        else:
            row['판정'] = '차이'
            row['차이'] = q - m['수량']
        out['rows'].append(row)
    return out


# ------------------------------------------------------------------ 집계 합계 <-> 내역서 수량(정수 올림·반올림 허용)
UNIT_CLASS = {'M3': 'vol', '㎥': 'vol', 'M2': 'area', '㎡': 'area', 'TON': 'weight', '톤': 'weight', 'T': 'weight', 'EA': 'count', '조': 'count', '개': 'count', '개소': 'count', '본': 'count', 'M': 'len'}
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
    pairs.sort()
    taken_i, taken_b, result = set(), set(), {}
    for grade, diff, ii, bi, label in pairs:
        if ii in taken_i or bi in taken_b:
            continue
        taken_i.add(ii)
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
        implied = sum(v['unit_qty'] * counts[n] for n, v in it['per_type'].items() if v['unit_qty'] is not None)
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

