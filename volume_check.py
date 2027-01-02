"""흙·돌의 부피 환산을 두 번 한 곳 찾기.

흙은 파내면 부피가 늘고(L) 다지면 준다(C). 환산은 수량이나 단가 한쪽에서만 해야 한다.
산출서의 수량에 이미 늘어난 부피(× L, × L/C)를 곱했는데 그 항목의 단가산출서도 환산계수 f = 1/L, C/L 을 쓰면 두 번 환산한 것일 수 있다.
계수 값은 서류에 적힌 것만 쓰고 어느 쪽을 고칠지는 정하지 않는다.
"""
import os
import re

import estimate_check as ec
import unit_cost_check as uc
from unit_cost_spread import read_blocks as read_spread

MAX_LIST = 20
N1, N2 = r'(1\.[0-9]+)', r'(0\.[89]\d*|1(?:\.0*)?)(?![\d.]*\d)'
KEY = re.compile(r'L\s*/\s*C|C\s*/\s*L|환산|변화율|다짐\s*계수|흐트러진|L\s*값|토량\s*계수')
PAIR = re.compile(rf'(?<![\d.]){N1}\s*[/÷]\s*{N2}')                       # 1.25/0.875, 1.25/1
TIMES = re.compile(rf'[×xX*]\s*{N1}(?![\d.])')                             # × 1.25 (L값)
FACTOR = re.compile(r'(?<![A-Za-z가-힣\d])[fF][a-zA-Z]?\s*(?:\([^)=]*\))?\s*[=:]\s*(1(?:\.0*)?|0\.[89]\d*)\s*[/÷]\s*(1\.\d+)')      # f = 1/1.25, f = 0.875 / 1.25
ONE_OFF = re.compile(r'일위(?:대가)?\s*(\d+)\s*(?:호표)?|제\s*(\d+)\s*호표')
TITLE = re.compile(r'^\s*(?:일위대가\s*)?제\s*(\d+)\s*호표')
UNIT_COST = re.compile(r'단산\s*(\d+)|산근\s*(\d+)\s*호표')
BULK = re.compile(r'^(?!.*(?:깨기|헐기|폐)).*(?:콘크리트|레미콘|철근|거푸집|아스콘|몰탈|모르타르)', re.S)      # 부피 환산이 아니라 할증·비중을 곱하는 것(깨면 부피가 느니 깨기는 본다)


def _text(row):
    return ' '.join(re.sub(r'\.0$', '', str(v)) if isinstance(v, float) else str(v) for _, v in sorted(row.items()) if v is not None)


def _numbers(row):
    out = []
    for v in row.values():
        n = ec.to_number(v)
        out += [n] if n is not None else [float(x.replace(',', '')) for x in re.findall(r'(?<![\d.])\d[\d,]*(?:\.\d+)?', str(v or '')) if x.replace(',', '')]
    return out


def _words(text):
    t = re.sub(r'[^가-힣]', ' ', re.sub(r'(?<=[가-힣])\s(?=[가-힣](?:\s|$))', '', str(text or '')))
    return {w[i:i + 2] for w in t.split() for i in range(len(w) - 1)} - {'해상', '육상', '수중', '수상', '적용', '운반', '현장', '환산', '계수', '다짐', '수량', '제외', '토량', '합계', '소계'}


def converted(text):
    """수량식에 늘어난 부피로 바꾸는 계수를 곱했는가 -> (적힌 식, L, 나눈 값) 또는 None."""
    key = KEY.search(text)
    for m in PAIR.finditer(text):
        a, b = float(m.group(1)), float(m.group(2))
        if 1.05 <= a <= 1.95 and (b < 1 or key):
            if b < 1 and not key and not re.search(r'[×xX*]\s*\(?\s*$', text[:m.start()]):
                continue
            return m.group(0), a, b
    if key and not re.search(r'할증', text):
        m = TIMES.search(text)
        if m and 1.05 <= float(m.group(1)) <= 1.95:
            return m.group(0).strip(), float(m.group(1)), 1.0
    return None


def quantity_rows(sheet, rows):
    """환산계수를 곱한 산출서 줄 -> [{'where', 'formula', 'L', 'numbers', 'words', 'name'}]. 이름이 없는 줄은 바로 위 세 줄에서 이름을 찾는다."""
    out, before = [], []
    for n, row in rows:
        text = _text(row)
        got = converted(text)
        if got:
            own = [str(v) for _, v in sorted(row.items()) if isinstance(v, str) and len(re.sub(r'[^가-힣]', '', v)) >= 2 and not KEY.search(v)]
            names = own[:2] or next(([x] for x in reversed(before) if x), [])
            if names and not BULK.search(re.sub(r'\s', '', ' '.join(names))):
                out.append({'where': f'{sheet} {n}행', 'formula': got[0], 'L': got[1], 'C': got[2], 'numbers': _numbers(row), 'name': ' '.join(names), 'words': _words(' '.join(names))})
        label = next((str(v) for _, v in sorted(row.items()) if isinstance(v, str) and len(re.sub(r'[^가-힣]', '', v)) >= 2), '')
        before = (before + [label])[-3:]
    return out


def factors(block):
    """단가산출서 안의 환산계수 -> [(적힌 식, 값, 줄)] (같은 값은 한 번만)."""
    out = {}
    for r, t, _ in block['lines']:
        for m in FACTOR.finditer(t):
            a, b = float(m.group(1)), float(m.group(2))
            if 1.05 <= b <= 1.95:
                out.setdefault(round(a / b, 3), (m.group(0).strip(), a / b, r))
    return list(out.values())


def twice_inside(block):
    """한 단가 안에서 f 를 이미 곱한 값에 또 f 를 곱한 식 -> [(정한 줄, 이름, 다시 쓴 줄)]"""
    had, out = {}, []
    for r, t, _ in block['lines']:
        for m in re.finditer(r'(?<![A-Za-z\d])([A-Za-z]\d?)\s*=\s*([^=]+)', t):
            name, body = m.group(1), m.group(2)
            if t[m.end():m.end() + 1] == '=':              # 'q = 0.4, f = 1/1.24': 다음에 정할 이름은 이 식의 일부가 아니다('q × k × f = ' 의 f 는 식의 일부다)
                body = re.sub(r'(?<![×xX*/÷(+\-\s])\s*[A-Za-z]{1,2}\d?\s*(?:\([^)]*\))?\s*$|(?<=[\d)])\s+[A-Za-z]{1,2}\d?\s*$|(?<=[㎥㎡초분회])\s+[A-Za-z]{1,2}\d?\s*$', '', body)
            used = set(re.findall(r'(?<![A-Za-z\d.])([A-Za-z]{1,2}\d?)(?![A-Za-z\d])', body))
            if 'f' in used:
                out += [(had[x], x, r) for x in sorted(used - {'f', name}) if x in had]
            if name in ('q', 'q1', 'q2', 'q3', 'q4', 'q5') or name == 'Q':
                if 'f' in used and name != 'Q':
                    had[name] = r
                elif used:
                    had.pop(name, None)
    return out


class Book:
    """내역서 한 파일: 내역서 줄, 일위대가가 쓰는 단가, 단가산출서."""
    def __init__(self, path):
        self.rows, self.sub, self.blocks = [], {}, {}
        repeated = False
        for sheet, rows, _cut in ec.iter_grid(path):
            rows = list(rows)
            blocks = uc.read_blocks(rows) or read_spread(rows, uc.number)
            if blocks:
                for b in blocks:
                    repeated = repeated or b['no'] in self.blocks
                    self.blocks[b['no']] = b
                continue
            if re.search(r'일위\s*대가', sheet) and not re.search(r'목록|총괄', sheet):
                cur = None
                for n, row in rows:
                    first = next((v for _, v in sorted(row.items()) if v not in (None, '')), '')
                    t = TITLE.match(first) if isinstance(first, str) else None      # 줄 끝의 '제 6호표'는 다른 일위대가를 가리키는 말이다
                    if t:
                        cur = int(t.group(1))
                        repeated = repeated or cur in self.sub
                        self.sub[cur] = []
                    elif cur is not None:
                        cost = self._refs(row)
                        self.sub[cur] += [('산근', no, self._share(row)) for no in cost] or [('일위', int(a or b), self._share(row)) for a, b in ONE_OFF.findall(_text(row))]
            elif not ec._is_unit_cost_sheet(sheet) and '총괄' not in sheet and '목록' not in sheet:
                raw = dict(rows)
                for t in ec.find_tables(rows):
                    for r in ec.parse_table(rows, t):
                        if r['is_total'] or not r['name'] or not r['qty'] or ec.norm_text(r['unit']) != 'm3':
                            continue
                        row = raw.get(r['row'], {})
                        refs = [(no, 1.0) for no in self._refs(row)]
                        text = _text(row)
                        one = [] if refs else [int(a or b) for a, b in ONE_OFF.findall(text)]
                        self.rows.append({'name': r['name'], 'spec': r['spec'], 'qty': r['qty'], 'where': f'{sheet} {r["row"]}행', 'refs': refs, 'one': one, 'amount': r['amount'].get('합계')})
        if repeated:                                       # 공구마다 번호가 새로 시작하면 어느 단가인지 알 수 없다
            self.rows = []
        self.repeated = repeated

    @staticmethod
    def _refs(row):
        return [int(a or b) for v in row.values() if isinstance(v, str) for a, b in UNIT_COST.findall(v)]

    @staticmethod
    def _share(row):
        """일위대가 1단위에 들어가는 그 단가의 수량(수량 칸을 모르면 1)."""
        vals = [ec.to_number(v) for k, v in sorted(row.items())]
        return next((v for v in vals if v is not None and 0 < v <= 10), 1.0)

    def unit_costs(self, r):
        """내역서 한 줄이 쓰는 단가산출서 -> [(산근, 1단위에 들어가는 수량)]"""
        def follow(no, share, depth=0):
            for kind, to, part in self.sub.get(no, []):
                if kind == '산근':
                    yield to, share * part
                elif depth < 3:                            # 일위대가가 다른 일위대가를 쓴다
                    yield from follow(to, share * part, depth + 1)
        refs = r['refs'] or [x for no in r['one'] for x in follow(no, 1.0)]
        seen = {}
        for no, share in refs:
            if no in self.blocks:
                seen[no] = seen.get(no, 0) + share
        return [(self.blocks[no], s) for no, s in seen.items()]


def _same_qty(q, numbers):
    half = 0.5 * 10 ** -len(f'{q:.6f}'.rstrip('0').split('.')[1])
    return abs(q) >= 3 and any(ec._qty_equal(q, x) or abs(q - x) <= half + 1e-9 for x in numbers)


def find_double(books, quantities):
    """-> [{'row': 내역서 줄, 'q': 산출서 줄, 'costs': [(산근, 식, f, 최대 영향 금액)]}]"""
    out, used = [], set()
    for book in books:
        for r in book.rows:
            words = _words(r['name'])                       # 규격('토사')만 같은 것은 같은 항목이 아니다
            hit = next((q for q in quantities if _same_qty(r['qty'], q['numbers']) and words & q['words']), None)
            if not hit or (r['where'], hit['where']) in used:
                continue
            hit['linked'] = True
            more = r['qty'] * hit['L'] / hit['C']
            if any(abs(x - more) <= max(0.5, 0.002 * more) for x in hit['numbers']):      # 같은 줄에 늘린 값이 따로 있다: 내역서는 늘리기 전 수량을 쓴 것이다
                continue
            costs = []
            for b, share in book.unit_costs(r):
                f = factors(b)
                if f:
                    low = min(f, key=lambda x: x[1])
                    price = (uc.final_price(b) or {}).get('합계')
                    costs.append((b, low[0], low[1], -r['qty'] * share * price * (1 - low[1]) if price else None, share))
            if costs:
                used.add((r['where'], hit['where']))
                out.append({'row': r, 'q': hit, 'costs': costs})
    return out


def analyze(estimate_inputs, quantity_inputs, changes=None, finds=None):
    """-> 보고서에 붙일 글('' 이면 볼 것이 없음)."""
    ok = lambda p: (p.get('name') or p['path']).lower().endswith(('.xlsx', '.xlsm'))
    books, quantities, notes = [], [], []
    for p in filter(ok, estimate_inputs):
        try:
            books.append(Book(p['path']))
        except Exception as e:
            notes.append(f'내역서 "{ec._md_cell(p.get("name") or os.path.basename(p["path"]))}"를 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    books = [b for b in books if b.blocks]
    if not books:
        return ''
    for p in filter(ok, quantity_inputs):
        try:
            for sheet, rows, _cut in ec.iter_grid(p['path']):
                quantities += quantity_rows(sheet, rows)
        except Exception as e:
            notes.append(f'산출서 "{ec._md_cell(p.get("name") or os.path.basename(p["path"]))}"를 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    double = find_double(books, quantities)
    money = money_changes(double)
    import findings
    priced = {m['where'] for m in money}
    for x in double:
        if x['row']['where'] not in priced:
            findings.add(finds, '🧾', '부피 환산을 두 번 함', text=x['row']['name'], where=x['row']['where'])      # 금액을 구한 것은 cost_sheet 가 적는다
    for b, (_a, _x, r) in ((b, x) for book in books for b in book.blocks.values() for x in twice_inside(b)):
        findings.add(finds, '🧾', '한 단가 안에서 부피 환산을 두 번 함', text=uc._name(b), where=f'{r}행')
    if changes is not None:                                  # 원가계산서 다시 계산(cost_sheet)에 넘길 비목별 차이
        text = report(books, quantities, notes)
        changes += money
        return text
    return report(books, quantities, notes)


def money_changes(found):
    out = []
    for x in found:
        r, change = x['row'], dict.fromkeys(('재료비', '노무비', '경비'), 0.0)
        for b, _text_, f, _money, share in x['costs']:
            for k in change:
                change[k] -= r['qty'] * share * ((uc.final_price(b) or {}).get(k) or 0.0) * (1 - f)
        if any(change.values()):
            out.append({'label': f'부피 환산: {r["name"]} {ec.fmt(r["qty"])}㎥ 단가의 f 를 1로', 'where': r['where'], 'change': change})
    return out


def report(books, quantities, notes=()):
    found = find_double(books, quantities)
    inside = [(b, x) for book in books for b in book.blocks.values() for x in twice_inside(b)]
    if not found and not inside and not quantities and not notes:
        return ''
    L = ['**부피 환산을 두 번 한 곳 찾기**', '', f'- 산출서에서 부피가 늘어나는 비율을 곱한 줄 {len(quantities)}개를 찾아, 그 항목의 단가산출서가 또 환산하는지 보았습니다: 🟡 {len(found)}개 항목.']
    lost = [q for q in quantities if not q.get('linked')]
    if lost:
        L.append(f'- 그중 {len(lost)}개는 이름과 수량이 같은 내역서 항목(㎥)을 찾지 못해 단가와 견주지 못했습니다: ' + ec._md_cell('; '.join(f'{q["name"][:20]} {q["formula"]} ({q["where"]})' for q in lost[:6])) + (f' 외 {len(lost) - 6}개' if len(lost) > 6 else ''))
    if any(b.repeated for b in books):
        L.append('- ⚠️ 같은 번호의 단가가 여러 번 나오는 내역서는 어느 단가인지 알 수 없어 이 점검에서 뺐습니다.')
    L += [f'- ⚠️ {n}' for n in notes]
    if found:
        L += ['', '| 내역서 항목 | 산출서에서 곱한 비율 | 단가산출서의 환산계수 | 줄어들 수 있는 금액(직접비, 재료값 제외) |', '|---|---|---|--:|']
        for x in found[:MAX_LIST]:
            r, q = x['row'], x['q']
            nm = r['name'] + (f' ({r["spec"]})' if r['spec'] else '')
            money = [m for *_, m, _s in x['costs'] if m is not None]
            cost = ' / '.join(f'{uc._name(b)}: {ec._md_cell(f)} = {v:.3g}' for b, f, v, _m, _s in x['costs'])
            L.append(f'| {ec._md_cell(nm)} {ec.fmt(r["qty"])}㎥ ({ec._md_cell(r["where"])}) | 🟡 {ec._md_cell(q["formula"])} ({ec._md_cell(q["where"])}) | 🟡 {cost} | {f"{sum(money):+,.0f}원" if money else "-"} |')
        if len(found) > MAX_LIST:
            L.append(f'\n(앞의 {MAX_LIST}개만 표시, {len(found) - MAX_LIST}개 더 있음)')
        L += ['', '수량을 늘어난 부피로 적었으면 단가의 f 는 1 이어야 하고, 단가에서 f 로 환산하면 수량은 늘리기 전 값이어야 합니다. 어느 쪽을 고칠지는 설계자에게 확인하십시오. 금액은 f 를 1 로 바꿨을 때 줄어들 수 있는 가장 큰 값이고, 재료값에도 늘어난 수량을 썼다면 더 커질 수 있습니다.']
    if inside:
        L += ['', '한 단가 안에서 환산계수 f 를 이미 곱한 값에 f 를 또 곱한 식:', '', '| 단가 | 먼저 곱한 줄 | 또 곱한 줄 |', '|---|--:|--:|']
        L += [f'| {uc._name(b)} | {a} ({x}) | 🟡 {r} |' for b, (a, x, r) in inside[:MAX_LIST]]
        if len(inside) > MAX_LIST:
            L.append(f'\n(앞의 {MAX_LIST}개만 표시, {len(inside) - MAX_LIST}개 더 있음)')
    return '\n'.join(L)
