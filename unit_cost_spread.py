"""식이 칸마다 흩어져 있는 단가산출서를 읽고 검산한다(프로그램 계산, AI 를 쓰지 않는다). unit_cost_check.py 가 부른다.

'산근 1 호표' 대신 '17.공종 이름(규격)[㎥]' 로 시작하고, 식의 숫자·기호가 한 칸에 하나씩 들어 있는 서식이다. 분수는 세 줄(분자 / ─ ─ ─ / 분모)로 그려져 있다.
줄을 글로 이어 붙여 '계산할 수 있는 식 = 바로 뒤의 숫자'만 견준다. 글자(변수)가 섞인 쪽은 계산하지 않는다.
"""
import re

PARTS = ('합계', '재료비', '노무비', '경비')
TITLE = re.compile(r'^(\d{1,4})\s*\.\s*(\S.*?)\s*\[\s*([^\[\]]{1,12})\s*\]$')
LISTED = re.compile(r'^\d{1,4}$')
REF = re.compile(r'단산\s*(\d+)\s*(?:호표)?\s*참조')
BAR = re.compile(r'^[─━―—-]+$')
_NUM = re.compile(r'\s*(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?)(?![\d,])')
_UNIT = re.compile(r'(?<=[\d.)])\s*(?:Ton|TON|ton|톤|km|Km|KM|hr|시간|sec|초|분|일|개월|개소|개|대|회|인|명|장|본|매|㎥|㎡|m3|m2|m|ℓ|L|kg|EA|ea|원|￦)(?:\s*/\s*(?:hr|시간|분|일|회|대|개|인|㎥|㎡|m3|m2|m|km|Km))?(?![A-Za-z가-힣\d])')
_PCT = re.compile(r'(\d+(?:\.\d*)?)\s*%')
_PART = re.compile(r'^(노\s*무\s*비|재\s*료\s*비|경\s*비)\s*:')
SUMS = ('소계', '계', '합계')


def squeeze(v):
    return re.sub(r'\s+', '', v) if isinstance(v, str) else ''


def header(row):
    """머리글의 금액 칸. '합계·노무비·재료비·경비'가 두 벌이면 오른쪽 것(왼쪽 것은 식이 적힌 칸과 겹친다)."""
    cols = {}
    for c in sorted(row):
        if squeeze(row[c]) in PARTS:
            cols[squeeze(row[c])] = c
    return cols if len(cols) == 4 else None


def _cells(row, lo, hi):
    return ' '.join(v.strip() if isinstance(v, str) else f'{v:.10g}' for c, v in sorted(row.items()) if lo <= c < hi)


def _fraction(up, bar, down, end):
    """세 줄로 그린 분수를 한 줄로. 줄표가 이어진 칸 범위의 위·아래 글을 묶는다."""
    out, run = [], []
    cells = sorted((c, v) for c, v in bar.items() if c < end)

    def close(stop):
        if run:
            a, b = _cells(up, run[0], stop), _cells(down, run[0], stop)
            out.append(f'(({a}) / ({b}))')
            run.clear()
    for c, v in cells:
        t = v.strip() if isinstance(v, str) else f'{v:.10g}'
        if BAR.match(t):
            run.append(c)
        else:
            close(c)
            out.append(t)
    close(end)
    return ' '.join(out)


def _bars(row, end):
    """분수의 가운데 줄인지. 등호가 없는 가로선은 장식이다."""
    return any(c < end and isinstance(v, str) and '=' in v for c, v in row.items()) and sum(1 for c, v in row.items() if c < end and isinstance(v, str) and BAR.match(v.strip())) >= 3


def read_blocks(rows, number):
    """-> [{'no','title','unit','row','spread': True,'price': {…},'lines': [(줄, 글, {'합계': 값, …})]}]"""
    blocks, cols, rows = [], None, list(rows)
    at = dict(rows)
    used = {rn + d for rn, row in rows if _bars(row, max(row, default=0) + 1) for d in (-1, 1)}
    for rn, row in rows:
        h = header(row)
        if h:
            cols = h
            continue
        if not cols:
            continue
        end = min(cols.values())
        money = {k: number(row.get(c)) for k, c in cols.items()}
        text = re.sub(r'\s+', ' ', _cells(row, 0, end)).strip()
        m = TITLE.match(text)
        if m and money['합계'] is not None:
            blocks.append({'no': int(m.group(1)), 'title': m.group(2), 'unit': m.group(3), 'row': rn, 'spread': True, 'price': money, 'lines': [], 'sums': []})
            continue
        if not blocks or rn in used and not _bars(row, end):
            continue
        if _bars(row, end):
            text = _fraction(at.get(rn - 1, {}), row, at.get(rn + 1, {}), end)
        label = re.match(r'^(소\s*계|합\s*계|계)\s*:', text)
        if label and money['합계'] is not None:
            n = _NUM.fullmatch(text[label.end():].rstrip())
            if n:                                                           # '소계 : 1,000.' 과 금액 칸
                blocks[-1]['sums'].append((rn, squeeze(label.group(1)), float(n.group(1).replace(',', '')), money['합계']))
            text = squeeze(label.group(1))
        blocks[-1]['lines'].append((rn, text, money))
    return blocks


def read_list(sheet, rows, number):
    """단가산출 목록표(번호·품명·금액) -> read_refs 와 같은 모양"""
    out, cols, no = [], None, None
    for rn, row in rows:
        h = header(row)
        if h:
            cols, no = h, next((c for c, v in row.items() if squeeze(v).lower().rstrip('.') in ('no', '번호', '호표')), None)
            continue
        if not cols or no is None:
            continue
        v = row.get(no)
        t = v.strip() if isinstance(v, str) else f'{v:g}' if isinstance(v, (int, float)) else ''
        if LISTED.match(t) and number(row.get(cols['합계'])) is not None:
            out.append({'no': int(t), 'name': '', 'qty': None, 'unit': None, 'price': {k: number(row.get(c)) for k, c in cols.items()}, 'where': f'{sheet.strip()} {rn}행', 'list': True})
    return out


def _plain(text):
    """단위·설명을 떼어 낸 식"""
    text = _PCT.sub(r'(\1/100)', text)
    text = _UNIT.sub(' ', text)
    return re.sub(r'(?<=\d)\.(?!\d)', '', text)


def formulas(text):
    """'이름 : 식 = 값'이 이어진 줄 -> [(식, 적힌 값, 적힌 소수 자릿수, 바로 앞 식에만 %가 있는지)]. 기호가 없는 쪽은 뺀다."""
    text = re.sub(r'\{[^}]*\}', ' ', text)
    seg, out = text.split('='), []
    for i, (left, right) in enumerate(zip(seg, seg[1:])):
        lost = i > 0 and '%' in seg[i - 1] and '%' not in left
        left = re.sub(r'^[가-힣][가-힣\s]*(?=\d)', '', left.split(':')[-1].strip())      # '보통인부 100,000 × 0.01' 의 이름
        if not re.search(r'[×÷+*/]|\d\s*-\s*[\d(]', _UNIT.sub(' ', left)):      # '5.5 km / hr' 의 / 는 식이 아니다
            continue
        m = _NUM.match(right)
        if not m:
            out.append((left, None, 0, lost))
            continue
        rest = _UNIT.sub(' ', right[:m.end()] + right[m.end():])[m.end():].strip() if right[m.end():].strip() else ''
        if re.match(r'^[×÷+*/^%-]', rest):                                  # 뒤도 식이면 값이 아니다
            out.append((left, None, 0, lost))
            continue
        shown = m.group(1)
        out.append((left, float(shown.replace(',', '')), len(shown.split('.')[1]) if '.' in shown else 0, lost))
    return out


def check_lines(block, value):
    """-> (맞는 식 수, [(줄, 식, 계산값, 적힌 값)], [], 풀지 못한 줄 수). 적힌 값의 마지막 자리에서 버림·반올림한 차이는 같은 것으로 본다."""
    ok, bad, unread, last = 0, [], 0, {}
    for rn, name, said, cell in block.get('sums', ()):
        if abs(said - cell) <= 1:
            ok += 1
        else:
            bad.append((rn, f'{name} : {said:,.10g} → 같은 줄의 합계 칸', said, cell))
    for rn, text, money in block['lines']:
        seen = blind = 0
        for left, shown, digits, lost in formulas(text):
            calc = value(_plain(left)) if shown is not None else None
            if calc is None:
                blind += bool(re.search(r'\d', left))
                continue
            seen += 1
            room = 10 ** -digits * 1.001 + abs(calc) * 1e-9
            if abs(calc - shown) <= room or lost and abs(calc / 100 - shown) <= room:      # '× 10 %' 를 숫자로 옮긴 식에서 % 를 빼고 적은 것
                ok += 1
            else:
                bad.append((rn, f'{left} = {shown:,.10g}', calc, shown))
        unread += bool(blind and not seen)                                  # 변수로 적은 식은 바로 뒤에 숫자로 옮긴 식이 있으면 그것으로 확인한 것이다
        m = _PART.match(text)
        if m and not any(money.values()):                                   # '노무비 : … = 1,000.5' 의 값이 아래 소계 줄의 노무비 칸에 그대로 있는지
            n = _NUM.fullmatch(text.split('=')[-1].split(':')[-1].rstrip() or '-')
            last[squeeze(m.group(1))] = (rn, float(n.group(1).replace(',', ''))) if n else None
        elif text in SUMS:
            for k, got in last.items():
                if got and money.get(k) is not None:
                    if abs(got[1] - money[k]) <= 1:
                        ok += 1
                    else:
                        bad.append((rn, f'{got[0]}줄의 {k} {got[1]:,.10g} → {text} 줄의 {k} 칸', got[1], money[k]))
            last = {}
    return ok, sorted(bad, key=lambda x: x[0]), [], unread


def _whole(v):
    got = {k: v.get(k) or 0 for k in PARTS}
    if v.get('합계') is None:
        got['합계'] = sum(got[k] for k in PARTS[1:])
    return got


def _gap(items, total):
    """항목 합과 적힌 값이 다른 비목"""
    out = {}
    for k in PARTS:
        s = sum(v[k] for v in items)
        if abs(s - total[k]) > 1.5 + 0.1 * len(items) + (3 if k == '합계' else 0):      # 비목마다 원 미만을 버린다
            out[k] = (s, total[k])
    return out


def check_total(block):
    """항목 합과 마지막 '계'가 다르면 {비목: (합, 적힌 값)}. 중간의 '계'가 어디까지 더한 것인지 모르면 보지 않는다(None)."""
    money = [(t, _whole(v)) for _, t, v in block['lines'] if any(x is not None for x in v.values())]
    if len(money) < 2 or money[-1][0] not in ('계', '합계'):
        return None
    items = []
    for t, v in money[:-1]:
        if t in ('계', '합계'):
            start = next((i for i in range(len(items) - 1, -1, -1) if not _gap(items[i:], v)), None)
            if start is None:
                return None
            del items[start:]
        items.append(v)
    return _gap(items, money[-1][1])


def final_price(block):
    """마지막 '계' 줄의 금액. 없으면 하나뿐인 금액 줄"""
    money = [(t, v) for _, t, v in block['lines'] if any(x is not None for x in v.values())]
    got = [v for t, v in money if t in ('계', '합계')]
    return got[-1] if got else _whole(money[0][1]) if len(money) == 1 else None
