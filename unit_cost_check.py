"""내역서 엑셀의 단가산출서(산근)를 점검한다(프로그램 계산, AI 를 쓰지 않는다).

1. 산근 검산: 줄마다 적힌 식의 계산, 항목 합과 '계', '계'와 내역서·목록표의 단가.
2. 소규모 공사 찾기: 전체 수량이 산근에 적힌 하루 시공량보다 적은 공종. 경남 기준과 표준품셈으로 추가 금액을 계산한다(small_standard.py).
   식이 칸마다 흩어진 서식('17.공종[㎥]')은 unit_cost_spread.py 가 읽어 1번만 한다.
3. 산근끼리 비교: 같은 작업의 운반거리·작업효율 등이 서로 다른 곳(unit_cost_compare.py).
4. 품셈 인용: 산근에 적힌 품셈의 부문·절 번호와 연도를 표준품셈 목차(data/pumsem_index.json)와 견준다. 품(숫자)이 맞는지는 보지 않는다.
"""
import findings
import ast
import json
import os
import re
import threading
from collections import OrderedDict

import unit_cost_compare
import unit_cost_spread as spread

HEAD = re.compile(r'산근\s*(\d+)\s*호표\s*[：:]\s*(.+)')
REF = re.compile(r'산근\s*(\d+)\s*호표')
PARTS = ('합계', '재료비', '노무비', '경비')
_SECTION = r'\d{1,2}-\d{1,2}(?:-\d{1,2})?(?![\d-])'
CITE = re.compile(rf'(공통|토목|건축|기계설비|기계|유지관리)\s*(?:부문)?\s*({_SECTION}(?:\s*,\s*{_SECTION})*)')
YEAR = re.compile(r"(?:(20\d\d)|['’‘](\d\d))\s*년?\s*(?:도|적용)?\s*(?:건설\s*공사|건설)?\s*표준\s*품셈|표준\s*품셈\s*(?:(20\d\d)|['’‘](\d\d))\s*년?")
UNITS = {'㎡': 'm2', 'm²': 'm2', 'm2': 'm2', '㎥': 'm3', 'm³': 'm3', 'm3': 'm3', 'm': 'm', 'ea': '개', '개': '개', '개소': '개', '본': '본', '주': '주', 'ton': 'ton', '톤': 'ton', 't': 'ton'}
_UNIT = r'(㎡|㎥|m²|m³|m2|m3|개소|개|본|주|톤|ton|ea|t|m)(?![a-z0-9²³㎡])'
_NUM = r'(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)'
DAILY = (re.compile(rf'{_NUM}\s*{_UNIT}\s*/\s*(?:일|day)', re.I), re.compile(rf'일\s*시공량[^\d]{{0,12}}{_NUM}\s*{_UNIT}', re.I),
         re.compile(rf'=\s*{_NUM}\s*{_UNIT}\s*/\s*8\s*(?:hr|시간)', re.I))
MAX_LIST = 30
_lock = threading.Lock()
_index = None


def squeeze(v):
    return re.sub(r'\s+', '', v) if isinstance(v, str) else ''


def number(v):
    from estimate_check import to_number
    return to_number(v)


def unit_of(v):
    return UNITS.get(squeeze(v).lower())


# ---------- 읽기 ----------
def _header(row):
    """'합계·재료비·노무비·경비'가 있는 머리글 줄이면 {'합계': 열, …}"""
    cols = {}
    for c in sorted(row):
        t = squeeze(row[c])
        if t in PARTS and t not in cols:
            cols[t] = c
    return cols if len(cols) == 4 else None


def read_blocks(rows):
    """단가산출 시트 -> [{'no','title','row','lines': [(줄, 글, {'합계': 값, …})]}]"""
    blocks, cols = [], None
    for rn, row in rows:
        cols = _header(row) or cols
        if not cols:
            continue
        first = min(cols.values())
        text = re.sub(r'\s+', ' ', ' '.join(v if isinstance(v, str) else f'{v:g}' for c, v in sorted(row.items()) if c < first)).strip()
        m = HEAD.match(text)
        if m:
            blocks.append({'no': int(m.group(1)), 'title': m.group(2).strip(), 'row': rn, 'lines': []})
        elif blocks:
            blocks[-1]['lines'].append((rn, text, {k: number(row.get(c)) for k, c in cols.items()}))
    return blocks


def read_refs(sheet, rows, ref=REF):
    """내역서·목록표에서 '산근 N호표'라고 적힌 줄 -> [{'no','name','qty','unit','price': {…},'where','list': 목록표인지}]"""
    out, cols, qty, unit = [], None, None, None
    listing = '목록' in squeeze(sheet) or '일위대가' in squeeze(sheet)      # 일위대가의 수량은 공사 전체 수량이 아니다
    for rn, row in rows:
        h = _header(row)
        if h:
            cols = h
            qty = next((c for c in row if squeeze(row[c]) == '수량'), None)
            unit = next((c for c in row if squeeze(row[c]) == '단위'), None)
            continue
        if not cols or qty is None:
            continue
        m = next((m for c, v in row.items() if c > max(cols.values()) and isinstance(v, str) for m in [ref.search(v)] if m), None)
        if m:
            names = [v.strip() for c, v in sorted(row.items()) if c < qty and isinstance(v, str) and v.strip()]
            out.append({'no': int(m.group(1)), 'name': ' '.join(names), 'qty': number(row.get(qty)), 'unit': unit_of(row.get(unit)),
                        'price': {k: number(row.get(c)) for k, c in cols.items()}, 'where': f'{sheet.strip()} {rn}행', 'list': listing})
    return out


# ---------- 산근 검산 ----------
def _value(expr):
    """숫자와 + - * / ^ 괄호만 있는 식의 값. 그 밖의 것이 있으면 None."""
    expr = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', expr).replace('×', '*').replace('÷', '/').replace('^', '**').strip()
    if not expr or len(expr) > 200 or not re.fullmatch(r'[\d.+\-*/() ]+', expr) or re.search(r'\d\s+[\d.]', expr) or re.search(r'\*\*(?!\s*\d(?:\.\d+)?(?![\d.]))', expr):
        return None

    def walk(n):
        if isinstance(n, ast.Expression):
            return walk(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -walk(n.operand) if isinstance(n.op, ast.USub) else walk(n.operand)
        if isinstance(n, ast.BinOp):
            a, b = walk(n.left), walk(n.right)
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Div):
                return a / b
            if isinstance(n.op, ast.Pow):
                return a ** b
        raise ValueError
    try:
        v = walk(ast.parse(re.sub(r'(?<![\d.])0+(?=\d)', '', expr), mode='eval'))
        return v if isinstance(v, float) and abs(v) < 1e15 else None
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, RecursionError, MemoryError):
        return None


_VAR = re.compile(r'(?<![A-Za-z가-힣\d.])([A-Za-z][A-Za-z]?\d?)(?![A-Za-z가-힣\d])')
_WORD = re.compile(r'(?<=[\d.)])\s*(?:인|대|본|개소|개월|개|회|매|장|식|동|조|일|명|시간|hr|kg|㎏|ton|㎡|㎥|m|M|ℓ|L|EA|ea)(?:/(?:일|hr|시간|본|개소|개|대|회|㎡|㎥|m|t|ton))?(?![A-Za-z가-힣\d])')
_AFTER = re.compile(r'(?<![A-Za-z])([A-Za-z][A-Za-z]?\d?)\s*(?:㎡|㎥)|(?<![A-Za-z])([A-Za-z][A-Za-z]?\d?)\s+(?:인|대|개소|개|본|회|EA|ea)(?![A-Za-z가-힣\d])')      # 'Qd ㎡', 'N EA'
_PCT = re.compile(r'(\d+(?:\.\d+)?)\s*%')


def _plain(expr, names):
    """식의 단위를 떼고 변수를 값으로 바꾼다 -> (식, 변수 값의 끝수 때문에 생길 수 있는 차이 비율). 값을 모르는 변수가 있으면 None."""
    if 't' in names and re.search(r'/t(?![A-Za-z\d])', expr):              # '1,000 ℓ/t' 의 t 가 단위인지 변수인지 알 수 없다
        return None
    expr = _WORD.sub(' ', _PCT.sub(r'(\1/100)', expr))
    expr = _AFTER.sub(lambda m: m.group(1) or m.group(2), expr)
    missing, loose = [], 0.0

    def put(m):
        nonlocal loose
        if m.group(1) not in names:
            missing.append(m.group(1))
            return '0'
        value, rel = names[m.group(1)]
        loose += rel
        return f'({value!r})'
    expr = _VAR.sub(put, expr)
    return None if missing else (expr, loose)


_SET = re.compile(r'(?<![A-Za-z가-힣\d.])([A-Za-z][A-Za-z]?\d?)\s*(?:\([^)]*\))?\s*=')


def _learn(text, names):
    """'q = 0.7 , k = 0.9', 'Q = 310 / 8 = 38.75', 'R(손율) = 6%' 같은 줄에서 변수 값을 배운다. 값을 못 읽으면 앞의 값도 지운다."""
    for part in re.split(r'\s,\s*|,\s+', text):
        found = [m.group(1) for m in _SET.finditer(part) if not re.search(r'[*/+×÷^(-]\s*$', part[:m.start()])]      # '… / Cm = 31.6' 의 Cm 은 정하는 것이 아니다
        for name in found:
            names.pop(name, None)
        if not found or any(x not in ('hr', 'm', 'kg', 'EA', 'ea', 't') for x in found[1:]):      # 한 칸에 변수가 둘이면 어느 값인지 모른다
            continue
        seg = part.split('=')
        m = re.match(rf'\s*{_NUM}\s*(%?)(?!\s*[\d*/+^.(-])(?!,\d)', seg[-1])
        if not m:
            m = re.match(rf'\s*{_NUM}\s*()(?:㎡|㎥|m|ton|kg|개|본|대|회|hr)\s*/\s*(?:일|hr|시간|개|본|대|동)\s*$', seg[-1])
        if not m:
            continue
        value = float(m.group(1).replace(',', '')) / (100 if m.group(2) else 1)
        digits = len(m.group(1).split('.')[1]) if '.' in m.group(1) else 0
        exact = len(seg) == 2 or not value                                 # 계산해 끝수를 정리한 값이면 그만큼 차이가 날 수 있다
        names[found[0]] = (value, 0.0 if exact else 10 ** -digits / (value * (100 if m.group(2) else 1)))


_RATE = re.compile(r'(?:재료비|노무비|인건비|인력품|품|경비)\s*의\s*(\d+(?:\.\d+)?)\s*%')


def check_lines(block):
    """-> (맞는 식 수, [(줄, 식, 계산값, 적힌 값)], [(줄, 식, 글에 적힌 %, 곱한 %)], 풀지 못한 식 수). 금액 칸이 있는 줄의 식만 본다."""
    if block.get('spread'):
        return spread.check_lines(block, _value)
    names, ok, bad, rates, told, unread = {}, 0, [], [], None, 0
    for rn, text, vals in block['lines']:
        shown = vals.get('합계')
        said = _RATE.findall(text)
        zero = shown == 0 and re.search(r'[가-힣]\s*[:：][^=]*[*/][^=]*=', text)      # 식이 있는데 금액 칸만 0원인 줄
        if not shown and not zero:
            _learn(text, names)
            if text.strip('- '):
                told = float(said[0]) if len(said) == 1 else None
            continue
        body = re.sub(r'^[^=]*?[가-힣)\]]\s*[:：]\s*', '', text)          # '보통인부 : 171,000 * 1인 / 20 = …'의 이름
        if '=' in body:
            left = body.split('=')[0]
            plain = _plain(left, names) if re.search(r'[*/+×÷]', left) else None
            calc = _value(plain[0]) if plain else None
            if calc is None:
                unread += 1
            else:
                if abs(calc - shown) <= max(1.0, abs(calc) * (0.002 + plain[1])):
                    ok += 1
                else:
                    bad.append((rn, text[:80], calc, shown))
            m = re.search(r'\*\s*(0?\.\d+)\s*$', left)
            if told and m and abs(float(m.group(1)) * 100 - told) > 1e-6:
                rates.append((rn, text[:80], told, float(m.group(1)) * 100))
        told = None
    return ok, bad, rates, unread


def _label(text):
    return re.sub(r'[\s\d.,]', '', text)


def final_price(block):
    """산근의 마지막 '계' 줄의 금액. 없으면 마지막 '합계' 줄."""
    if block.get('spread'):
        return spread.final_price(block)
    for name in ('계', '합계'):
        got = [v for _, t, v in block['lines'] if _label(t) == name and v.get('합계') is not None]
        if got:
            return got[-1]
    return None


def check_total(block):
    """항목 합과 마지막 '계'가 다르면 {비목: (항목 합, 적힌 값)}. '계'가 여러 번 나오거나 나누는 줄이 있는 산근은 보지 않는다(None)."""
    if block.get('spread'):
        return spread.check_total(block)
    total = final_price(block)
    labels = [_label(t) for _, t, _ in block['lines']]
    if total is None or labels.count('계') > 1 or labels.count('합계') > 1 or any('제외금액' in x for x in labels) or any(re.match(r'\(?\s*/', t) for _, t, _ in block['lines']):
        return None
    out, items = {}, [v for _, t, v in block['lines'] if _label(t) not in ('계', '합계', '소계')]
    if not items:
        return None
    for k in PARTS:
        s, shown = sum(v.get(k) or 0 for v in items), total.get(k)
        if shown is not None and abs(s - shown) > max(4.0, 0.1 * len(items) + 1.5, abs(s) * 0.0005):      # 비목마다 원 미만을 버린다
            out[k] = (s, shown)
    if '합계' not in out and sum(1 for k in PARTS[1:] if total.get(k)) == 1:      # 세 비목을 모아 한 비목(보통 경비)으로 적은 산근
        return {}
    return out


# ---------- 소규모 공사 ----------
def daily_outputs(block, unit):
    """산근에 적힌 하루 시공량 가운데 내역서 수량과 단위가 같은 것(작은 것부터). 일수는 가장 작은 것으로 본다(길게 봐서 덜 지적한다)."""
    got = []
    for _, text, vals in block['lines']:
        if '기준시공량' in squeeze(text):
            continue
        for rx in DAILY:
            got += [float(m.group(1).replace(',', '')) for m in rx.finditer(text) if unit_of(m.group(2)) == unit]
    return sorted({x for x in got if x > 1})


def small_works(blocks, refs):
    """-> [{'block','qty','unit','daily','days','group','members','sure','cost'}]. group 은 같은 품셈 절을 쓴 공종의 일수 합(규정 ③), members 는 그 공종 수,
    sure 는 하루 시공량이 하나로 정해지는지, most 는 적힌 것 중 가장 큰 하루 시공량."""
    rows, groups, members = [], {}, {}
    for b in blocks:
        if b.get('spread'):                                                # 일위대가를 거쳐 내역서로 가서 전체 수량을 알 수 없다
            continue
        mine = [r for r in refs.get(b['no'], []) if not r['list'] and r['qty'] and r['qty'] > 0]
        units = {r['unit'] for r in mine}
        if not mine or len(units) != 1 or None in units:
            continue
        unit = units.pop()
        found = daily_outputs(b, unit)
        if not found:
            continue
        daily = found[0]
        qty = sum(r['qty'] for r in mine)
        cites = [c for c in citations(b)['sections'] if not (c[0] == '공통' and c[1].startswith('8-'))]
        key = cites[0] if cites else ('', b['no'])
        rows.append({'block': b, 'qty': qty, 'unit': unit, 'daily': daily, 'days': qty / daily, 'key': key, 'sure': len(found) == 1, 'most': found[-1],
                     'cost': sum(((r['price'].get('노무비') or 0) + (r['price'].get('경비') or 0)) * r['qty'] for r in mine)})
        groups[key] = groups.get(key, 0) + qty / daily
        members[key] = members.get(key, 0) + 1
    for r in rows:
        r['group'], r['members'] = groups[r['key']], members[r['key']]
    return [r for r in rows if r['qty'] / r['most'] < 1]                   # 하루 시공량이 여럿이면 가장 큰 것으로도 하루가 안 될 수 있는 것은 빼지 않는다


# ---------- 품셈 인용 ----------
def index():
    global _index
    with _lock:
        if _index is None:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'pumsem_index.json'), encoding='utf-8') as f:
                _index = json.load(f)
        return _index


def citations(block):
    """-> {'sections': [('공통', '3-2-3'), …], 'years': [2025, …]}. '품셈'이라고 적힌 줄만 본다."""
    sections, years = [], []
    for _, text, _ in block['lines']:
        if '품셈' not in text.replace(' ', ''):
            continue
        for m in CITE.finditer(text):
            part = {'기계': '기계설비'}.get(m.group(1), m.group(1))
            sections += [(part, s) for s in re.findall(_SECTION, m.group(2))]
        for m in YEAR.finditer(text):
            y = next(x for x in m.groups() if x)
            years.append(int(y) if len(y) == 4 else 2000 + int(y))
    return {'sections': list(OrderedDict.fromkeys(sections)), 'years': years}


_COMMON = re.compile(r'설치|해체|철거|제작|운반|및|부설|접합|시공|공사|인력|기계|장비|소형|대형|콘크리트|기타|\([^)]*\)')
_SAME = (('깍기', '깎기'), ('터파기', '굴착'), ('드러내기', '들어내기'), ('레미콘', '콘크리트타설'), ('블럭', '블록'), ('굴삭기', '굴착기'), ('휀스', '울타리'), ('방음벽', '울타리'))


def _pairs(title, keep=False):
    t = squeeze(title).lower()
    for a, b in _SAME:
        t = t.replace(a, b)
    t = re.sub(r'[^가-힣a-z]', ' ', t if keep else _COMMON.sub(' ', t))
    return {w[i:i + 2] for w in t.split() for i in range(len(w) - 1)}


def related(block, title, only_title=False):
    """산근의 제목(과 인용 줄 밖의 글)에 절 제목의 낱말(두 글자)이 하나라도 있으면 관련 있는 것으로 본다."""
    title = title.replace('.', '')                                          # 'P.E관' -> 'PE관'
    want = _pairs(title) or _pairs(title, True)
    text = ' '.join([block['title']] + [t for _, t, _ in block['lines'] if not only_title and '품셈' not in t.replace(' ', '')]).replace('.', '')
    return not want or bool(want & _pairs(text, True))


def check_citations(blocks):
    """-> {'years': {연도: [산근]}, 'missing': [...], 'unrelated': [...], 'none': 인용이 없는 산근 수, 'cited': 인용한 산근 수}"""
    editions = index()['editions']
    out = {'years': OrderedDict(), 'missing': [], 'unrelated': [], 'none': 0, 'cited': 0}
    for b in blocks:
        c = citations(b)
        for y in dict.fromkeys(c['years']):
            out['years'].setdefault(y, []).append(b['no'])
        if not c['sections']:
            out['none'] += 1
            continue
        out['cited'] += 1
        year = max(c['years'], default=None)
        order = sorted(editions, key=lambda e: not (year and e['name'].startswith(str(year))))      # 적힌 연도의 판을 먼저 본다
        found = {}
        for part, sec in c['sections']:
            titles = [(e['name'], e['sections'].get(part, {}).get(sec)) for e in order]
            titles = [(n, t) for n, t in titles if t]
            if not titles:
                out['missing'].append((b, part, sec, _elsewhere(b, part, sec, order[0])))
            else:
                found[part, sec] = titles
        # 한 산근이 여러 절을 인용하면 하나라도 관련 있으면 넘어간다. 건설기계(공통 8장)·적용기준(1장)은 어느 공종에나 쓰인다
        if found and not any(part == '공통' and sec.startswith(('8-', '1-')) for part, sec in found) and not any(related(b, t) for v in found.values() for _, t in v) and not any(
                related(b, t, True) for part, sec in found for t in [order[0]['sections'][part].get(sec.rsplit('-', 1)[0])] if sec.count('-') == 2 and t):      # 관 종류처럼 윗절 제목에만 있는 이름
            part, sec = next(iter(found))
            out['unrelated'].append((b, part, sec, found[part, sec][0], _elsewhere(b, part, sec, order[0])))
    return out


def _elsewhere(block, part, sec, edition):
    """적으려던 번호로 보이는 것(많아야 둘): 같은 번호의 다른 부문, 또는 제목이 산근 이름과 비슷한 절. 확정이 아니라 찾아볼 곳이다."""
    name, out = _pairs(block['title'].replace('.', ''), True), []
    for p, secs in edition['sections'].items():
        for s, t in secs.items():
            want = _pairs(t.replace('.', '')) if (p, s) != (part, sec) else set()
            hit = len(want & name)
            if hit and (s == sec or hit >= 2 and hit * 2 > len(want)):
                out.append(((s != sec, -hit / len(want), p != part), (p, s, t)))
    return [x for _, x in sorted(out)[:2]]


# ---------- 보고서 ----------
def _cell(s, n=60):
    s = re.sub(r'\s+', ' ', str(s)).replace('|', '/').strip()
    return s if len(s) <= n else s[:n] + '…'


def _name(b):
    return f"{'단산' if b.get('spread') else '산근'} {b['no']} {_cell(b['title'], 40)}"


def _more(n):
    return [f'- 이 밖에 {n - MAX_LIST}개가 더 있습니다.'] if n > MAX_LIST else []


def report(blocks, refs, tag='', costs=(), text='', finds=None):
    """한 내역서의 산근 점검 결과 -> 보고서 줄"""
    ok, bad, rates, unread, totals, skipped, prices, compared = 0, [], [], 0, [], 0, [], 0
    for b in blocks:
        n, wrong, off, left = check_lines(b)
        ok += n
        unread += left
        bad += [(b, *w) for w in wrong]
        rates += [(b, *x) for x in off]
        diff = check_total(b)
        skipped += diff is None
        if diff:
            totals.append((b, diff))
        final = final_price(b)
        head = [{'price': b['price'], 'where': f"제목 줄({b['row']}행)"}] if b.get('spread') else []
        for r in head + refs.get(b['no'], []) if final else []:
            pair = {k: (final[k], r['price'][k]) for k in PARTS if final.get(k) is not None and r['price'].get(k) is not None}
            compared += bool(pair)
            pair = {k: v for k, v in pair.items() if abs(v[0] - v[1]) > 1}
            if pair:
                prices.append((b, r, pair))
    L = [f'**산근 검산**{tag}', '', f'- 산근 {len(blocks)}개를 읽었습니다. 계산식 {ok + len(bad)}개를 다시 계산해 {len(bad)}개가 적힌 값과 다릅니다.' + (f' 글이 섞여 풀지 못한 식 {unread}개는 확인하지 않았습니다.' if unread else ''),
         f'- 항목 합과 "계"를 견준 산근 {len(blocks) - skipped}개 중 {len(totals)}개가 다릅니다.' + (f' {skipped}개는 "계"가 여러 번 나오거나 나누는 줄이 있어 견주지 않았습니다.' if skipped else ''),
         f'- 산근의 "계"와 내역서·목록표의 단가를 {compared}곳 견주어 {len(prices)}곳이 다릅니다.']
    see = '🧾'
    for b, rn, t, c, s in bad:
        findings.add(finds, see, '단가산출서의 계산식', text=f'{_name(b)}: {t}', where=f'{rn}행')
    for b, rn, t, x, y in rates:
        findings.add(finds, see, '단가산출서의 비율이 글과 식에서 다름', text=f'{_name(b)}: {x:g}% / {y:g}%', where=f'{rn}행')
    for b, d in totals:
        findings.add(finds, see, '단가산출서의 "계"', text=_name(b))
    for b, r, d in prices:
        gap = {k: x - y for k, (x, y) in d.items()}                         # 합계와 비목이 함께 들어 있다. 다른 것만 들어 있어, 둘 다 적혔는데 합계가 없으면 합계는 같다
        same = (final_price(b) or {}).get('합계') is not None and r['price'].get('합계') is not None
        qty = None if r.get('list') else r.get('qty')                        # 목록표에는 공사 수량이 없다
        findings.add(finds, see, '단가산출서와 내역서의 단가가 다름', text=f'내역서 단가를 단가산출서대로: {_name(b)}', where=r['where'], won=(gap['합계'] if '합계' in gap else 0 if same else sum(gap.values())) * qty if qty else None)
    if rates:
        L.append(f'- 글에 적힌 비율(%)과 식에서 곱한 비율이 다른 곳이 {len(rates)}곳입니다.')
    if bad:
        L += ['', '| 산근 | 줄 | 식 | 계산한 값 | 적힌 값 |', '|---|--:|---|--:|--:|'] + [f'| {_name(b)} | {rn} | `{_cell(t.replace("`", ""), 70)}` | {c:,.1f} | 🟡 {s:,.1f} |' for b, rn, t, c, s in bad[:MAX_LIST]] + _more(len(bad))
    if rates:
        L += ['', '| 산근 | 줄 | 식 | 글에 적힌 비율 | 곱한 비율 |', '|---|--:|---|--:|--:|'] + [f'| {_name(b)} | {rn} | `{_cell(t.replace("`", ""), 70)}` | {x:g}% | 🟡 {y:g}% |' for b, rn, t, x, y in rates[:MAX_LIST]] + _more(len(rates))
    if totals:
        L += ['', '| 산근 | 비목 | 항목을 더한 값 | "계"에 적힌 값 |', '|---|---|--:|--:|'] + [f'| {_name(b)} | {k} | {s:,.1f} | 🟡 {v:,.0f} |' for b, d in totals[:MAX_LIST] for k, (s, v) in d.items()] + _more(len(totals))
    if prices:
        L += ['', '| 산근 | 비목 | 산근 단가 | 내역서 단가 | 위치 |', '|---|---|--:|--:|---|'] + [f"| {_name(b)} | {k} | {x:,.0f} | 🟡 {y:,.0f} | {_cell(r['where'])} |" for b, r, d in prices[:MAX_LIST] for k, (x, y) in d.items()] + _more(len(prices))

    if any(b.get('spread') for b in blocks):
        L += ['', '- 이 서식에서는 계산과 단가만 견주었습니다. 소규모 공사 추가 금액은 계산하지 않았습니다.']
    try:
        same = unit_cost_compare.report(blocks, _name, _cell, MAX_LIST, tag, finds)
    except Exception as e:                                                  # 비교가 실패해도 검산 결과는 남긴다
        print(f'[Unit Cost Compare] {type(e).__name__}')
        same = [f'- ⚠️ 산근끼리 조건을 견주는 중 오류가 나 건너뛰었습니다({type(e).__name__}).']
    L += [''] + same if same else []
    small = small_works(blocks, refs)
    if small:
        import small_standard
        L += ['', f'**소규모 공사 추가 금액**{tag}', '', f'- 전체 수량이 하루 시공량보다 적은 공종이 {len(small)}개입니다.'] + small_standard.lines(small, costs, text, _name, _cell, MAX_LIST, finds)

    c = check_citations(blocks)
    if c['cited'] or c['years']:
        names = [e['name'] for e in index()['editions']]
        L += ['', f'**품셈 인용 확인**{tag} (앱에 있는 판: {", ".join(names)})', '', f"- 품셈의 부문과 절 번호를 적은 산근 {c['cited']}개를 표준품셈 목차와 견주었습니다. {c['none']}개는 부문과 번호가 적혀 있지 않습니다."]
        if c['years']:
            L.append('- 적힌 연도: ' + ', '.join(f'{y}년 {len(v)}개' for y, v in sorted(c['years'].items())))
            top = max(c['years'], key=lambda y: (len(c['years'][y]), y))
            most = len(c['years'][top]) * 2 > sum(map(len, c['years'].values()))
            L += [] if most else ['- 🟡 산근마다 적힌 품셈 연도가 섞여 있습니다. 어느 해 품셈을 기준으로 했는지 확인하십시오.']
            L += [f"- 🟡 산근 {', '.join(map(str, v[:MAX_LIST]))}: 다른 산근은 {top}년인데 {y}년 품셈이라고 적혀 있습니다." for y, v in sorted(c['years'].items()) if most and y != top]
            newest = max(int(n[:4]) for n in names)
            if most and top < newest:
                L.append(f'- 🟡 대부분 {top}년 품셈입니다. {newest}년 판이 나와 있으니, 설계·발주 시점에 맞는 판인지 확인하십시오.')
        odd = [(b, p, s, '목차에 없는 번호', e) for b, p, s, e in c['missing']] + [(b, p, s, f'목차의 제목은 "{t[1]}"({t[0]})', e) for b, p, s, t, e in c['unrelated']]
        findings.add(finds, see, '품셈 번호', len(odd), f'{_name(odd[0][0])} {odd[0][1]} {odd[0][2]}' if odd else '')
        if odd:
            L += ['', '| 산근 | 적힌 번호 | 살펴볼 점 | 혹시 이것인지 |', '|---|---|---|---|']
            same = OrderedDict()                                            # 같은 번호를 적은 산근은 한 줄로
            for b, p, s, why, e in odd:
                same.setdefault((p, s, why, tuple(e)), []).append(b)
            L += [f"| {_name(bs[0])}{f' 외 {len(bs) - 1}개(산근 ' + ', '.join(str(b['no']) for b in bs[1:]) + ')' if len(bs) > 1 else ''} | {p} {s} | 🟡 {_cell(why, 70)} | {_cell(', '.join(f'{q} {n} {t}' for q, n, t in e), 80) or '-'} |" for (p, s, why, e), bs in list(same.items())[:MAX_LIST]] + _more(len(same))
            L += ['', '번호는 판마다 바뀝니다. 앱에 없는 판(2025년 상반기 이전)을 쓴 설계라면 그 해 원문에서 확인하십시오. 제목 비교는 낱말로 하므로 이름만 다르고 맞는 인용일 수도 있습니다.']
        L += ['', '적힌 품(인원·시공량)이 원문과 같은지는 이 점검이 보지 않습니다.']
    return L


def analyze(estimate_inputs, text='', finds=None):
    """-> {'markdown': 보고서에 붙일 글, 'ai': AI 에 줄 글}. 단가산출서가 없으면 둘 다 ''. text 는 경남 공사인지 볼 글(프로젝트명과 서류의 글)이다."""
    import small_standard
    import estimate_check as ec
    L, notes, books, costs, words = [], [], [], [], [text]
    files = [p for p in estimate_inputs if (p.get('name') or p['path']).lower().endswith(('.xlsx', '.xlsm'))]
    for p in files:
        name = p.get('name') or os.path.basename(p['path'])
        try:
            blocks, refs, sheets, wide = [], {}, [], False
            for sheet, rows, cut in ec.iter_grid(p['path']):
                rows = list(rows)
                got = read_blocks(rows)
                if not got:
                    got = spread.read_blocks(rows, number)
                    wide = wide or bool(got)
                if got and cut:
                    notes.append(f'"{_cell(name)}"의 시트 "{_cell(sheet)}"는 줄이 많아 앞부분만 점검했습니다')
                blocks += got
                if got:
                    p.setdefault('used', {}).setdefault(sheet, '단가산출서 점검')                   # 어느 시트를 읽었는지 적어 둔다(read_scope)
                t = small_standard.read_totals(sheet, rows)
                costs += [t] if t else []
                words += [v for _, row in rows[:10] for v in row.values() if isinstance(v, str)]      # 표지·제목
                if not got:
                    sheets.append((sheet, rows))
            if not blocks:
                continue
            for sheet, rows in sheets:
                found = read_refs(sheet, rows, spread.REF) if wide else read_refs(sheet, rows)
                if wide and '단가산출' in squeeze(sheet):
                    found = spread.read_list(sheet, rows, number)
                for r in found:
                    refs.setdefault(r['no'], []).append(r)
            if len({b['no'] for b in blocks}) != len(blocks):              # 공구마다 번호가 새로 시작하면 내역서 줄과 짝지을 수 없다
                refs = {}
                notes.append(f'"{_cell(name)}"에 같은 산근 번호가 여러 번 나와, 내역서 단가·수량과는 견주지 않았습니다')
            books.append((name, blocks, refs))
        except Exception as e:
            print(f'[Unit Cost] {type(e).__name__}')
            notes.append(f'내역서 "{_cell(name)}"의 단가산출서를 점검하는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    for name, blocks, refs in books:                                        # 원가계산서가 다른 파일에 있을 수 있어 모두 읽은 뒤 쓴다
        try:
            found = []                                                      # 점검하다 고장 난 파일의 것은 버린다
            L += ([''] if L else []) + report(blocks, refs, f' ({_cell(name)})' if len(files) > 1 else '', costs, ' '.join(words), found)
            if finds is not None:
                finds += found
        except Exception as e:
            print(f'[Unit Cost] {type(e).__name__}')
            notes.append(f'내역서 "{_cell(name)}"의 단가산출서를 점검하는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    if not L and not notes:
        return {'markdown': '', 'ai': ''}
    L += ([''] if L and notes else []) + [f'- ⚠️ {n}' for n in notes]
    md = '\n'.join(L)
    return {'markdown': md, 'ai': md + '\n위 점검 결과만 사실로 쓰십시오. 표준품셈의 번호·품·시공량을 기억으로 쓰거나, 소규모 공사의 추가 금액을 새로 계산하지 마십시오. 산근끼리 조건이 다른 것은 다르다는 사실만 쓰고, 어느 쪽이 맞는지 단정하지 마십시오. 경남 기준이 "확인이 필요합니다"로 나왔으면 적용 대상이라고 단정하지 마십시오.'}
