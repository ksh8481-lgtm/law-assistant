"""AI 가 찾은 지적을 프로그램이 확인한다: 근거로 든 문장이 서류에 정말 있는지 찾고, 계산은 다시 한다.

AI 는 보고서 끝에 근거 목록(JSON)을 함께 낸다. 따로 부르지 않으므로 서류를 두 번 보내지 않는다.
확인한다는 것은 '원문에 그 글이 있다', '계산하면 그 값이다'까지다. 지적의 해석이 옳은지는 사람이 본다.
"""
import ast
import bisect
import json
import re
import unicodedata

MAX_ITEMS, MAX_QUOTES, MAX_CALCS = 60, 4, 4
MIN_QUOTE = 6                                           # 이보다 짧은 글은 어디에나 있어 근거가 되지 않는다
OK, TABLE, RESULT, MISSING, SHORT = '원문에 있음', '표에 있음', '프로그램 결과에 있음', '원문에서 찾지 못함', '근거가 너무 짧음'
SIMILAR = '비슷한 줄만 있음(글자가 다름)'                    # 확인된 것으로 치지 않고 위치만 알려 준다
PLAIN = {1.0, 2.0, 10.0, 100.0, 1000.0, 10000.0, 0.5, 0.01, 0.001}      # 단위 환산·백분율·평균에 쓰는 수는 원문에 없어도 된다

PROMPT = """
        [지적의 근거 - 프로그램이 원문과 대조하고 다시 계산함]
        - 🔴와 🟡 지적마다 제목 끝에 [근거 1], [근거 2]처럼 번호를 붙이십시오. 번호는 겹치지 않게 하십시오.
        - 보고서를 모두 쓴 뒤 맨 끝에 아래 모양의 JSON 을 ```json 과 ``` 사이에 한 번만 쓰십시오.
          [{"번호": 1, "지적": "40자 이내", "원문": ["서류에 적힌 문장이나 표의 한 줄을 글자 그대로"], "계산": [{"식": "12.5*8", "적힌값": "110", "설명": "면적"}]}]
        - "원문"은 서류나 프로그램 결과에서 글자를 바꾸지 말고 옮기십시오. 요약하거나 이어 붙이지 마십시오. 서로 어긋나는 두 곳이면 두 개를 따로 쓰십시오. 표는 한 줄의 칸을 순서대로 쓰십시오.
        - 서류에 없어서 지적하는 것(빠진 비목 등)이면 "원문"을 []로 두십시오.
        - 적힌 숫자가 계산과 다르다는 지적에만 "계산"을 쓰고, 아니면 []로 두십시오. "식"에는 원문에 있는 숫자와 + - * / ( ) 만 쓰고, "적힌값"은 원문에 적힌 결과입니다. 계산은 프로그램이 합니다. 계산해 보아 적힌 값이 맞으면 지적하지 마십시오.
"""


_COMMA = re.compile(r'(?<![\d.,A-Za-z])\d{1,3}(?:,\d{3})+(?![\d])')     # 1,250 만. 'm2,100' 은 2100 이 아니다


def _norm(s):
    """띄어쓰기·쉼표·칸 나눔·㎡ 같은 표기 차이를 없앤 글."""
    s = unicodedata.normalize('NFKC', str(s)).lower()
    s = _COMMA.sub(lambda m: m.group().replace(',', ''), s)
    s = re.sub(r'(?<![\d.])(\d+)\.0+(?!\d)', r'\1', s)
    return re.sub(r'(?<!\d)\.|\.(?!\d)|[^0-9a-z가-힣.%~+/-]', '', re.sub(r'(?<=\d)\s+(?=[\d-])|(?<=\d)\s*\|\s*(?=[\d-])', '~', s))


def _numbers(s):
    s = _COMMA.sub(lambda m: m.group().replace(',', ''), unicodedata.normalize('NFKC', str(s)))
    return re.findall(r'\d+(?:\.\d+)?', s)


def _in_order(wants, have):
    """근거의 수가 줄의 수에 같은 순서로 모두 있는가(0 하나를 3 으로 바꾼 것이 다른 칸의 3 과 맞지 않게)."""
    it = iter(have)
    return all(any(_near(w, [h]) for h in it) for w in wants)


def _near(want, have):
    """AI 가 본 표의 12.35 와 엑셀에 저장된 12.345678 을 같은 수로 본다."""
    n = len(want.split('.')[1]) if '.' in want else 0
    return any(abs(float(want) - float(h)) <= (0.5 * 10 ** -n if '.' in h else 0) + 1e-9 for h in have)


class Source:
    def __init__(self, name, text, result=False):
        self.name, self.text, self.result = name, text or '', result
        self.lines, self.norm, self.starts = [], '', []
        pos, parts, sheet = 0, [], ''
        for line in self.text.split('\n'):
            m = re.match(r'\[엑셀 시트: (.*)\]$', line.strip())
            sheet = m.group(1).strip() if m else sheet
            n = _norm(line)
            if n:
                self.lines.append((n, line, sheet))
                self.starts.append(pos)
                parts.append(n)
                pos += len(n)
        self.norm = ''.join(parts)

    def where(self, i):
        sheet = self.lines[i][2]
        return f'{self.name}' + (f' 시트 "{sheet}"' if sheet else f' (전체의 {round(100 * i / max(1, len(self.lines)))}% 지점)' if not self.result and len(self.lines) > 20 else '')

    def _at(self, p, at):
        """p 가 나오는 자리. '14' 가 '143000' 의 앞부분과 맞는 것처럼 수의 가운데에서 끊기면 아니다(줄이 바뀌는 곳은 괜찮다)."""
        while True:
            at = self.norm.find(p, at)
            if at < 0:
                return -1
            end, line = at + len(p), lambda i: i == len(self.norm) or self.starts[bisect.bisect_right(self.starts, i) - 1] == i
            left = at == 0 or line(at) or not (p[0].isdigit() and self.norm[at - 1] in '0123456789.')
            right = line(end) or not (p[-1].isdigit() and re.match(r'\d|\.\d', self.norm[end:end + 2]))
            inner = self.starts[bisect.bisect_right(self.starts, at):bisect.bisect_left(self.starts, end)]
            joined = any(self.norm[i - 1].isdigit() and self.norm[i].isdigit() for i in inner)      # 줄 끝 '1' 과 다음 줄 '234' 는 1234 가 아니다
            if left and right and not joined:
                return at
            at += 1

    def find(self, quote):
        """-> (상태, 위치) 또는 None"""
        hit = self._find(quote)
        if (hit is None or hit[0] == SIMILAR) and quote.count(',') >= 2:      # AI 가 표의 칸을 쉼표로 이어 쓴 것
            return self._find(re.sub(r'\s*,\s*', ' | ', quote)) or hit
        return hit

    def _find(self, quote):
        pieces = [p for p in (_norm(x) for x in re.split(r'\.{3,}|…|\n', quote)) if len(p) >= 2]
        at, first = 0, None
        for p in pieces:
            at = self._at(p, at)
            if at < 0:
                break
            first = at if first is None else first
            at += len(p)
        else:
            if first is not None:
                return (RESULT if self.result else OK), self.where(max(0, bisect.bisect_right(self.starts, first) - 1))
        nums, words = _numbers(quote), [w for w in (_norm(x) for x in re.findall(r'[가-힣A-Za-z]{2,}', quote)) if w]
        if nums and words:                                # 표의 한 줄: 숫자는 순서대로 모두, 낱말도 모두 같은 줄에 있어야 한다
            similar = None
            for i, (n, line, _sheet) in enumerate(self.lines):
                hit = sum(w in n for w in words)
                if hit >= 0.7 * len(words) and (hit == len(words) or similar is None) and _in_order(nums, _numbers(line)):
                    if hit == len(words):
                        return (RESULT if self.result else TABLE), self.where(i)
                    similar = SIMILAR, self.where(i)
            return similar
        return None


def calculate(text):
    """사칙연산만 계산한다 -> (값, [식에 쓴 수]). 다른 것이 섞이면 ValueError."""
    s = _COMMA.sub(lambda m: m.group().replace(',', ''), unicodedata.normalize('NFKC', str(text)))
    s = s.split('=')[0].replace('×', '*').replace('÷', '/').replace('−', '-').strip()
    if len(s) > 300 or not re.fullmatch(r'[\d.\s+\-*/()]+', s) or '**' in s or '//' in s:
        raise ValueError('식')
    used = []

    def go(n):
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = go(n.left), go(n.right)
            return a + b if isinstance(n.op, ast.Add) else a - b if isinstance(n.op, ast.Sub) else a * b if isinstance(n.op, ast.Mult) else a / b
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -go(n.operand) if isinstance(n.op, ast.USub) else go(n.operand)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            used.append(float(n.value))
            return float(n.value)
        raise ValueError('식')
    try:
        v = go(ast.parse(s, mode='eval').body)
    except (SyntaxError, ZeroDivisionError, RecursionError, OverflowError, MemoryError) as e:
        raise ValueError('식') from e
    if len(used) < 2 or abs(v) > 1e15:
        raise ValueError('식')
    return v, used


def check_calc(c, quotes):
    """-> {'text','value','stated','state': 'wrong'|'right'|'unknown','why'}. quotes 는 원문에서 확인한 글만."""
    text = str(c.get('식') or '')
    out = {'text': text[:120], 'value': None, 'stated': str(c.get('적힌값') or '')[:40], 'state': 'unknown', 'why': ''}
    told = _numbers(out['stated'])
    try:
        out['value'], used = calculate(text)
    except ValueError:
        out['why'] = '계산할 수 없는 식'
        return out
    have = [n for q in quotes for n in _numbers(q)]
    lost = [u for u in used if u not in PLAIN and not any(abs(u - float(h)) < 1e-9 for h in have)]
    known = any(abs(u - float(h)) < 1e-9 for u in used for h in have)
    if lost or not known or len(told) != 1 or not any(abs(float(told[0]) - float(h)) < 1e-9 for h in have):
        out['why'] = '식의 수가 근거로 든 원문에 없어 판정하지 않음'
        return out
    digits = len(told[0].split('.')[1]) if '.' in told[0] else 0
    stated = -float(told[0]) if re.match(r'\s*[-−△▲]', out['stated']) else float(told[0])
    gap, unit, ratio = abs(out['value'] - stated), 10 ** -digits, abs(out['value'] / stated) if stated else 0
    if gap <= unit / 2 + 1e-9:
        if '%' in unicodedata.normalize('NFKC', out['stated']) and '/' in text.replace('÷', '/') and 100.0 not in used:
            out['why'] = '백분율 단위를 확인해야 함'
        else:
            out['state'] = 'right'
    elif gap < unit + 1e-9:
        out['why'] = '버림·올림 차이일 수 있음'
    elif any(abs(ratio / 10 ** k - 1) < 0.001 for k in (-8, -6, -4, -3, -2, -1, 1, 2, 3, 4, 6, 8)):
        out['why'] = '자릿수만 다름. 단위(%, 천원 등) 차이인지 확인해야 함'
    else:
        out['state'] = 'wrong'
    return out


def split(ai_text):
    """AI 답 -> (근거 목록을 뗀 보고서, 근거 목록 또는 None)"""
    found = None
    for m in re.finditer(r'```(?:json)?\s*\n(\s*\[.*?\])\s*```', ai_text, re.S):
        if '"번호"' in m.group(1):
            found = m
    if not found:
        i = ai_text.rfind('```json')                       # 답이 길어 끝이 잘린 것
        return (ai_text[:i].rstrip(), None) if i >= 0 and '"번호"' in ai_text[i:] else (ai_text, None)
    report = (ai_text[:found.start()].rstrip() + '\n' + ai_text[found.end():].lstrip()).rstrip()
    try:
        items = json.loads(found.group(1), strict=False)
    except ValueError:
        return report, None
    return report, [x for x in items if isinstance(x, dict)][:MAX_ITEMS]


def check(items, sources):
    """-> [{'no','title','quotes': [(글, 상태, 위치)], 'calcs': [...], 'state': 'ok'|'part'|'missing'|'none'}]"""
    out, seen = [], set()
    lst = lambda v: v if isinstance(v, list) else [v] if v else []
    for x in items:
        m = re.search(r'\d+', str(x.get('번호', '')))
        no = int(m.group()[:4]) if m else None
        if no is None or no in seen:
            continue
        seen.add(no)
        quotes = []
        for q in [q for q in lst(x.get('원문')) if isinstance(q, str) and q.strip()][:MAX_QUOTES]:
            if len(_norm(q)) < MIN_QUOTE:
                quotes.append((q, SHORT, ''))
                continue
            hits = [h for s in sources for h in [s.find(q)] if h]
            hit = next((h for h in hits if h[0] != SIMILAR), hits[0] if hits else None)
            quotes.append((q, *hit) if hit else (q, MISSING, ''))
        good = [q for q, st, _ in quotes if st in (OK, TABLE, RESULT)]
        calcs = [check_calc(c, good) for c in lst(x.get('계산'))[:MAX_CALCS] if isinstance(c, dict)]
        state = 'none' if not quotes else 'ok' if len(good) == len(quotes) else 'part' if good else 'missing'
        out.append({'no': no, 'title': str(x.get('지적') or '')[:80], 'quotes': quotes, 'calcs': calcs, 'state': state})
    return out


def _bad(r):
    return r['state'] in ('missing', 'part') or any(c['state'] == 'right' for c in r['calcs'])


def mark(text, results):
    """보고서 글의 [근거 3] 을 확인 결과로 바꾼다."""
    by = {r['no']: r for r in results}

    def one(no):
        r = by.get(no)
        if r is None or r['state'] == 'none':
            return f'[근거 {no}: 원문 인용 없음]'
        if any(c['state'] == 'right' for c in r['calcs']):
            return f'[근거 {no}: ⚠️ 계산해 보니 적힌 값이 맞음]'
        if r['state'] != 'ok':
            return f'[근거 {no}: ⚠️ 원문에서 {"일부만 찾음" if r["state"] == "part" else "찾지 못함"}]'
        return f'[근거 {no}: ✅ 원문 확인' + (', 계산도 다름 확인' if any(c['state'] == 'wrong' for c in r['calcs']) else '') + ']'
    return re.sub(r'\[근거\s*((?:\d+\s*[,·]\s*(?:근거\s*)?)*\d+)\]', lambda m: ' '.join(one(int(n)) for n in re.findall(r'\d+', m.group(1))), text)


def _cell(s, n=110):
    s = re.sub(r'\s+', ' ', str(s)).replace('|', '/').replace('`', "'").replace('<', '〈').replace('>', '〉').strip()
    return s if len(s) <= n else s[:n] + '…'


def report(results, no_text=()):
    """-> 보고서에 붙일 글. no_text: 글을 뽑지 못해 대조할 수 없는 파일 이름."""
    if results is None:
        return '- ⚠️ AI가 지적의 근거 목록을 내지 않아 원문과 대조하지 못했습니다. 지적마다 원본을 확인하십시오.'
    if not results:
        return ''
    n = {k: sum(r['state'] == k for r in results) for k in ('ok', 'part', 'missing', 'none')}
    wrong, right = (sum(c['state'] == k for r in results for c in r['calcs']) for k in ('wrong', 'right'))
    L = [f'AI가 낸 지적 {len(results)}개의 근거 문장을 프로그램이 서류에서 찾아보고, 계산은 다시 했습니다. **원문에 있다는 것이 지적이 옳다는 뜻은 아닙니다.**', '',
         f'- 근거를 모두 찾음 {n["ok"]}개, 일부만 찾음 {n["part"]}개, 찾지 못함 {n["missing"]}개, 인용할 원문이 없는 지적(빠진 것 등) {n["none"]}개']
    unsure = sum(c['state'] == 'unknown' for r in results for c in r['calcs'])
    if wrong or right or unsure:
        L.append(f'- AI가 틀렸다고 한 계산식: 다시 계산해 실제로 다른 것 {wrong}건, 적힌 값이 맞는 것 {right}건(지적할 것이 아님), 판정하지 못한 것 {unsure}건')
    if no_text and n['missing'] + n['part']:
        L.append('- 글을 뽑을 수 없는 파일(그림·스캔)이 있어 거기서 읽은 근거는 찾지 못합니다: ' + _cell(', '.join(no_text[:6])))
    L += ['', '| 번호 | 지적 | 근거로 든 원문 | 확인 |', '|--:|---|---|---|']
    for r in sorted(results, key=lambda r: (not _bad(r), r['no'])):
        q = ' / '.join(f'"{_cell(t)}"' + (f' - {_cell(w, 60)}' if w else '') for t, _, w in r['quotes']) or '(인용 없음)'
        st = ', '.join(dict.fromkeys(('✅ ' if s in (OK, TABLE, RESULT) else '⚠️ ') + s for _, s, _ in r['quotes'])) or '원문 대조 대상 아님'
        for c in r['calcs']:
            st += f'; {_cell(c["text"], 60)} = ' + (f'{c["value"]:,.4f}'.rstrip('0').rstrip('.') if c['value'] is not None else '?')
            st += {'wrong': f' (적힌 값 {_cell(c["stated"])}) 🟡 다름', 'right': f' (적힌 값 {_cell(c["stated"])}) ⚠️ 적힌 값이 맞음', 'unknown': f' - 확인 못 함: {c["why"]}'}[c['state']]
        L.append(f'| {r["no"]} | {_cell(r["title"])} | {q} | {st} |')
    return '\n'.join(L)
