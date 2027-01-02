"""내역서와 물량산출서에서 짝을 찾지 못하고 남은 항목을 한 번 더 맞춰 본다(모두 '추정').

이름을 다르게 적은 것, 여러 줄의 합이 같은 것, 단위만 다른 것, 상·하위 표에 되풀이된 것을 풀어 내고,
이름은 같은데 수량이 다른 것과 정말 한쪽에만 있는 것을 금액이 큰 순서로 남긴다. 어느 쪽이 맞는지는 정하지 않는다.
"""
import re
from difflib import SequenceMatcher

import estimate_check as ec

MAX_PAIRS = 250000
# 단위 -> (종류, 곱할 수). 0.33 a 와 33.2 ㎡ 는 같은 넓이다
UNITS = dict({u: (g, 1.0) for u, g in ec.UNIT_GROUPS.items()}, a=('m2', 100.0), kg=('ton', 0.001), g=('ton', 1e-6), km=('m', 1000.0), ml=('l', 0.001), l=('l', 1.0),
             **{'ℓ': ('l', 1.0)}, **{u: ('개수', 1.0) for u in ('기', '동', 'span', '스판', 'set', '세트')}, 회=('회', 1.0), 개월=('개월', 1.0), 월=('개월', 1.0), 일=('일', 1.0), hr=('시간', 1.0), 시간=('시간', 1.0),
             공m3=('m3', 1.0), m3공=('m3', 1.0))                # 동바리의 공/㎥ 는 산출서에서 ㎥ 로 적는다
SAME = ec.SAME_WORDS + (('매쉬', '메시'), ('메쉬', '메시'), ('블럭', '블록'), ('용접철망', '와이어메시'), ('스페이서', '간격재'), ('이형철근', '철근'), ('스트레이트', '스레트'), ('스치로폴', '스티로폼'), ('스치로폼', '스티로폼'), ('사무소', '사무실'),
                        ('주입액', '주입재'), ('지보공', '동바리'), ('집수구', '배수구'), ('배수시설', '배수구'), ('몰탈', '모르타르'), ('아스콘', 'asp'), ('아스팔트', 'asp'), ('notch', '노치'), ('케미칼앵커', '케미칼'), ('구멍뚫기', '천공'), ('쇄석골재', '잡석'), ('경계블록', '경계석'))
# 일의 종류. 양쪽에 다르게 적혀 있으면 이름이 같아도 다른 항목이다
ACTS = (('폐기', r'폐'), ('예비', r'예비'), ('이설', r'이설'), ('관리', r'유지관리|관리비'), ('점검', r'점검'), ('보수', r'보수'), ('하차', r'하차'), ('운반', r'운반'), ('처리', r'처리'), ('보유', r'보유|재사용|유용'),
        ('제거', r'제거|철거|해체|깨기|헐기'), ('고르기', r'고르기|면정리'), ('절단', r'절단'), ('깎기', r'깎기|깍기|절토'), ('터파기', r'터파기'), ('채움', r'채움|채우기|메우기'), ('쌓기', r'쌓기|성토'),
        ('제작', r'제작|신규'), ('설치', r'설치|부설|포설|거치|타설|접합|조립'))
LOOSE = frozenset(('설치', '제작'))                    # 산출서에는 적지 않는 일이 많은 말
FIXED = frozenset(('폐기', '예비', '이설', '관리', '점검', '보수', '하차', '보유'))      # 한쪽에만 적혀 있으면 수량이 같아도 다른 항목이다
FILL = re.compile(r'관급|사급|별도|설치포함|상차포함|상차제외|도착도|현장|기계식|인력|소형장비|대형장비|대형브레이커|장비|기계|소운반|해상|육상|수중|수상|공사용|신규|예비용품|예비품|예비|법적|보유|유용|재사용|구입|제작|재설치|설치|부설|포설|거치|접합|가공|조립|및|기타|비$')
STATUS = (('예비', r'예비'), ('새로 만듦', r'신규|신설|제작'), ('이미 있는 것을 씀', r'보유|재사용|유용'), ('이설', r'이설'), ('철거', r'철거|제거'))
RARE = re.compile(r'하차비|운반비|운반|소운반|가설|컨테이너|계측|보고서|손료|관리비|협력금|부담금|보험|지도비|시험|물푸기|중기|측량|안내|현장사무|사무실|창고|숙소|살수|세륜|신호수|재료비|잡비|정화조')
TOTAL_SPEC = re.compile(r'^(?:소|합|총|누)?계$|^함계$')


def _unit(u):
    return UNITS.get(ec.norm_text(u))


def _core(text):
    """이름에서 일의 종류와 어디에나 붙는 말을 뺀 물건 이름."""
    t = re.sub(r'(?<=[가-힣])\s+(?=[가-힣]\b)|(?<=\b[가-힣])\s+(?=[가-힣])', '', ec.strip_numbering(text))      # '이 형 철 근'
    t = re.sub(r'\s+', '', t).lower().replace('t.t.p', 'ttp')
    for a, b in SAME:
        t = t.replace(a, b)
    out = []
    for part in (re.sub(r'[(\[{].*?[)\]}]|[(\[{].*$', '', t), t):                 # 괄호 밖 이름을 먼저, 비면 괄호 안까지
        out = re.sub(r'[^가-힣a-z]', '', FILL.sub('', part))
        if len(out) >= 2:
            return out
    return out


def _acts(text):
    t = re.sub(r'\s+', '', text)
    return frozenset(k for k, rx in ACTS if re.search(rx, t))


def _sizes(text):
    t = re.sub(r'(\d+(?:\.\d+)?)\s*kn', lambda m: ec.fmt(float(m.group(1)) / 10), str(text or ''), flags=re.I)
    return set(ec._numbers(t)) - {0.0, 1.0}


def _marks(it, name, spec):
    """다르면 다른 항목인 말. 물속·물 위는 이름에서 먼저 찾고, '수상→수중' 은 옮기는 방향이라 보지 않는다."""
    place = set(re.findall(r'수중|수상', re.sub(r'[수해육][중상]+\s*→\s*\S+', '', name))) or (set() if '→' in spec else set(re.findall(r'수중|수상', spec)))
    rest = ec._conflict_marks(it)[1:]
    rest[0] = {x for m in rest[0] for x in {'리핑암': ('풍화암',), '발파암': ('연암', '경암')}.get(m, (m,))}      # 리핑으로 깎는 암, 발파로 깎는 암
    kind = set(re.findall(r'무근|철근', re.sub(r'\s', '', name + spec))) if re.search(r'콘크리트|레미콘', re.sub(r'\s', '', name + spec)) else set()
    return [place, kind if len(kind) == 1 else set()] + rest


class _Line:
    def __init__(self, it):
        self.it, self.qty = it, it['qty']
        self.total = bool(TOTAL_SPEC.match(re.sub(r'\s', '', str(it['spec'] or ''))))      # '소계' 줄은 짝이 있으면 쓰고, 없으면 마지막에 뺀다. 우연히 맞기 쉬워 두 줄의 합에는 쓰지 않는다
        u = _unit(it['unit'])
        self.kind, self.q = (u[0], it['qty'] * u[1]) if u else (None, it['qty'])
        name, spec = ec.strip_numbering(it['name']), str(it['spec'] or '')
        self.core, self.acts = _core(name), _acts(name + spec)
        self.pieces = {self.core[i:i + 2] for i in range(len(self.core) - 1)}
        self.spec = re.sub(r'[^가-힣a-z]', '', re.sub(r'\s+', '', spec).lower())
        self.marks, self.sizes = _marks(it, name, spec), _sizes(spec) | _sizes(name)
        self.key = (self.core, self.kind, self.acts, tuple(tuple(sorted(m)) for m in self.marks), frozenset(self.sizes), self.spec)


def _score(a, b):
    """두 항목의 이름이 얼마나 같은가(0 이면 다른 항목)."""
    x, y = a.core, b.core
    if len(x) < 2 or len(y) < 2 or any(p and q and not p & q for p, q in zip(a.marks, b.marks)):
        return 0.0
    if not a.pieces & b.pieces:                              # 두 글자도 겹치지 않으면 볼 것이 없다(빠르게 거른다)
        return 0.0
    short, long_ = sorted((x, y), key=len)
    m = SequenceMatcher(None, x, y, autojunk=False).find_longest_match(0, len(x), 0, len(y))
    size = m.size
    if len(short) >= 4 and re.search('.*'.join(map(re.escape, short)), long_):      # '전석(및)석축소할' 안의 '전석소할'
        size = max(size, len(short) - 1)
    elif short not in long_ and (size < 3 or size < 0.6 * len(short)):
        return 0.0
    s = 2.0 * size / (len(x) + len(y))
    if s < 0.45:
        return 0.0
    s += 0.1 * (len(a.sizes & b.sizes) > 0) - 0.15 * bool(a.sizes and b.sizes and not a.sizes & b.sizes) + 0.05 * (a.acts == b.acts)
    words = [w for w in re.findall(r'[가-힣]{2,}', b.it['spec'] or '') if w in (a.it['spec'] or '')]
    return s + 0.05 * bool(words)


def _same_work(a, b, strict):
    """일의 종류가 어긋나지 않는가. strict: 수량이 다른 것끼리 짝지을 때는 한쪽에만 적힌 일의 종류도 다른 항목으로 본다."""
    if a.acts & FIXED != b.acts & FIXED or a.acts and b.acts and not a.acts & b.acts:
        return False
    x, y = a.acts - LOOSE, b.acts - LOOSE
    if strict:
        return x == y and not (a.sizes and b.sizes and not a.sizes & b.sizes)
    return x <= y or y <= x


def _rounded(e, q):
    """산출서 수량을 내역서에 적힌 자릿수로 반올림하면 내역서 수량인가(1.544 -> 2). 아주 작은 수는 근거가 되지 않는다."""
    if not e.qty or abs(q.q) < 1:
        return False
    places = len(f'{e.qty:.6f}'.rstrip('0').split('.')[1])
    return abs(e.qty - q.q * e.qty / e.q) <= 0.5 * 10 ** -places + 1e-9


def _split(a, b):
    """한 줄을 둘로 나눠 적었다고 볼 수 있는가. 폐기분을 따로 적는 것은 되지만, 신규와 보유·예비·이설을 더해서 맞추면 안 된다(신규 2 = 신규 1 + 보유 1 은 찾아야 할 차이다)."""
    return not (a.acts ^ b.acts) & (FIXED - {'폐기'}) and not (a.acts and b.acts and not a.acts & b.acts)


def _group(lines):
    out = {}
    for l in lines:
        out.setdefault((l.core, l.kind, l.acts, tuple(tuple(sorted(m)) for m in l.marks)), []).append(l)
    return list(out.values())


def _sum(ls):
    return sum(l.q for l in ls)


def _merge(lines):
    """남은 줄 가운데 이름·규격·단위가 같은 것을 한 줄로 모은다."""
    out = {}
    for l in lines:
        a = out.setdefault(ec.norm_key(l.it), dict(l.it, qty=0.0, lines=0, amount=None, split={}))
        a['qty'] += l.qty
        a['lines'] += 1
        if l.it.get('amount') is not None:
            a['amount'] = (a['amount'] or 0) + l.it['amount']
        for g, v in (l.it.get('split') or {}).items():
            a['split'][g] = (a['split'].get(g) or 0) + (v or 0)
    return list(out.values())


def _half(l):
    """내역서에 적힌 마지막 자리의 절반(반올림으로 생길 수 있는 차이)."""
    return 0.5 * 10 ** -len(f'{l.qty:.6f}'.rstrip('0').split('.')[1]) * (l.q / l.qty if l.qty else 1)


def _sum_equal(es, qs):
    a, b, tol = _sum(es), _sum(qs), sum(_half(l) for l in es)
    return ec._qty_equal(a, b) or (abs(a) >= 20 * tol and abs(a - b) <= tol + 1e-9)


def pair_rest(only_estimate, only_quantity, matched=()):
    """-> dict(same, sums, unit, diff, groups, repeated, blank, only_estimate, only_quantity, skipped). same·sums·unit·diff 는 [(내역서 줄들, 산출서 줄들)]."""
    parts = lambda items: [_Line(p) for it in items for p in it.get('parts', [it])]
    es, qs, blank = parts(only_estimate), [], []
    for l in parts(only_quantity):
        (blank if not l.qty or l.kind is None else qs).append(l)
    res = {'same': [], 'sums': [], 'unit': [], 'diff': [], 'groups': [], 'spec': [], 'repeated': [], 'blank': [], 'skipped': False}
    if len(es) * len(qs) > MAX_PAIRS:
        return dict(res, skipped=True, blank=[l.it for l in blank], only_estimate=_merge(es), only_quantity=_merge(qs))
    memo = {}

    def score(a, b):
        k = (a.key, b.key)
        if k not in memo:
            memo[k] = _score(a, b)
        return memo[k]

    def take(kind, test, floor):
        """점수가 높은 쌍부터 한 줄씩 짝짓는다. 수량까지 맞는 쌍이라 점수가 같으면 어느 쪽과 짝지어도 결과가 같다."""
        cand = sorted(((-score(e, q), abs(e.q - q.q), i, j) for i, e in enumerate(es) for j, q in enumerate(qs) if test(e, q) and score(e, q) >= floor), key=lambda c: c)
        ue, uq = set(), set()
        for _s, _d, i, j in cand:
            if i not in ue and j not in uq:
                ue.add(i)
                uq.add(j)
                res[kind].append(([es[i]], [qs[j]]))
        es[:], qs[:] = [e for i, e in enumerate(es) if i not in ue], [q for j, q in enumerate(qs) if j not in uq]

    def plain(e, q):                                         # 1개·2개 같은 수는 우연히 같을 수 있어 규격 숫자가 어긋나면 믿지 않는다
        return e.core == q.core and e.acts == q.acts and e.acts != frozenset() or not (e.q == round(e.q) and abs(e.q) < 10 and e.sizes and q.sizes and not e.sizes & q.sizes)
    take('same', lambda e, q: e.kind == q.kind and ec._qty_equal(e.q, q.q) and _same_work(e, q, False) and plain(e, q), 0.45)
    take('same', lambda e, q: e.kind == q.kind and _rounded(e, q) and _same_work(e, q, False) and plain(e, q), 0.5)
    # 수량은 같은데 규격 숫자가 겹치지 않는 것은 '맞음'에 묻지 않고 따로 보인다(쇄석 Φ40 ↔ Ø100)
    res['spec'] = [p for p in res['same'] if p[0][0].sizes and p[1][0].sizes and not p[0][0].sizes & p[1][0].sizes]
    res['same'] = [p for p in res['same'] if p not in res['spec']]

    def sums(lefts, rights):                                 # 여러 줄의 합이 같은 것(묶음 대 묶음, 한 줄 대 묶음)
        for a in lefts:
            for b in rights:
                if len(a) + len(b) > 2 and a[0].kind == b[0].kind and _sum_equal(a, b) and _same_work(a[0], b[0], False) \
                        and all(l in es for l in a) and all(l in qs for l in b) and min(score(x, y) for x in a for y in b) >= 0.5:
                    res['sums'].append((a, b))
                    es[:], qs[:] = [e for e in es if e not in a], [q for q in qs if q not in b]
                    break
    sums(_group(es), _group(qs))
    sums([[e] for e in es], [g for g in _group(qs) if len(g) > 1])
    sums([g for g in _group(es) if len(g) > 1], [[q] for q in qs])
    def pairs(ones, many, flip):                              # 한 줄 = 다른 쪽의 두 줄: 제거 62 + 폐기 16 = 78, '전석 및 석축' 1,308 = 전석 680.3 + 석축 628.1
        for one in list(ones):
            near = [] if one.total else [l for l in many if not l.total and l.kind == one.kind and 0 < l.q < one.q and _split(l, one) and score(*((one, l) if flip else (l, one))) >= 0.45][:40]
            hit = [(x, y) for i, x in enumerate(near) for y in near[i + 1:] if _sum_equal(*(([one], [x, y]) if flip else ([x, y], [one])))]
            if len(hit) == 1 and one.q >= 10:
                two = list(hit[0])
                res['sums'].append(([one], two) if flip else (two, [one]))
                ones.remove(one)
                many[:] = [l for l in many if l not in two]
    pairs(qs, es, False)
    pairs(es, qs, True)
    take('unit', lambda e, q: e.kind and e.kind != q.kind and abs(e.qty) >= 10 and (ec._qty_equal(e.qty, q.qty) or _rounded(e, q)) and _same_work(e, q, False), 0.6)
    blank += [q for q in qs if q.total]
    res['blank'], qs[:] = [l.it for l in blank], [q for q in qs if not q.total]
    # 이미 짝지은 산출서 줄과 이름·수량이 같은 줄: 상위 집계표와 하위 표에 되풀이된 것
    done = [_Line(x) for x in matched] + [q for k in ('same', 'spec', 'sums', 'unit') for _e, qg in res[k] for q in qg]
    keep = []
    for q in qs:
        twin = next((d for d in done + keep if d.kind == q.kind and d.it['where'].rsplit(' ', 1)[0] != q.it['where'].rsplit(' ', 1)[0] and ec._qty_equal(d.q, q.q) and _same_work(d, q, False) and score(d, q) >= 0.6), None)
        (res['repeated'] if twin else keep).append(q)
    qs[:] = keep
    res['repeated'] = [q.it for q in res['repeated']]
    # 이름과 일의 종류가 같은데 수량이 다른 것: 서로에게 하나뿐인 가장 비슷한 묶음일 때만
    eg, qg = _group(es), _group(qs)
    table = {(i, j): score(a[0], b[0]) for i, a in enumerate(eg) for j, b in enumerate(qg) if a[0].kind == b[0].kind and _same_work(a[0], b[0], True)}
    table = {k: v for k, v in table.items() if v >= 0.7}

    def best(pairs):
        pairs = sorted(pairs, reverse=True)
        return pairs[0][1] if pairs and (len(pairs) == 1 or pairs[0][0] > pairs[1][0] + 1e-9) else None
    be = {i: best([(v, b) for (a, b), v in table.items() if a == i]) for i in {a for a, _ in table}}
    bq = {j: best([(v, a) for (a, b), v in table.items() if b == j]) for j in {b for _, b in table}}
    gone = []
    for i, j in be.items():
        if j is not None and bq.get(j) == i:
            left, right = eg[i], qg[j]
            if len(left) == len(right) == 1:
                res['diff'].append((left, right))
            elif 0.4 <= _sum(right) / (_sum(left) or 1) <= 2.5:      # 여러 줄끼리인데 크기가 많이 다르면 같은 항목이라고 볼 수 없다
                res['groups'].append((left, right))
            else:
                continue
            gone += eg[i] + qg[j]
    res['only_estimate'] = _merge([e for e in es if e not in gone])
    res['only_quantity'] = _merge([q for q in qs if q not in gone])
    return res


def status_table(est_items, qty_items):
    """새로 만드는 것·이미 있는 것·예비를 나눠 적은 물건(등부표 등)의 구분별 수량. -> [{'name', 'rows': [(구분, 내역서 수, 산출서 수, 내역서 위치, 산출서 위치)]}] 구분이 어긋난 것만."""
    def collect(items):
        out = {}
        for it in items:
            for p in it.get('parts', [it]):
                text = re.sub(r'\s+', '', f'{p["name"]}{p["spec"] or ""}')
                kind = next((k for k, rx in STATUS if re.search(rx, text)), None)
                l = _Line(p)
                name = re.sub(r'이설|철거|제거|가$', '', l.core)
                if kind and l.kind == '개수' and len(name) >= 2 and not re.search(r'운반|처리|관리|점검', text):
                    a = out.setdefault(name, {}).setdefault(kind, [0.0, []])
                    a[0] += l.q
                    a[1].append(p['where'])
        return out
    e, q = collect(est_items), collect(qty_items)
    out = []
    for name in sorted(set(e) & set(q)):
        kinds = [k for k, _ in STATUS if k in e[name] or k in q[name]]
        used = '이미 있는 것을 씀'
        if '새로 만듦' not in kinds or '새로 만듦' not in e[name] or '새로 만듦' not in q[name] or not (used in kinds or '예비' in kinds):
            continue
        rows = [(k,) + tuple(d[name].get(k, (None, []))[0] for d in (e, q)) + tuple(', '.join(d[name].get(k, (0, []))[1][:3]) for d in (e, q)) for k in kinds]
        if rows[kinds.index('새로 만듦')][1] != rows[kinds.index('새로 만듦')][2]:
            out.append({'name': name, 'rows': rows})
    return out


def money(e_lines, q_lines):
    """내역서 금액을 산출서 수량으로 바꾸면 얼마나 달라지는가(단가가 그대로라고 볼 때). 금액을 모르면 None."""
    amount, e, q = sum(l.it.get('amount') or 0 for l in e_lines), _sum(e_lines), _sum(q_lines)
    return amount * (q / e - 1) if amount and e else None


def is_rare(it):
    return bool(RARE.search(re.sub(r'\s+', '', f'{it["name"]}{it["spec"] or ""}')))


# ------------------------------------------------------------------ 대조 결과에 붙이기와 보고서 글
def _fill_known(c, r):
    """이미 짝지었지만 수량이 다른 항목 가운데, 차이만큼이 같은 이름의 남은 줄에 있는 것: 유용 143 = 유용 108 + 재설치(유용) 35."""
    for p in list(c['diff']):
        e = _Line({'name': p['name'], 'spec': p['spec'], 'unit': p['unit_est'], 'qty': p['qty_est'], 'where': p['where_est']})
        q = _Line({'name': p['name_qty'], 'spec': p['spec_qty'], 'unit': p['unit_qty'], 'qty': p['qty_qty'], 'where': p['where_qty']})
        if e.kind is None or e.kind != q.kind:
            continue
        side = 'only_quantity' if e.q > q.q else 'only_estimate'
        base = q if e.q > q.q else e
        more = [l for l in map(_Line, r[side]) if l.kind == e.kind and l.it['lines'] == 1 and _split(l, base) and _score(l, base) >= 0.45 and abs(l.q) >= 1
                and _sum_equal([e] if base is q else [e, l], [q, l] if base is q else [q])]
        if len(more) == 1:
            r['sums'].append(([e], [q, more[0]]) if base is q else ([e, more[0]], [q]))
            r[side].remove(more[0].it)
            c['diff'].remove(p)


def _nm(it):
    spec = str(it['spec'] or '').strip()
    spec = spec[1:-1].strip() if re.fullmatch(r'\([^()]*\)', spec) else spec
    return re.sub(r'(?<![가-힣])([가-힣])(?= [가-힣](?![가-힣])) ', r'\1', it['name'].strip()) + (f' ({spec})' if spec else '')


_SIZE = re.compile(r'(?:[φΦøØ∅]|(?<![A-Za-z])HD|(?<![A-Za-z])[DHT]\s*=?|t\s*=)\s*(\d+(?:\.\d+)?)(?!\s*[~∼]|\.?\d)', re.I)


def _other_size(e, q):
    """지름·두께(Φ40, D100, T=20)를 양쪽에 하나씩 적었는데 서로 다른가. 범위나 여러 치수를 적은 것은 보지 않는다."""
    a, b = (set(map(float, _SIZE.findall(str(l.it['spec'] or '')))) for l in (e, q))
    return len(a) == len(b) == 1 and a != b


def refine(c):
    """compare_quantities 의 결과에서 '한쪽에만 있음' 목록을 다시 맞춰 본 것으로 바꾼다."""
    matched = [{'name': p['name_qty'], 'spec': p['spec_qty'], 'unit': p['unit_qty'], 'qty': p['qty_qty'], 'where': p['where_qty']}
               for k in ('equal', 'diff', 'rounding', 'unit_diff', 'spec_diff', 'similar', 'same_qty') for p in c[k]]
    r = pair_rest(c['only_estimate'], c['only_quantity'], matched)
    _fill_known(c, r)
    for p in list(c['same_qty']):                            # 먼저 짝지은 것도 규격 숫자가 다르면 따로 보인다
        e = _Line({'name': p['name'], 'spec': p['spec'], 'unit': p['unit_est'], 'qty': p['qty_est'], 'where': p['where_est']})
        q = _Line({'name': p['name_qty'], 'spec': p['spec_qty'], 'unit': p['unit_qty'], 'qty': p['qty_qty'], 'where': p['where_qty']})
        if _other_size(e, q):
            r['spec'].append(([e], [q]))
            c['same_qty'].remove(p)
    r['status'] = status_table(*c['items'])
    c['only_estimate'] = sorted(r.pop('only_estimate'), key=lambda it: -abs(it.get('amount') or 0))
    c['only_quantity'] = r.pop('only_quantity')
    c['pairing'] = r
    return c


def _names(lines):
    """같은 이름은 한 번만: '저면매트부설(수중) (10T/m) 3,671 + 11,986 + 805 ㎡'"""
    out = []
    for l in lines:
        nm = _nm(l.it)
        if out and out[-1][0] == nm and out[-1][2] == l.it['unit']:
            out[-1][1].append(ec.fmt(l.qty))
        else:
            out.append([nm, [ec.fmt(l.qty)], l.it['unit']])
    txt = [f'{n} {" + ".join(q[:6])}{" + …" if len(q) > 6 else ""} {u}' for n, q, u in out]
    return ec._md_cell(' / '.join(txt[:4]) + (f' / 외 {len(txt) - 4}가지' if len(txt) > 4 else ''))


def _where(e, q):
    f = lambda ls: ', '.join(dict.fromkeys(l.it['where'] for l in ls[:3])) + (' 등' if len(ls) > 3 else '')
    return _places(f(e), f(q))


def _places(e, q):
    return ec._md_cell((e if e.startswith('내역서') else f'내역서 {e or "-"}') + f' / 산출서 {q or "-"}')


def _won(v):
    return '-' if v is None else f'{v:+,.0f}원'


def important_lines(r, limit):
    """사람이 먼저 볼 것: 신규·보유 구분, 수량 차이, 단위 차이."""
    out = []
    for s in r['status'][:limit]:
        out += ['', f'🟡 **{ec._md_cell(s["name"])}**: 새로 만드는 수량이 내역서와 산출서에서 다릅니다(이미 있는 것을 쓰기로 했는지, 예비가 몇 개인지 함께 확인).', '', '| 구분 | 내역서 | 물량산출서 | 위치 |', '|---|--:|--:|---|']
        for kind, a, b, wa, wb in s['rows']:
            out.append(f'| {kind} | {"없음" if a is None else ec.fmt(a)} | {"🟡 " if (a or 0) != (b or 0) else ""}{"없음" if b is None else ec.fmt(b)} | {_places(wa, wb)} |')
    rows = sorted(r['diff'] + r['groups'], key=lambda p: -abs(money(*p) or 0))
    if rows:
        out += ['', f'이름을 다르게 적었지만 같은 항목으로 **추정**되고 **수량이 다른 것**({len(rows)}개, 금액 영향이 큰 순). 금액은 내역서 단가를 그대로 두고 산출서 수량으로 바꿨을 때의 직접비 차이입니다:', '',
                '| 내역서 | 물량산출서 | 합계(내역서 / 산출서) | 금액 차이 | 위치 |', '|---|---|---|--:|---|']
        for e, q in rows[:limit]:
            f = e[0].q / e[0].qty if e[0].qty else 1              # 합계는 내역서 단위로
            out.append(f'| {_names(e)} | {_names(q)} | {ec.fmt(_sum(e) / f)} / 🟡 {ec.fmt(_sum(q) / f)} {ec._md_cell(e[0].it["unit"])} | {_won(money(e, q))} | {_where(e, q)} |')
        if len(rows) > limit:
            out.append(f'\n(앞의 {limit}개만 표시, {len(rows) - limit}개 더 있음)')
    if r['unit']:
        out += ['', f'숫자는 같은데 **단위가 다른 것**({len(r["unit"])}개, 추정). 단위를 잘못 적은 것인지, 두께 등을 곱하지 않은 것인지 확인하십시오:', '', '| 내역서 | 물량산출서 | 위치 |', '|---|---|---|']
        out += [f'| {_names(e)} | {_names(q)} | {_where(e, q)} |' for e, q in r['unit'][:limit]]
        if len(r['unit']) > limit:
            out.append(f'\n(앞의 {limit}개만 표시, {len(r["unit"]) - limit}개 더 있음)')
    if r['spec']:
        out += ['', f'수량은 같은데 **규격의 숫자가 다른 것**({len(r["spec"])}개, 추정). 규격을 잘못 적은 것인지, 서로 다른 품목인지 확인하십시오:', '', '| 내역서 | 물량산출서 | 위치 |', '|---|---|---|']
        out += [f'| {_names(e)} | {_names(q)} | {_where(e, q)} |' for e, q in r['spec'][:limit]]
        if len(r['spec']) > limit:
            out.append(f'\n(앞의 {limit}개만 표시, {len(r["spec"]) - limit}개 더 있음)')
    return out


def rest_lines(r, c, limit):
    """맞는 것으로 정리한 항목과, 끝까지 한쪽에만 남은 항목."""
    out = []
    if r['sums']:
        out += ['', f'여러 줄의 합이 같아 맞는 것으로 **추정**한 것({len(r["sums"])}개):', '', '| 내역서 | 물량산출서 | 위치 |', '|---|---|---|']
        out += [f'| {_names(e)} | {_names(q)} | {_where(e, q)} |' for e, q in r['sums'][:limit]]
        if len(r['sums']) > limit:
            out.append(f'\n(앞의 {limit}개만 표시, {len(r["sums"]) - limit}개 더 있음)')
    if r['same']:
        out += ['', f'- 이름은 다르게 적었지만 수량이 같아(반올림 포함) 맞는 것으로 **추정**한 것 {len(r["same"])}개: ' + '; '.join(f'{_names(e)} = {_names(q)}' for e, q in r['same'][:limit]) + (f'; 외 {len(r["same"]) - limit}개' if len(r['same']) > limit else '')]
    for key, text in (('repeated', '이미 짝지은 항목이 상·하위 표에 되풀이된 것으로 보이는 산출서 줄'), ('blank', '수량이 0이거나 단위가 없거나 소계인 산출서 줄')):
        if r[key]:
            names = list(dict.fromkeys(it['where'].rsplit(' ', 1)[0] for it in r[key]))
            out.append(f'- {text} {len(r[key])}개는 아래 목록에서 뺐습니다(시트: {ec._md_cell(", ".join(names[:6]))}{" 등" if len(names) > 6 else ""}).')
    est = c['only_estimate']
    for items, title, note in (([x for x in est if not is_rare(x)], '내역서에만 있고 물량산출서에서 찾지 못한 항목', '금액이 큰 순. 수량의 근거가 어디에 있는지 확인하십시오'),
                               ([x for x in est if is_rare(x)], '내역서에만 있는 운반비·가설건물·계측·시험 등', '산출서에 따로 적지 않는 일이 많은 항목입니다. 금액이 큰 것은 근거를 확인하십시오')):
        if items:
            out += ['', f'{title} ({len(items)}개, {note}):', '', '| 품명(규격) | 수량 | 금액 | 위치 |', '|---|--:|--:|---|']
            for it in items[:limit]:
                out.append(f'| {ec._md_cell(_nm(it))} | {ec.fmt(it["qty"])} {ec._md_cell(it["unit"])} | {ec.fmt(it.get("amount"))} | {ec._md_cell(it["where"])}{" 등 %d줄" % it["lines"] if it["lines"] > 1 else ""} |')
            if len(items) > limit:
                out.append(f'\n(앞의 {limit}개만 표시, {len(items) - limit}개 더 있음)')
    items = c['only_quantity']
    if items:
        out += ['', f'물량산출서에만 있고 내역서에서 찾지 못한 항목 ({len(items)}개, 내역서에 빠졌거나 다른 항목의 단가에 들어 있을 수 있음):', '']
        for it in items[:limit]:
            out.append(f'- {ec._md_cell(_nm(it))} - {ec.fmt(it["qty"])} {ec._md_cell(it["unit"])} ({it["where"]})')
        if len(items) > limit:
            out.append(f'- ... 외 {len(items) - limit}개')
    return out
