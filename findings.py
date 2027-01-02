"""보고서 맨 앞의 '먼저 볼 것': 점검마다 흩어진 지적을 모아 건수를 세고 금액이 큰 순서로 늘어놓는다.

점검은 표를 만들 때 add(finds, ...) 로 같은 모양의 목록에도 적는다. 표의 글을 다시 읽어 세지 않는 것은 '앞의 40개만 표시' 때문에 건수가 틀어지기 때문이다.
금액은 프로그램이 계산한 것만 쓴다. 지적이 맞는지는 판정하지 않는다.
"""
import re

MAX_MONEY, MAX_KINDS, MAX_TITLES = 10, 25, 6
RED, YELLOW = '🔴', '🟡'
ALONE = (('only_quantity', '산출서에만 있고 내역서에 없음(빠졌을 수 있음)'), ('only_estimate', '내역서에만 있고 산출서에 없음(수량 근거)'))


def add(out, see, kind, n=1, text='', where='', won=None, total=None, doubt=''):
    """see: 보고서에서 자세히 볼 제목의 그림 글자, n: 건수, won: 지적대로 고치면 바뀌는 금액, total: 그때 총공사비 변화, doubt: 큰 금액이라도 뒤로 미룰 까닭"""
    if won is not None and abs(won) < 0.5:                                      # 고쳐도 금액이 그대로인 것
        won = total = None
    if out is not None and n > 0:
        out.append({'see': see, 'kind': kind, 'n': n, 'text': str(text or ''), 'where': str(where or ''), 'won': won, 'total': total, 'doubt': doubt})


def _name(x):
    return str(x.get('name') or '') + (f' ({x["spec"]})' if x.get('spec') else '')


def _cell(s, n=70):
    s = ' '.join(str(s or '').replace('|', '/').replace('`', '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


# ------------------------------------------------------------------ 결과 dict 를 돌려주는 점검
def from_estimate(out, res):
    """estimate_check.analyze 의 결과. 수량 차이는 금액과 함께 cost_sheet 가 적는다."""
    rows, other = {}, {}
    for x in res.get('estimate_findings') or []:
        if x.get('gap') is not None:
            rows.setdefault((x.get('file'), x['sheet'], x['row']), []).append(x)               # 한 줄에서 노무비와 합계가 함께 틀리면 한 건
        else:
            other.setdefault(x['kind'], []).append(x)
    for (_file, sheet, row), xs in rows.items():
        whole = [x for x in xs if x.get('whole') and x['kind'] == '금액 불일치']      # 합계가 틀렸으면 합계의 차이. 비목만 틀렸으면 비목을 고친 합과 적힌 합계의 차이(합계가 맞으면 0)
        add(out, '🧮', '내역서 금액 계산', text=f'금액 계산: {_name(xs[0])}', where=f'{sheet.strip()} {row}행', won=None if xs[0].get('settled') else whole[0]['gap'] if whole else sum(x['gap'] for x in xs))
    for kind, xs in other.items():
        add(out, '🧮', kind, len(xs), _name(xs[0]), f'{xs[0]["sheet"].strip()} {xs[0]["row"]}행')
    for x in res.get('included') or []:
        money = x['other']['amount'].get('합계')
        add(out, '🧮', '두 번 센 것인지', text=f'"{x["work"]} 포함"인데 따로 또 있음: {x["other"]["name"]}', where=f'{x["sheet"].strip()} {x["other"]["row"]}행', won=-money if money else None)
    c = res.get('compare')
    if c:
        more = c.get('pairing') or {}
        pair = lambda e: e[0][0].it if e else {}
        add(out, '🧮', '산출서와 단위가 다름', len(c['unit_diff']) + len(more.get('unit') or []), _name((c['unit_diff'] or [pair((more.get('unit') or [None])[0])])[0]))
        add(out, '🧮', '산출서와 규격이 다름', len(c['spec_diff']) + len(more.get('spec') or []), _name((c['spec_diff'] or [pair((more.get('spec') or [None])[0])])[0]))
        add(out, '🧮', '새로 만드는 수량과 보유 수량', len(more.get('status') or []), (more.get('status') or [{}])[0].get('name'))
        for key, kind in ALONE:
            add(out, '🧮', kind, len(c[key]), _name((c[key] or [{}])[0]), (c[key] or [{}])[0].get('where'))
    for x in (res.get('matrix') or {}).get('findings') or []:
        add(out, '🧮', f'산출서 집계표: {x["kind"]}', text=_name(x), where=f'{x["sheet"].strip()} {x["row"]}행')
    for x in res.get('anchor') or []:
        add(out, '🧮', '앵커 접착제 주입량의 구멍 깊이', text=f'{x["used"]:g}mm / {x["depth"]:g}mm', where=f'{x["sheet"]} {x["row"]}행')
    bad = res.get('errors') or []
    add(out, '🧮', '엑셀 수식 오류 칸', len(bad), *((f'{bad[0]["value"]}', f'{bad[0]["sheet"]} {bad[0]["cell"]}') if bad else ()))


def from_drawing(out, res):
    """drawing_pipeline.analyze_project 의 결과."""
    import quantity_summary as qs
    see = '📐'
    for p in res.get('pages') or []:
        for f in p['cons']['confirmed']:
            add(out, see, '도면 안의 숫자끼리 다름', text=f'{f["kind"]}: {f["detail"]}', where=p['file'])
    for d in res.get('drawing_vs_summary') or []:
        for r in d['cmp']['rows'] if d['cmp']['type'] else ():
            if r['판정'] not in ('일치', '판독 불확실'):
                add(out, see, '도면 재료표와 산출서가 다름', text=f'{d["structure"]} {r["공종"]} {r["규격"]}', where=d['file'])
    for s in res.get('summaries') or []:
        sm = s['summary']
        bad = [f['detail'] for f in sm['findings']] + [f['detail'] for f in (qs.check_types_vs_locations(sm, s['location']) if s['location'] else [])]
        bad += [f'{r["공종"]} {r["규격"]} 합계' for r in qs.implied_totals(sm) if r['mismatch']]
        for t in bad:
            add(out, see, '산출서 집계 시트의 계산', text=t, where=s['sheet'])
    for b in res.get('bill') or []:
        for r in b['rows'] or []:
            if r['판정'] == '차이':
                add(out, see, '산출서 집계와 내역서가 다름', text=f'{r["공종"]} {r["규격"]}', where=b['sheet'])
    plan = res.get('plan') or {}
    for r in plan.get('items') or []:
        if r['verdict'] == '다름' or any(not o['same'] for o in r['other_drawings']) or (r.get('bill') or {}).get('verdict') == '다름':
            add(out, see, '평면도 수량집계표와 다름', text=_name(r), where=r['file'])
    for x in plan.get('labels') or []:
        if x['verdict'] == '큼':
            add(out, see, '평면도의 길이 표기와 집계표', text=', '.join(x['items']), where=x['file'])
    sp = res.get('specs') or {}
    add(out, see, '천공 지름이 서로 다름', 1 if sp.get('drill') else 0)
    for g in sp.get('conflicts') or []:
        add(out, see, '도면끼리 규격이나 연장이 다름', text=g[0]['name'], where=g[0]['file'])
    for x in sp.get('lengths') or []:
        if x['match'] and x['verdict'] != '일치':
            add(out, see, '도면 연장과 산출서', text=x['name'], where=x['file'])
    for r in (res.get('units') or {}).get('rows') or []:
        for d in r['diffs']:
            add(out, see, '상세도 재료표와 산출서 단위수량', text=f'{r["take"]["name"]} {d["item"]}')
    for k in (res.get('counts') or {}).get('rows') or []:
        if k['found'] and k['verdict'] != '일치':
            add(out, see, '평면도 기호 개수', text=f'{k["name"]} {k["count"]:g}개', where=k['file'])
    for t in (res.get('stations') or {}).get('tables') or []:
        at = f'{t["file"]} {t["sheet"]}'
        add(out, see, '횡단면도 면적과 산출서가 다름', len((t['paired'] or {}).get('diff') or []), where=at)
        add(out, see, '도면 그림을 잰 면적과 적힌 값이 다름', len((t.get('shapes') or {}).get('diff') or []), where=at)
        add(out, see, '산출서 체적·거리·합계 계산', sum(len(t[k]) for k in ('volume', 'distance', 'total')), where=at)
        add(out, see, '단면적 한 자리 오타 의심', len(t.get('suspects') or []), where=at)
    for t in (res.get('cards') or {}).get('tables') or []:
        add(out, see, '횡단면도 면적과 산출서가 다름', len(t['diff']), where=f'{t["file"]} {t["sheet"]}')


def from_earthwork(out, results):
    for r in results or []:
        if r['findings']:
            add(out, '🏗️', '토공량·토량운반 계산서의 계산', len(r['findings']), r['findings'][0]['text'], r['name'])


def from_xsection(out, r):
    for d in r.get('differences') or []:
        add(out, '📐', '횡단면도와 토공량계산서가 다름', text=f'{d["station"]} {d["item"]}({d["kind"]})', where=d['file'])
    for n, pf in (r.get('per_file') or {}).items():
        add(out, '📐', '도면 전체가 토공량계산서와 맞지 않음', 1 if pf.get('foreign') else 0, n)


def from_consistency(out, res):
    for vs in res.get('diff') or []:
        f = vs[0][0]
        add(out, '📖', '서류끼리 값이 다름', text=f'{f["t"]} {f["i"]}: ' + ' / '.join(f'{g[0]["v"]}{g[0]["u"]}' for g in vs[:3]), where=f['sec']['file'])


def from_actions(out, res):
    import review_actions
    for it in res.get('items') or []:
        if review_actions.label(it)[0] in (0, 1, 2):
            add(out, '🗂️', 'VE·심의 의견 반영', text=it['q'], where=it['sec']['loc'])


def gather(out, results):
    """점검 결과들을 모은다 -> 모으지 못한 것의 그림 글자. 하나가 실패해도 나머지는 모은다."""
    broken = []
    for key, see, read in (('estimate', '🧮', from_estimate), ('drawing', '📐', from_drawing), ('earthwork', '🏗️', from_earthwork), ('xsection', '📐', from_xsection),
                           ('consistency', '📖', from_consistency), ('actions', '🗂️', from_actions)):
        got = []
        try:
            if results.get(key):
                read(got, results[key])
        except Exception as e:
            print(f'[findings] {key} {type(e).__name__}: {e}')
            broken.append(f'{see} 지적 모으기')
        out += got
    return broken


SECTIONS = {'🧮': '내역서·산출서 대조', '💰': '제비율·원가계산서', '👷': '노임·시장단가', '🧾': '단가산출서', '🏗️': '토공량계산서', '📐': '도면·횡단면도', '📖': '서류끼리 비교', '📏': '기준값 대조', '🗂️': 'VE·심의 의견'}


def skipped(parts):
    """오류로 건너뛰었다고 적힌 점검의 이름."""
    return [f'{k} {SECTIONS[k]}' for k, v in parts.items() if re.search('오류가 나 (?:건너뛰|일부 결과가 빠졌|빠졌|표시하지 못)', v or '')]


# ------------------------------------------------------------------ AI 의견
def ai_titles(text):
    """AI 보고서에서 [근거 N] 이 붙은 제목 -> [(🔴 또는 🟡, 제목)]. 🟢·💡 아래의 것은 지적이 아니다."""
    out, mark, level, seen = [], '', 0, set()
    for line in (text or '').split('\n'):
        head = re.match(r'\s*(?:#+|[-*]|\d+[.)]|\*\*)', line)
        found = re.search('[🔴🟡🟢💡]', line)
        m = re.search(r'\[근거\s*\d[^\]]*\]?', line)
        nos = set(re.findall(r'\d+', re.split(':', m.group())[0])) if m else set()
        depth = len(re.match(r'\s*(#*)', line).group(1))
        if depth and not found and not m and depth <= level:                     # 표시 없는 새 제목이 나오면 앞 표시는 끝난다
            mark, level = '', 0
        if depth and found:
            mark, level = found.group(), min(depth, 5)
        if head and found:
            here = found.group()
            if not m:
                if not mark or level == 6 or head.group().strip() == '**':        # 제목 아래의 '💡 참고' 같은 덧붙임은 제목의 표시를 바꾸지 않는다
                    mark, level = here, level or 6
                continue
        else:
            here = mark
        if m and head and here in (RED, YELLOW) and not nos <= seen:      # 제목 아래 설명에 같은 번호를 또 적은 것은 한 건
            seen |= nos
            t = re.sub(r'^[\s#*\-🔴🟡]*(?:\d+[.)]\s*)*', '', line[:m.start()])
            t = t if re.search(r'\w', t) else line[m.end():]
            out.append((here, _cell(re.sub('[🔴🟡*]', '', t), 90)))
    return out


# ------------------------------------------------------------------ 보고서
def _won(v):
    return '-' if v is None else f'{v:+,.0f}원'


def report(finds, titles=(), unread=0, skipped=(), ai_ok=True):
    """-> 보고서 맨 앞에 붙일 글."""
    n = sum(f['n'] for f in finds)
    red = sum(m == RED for m, _ in titles)
    alone = sum(f['n'] for f in finds if f['kind'] in dict(ALONE).values())
    L = [f'**프로그램이 찾은 확인할 것 {n:,}건' + (f', AI 의견 {len(titles)}건(🔴 {red}, 🟡 {len(titles) - red}).**' if titles else '.**' if ai_ok else '. AI 검토는 실패했습니다.**')
         + ' 잘못으로 확정된 것이 아니라, 원본에서 먼저 확인할 것을 모은 것입니다. 프로그램과 AI 가 같은 것을 함께 지적했을 수 있습니다.']
    if alone:
        L += ['', f'그중 {alone:,}건은 내역서와 산출서에서 짝을 찾지 못한 항목입니다. 이름을 다르게 적었을 뿐일 수도 있습니다.']
    if unread:
        L += ['', f'⚠️ 올린 서류 중 {unread}개에는 **읽지 못한 부분**이 있습니다(바로 아래 📂). 여기에 없다고 이상이 없는 것은 아닙니다.']
    if skipped:
        L += ['', '⚠️ 오류로 건너뛴 점검이 있습니다: ' + ', '.join(skipped)]
    money = sorted((f for f in finds if f['won'] is not None), key=lambda f: (bool(f['doubt']), -abs(f['won'])))
    if money:
        both = any(f['total'] is not None for f in money)
        L += ['', f'**금액이 큰 순서** ({len(money)}건 중 {min(len(money), MAX_MONEY)}건. 지적대로 고쳤을 때 바뀌는 금액이며, 프로그램이 계산했습니다)', '',
              '| 순서 | 확인할 것 | 바뀌는 금액 |' + (' 총공사비로는 |' if both else '') + ' 위치 | 자세히 |', '|--:|---|--:|' + ('--:|' if both else '') + '---|:-:|']
        for i, f in enumerate(money[:MAX_MONEY], 1):
            L.append(f'| {i} | {_cell(f["text"] or f["kind"])}{" ⚠️ " + _cell(f["doubt"]) if f["doubt"] else ""} | {_won(f["won"])} |' + (f' {_won(f["total"])} |' if both else '') + f' {_cell(f["where"], 50)} | {f["see"]} |')
        L += ['', '서로 겹치는 것이 있을 수 있어 더하지 않았습니다.' + (' "총공사비로는"은 간접비·이윤·부가가치세까지 따라 바뀐 값이고, "-"는 계산하지 못한 것입니다.' if both else '')]
        if len(money) > MAX_MONEY:
            kinds = {}
            for f in money[MAX_MONEY:]:
                kinds[(f['see'], f['kind'])] = kinds.get((f['see'], f['kind']), 0) + f['n']
            L += ['', '나머지: ' + ', '.join(f'{s} {k} {c}건' for (s, k), c in kinds.items())]
    groups = {}
    for f in finds:
        if f['won'] is None:
            g = groups.setdefault((f['see'], f['kind']), [0, f])
            g[0] += f['n']
    if groups:
        order = list(SECTIONS)
        groups = dict(sorted(groups.items(), key=lambda g: order.index(g[0][0]) if g[0][0] in order else 99))
        L += ['', '**금액을 계산하지 않은 것**', '', '| 확인할 것 | 건수 | 그중 하나 | 자세히 |', '|---|--:|---|:-:|']
        L += [f'| {_cell(k)} | {c:,} | {_cell(" - ".join(x for x in (_cell(f["text"], 60), _cell(f["where"], 40)) if x)) or "-"} | {s} |' for (s, k), (c, f) in list(groups.items())[:MAX_KINDS]]
        rest = list(groups.values())[MAX_KINDS:]
        if rest:
            L.append(f'| 그 밖의 {len(rest)}가지 | {sum(c for c, _ in rest):,} | - | - |')
    if titles:
        first = sorted(titles, key=lambda t: t[0] != RED)
        L += ['', '**AI 의견** (프로그램이 확인한 것이 아님. 자세히는 🤖)', ''] + [f'- {m} {t}' for m, t in first[:MAX_TITLES]]
        if len(first) > MAX_TITLES:
            L.append(f'- 외 {len(first) - MAX_TITLES}건')
    return '\n'.join(L)
