"""단가산출서(산근)끼리 계산 조건을 견준다(프로그램 계산, AI 를 쓰지 않는다). unit_cost_check.py 가 부른다.

1. 같은 작업인데 다르게 적힌 조건(운반거리·작업효율·환산계수…). 어느 쪽이 맞는지는 판단하지 않는다.
2. 같은 장비·같은 직종인데 다르게 적힌 금액, 같은 단위중량인데 다른 토량변화율.
3. 한 산근 안에서 정한 조건과 식에 넣은 숫자, 제목·설명의 숫자와 식의 숫자가 다른 곳.
"""
import re
from collections import OrderedDict

PARTS = ('재료비', '노무비', '경비')
_N = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?'
_U = (r'(?:km|Km|KM|㎞|㎥|㎡|m³|m²|m3|m2|m|Ton|TON|ton|톤급|톤|tf|t|개소|개월|개|대|회|인|일|분|초|sec|min|hr|시간|본|매|장|명|척|cm|ℓ|L|kg|EA|ea)'
      r'(?:\s*/\s*(?:hr|시간|분|일|회|대|개소|개|본|인|㎥|㎡|m³|m²|m3|m2|m|km))?(?![A-Za-z가-힣\d])')
HEADING = re.compile(r'^(?:[가나다라마바사아자차카타파하]|\d{1,2})\s*[.)]\s*(?!\d)(.+)$')
ITEM = re.compile(r'(?:거리|속도|용량|효율|시간|계수|중량|변화율|방법|적출장|기준)$')                 # '4. 운반속도'는 작업이 아니라 조건의 이름이다
MACHINE = re.compile(r'^[가-힣A-Za-z+ ·]+(?:\([^()]*\)\s*)*\([^()]*\d[^()]*(?:\)|$)')
ASSIGN = re.compile(r'(?<![A-Za-z가-힣\d.])([A-Za-z]{1,3}\d{0,2})\s*(\{[^}]*\}|\([^()]*[가-힣][^()]*\))?\s*=(?!=)')
_VAR = re.compile(r'[A-Za-z]{1,3}\d{0,2}')
NOT_NAMES = {'hr', 'km', 'kg', 'mm', 'ton', 'ea', 'sec', 'min', 'day', 'm', 'm2', 'm3'}      # 't = 30분'의 t 와 달리 늘 단위로 쓰는 것
_TOKEN = re.compile(rf'{_N}|[A-Za-z]{{1,3}}\d{{0,2}}|[-+×÷*/^()%]')
_COST = re.compile(rf'^(노\s*무\s*비|재\s*료\s*비|경\s*비)\s*[:：]\s*({_N})\s*([×÷*/])\s*(.*)$')
_JOB = re.compile(rf'(?<![가-힣])((?:[가-힣]\s*){{1,12}}(?:공|인부|기술자|기능사|기술인|운전사|조종원|조종사)(?:\s*\([가-힣]+\))?)\s*[:：]?\s*(?:\d+(?:\.\d+)?\s*인\s*[×*]\s*({_N})|({_N})\s*(?:원\s*)?[×*])')
_LOAD = re.compile(rf'(?<![\d.])\(?\s*(\d{{1,2}})(?:\.0*)?\s*(?:Ton|ton|톤)?\s*/\s*([12]\.\d+)\s*\)?\s*[×*]\s*(1\.\d+)')
_MADE = re.compile(r'(?:노무비|재료비|경비|인건비|인력품|기계경비|품)\s*의\s*(\d+(?:\.\d+)?)\s*%')
GENERIC = re.compile(r'^(?:기계|기계경비|인력|인력편성|장비비|장비|인건비|배치인원|별도계상|설치비|(?:[^()]*(?:굴삭기|굴착기|롤러|로울러|덤프|트럭|크레인|기중기선|펌프차|브레이카|BH|백호)[^()]*(?=\()))(?:\(.*)?$')      # 이것만으로는 무슨 작업인지 모르는 제목
BUCKET = re.compile(r'굴삭기|굴착기|백호|BH|크[람램][쉘셀]')


def squeeze(v):
    return re.sub(r'\s+', '', v)


def num(s):
    return float(s.replace(',', ''))


def _digits(s):
    return len(s.split('.')[1]) if '.' in s else 0


def same(a, b):
    """적힌 두 수가 같은지. 자릿수가 적은 쪽까지 반올림·버림한 차이는 같은 것으로 본다."""
    return abs(num(a) - num(b)) <= (10 ** -min(_digits(a), _digits(b)) * 1.001 if '.' in a and '.' in b and _digits(a) != _digits(b) else 1e-9)


def _strip_unit(text):
    """숫자와 닫는 괄호 바로 뒤의 단위, 설명({…}, '나.항 참조')을 뗀다."""
    text = re.sub(r'\{[^}]*\}', ' ', text)
    return re.sub(rf'(?<=[\d.)])\s*{_U}', ' ', text)


def _tokens(text):
    """식이면 토막 목록, 글이 섞였으면 None"""
    text = _strip_unit(text).strip().rstrip(',')
    return _TOKEN.findall(text) if text and not _TOKEN.sub('', text).strip() else None


def _heading(text):
    """작업 제목 줄 -> (작업 이름, 장비). 장비가 괄호 속에 한 겹 더 들어 있으면('예인 ( 예선 (100kW) )') 작업 이름에는 넣지 않는다."""
    m = HEADING.match(text)
    if not m or '=' in text or ITEM.search(m.group(1).split(':')[0].strip()):
        return None
    t = m.group(1).split(' : ')[-1].strip()
    if re.match(r'^(?:합\s*계|소\s*계|재\s*료\s*비|노\s*무\s*비|경\s*비)', t):
        return '', None
    inner = re.search(r'\(\s*([^()]*\([^()]*\d[^()]*\))\s*\)?', t)
    if inner:
        return squeeze(t[:inner.start()]), squeeze(inner.group(1))
    name = re.sub(r'\([^()]*\)?', '', t)
    direct = MACHINE.match(t)
    return squeeze(t if direct else name), squeeze(t) if direct else None


def conditions(block):
    """-> {'set': [정한 조건], 'cost': [비목 줄], 'job': [노임], 'load': [(줄, 단위중량, 변화율)], 'odd': [(줄, 내용, 한쪽, 다른 쪽)]}"""
    out = {'set': [], 'cost': [], 'job': [], 'load': [], 'odd': []}
    work = squeeze(re.sub(r'\(.*', '', block['title']))
    step, machine = work, None
    env, seen, told, days, before = {}, set(), None, None, None              # env: 변수 -> 적힌 숫자
    title = re.search(r'(?<![~\d.])(\d+(?:\.\d+)?)\s*㎥급(?!\s*(?:이하|까지|이상|~))', block['title'])
    for rn, text, _ in block['lines']:
        head = _heading(text)
        if head:
            step, machine = head[0] or step, head[1]
            if GENERIC.match(step):
                step = f'{work} {step}'
        elif '=' not in text and MACHINE.match(text) and not re.search(r'[※*]|품셈|[:：]', text.split('[')[0]):
            machine = squeeze(re.sub(r'\[.*', '', text))
        m = re.search(r'월\s*(\d+(?:\.\d+)?)\s*일', text)
        days = m.group(1) if m else days
        m = re.search(r'[×*]\s*(\d+(?:\.\d*)?)\s*일\s*[×*]', text)
        if m and days and re.search(r'개월', text) and not same(days, m.group(1)):
            out['odd'].append((rn, '한 달 일수', f'설명에 월 {days}일', f'식에는 {m.group(1).rstrip(".")}일'))

        # 설명에 적힌 비율과 바로 다음 식의 비율(다른 서식은 unit_cost_check.check_lines 가 본다)
        said = _MADE.findall(text)
        m = re.search(r'×\s*(\d+(?:\.\d*)?)\s*%', text)
        if block.get('spread') and told and m and not said and not same(told, m.group(1)):
            out['odd'].append((rn, '비율', f'설명에 {told}%', f'식에는 {m.group(1).rstrip(".")}%'))
        if text.strip():
            told = said[0] if len(said) == 1 else None

        marks = [x for x in ASSIGN.finditer(text) if x.group(1).lower() not in NOT_NAMES and not re.search(r'[×÷*/+^(-]\s*$', text[:x.start()])]
        for i, a in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            _assign(out, env, rn, text, a, text[a.end():end], step, machine, title)
        if not marks:
            body = re.split(r'\s[:：]\s|[:：]', text, maxsplit=1)[-1]
            _chain(out, env, rn, body)

        m = _LOAD.search(_strip_unit(text))
        if m:
            out['load'].append((rn, m.group(2), m.group(3)))
        for m in _JOB.finditer(text):
            if num(m.group(2) or m.group(3)) >= 50000:
                out['job'].append((rn, squeeze(m.group(1)), m.group(2) or m.group(3)))
        m = _COST.match(text)
        if m:
            part = squeeze(m.group(1))
            if machine and num(m.group(2)) >= 100:
                out['cost'].append((rn, machine, part, m.group(2)))
            d = re.match(rf'({_N})\s*(?:=|$)', m.group(4))
            if m.group(3) in '÷/' and d and env and not any(same(d.group(1), v) for v in seen | set(env.values())):
                out['odd'].append((rn, f'{part}를 나눈 시공량', '앞에서 구한 값 가운데 없음', f'식에는 {d.group(1)}'))
        seen |= set(env.values())
    return out


def _assign(out, env, rn, text, a, rhs, step, machine, title):
    """'L = 0.3 km' 같은 줄. 숫자만으로 정한 것은 조건으로 적고, 식이면 넣은 숫자를 확인한다."""
    name = a.group(1)
    seg = [s.strip() for s in rhs.split('=')]
    _chain(out, env, rn, rhs, name)
    last = re.match(rf'({_N})(?!\d|,\d)\s*(%|{_U})?', seg[-1])
    first = _tokens(re.split(r'☞|\s,|\s:\s', seg[0])[0] if len(seg) == 1 else seg[0])
    if not last or len(seg) == 1 and re.match(r'\s*[×÷*/+^-]', _strip_unit(seg[0][:last.end(1)] + ' ' + seg[0][last.end():])[last.end(1):]):
        env.pop(name, None)                                                 # 값을 못 읽으면 앞의 값으로 견주지 않는다
        return
    env[name] = last.group(1)
    plain = bool(first) and not any(_VAR.fullmatch(t) for t in first) or len(seg) == 1
    if not plain:
        return
    label = re.sub(r'[{}()]', '', a.group(2) or '').strip()
    after = re.match(r'[^={]{0,25}\{([^}]*)\}', rhs)
    front = re.sub(r'^\s*\d{1,2}\s*\.\s*', '', text[:a.start()])
    front = front.split(':')[-2 if front.rstrip().endswith(':') else -1] if re.search(r'[가-힣]', front) and '=' not in front else ''
    label = label or (after.group(1) if after else '') or front
    unit = re.sub(r'(?i)km|㎞', 'km', squeeze(last.group(2) or ''))
    out['set'].append({'row': rn, 'step': step, 'name': name, 'unit': unit, 'value': last.group(1), 'label': re.sub(r'\s+', ' ', label).strip(' ,:'),
                       'plain': not first or len([t for t in first if re.match(r'\d', t)]) < 2})
    if re.match(r'(?i)q', name) and first and re.match(r'\d', first[0]):
        m = machine and BUCKET.search(machine) and re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s*㎥', machine)
        small = num(first[0]) < 10 and unit in ('', '㎥')
        if m and small and not same(m.group(1), first[0]) and abs(num(m.group(1)) - num(first[0])) > 1e-9 and not title:
            out['odd'].append((rn, '버킷 용량', f'장비 이름에 {m.group(1)}㎥', f'식에는 {name} = {first[0].rstrip(".")}'))
        if title and small and len(first) >= 3 and first[1] in '×*' and abs(num(title.group(1)) - num(first[0])) > 1e-9:
            out['odd'].append((rn, '규격', f'제목에 {title.group(1)}㎥급', f'식에는 {first[0].rstrip(".")}㎥'))


def _chain(out, env, rn, text, own=None):
    """'60 × q / Cm = 60 × 0.7 / 21 = …' 처럼 글자 식 뒤에 숫자 식이 있으면 글자마다 넣은 숫자를 앞에서 정한 값과 견준다."""
    seg = [_tokens(s) for s in text.split('=')]
    for left, right in zip(seg, seg[1:]):
        if not left or not right or len(left) != len(right) or len(left) < 3 or not any(_VAR.fullmatch(t) for t in left) or any(_VAR.fullmatch(t) for t in right):
            continue
        pairs = list(zip(left, right))
        if any((a in '+-×÷*/^()%' or b in '+-×÷*/^()%') and a != b for a, b in pairs):      # 모양이 다른 식
            continue
        for a, b in OrderedDict.fromkeys(pairs):
            if re.match(r'\d', a):
                if not same(a, b):
                    out['odd'].append((rn, '식에 넣은 숫자', f'글자 식에는 {a}', f'숫자 식에는 {b}'))
            elif _VAR.fullmatch(a) and a in env and a != own and not same(env[a], b):
                out['odd'].append((rn, f'{a} 값', f'앞에서 정한 값 {env[a]}', f'식에는 {b}'))


# ---------- 산근끼리 ----------
def _norm(v):
    return f'{num(v):.10g}'


def _split(seen):
    """{값: [(산근, 줄)]} -> 값이 둘 이상이면 (많이 쓴 순서의 목록, 하나만 다른지)"""
    if len(seen) < 2:
        return None
    order = sorted(seen.items(), key=lambda x: -len({n for n, _ in x[1]}))
    many = [len({n for n, _ in v}) for _, v in order]
    return order, many[0] >= 3 and sum(many[1:]) == 1                       # 셋 넘게 같은데 하나만 다르다


def compare(blocks):
    """-> {'steps': [(작업, 조건, 단위, 설명, 목록, 하나만 다른지)], 'costs': [...], 'loads': [...], 'odd': [(산근, 줄, …)], 'keys': 견준 조건 수, 'scattered': [산근마다 다 다른 조건], 'shared': 견준 금액 수}"""
    steps, costs, loads, odd = OrderedDict(), OrderedDict(), OrderedDict(), []
    for i, b in enumerate(blocks):
        got, times = conditions(b), {}
        odd += [(b, *x) for x in got['odd']]
        for c in got['set']:
            if c['plain'] or not re.match(r'(?i)q|cm', c['name']):          # 규격에서 나온 시공량은 조건이 아니라 계산 결과다
                key = (c['step'], c['name'], c['unit'])
                times[key] = times.get(key, 0) + 1                          # 한 작업에서 같은 글자를 두 번 정하면 첫째는 첫째끼리 견준다
                g = steps.setdefault((*key, times[key]), {'label': {}, 'seen': OrderedDict()})
                g['label'][c['label']] = g['label'].get(c['label'], 0) + 1
                g['seen'].setdefault(_norm(c['value']), []).append((i, c['row']))
        for rn, machine, part, v in got['cost']:
            costs.setdefault((machine, part), OrderedDict()).setdefault(_norm(v), []).append((i, rn))
        for rn, job, v in got['job']:
            costs.setdefault((job, '노임'), OrderedDict()).setdefault(_norm(v), []).append((i, rn))
        for rn, rt, lt in got['load']:
            loads.setdefault(_norm(rt), OrderedDict()).setdefault(_norm(lt), []).append((i, rn))
    out = {'shared': sum(len({n for v in s.values() for n, _ in v}) > 1 for s in costs.values()), 'steps': [], 'costs': [], 'loads': [], 'odd': odd, 'keys': 0, 'scattered': []}
    for (step, name, unit, _), g in steps.items():
        who = {n for v in g['seen'].values() for n, _ in v}
        out['keys'] += len(who) > 1
        got = _split(g['seen']) if len(who) > 1 else None
        if got and len(who) > 2 and len(got[0]) == len(who):
            out['scattered'].append(f'{step} {name}')
        elif got:
            top = max(g['label'], key=lambda x: (bool(x), g['label'][x]))
            label = top if sum(n for x, n in g['label'].items() if x) * 2 >= sum(g['label'].values()) else ''      # 몇 줄에만 적힌 설명은 대표로 쓰지 않는다
            out['steps'].append((step, name, unit, label, *got))
    for k, seen in costs.items():
        got = _split(seen)
        if got:
            out['costs'].append((*k, *got))
    for rt, seen in loads.items():
        got = _split(seen)
        if got:
            out['loads'].append((rt, *got))
    out['steps'].sort(key=lambda x: not x[5])
    return out


# ---------- 보고서 ----------
def report(blocks, name, cell, limit, tag='', finds=None):
    """-> 보고서 줄. 견줄 것이 없으면 []. name(산근)·cell(글)은 unit_cost_check 의 것을 쓴다."""
    r = compare(blocks)
    if not (r['keys'] or r['shared'] or r['odd']):
        return []
    kind = '단산' if blocks[0].get('spread') else '산근'

    def who(where):
        nos = list(OrderedDict.fromkeys(blocks[i]['no'] for i, _ in where))
        rows = f' ({where[0][1]}행)' if len(where) == 1 else ''
        return f"{kind} {', '.join(map(str, nos[:30]))}{f' 외 {len(nos) - 30}개' if len(nos) > 30 else ''}{rows}"

    def values(order, unit='', lone=False):
        return ' / '.join(f"{'🟡 ' if lone and i else ''}{float(v):,.10g}{' ' + unit if unit else ''}: {who(w)}" for i, (v, w) in enumerate(order))

    def more(rows):
        return rows[:limit] + ([f'- 이 밖에 {len(rows) - limit}개가 더 있습니다.'] if len(rows) > limit else [])
    lone = sum(x[5] for x in r['steps'])
    import findings
    findings.add(finds, '🧾', '단가산출서의 설명과 식의 숫자가 다름', len(r['odd']), name(r['odd'][0][0]) if r['odd'] else '')
    findings.add(finds, '🧾', '비슷한 단가끼리 조건이 다름', len(r['loads']) + len(r['costs']) + len(r['steps']) + len(r['scattered']))
    L = [f'**비슷한 단가끼리 조건 비교**{tag}', '',
         f"- 둘 이상의 산근에 나오는 같은 작업의 조건 {r['keys']}가지를 견주어 {len(r['steps']) + len(r['scattered'])}가지가 서로 다릅니다." + (f' 이 중 {lone}가지는 한 산근만 다릅니다(🟡).' if lone else ''),
         f"- 같은 장비·직종의 금액 {r['shared']}가지를 견주어 {len(r['costs'])}가지가 서로 다릅니다.",
         f"- 한 산근 안에서 설명·앞줄의 숫자와 식의 숫자가 다른 곳은 {len(r['odd'])}곳입니다."]
    if r['odd']:
        L += ['', '| 산근 | 줄 | 무엇 | 한쪽 | 다른 쪽 |', '|---|--:|---|---|---|'] + more([f'| {name(b)} | {rn} | {cell(what)} | {cell(x)} | 🟡 {cell(y)} |' for b, rn, what, x, y in r['odd']])
    if r['loads']:
        L += ['', '| 흙·돌의 단위중량 | 산근마다 쓴 토량변화율(L) |', '|--:|---|'] + more([f'| {float(rt):g} t/㎥ | 🟡 {values(order)} |' for rt, order, _ in r['loads']])
        L += ['', '단위중량이 같으면 보통 같은 재료입니다. 토량변화율이 다르면 덤프 한 대에 싣는 양이 달라집니다.']
    if r['costs']:
        L += ['', '| 장비·직종 | 비목 | 산근마다 적힌 금액(원) |', '|---|---|---|'] + more([f'| {cell(m, 40)} | {part} | {values(order, lone=one)} |' for m, part, order, one in r['costs']])
    if r['steps']:
        L += ['', '| 작업 | 조건 | 산근마다 적힌 값 |', '|---|---|---|'] + more([f"| {cell(step, 40)} | {n}{f' ({cell(label, 40)})' if label else ''} | {values(order, unit, one)} |" for step, n, unit, label, order, one in r['steps']])
    if r['scattered']:
        L += ['', f"- 산근마다 값이 모두 다른 조건(규격 차이일 수 있음): {cell(', '.join(r['scattered']), 600)}"]
    if r['steps'] or r['costs'] or r['loads']:
        L += ['', '값이 다르다고 틀린 것은 아닙니다. 장소·규격·흙의 종류가 달라서일 수 있으니, 다르게 적은 이유가 설계서에 있는지 확인하십시오. 모든 산근에 똑같이 잘못 적힌 조건은 이 비교로 찾지 못합니다.']
    return L
