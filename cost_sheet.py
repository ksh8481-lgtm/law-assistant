"""원가계산서를 서류에 적힌 식 그대로 다시 계산하고, 직접비가 바뀌면 총공사비가 얼마나 바뀌는지 구한다(AI 를 쓰지 않는다).

- '산출근거' 칸의 식([3+5] x 3.56%, B × 0.0356, (6:22))과 줄 번호만 쓴다. 비율이나 계산 방법을 앱이 정하지 않는다.
- 총공사비에 한 번도 더하지 않았거나 두 번 더한 줄, 일반관리비·이윤·부가가치세의 식에 들지 않은 줄, 다른 시트와 금액이 다른 줄도 찾는다.
- 바뀐 총공사비는 비율과 금액만 적힌 비목(안전관리비, 관급자재대 등)을 그대로 두고, 끝수를 맞추지 않은 값이다.
"""
import os
import re
from collections import Counter

import estimate_check as ec

PARTS = ('재료비', '노무비', '경비')
MAX_LIST, MAX_COL = 15, 40
FAR = 3                                                # 수량이 이 배수를 넘게 다르면 한쪽이 일부 수량만 적은 것일 수 있어 합계에 넣지 않는다
BASE = {'재료비': ('재료비', '직접재료비'), '노무비': ('직접노무비', '노무비'), '경비': ('경비', '산출경비', '직접경비', '기계경비')}
TOTAL = re.compile(r'총(?:공사|사업|설계)(?:비|금액|액)')
CONTRACT = re.compile(r'도급(?:예정|공사)?(?:액|금액|비)')
VAT, PROFIT, ADMIN = re.compile(r'부가(?:가치)?세'), re.compile(r'이윤'), re.compile(r'일반관리비')
_TOKEN = re.compile(r'\s*(?:(\d[\d,]*\.\d+|\d[\d,]*)\s*([%％])?|([A-Za-z])(?![A-Za-z])|([-+*/():\[\]×÷·~∼,]))')


class FormulaError(Exception):
    pass


def _flat(v):
    return re.sub(r'\s+', '', str(v or ''))


def _name(v):
    return re.sub(r'\([^)]*\)|[△▲]', '', re.sub(r'^(?:\d{1,3}[.)]|[가-하A-Z][.)]|[①-⑳*■▣○·.\-])+', '', _flat(v)))


# ------------------------------------------------------------------ 식 읽기
def parse_formula(text, ids):
    """'([2+3] x 3.15%) x 1.2' -> 식 나무. 꺾쇠가 있으면 꺾쇠 안의 수만 줄 번호이고, 없으면 글자와 (곱하거나 나누는 수가 아닌) 정수를 줄 번호로 본다."""
    s, toks, i = re.sub(r'(?<=[\d%\])\s])\s*[xX]\s*(?=[\d(\[\s])', '*', str(text).split('=')[0].strip().replace('..', ':')), [], 0
    while i < len(s.rstrip()):
        m = _TOKEN.match(s, i)
        if not m:
            raise FormulaError(text)
        toks.append((m.group(1), m.group(2), m.group(3), {'×': '*', '·': '*', '÷': '/', '~': ':', '∼': ':'}.get(m.group(4), m.group(4))))
        i = m.end()
    square, pos, inside = '[' in s, 0, 0

    def peek(k=0):
        return toks[pos + k] if pos + k < len(toks) else (None,) * 4

    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def atom(after):
        nonlocal inside
        if pos >= len(toks):
            raise FormulaError(text)
        num, pct, letter, op = take()
        if op in ('(', '['):
            inside += op == '['
            x = add()
            if take_op() != {'(': ')', '[': ']'}[op]:
                raise FormulaError(text)
            inside -= op == '['
            return x
        if op == '-':
            return ('*', ('n', -1.0, 0.0), atom(after))
        if letter and letter.upper() in ids:
            return ref(letter.upper())
        if num is None:
            raise FormulaError(text)
        v, digits = float(num.replace(',', '')), len(num.split('.')[1]) if '.' in num else 0
        if pct:
            return ('n', v / 100, 10 ** -digits / 100 if digits >= 4 else 0.0)      # 이윤율 14.9896% 처럼 줄여 적은 비율(반올림하거나 버린 것)
        if not digits and ((square and inside) or (not square and after not in ('*', '/') and str(int(v)) in ids)):
            return ref(str(int(v)))
        return ('n', v, 0.0)

    def take_op():
        return take()[3] if pos < len(toks) else None

    def ref(a):
        if a not in ids:
            raise FormulaError(text)
        if peek()[3] == ':':                                       # 6:22 는 6부터 22까지 더한 것
            take()
            b = take() if pos < len(toks) else (None,) * 4
            b = (b[0] or b[2] or '').upper()
            order = list(ids)
            if b not in ids or order.index(b) < order.index(a):
                raise FormulaError(text)
            out = None
            for x in order[order.index(a):order.index(b) + 1]:
                out = ('+', out, ('r', x)) if out else ('r', x)
            return out
        return ('r', a)

    def mul():
        x = atom('')
        while peek()[3] in ('*', '/'):
            op = take()[3]
            x = (op, x, atom(op))
        return x

    def add():
        x = mul()
        while peek()[3] in ('+', '-', ','):
            op = take()[3]
            x = ('+' if op == ',' else op, x, mul())
        return x

    tree = add()
    if pos != len(toks) or not refs(tree):
        raise FormulaError(text)
    return tree


def refs(t):
    if t[0] == 'r':
        return [t[1]]
    return [] if t[0] == 'n' else refs(t[1]) + refs(t[2])


def value(t, get, shift=0):
    if t[0] == 'r':
        return get(t[1])
    if t[0] == 'n':
        return t[1] + shift * t[2]
    a, b = value(t[1], get, shift), value(t[2], get, shift)
    if t[0] == '/':
        if not b:
            raise FormulaError('0으로 나눔')
        return a / b
    return a + b if t[0] == '+' else a - b if t[0] == '-' else a * b


def is_sum(t):
    return t[0] == 'r' or (t[0] == '+' and is_sum(t[1]) and is_sum(t[2]))


# ------------------------------------------------------------------ 원가계산서 읽기
def read_sheet(sheet, rows):
    """-> {'where', 'lines': {번호: {'name','amount','row','text','tree'}}} 또는 None. 금액·산출근거 칸이 있고 식이 네 줄 이상인 시트만 본다."""
    head = None
    for n, (rn, row) in enumerate(rows[:12]):
        lab = {_flat(v): c for c, v in row.items() if isinstance(v, str) and c <= MAX_COL}
        money, basis = lab.get('금액'), next((lab[k] for k in ('산출근거', '산출기초', '계산식', '산식', '구성비') if k in lab), None)
        if money and basis:
            head = (n, money, basis, lab.get('구분'))
            break
    if not head:
        return None
    start, money, basis, mark = head
    lines, raw = {}, []
    for rn, row in rows[start + 1:]:
        amount = ec.to_number(row.get(money))
        texts = [(c, v) for c, v in sorted(row.items()) if isinstance(v, str) and c < min(money, basis) and _flat(v)]
        key = re.sub(r'\.0$', '', _flat(row.get(mark))) if mark else ''
        if re.fullmatch(r'\d{1,2}|[A-Z]', key):                     # 번호 칸이 따로 있는 서식
            name = _name(next((v for c, v in reversed(texts) if c != mark), ''))
        else:
            m = next((m for _, v in texts for m in [re.match(r'\s*(\d{1,2})\s*[.)]\s*(\S.*)', v)] if m), None)
            if not m:
                continue
            key, name = m.group(1), _name(m.group(2))
        if key in lines:
            return None                                            # 번호가 겹치면 식이 어느 줄을 가리키는지 알 수 없다
        text = row.get(basis)
        lines[key] = {'name': name, 'amount': amount, 'row': rn, 'text': str(text).strip() if isinstance(text, str) else '', 'tree': None, 'bad': False}
    for x in lines.values():
        if re.search(r'\d|[A-Z]', x['text']):
            try:
                x['tree'] = parse_formula(x['text'], lines)
            except (FormulaError, ValueError, RecursionError):
                x['bad'] = True
    if sum(x['tree'] is not None for x in lines.values()) < 4:
        return None
    s = {'where': sheet.strip(), 'lines': lines}
    s['base'] = {k: next((i for w in names for i, x in lines.items() if x['name'] == w and not x['tree'] and not x['bad']), None) for k, names in BASE.items()}
    s['total'] = next((i for i, x in reversed(lines.items()) if TOTAL.fullmatch(x['name'])), None)
    top = next((i for i, x in lines.items() if re.fullmatch(r'순공사비|직접공사비', x['name']) and not x['tree'] and not x['bad']), None)
    parts = list(s['base'].values())
    if top and None not in parts and abs(sum(_amount(lines, p) for p in parts) - _amount(lines, top)) <= 2:
        lines[top]['tree'] = ('+', ('+', ('r', parts[0]), ('r', parts[1])), ('r', parts[2]))      # 순공사비 = 재료비 + 직접노무비 + 경비 (금액이 맞을 때만)
    return s


def _amount(lines, i):
    return lines[i]['amount'] or 0.0


def _unit_of(v):
    """도급액을 끊은 자리: 735,800,000 -> 100,000"""
    n, k = int(round(v or 0)), 1
    while n and n % (k * 10) == 0:
        k *= 10
    return k


# ------------------------------------------------------------------ 다시 계산하고 빠진 줄 찾기
def check(s):
    """-> {'ok': 맞는 식 수, 'wrong': [(번호, 계산값)], 'cut': [(번호, 계산값)] 끝수를 맞춘 이윤, 'unread': [번호]}"""
    lines = s['lines']
    get = lambda i: _amount(lines, i)
    contract = next((x['amount'] for x in lines.values() if CONTRACT.fullmatch(x['name']) and x['amount']), None)
    unit = _unit_of(contract)
    out = {'ok': 0, 'wrong': [], 'cut': [], 'unread': [i for i, x in lines.items() if x['bad']], 'unit': unit}
    for i, x in lines.items():
        if not x['tree']:
            continue
        try:
            lo, v, hi = sorted((value(x['tree'], get, -1), value(x['tree'], get), value(x['tree'], get, 1)))
        except FormulaError:
            out['unread'].append(i)
            continue
        if x['amount'] is None and abs(v) < 1:
            continue
        a = x['amount'] or 0.0
        if lo - 2 <= a <= hi + 2:
            out['ok'] += 1
        elif PROFIT.fullmatch(x['name']) and unit >= 1000 and 0 < v - a <= unit:
            out['cut'].append((i, v))
        else:
            out['wrong'].append((i, v))
    return out


def _leaves(lines, t, seen=()):
    """더하기만 한 식을 따라 내려가 만나는 줄 -> Counter. 비율을 곱한 줄은 그 줄 자체로 센다."""
    out = Counter()
    for i in refs(t):
        tree = lines[i]['tree']
        if i in seen:
            continue
        out += _leaves(lines, tree, seen + (i,)) if tree and is_sum(tree) else Counter({i: 1})
    return out


def coverage(s):
    """-> {'missing': 총공사비에 더하지 않은 줄, 'twice': 두 번 더한 줄, 'out': [(일반관리비·이윤·부가세 줄, [식에 들지 않은 줄])]}"""
    lines, out = s['lines'], {'missing': [], 'twice': [], 'out': []}
    order = list(lines)
    single = [i for i, x in lines.items() if (x['amount'] or 0) > 0 and not (x['tree'] and is_sum(x['tree'])) and not x['bad']]
    t = s['total'] and lines[s['total']]['tree']
    if t and is_sum(t):
        got = _leaves(lines, t)
        out['missing'] = [i for i in single if i not in got and i != s['total']]
        out['twice'] = [i for i in single if got[i] > 1]
    for i, x in lines.items():
        if not x['tree']:
            continue
        if ADMIN.fullmatch(x['name']) or PROFIT.fullmatch(x['name']):
            should = [j for j in single if order.index(j) < order.index(i)]
            if PROFIT.fullmatch(x['name']):                          # 이윤은 재료비에 붙이지 않는 식이 보통이라 재료비는 묻지 않는다
                should = [j for j in should if '재료비' not in lines[j]['name']]
        elif VAT.fullmatch(x['name']):
            c = next((y for y in lines.values() if CONTRACT.fullmatch(y['name']) and y['tree'] and is_sum(y['tree'])), None)
            should = [j for j in _leaves(lines, c['tree']) if j != i and j in single] if c else []
        else:
            continue
        got = _leaves(lines, x['tree'])
        lost = [j for j in should if j not in got]
        if lost:
            out['out'].append((i, lost))
    return out


def other_sheets(s, grids):
    """같은 비목을 옮겨 적은 다른 시트와 금액 견주기 -> ([(시트, 맞춘 줄 수)], [(번호, 시트, 줄, 그 시트의 금액)])"""
    names = Counter(x['name'] for x in s['lines'].values())
    want = {x['name']: i for i, x in s['lines'].items() if x['amount'] and names[x['name']] == 1 and len(x['name']) >= 2}
    looked, bad = [], []
    for sheet, rows in grids:
        if sheet.strip() == s['where']:
            continue
        found = {}
        for rn, row in rows:
            name = next((_name(v) for _, v in sorted(row.items()) if isinstance(v, str)), '')
            nums = [n for c, v in row.items() if c <= MAX_COL and isinstance(v, (int, float, str)) for n in [ec.to_number(v)] if n is not None and abs(n) > 1]
            if name in want and nums:
                found.setdefault(name, []).append((rn, nums))
        found = {k: v[0] for k, v in found.items() if len(v) == 1}
        if len(found) < 6:
            continue
        looked.append((sheet.strip(), len(found)))
        for name, (rn, nums) in found.items():
            a = s['lines'][want[name]]['amount']
            if not any(abs(n - a) <= 1 for n in nums):
                bad.append((want[name], sheet.strip(), rn, max(nums, key=abs)))
    return looked, bad


# ------------------------------------------------------------------ 직접비가 바뀔 때의 총공사비
def can_recalculate(s):
    """총공사비까지 식으로 이어져 있는가."""
    lines = s['lines']
    if not s['total'] or not lines[s['total']]['tree'] or None in s['base'].values():
        return False
    try:
        return all(total_change(s, {p: 1e6}) >= 1e6 - 1 for p in PARTS)
    except (FormulaError, RecursionError):
        return False


def recalculate(s, change):
    """직접비의 변화 {'재료비': 원, …} -> {번호: 바뀐 금액의 차이}. 적힌 금액과 식의 차이(끝수)는 그대로 둔다."""
    lines, memo = s['lines'], {}
    base = {i: change.get(p, 0.0) for p, i in s['base'].items()}

    def delta(i, path=()):
        if i in memo:
            return memo[i]
        if i in path:
            raise FormulaError('식이 서로를 가리킴')
        t = lines[i]['tree']
        if i in base:
            d = base[i]
        elif t:
            old = value(t, lambda j: _amount(lines, j))
            d = value(t, lambda j: _amount(lines, j) + delta(j, path + (i,))) - old
        else:
            d = 0.0
        memo[i] = d
        return d
    for i in lines:
        delta(i)
    return memo


def total_change(s, change):
    return recalculate(s, change)[s['total']]


# ------------------------------------------------------------------ 앞의 대조에서 나온 직접비 차이 모으기
def _split(items):
    """내역서 줄들의 비목별 금액. 비목의 합이 합계와 맞지 않으면 None."""
    out, whole = dict.fromkeys(PARTS, 0.0), 0.0
    for it in items:
        for p in it.get('parts') or [it]:
            for k in PARTS:
                out[k] += (p.get('split') or {}).get(k) or 0.0
            whole += p.get('amount') or 0.0
    return out if whole and abs(sum(out.values()) - whole) <= max(5, 1e-4 * abs(whole)) else None


def quantity_changes(compare, left=None):
    """수량이 다른 항목 -> ([{'label','where','change'}], 비목별 금액을 몰라 뺀 수). left: 뺀 항목의 (이름, 위치, 합계 금액으로만 구한 차이 또는 None)을 담을 목록"""
    import estimate_pairing as ep
    out, lost = [], 0
    by = {it['where']: it for it in compare['items'][0]}
    pairs = []
    for k in ('diff', 'similar'):
        for p in compare.get(k) or []:
            if k == 'similar' and (ec._qty_equal(p['qty_est'], p['qty_qty']) or ec._is_rounding(p)):
                continue
            it = by.get(p['where_est'])
            pairs.append(([it] if it else [], p['qty_est'], p['qty_qty'], p['unit_est'], ep._nm(p), p['where_est']))
    more = compare.get('pairing') or {}
    for E, Q in (more.get('diff') or []) + (more.get('groups') or []):
        e, q = ep._sum(E), ep._sum(Q)
        pairs.append(([l.it for l in E], e, q, E[0].it['unit'], ep._nm(E[0].it) + (f' 외 {len(E) - 1}줄' if len(E) > 1 else ''), E[0].it['where']))
    def skip(items, e, q, unit, name, where):
        money = sum(it.get('amount') or 0 for it in items)
        if left is not None:
            left.append((f'수량: {name} {ec.fmt(e)} → {ec.fmt(q)} {unit}', where, money * (q / e - 1) if money and e else None, bool(e) and not 1 / FAR <= q / e <= FAR))
        return 1
    for items, e, q, unit, name, where in pairs:
        if not any(p.get('amount') for it in items for p in it.get('parts') or [it]):
            lost += skip(items, e, q, unit, name, where)          # 금액이 없는 줄(관급자재 등)
            continue
        money = _split(items)
        if not money or not e:
            lost += skip(items, e, q, unit, name, where)
            continue
        out.append({'label': f'수량: {name} {ec.fmt(e)} → {ec.fmt(q)} {unit}', 'where': where, 'change': {k: v * (q / e - 1) for k, v in money.items()}, 'far': not 1 / FAR <= q / e <= FAR})
    return out, lost


# ------------------------------------------------------------------ 보고서
def _won(v):
    return f'{v:+,.0f}원'


def analyze(estimate_inputs, compare=None, extra=(), finds=None):
    """-> 보고서에 붙일 글('' 이면 볼 것이 없음). compare = estimate_check 의 대조 결과, extra = 다른 점검이 찾은 직접비 차이."""
    sheets, notes, seen = [], [], set()
    for p in estimate_inputs:
        fname = p.get('name') or os.path.basename(p['path'])
        if not fname.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            grids = [(n, list(rows)) for n, rows, _cut in ec.iter_grid(p['path'])]
            for n, rows in grids:
                s = read_sheet(n, rows)
                if s:
                    p.setdefault('used', {}).setdefault(n, '원가계산서 재계산')
                    s['grids'] = other_sheets(s, grids)
                    key = tuple((i, x['name'], x['amount'], x['text']) for i, x in s['lines'].items())
                    if key not in seen:
                        seen.add(key)
                        sheets.append(s)
        except Exception as e:
            notes.append(f'내역서 "{ec._md_cell(fname)}"의 원가계산서를 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    try:
        collect(finds, sheets, compare, list(extra))
    except Exception as e:                                      # 모으지 못해도 아래 결과는 남긴다
        notes.append(f'보고서 맨 앞의 📌에 원가계산서와 수량 차이를 넣는 중 오류가 나 빠졌습니다({type(e).__name__})')
    if not sheets and not notes:
        return ''
    L = ['**원가계산서 다시 계산하기** (서류에 적힌 식 그대로 계산)', '']
    L += [f'- ⚠️ {n}' for n in notes]
    for s in sheets:
        L += sheet_report(s)
    if sheets:
        L += impact_report(sheets, compare, list(extra))
    return '\n'.join(L)


def collect(finds, sheets, compare, extra):
    """보고서 맨 앞 '먼저 볼 것'에 넣을 것(findings). 원가계산서가 없어도 수량 차이의 직접비는 적는다."""
    import findings
    if finds is None:
        return
    s = sheets[0] if len(sheets) == 1 and can_recalculate(sheets[0]) else None
    left = []
    rows = quantity_changes(compare, left)[0] if compare else []
    for r in rows + extra:
        qty = r['label'].startswith('수량')
        findings.add(finds, '🧮' if qty else '🧾', '수량이 산출서와 다름' if qty else '부피 환산을 두 번 함', text=r['label'], where=r['where'], won=sum(r['change'].values()),
                     total=total_change(s, r['change']) if s else None, doubt=f'{FAR}배 넘게 다름(구간이나 단위부터 확인)' if r.get('far') else '')
    for text, where, won, far in left:                            # 재료비·노무비·경비로 나뉘지 않은 줄은 합계 금액만으로 어림한다(총공사비 영향은 모른다)
        findings.add(finds, '🧮', '수량이 산출서와 다름', text=text, where=where, won=won, doubt=f'{FAR}배 넘게 다름(구간이나 단위부터 확인)' if far else '')
    for s in sheets:
        name = lambda i: s['lines'][i]['name']
        for i, x in check(s)['wrong']:
            findings.add(finds, '💰', '원가계산서의 계산', text=f'원가계산서 계산: {name(i)}', where=f'{s["where"]} {s["lines"][i]["row"]}행', won=x - (s['lines'][i]['amount'] or 0))
        for i, k, rn, a in s['grids'][1]:
            findings.add(finds, '💰', '원가계산서와 다른 시트의 금액이 다름', text=name(i), where=f'{k} {rn}행')
        v = coverage(s)
        for i, sign in [(i, 1) for i in v['missing']] + [(i, -1) for i in v['twice']]:
            findings.add(finds, '💰', '총공사비에서 빠지거나 두 번 든 비목', text=f'총공사비에 {"더하지 않음" if sign > 0 else "두 번 더함"}: {name(i)}', where=f'{s["where"]} {s["lines"][i]["row"]}행', won=sign * (s['lines'][i]['amount'] or 0) or None)
        for i, gone in v['out']:
            findings.add(finds, '💰', '비목의 식에서 빠진 것', len(gone), name(gone[0]) if gone else '', s['where'])


def sheet_report(s):
    lines, c, v = s['lines'], check(s), coverage(s)
    nm = lambda i: f'{i}. {ec._md_cell(lines[i]["name"])}'
    n = c['ok'] + len(c['wrong']) + len(c['cut'])
    L = [f'- 시트 "{ec._md_cell(s["where"])}": 계산식 {n}개를 다시 계산해 {len(c["wrong"])}개가 적힌 금액과 다릅니다.']
    L += [f'- {nm(i)}은 식보다 {x - lines[i]["amount"]:,.0f}원 적습니다. 도급액을 {c["unit"]:,}원 단위로 맞추려고 줄인 것으로 보입니다.' for i, x in c['cut']]
    if c['unread']:
        L.append('- 식을 풀지 못해 계산하지 않은 줄: ' + ', '.join(f'{nm(i)}({lines[i]["row"]}행)' for i in c['unread'][:MAX_LIST]))
    looked, bad = s['grids']
    L += [f'- 시트 "{ec._md_cell(k)}"에 같은 이름으로 적힌 비목 {m}개와 금액을 견주어 {sum(b[1] == k for b in bad)}개가 다릅니다.' for k, m in looked]
    if c['wrong']:
        L += ['', '| 비목 | 식 | 계산한 값 | 적힌 값 | 차이 | 위치 |', '|---|---|--:|--:|--:|---|']
        L += [f'| {nm(i)} | `{ec._md_cell(lines[i]["text"].replace("`", ""))[:90]}` | {x:,.0f} | 🟡 {lines[i]["amount"] or 0:,.0f} | {(lines[i]["amount"] or 0) - x:+,.0f} | {lines[i]["row"]}행 |' for i, x in c['wrong'][:MAX_LIST]]
    if bad:
        L += ['', '| 비목 | 원가계산서 | 다른 시트 | 위치 |', '|---|--:|--:|---|'] + [f'| {nm(i)} | {lines[i]["amount"]:,.0f} | 🟡 {a:,.0f} | {ec._md_cell(k)} {rn}행 |' for i, k, rn, a in bad[:MAX_LIST]]
    odd = [(i, '총공사비에 더하지 않았습니다') for i in v['missing']] + [(i, '총공사비에 두 번 더했습니다') for i in v['twice']]
    odd += [(j, f'{nm(i)}의 식에 들어 있지 않습니다') for i, lost in v['out'] for j in lost]
    if odd:
        L += ['', '식에서 빠졌거나 두 번 든 비목(일부러 그렇게 한 것인지 확인하십시오):', ''] + [f'- 🟡 {nm(i)} {lines[i]["amount"]:,.0f}원({lines[i]["row"]}행): {why}' for i, why in odd[:MAX_LIST]]
        if len(odd) > MAX_LIST:
            L.append(f'- (앞의 {MAX_LIST}개만 표시, {len(odd) - MAX_LIST}개 더 있음)')
    return L


def impact_report(sheets, compare, extra):
    L = ['', '**직접비가 바뀌면 총공사비는 얼마나 바뀌나**', '']
    if len(sheets) > 1:
        return L + [f'- 서로 다른 원가계산서가 {len(sheets)}장이라 어느 것에 넣을 항목인지 정하지 못해 계산하지 않았습니다.']
    s = sheets[0]
    if not can_recalculate(s):
        return L + ['- 직접비에서 총공사비까지 식이 이어지지 않아 계산하지 않았습니다.']
    now = s['lines'][s['total']]['amount'] or 0.0
    L += ['- 직접비 100만 원이 바뀔 때 총공사비의 변화: ' + ', '.join(f'{p} {total_change(s, {p: 1e6}) / 1e4:,.1f}만 원' for p in PARTS) + '. 위 보고서의 다른 직접비 차이도 이 값으로 가늠할 수 있습니다.',
          '- 비율은 그대로 두고, 끝수는 맞추지 않은 값입니다. 금액만 적힌 비목(안전관리비, 관급자재대 등)은 바꾸지 않았습니다. 공사비 규모가 바뀌어 비율 구간이 달라지면 결과도 달라집니다.']
    found, lost = quantity_changes(compare) if compare else ([], 0)
    rows = found + extra
    if lost:
        L.append(f'- 수량이 다른 항목 {lost}개는 내역서에 금액이 없거나 재료비·노무비·경비로 나뉘어 있지 않아 계산에서 뺐습니다.')
    if not rows:
        return L + ['- 금액으로 바꿀 수 있는 수량·환산 차이는 나오지 않았습니다.']
    rows.sort(key=lambda r: -abs(total_change(s, r['change'])))
    L += ['', f'앞에서 찾은 차이 {len(rows)}개를 지적대로 고쳤을 때(지적이 맞는지는 먼저 확인하십시오. 현재 총공사비 {now:,.0f}원):', '', '| 바꿀 것 | 직접비 | 총공사비 | 위치 |', '|---|--:|--:|---|']
    L += [f'| {ec._md_cell(r["label"])}{" ⚠️" if r.get("far") else ""} | {_won(sum(r["change"].values()))} | 🟡 {_won(total_change(s, r["change"]))} | {ec._md_cell(r["where"])} |' for r in rows[:MAX_LIST]]
    if len(rows) > MAX_LIST:
        L.append(f'\n(앞의 {MAX_LIST}개만 표시, {len(rows) - MAX_LIST}개 더 있음)')
    far = sum(bool(r.get('far')) for r in rows)
    if far:
        L += ['', f'⚠️ {far}개는 수량이 {FAR}배 넘게 다릅니다. 한쪽이 일부 구간의 수량만 적었거나 단위가 다른 것일 수 있어 아래 합계에 넣지 않았습니다.']
    rows = [r for r in rows if not r.get('far')]
    double = [w for w, n in Counter(r['where'] for r in rows).items() if n > 1]
    if len(rows) > 1 and not double:
        every = {p: sum(r['change'].get(p, 0.0) for r in rows) for p in PARTS}
        L += ['', f'{"나머지 " if far else ""}{len(rows)}개를 모두 고치면 총공사비는 {_won(total_change(s, every))} 바뀌어 약 {now + total_change(s, every):,.0f}원이 됩니다.']
    elif double:
        L += ['', '같은 내역서 줄에 차이가 둘 이상 겹쳐(' + ec._md_cell(', '.join(double[:5])) + ') 모두 더한 값은 적지 않았습니다.']
    return L
