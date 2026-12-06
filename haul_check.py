"""토량운반계산서(글자 PDF)를 프로그램이 직접 검산한다. AI 를 쓰지 않는다.

계산서에는 두 표가 있다.
  - 운반 구간 표: 번호·시점·종점·중간점·토사·리핑암·발파암·계, 쪽마다 소계, 마지막에 총계
  - 횡무대(횡방향 토) 표: 측점·토사·리핑암·발파암·계, 쪽마다 소계, 누계(총계)
이 모듈은 줄의 계 = 토사+리핑암+발파암, 번호 순서, 구간이 끊김 없이 이어지는지(앞 종점 = 다음 시점),
소계·누계·총계가 줄들의 합과 같은지를 확인하고, 같이 올린 토공량계산서가 있으면 총 운반량 = 누가토량,
횡무대 합계 = 집계표 누가토량의 흙쌓기, 측점별 횡무대 = 누가토량 표의 횡방향토, 구간 끝의 누적 운반량 = 그 측점의 누가토량을 대조한다.
사실(숫자 차이)만 적고 원인은 추측하지 않는다.

글자가 한 줄에 하나씩 세로로 뽑히는 PDF 도 있어 줄이 아니라 글자 순서(토큰)로 읽는다.
"""
import re

SUM_TOL = 0.02            # 소수 둘째 자리로 찍힌 값끼리의 반올림 허용
PER_ROW_TOL = 0.005       # 줄이 늘 때마다 더해 주는 반올림 허용
MAX_FINDINGS = 40

_STA = re.compile(r'^\d+\+\d+(?:\.\d+)?$')               # 14+015.90
_WIDE_STA = re.compile(r'^(\d+)(\d{4}\.\d{4})$')          # 횡무대 측점: 10008.0000 = 1+08.0000
_NUM = re.compile(r'^-?\d+\.\d+$')
_INT = re.compile(r'^\d+$')


def _sq(s):
    return re.sub(r'\s+', '', s or '')


def is_haul(pages):
    return '토량운반계산서' in ''.join(_sq(p) for p in pages[:3])


def _tokens(text):
    """글자 순서 목록. '소 계'·'총 계'·'누 계'(공백 때문에 둘로 갈린 것)를 한 낱말로 합친다."""
    toks = text.split()
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if t in ('소', '총', '누') and i + 1 < len(toks) and toks[i + 1] == '계':
            out.append(t + '계')
            i += 2
            continue
        out.append(t)
        i += 1
    return out


def station_key(s):
    """'14+015.90' -> (14, 15.9),  '10008.0000' -> (1, 8.0)."""
    m = re.match(r'^(\d+)\+(\d+(?:\.\d+)?)$', s)
    if m:
        return (int(m.group(1)), round(float(m.group(2)), 2))
    m = _WIDE_STA.match(s)
    if m:
        return (int(m.group(1)), round(float(m.group(2)), 2))
    return None


def _floats(toks, i, n):
    if i + n > len(toks):
        return None
    out = []
    for t in toks[i:i + n]:
        if not _NUM.match(t):
            return None
        out.append(float(t))
    return out


def parse_pages(pages):
    """쪽 -> {'haul': {rows, subtotals, totals}, 'wide': {rows, subtotals, totals}}. 줄은 쪽 번호와 함께."""
    haul = {'rows': [], 'sub': [], 'tot': []}
    wide = {'rows': [], 'sub': [], 'tot': []}
    unread = []
    for pno, text in enumerate(pages, 1):
        toks = _tokens(text)
        kind, i = None, 0
        while i < len(toks):
            t = toks[i]
            if t == '번호':                                     # 표 머리글을 만나면 표 종류를 새로 정한다(앞 표의 종류가 남아 합계가 엉뚱한 표에 붙지 않게)
                kind = 'haul'
            elif t.startswith('측점(NO'):
                kind = 'wide'
            # 운반 구간 줄: 번호 시점 종점 중간점 토사 리핑암 발파암 계
            if _INT.match(t) and i + 7 < len(toks) and all(_STA.match(x) for x in toks[i + 1:i + 4]):
                v = _floats(toks, i + 4, 4)
                if v:
                    haul['rows'].append({'page': pno, 'no': int(t), 'start': toks[i + 1], 'end': toks[i + 2], 'mid': toks[i + 3], 'vals': v})
                    kind = 'haul'
                    i += 8
                    continue
            # 횡무대 줄: 측점 토사 리핑암 발파암 계
            if _WIDE_STA.match(t):
                v = _floats(toks, i + 1, 4)
                if v:
                    wide['rows'].append({'page': pno, 'station': t, 'vals': v})
                    kind = 'wide'
                    i += 5
                    continue
            if t in ('소계', '총계', '누계'):
                v = _floats(toks, i + 1, 4)
                if v is None:
                    unread.append((pno, t))
                elif kind is None:
                    unread.append((pno, t + ' (어느 표의 합계인지 알 수 없음)'))
                else:
                    {'소계': (haul if kind == 'haul' else wide)['sub'], '총계': (haul if kind == 'haul' else wide)['tot'],
                     '누계': (haul if kind == 'haul' else wide)['tot']}[t].append({'page': pno, 'label': t, 'vals': v, 'upto': len((haul if kind == 'haul' else wide)['rows'])})
                    i += 5
                    continue
            i += 1
    return haul, wide, unread


def _f(v):
    return f'{v:,.2f}'


COLS = ('토사', '리핑암', '발파암', '계')


def _check_table(table, label, name_of):
    """줄의 계 = 세 열 합, 소계 = 그 쪽 줄 합, 누계·총계 = 지금까지 줄 합."""
    findings, rows = [], table['rows']
    for r in rows:
        v = r['vals']
        if abs(sum(v[:3]) - v[3]) > SUM_TOL:
            findings.append({'kind': 'row', 'text': f'{label} p.{r["page"]} {name_of(r)}: 계 {_f(v[3])} / 토사+리핑암+발파암 {_f(sum(v[:3]))} (차이 {_f(v[3] - sum(v[:3]))})'})
    # 소계는 직전 합계 줄 이후의 줄들, 누계·총계는 처음부터 그 합계 줄 앞까지의 줄들
    sums = sorted([('소계', s) for s in table['sub']] + [(s['label'], s) for s in table['tot']], key=lambda x: (x[1]['upto'], x[0] != '소계'))
    last_sub_upto = 0
    n_sums = 0
    for lab, s in sums:
        if lab == '소계':
            part = rows[last_sub_upto:s['upto']]
            last_sub_upto = s['upto']
        else:
            part = rows[:s['upto']]
        for c in range(4):
            tot = sum(r['vals'][c] for r in part)
            n_sums += 1
            if abs(tot - s['vals'][c]) > SUM_TOL + PER_ROW_TOL * len(part):
                findings.append({'kind': 'sum', 'text': f'{label} p.{s["page"]} {lab} {COLS[c]}: 적힌 값 {_f(s["vals"][c])} / 줄 합계 {_f(tot)} (차이 {_f(s["vals"][c] - tot)})'})
    return findings, n_sums


def check_haul(haul):
    findings, n = _check_table(haul, '운반', lambda r: f'번호 {r["no"]}({r["start"]}~{r["end"]})')
    rows = haul['rows']
    for a, b in zip(rows, rows[1:]):
        if b['no'] != a['no'] + 1:
            findings.append({'kind': 'seq', 'text': f'운반 번호가 이어지지 않습니다: p.{a["page"]} 번호 {a["no"]} 다음에 p.{b["page"]} 번호 {b["no"]}'})
        ka, kb = station_key(a['end']), station_key(b['start'])
        if ka != kb:
            findings.append({'kind': 'seq', 'text': f'운반 구간이 끊기거나 겹칩니다: 번호 {a["no"]} 종점 {a["end"]} / 번호 {b["no"]} 시점 {b["start"]}'})
    return findings, n


def check_wide(wide):
    return _check_table(wide, '횡무대', lambda r: f'측점 {r["station"]}')


# ------------------------------------------------------------------ 토공량계산서와 대조
def cross_check(haul_res, ew_res):
    """haul_res: analyze_pages 결과(kind=haul), ew_res: earthwork_check.analyze_pages 결과(토공량계산서). 읽은 값끼리만 대조."""
    out, notes, n = [], [], 0
    summary = {s['path']: s for s in ew_res.get('_summary', [])}
    hrows, wrows = haul_res['_haul']['rows'], haul_res['_wide']['rows']
    htot = (haul_res['_haul']['tot'] or [None])[-1]
    wtot = (haul_res['_wide']['tot'] or [None])[-1]
    cum = ew_res.get('_cumulative') or []
    cum_tab = next((t for t in cum if '누가토량' in t['names'] and '횡방향토' in t['names']), None)
    nugaton = summary.get(('누가토량',))
    if not nugaton:
        notes.append('같이 올린 토공량계산서에서 집계표 누가토량을 찾지 못해 총 운반량 대조를 하지 않았습니다.')
    if htot and nugaton:
        n += 1
        if abs(htot['vals'][3] - nugaton['value']) > SUM_TOL:
            out.append({'kind': 'cross', 'text': f'총 운반량 {_f(htot["vals"][3])}(운반 총계 계) / 토공량계산서 집계표 누가토량 {_f(nugaton["value"])} (차이 {_f(htot["vals"][3] - nugaton["value"])})'})
    fill = summary.get(('누가토량', '흙쌓기'))
    if wtot and not fill:
        notes.append('토공량계산서 집계표에서 누가토량·흙쌓기를 찾지 못해 횡무대 합계 대조를 하지 않았습니다.')
    if fill and not wtot:
        notes.append('횡무대 표에 누계·총계가 없어 집계표 누가토량·흙쌓기와 대조하지 못했습니다.')
    if not cum_tab:
        notes.append('토공량계산서의 누가토량 표(횡방향토 열)를 찾지 못해 횡무대 측점별 대조와 구간 끝 누적 운반량 대조를 하지 않았습니다.')
    if wtot and fill:
        n += 1
        if abs(wtot['vals'][3] - fill['value']) > SUM_TOL:
            out.append({'kind': 'cross', 'text': f'횡무대 합계 {_f(wtot["vals"][3])} / 토공량계산서 집계표 누가토량·흙쌓기 {_f(fill["value"])} (차이 {_f(wtot["vals"][3] - fill["value"])})'})
    if cum_tab and wrows:
        idx = cum_tab['names'].index('횡방향토')
        keys_w = [station_key(r['station']) for r in wrows]
        keys_c = [station_key(r['station']) for r in cum_tab['rows']]
        if len(keys_w) == len(keys_c) and keys_w == keys_c:
            for rw, rc in zip(wrows, cum_tab['rows']):
                n += 1
                if abs(rw['vals'][3] - rc['vals'][idx]) > SUM_TOL:
                    out.append({'kind': 'cross', 'text': f'횡무대 측점 {rw["station"]}: {_f(rw["vals"][3])} / 토공량계산서 누가토량 표 횡방향토 {_f(rc["vals"][idx])} (차이 {_f(rw["vals"][3] - rc["vals"][idx])})'})
        else:
            notes.append(f'횡무대 측점 {len(keys_w)}개와 토공량계산서 누가토량 표 측점 {len(keys_c)}개가 같은 순서로 맞지 않아 측점별 대조는 하지 않았습니다.')
    if cum_tab and hrows and '누가토량' in cum_tab['names']:
        ia = cum_tab['names'].index('누가토량')
        by_sta = {}
        for rc in cum_tab['rows']:
            by_sta.setdefault(station_key(rc['station']), []).append(rc['vals'][ia])
        run = 0.0
        for r in hrows:
            run += r['vals'][3]
            vals = by_sta.get(station_key(r['end']))
            if not vals:
                continue
            n += 1
            if not any(abs(run - v) <= SUM_TOL + PER_ROW_TOL * r['no'] for v in vals):
                out.append({'kind': 'cross', 'text': f'운반 번호 {r["no"]} 종점 {r["end"]}까지 누적 운반량 {_f(run)} / 토공량계산서 그 측점 누가토량 {", ".join(_f(v) for v in vals)}'})
        first, last = hrows[0], hrows[-1]
        ks = [station_key(r['station']) for r in cum_tab['rows']]
        if ks and station_key(first['start']) != ks[0]:
            out.append({'kind': 'cross', 'text': f'운반 첫 시점 {first["start"]} / 토공량계산서 첫 측점 {cum_tab["rows"][0]["station"]}'})
        if ks and station_key(last['end']) != ks[-1]:
            out.append({'kind': 'cross', 'text': f'운반 마지막 종점 {last["end"]} / 토공량계산서 마지막 측점 {cum_tab["rows"][-1]["station"]}'})
    return out, notes, n


# ------------------------------------------------------------------ 전체
def analyze_pages(pages, name, total_pages=None):
    haul, wide, unread = parse_pages(pages)
    findings, n1 = check_haul(haul)
    f2, n2 = check_wide(wide)
    findings += f2
    notes = []
    if total_pages and total_pages > len(pages):
        notes.append(f'PDF가 {total_pages}쪽이라 앞 {len(pages)}쪽만 읽었습니다.')
    if not haul['rows']:
        notes.append('운반 구간 표(번호·시점·종점)를 읽지 못해 운반 표 검산을 하지 못했습니다.')
    elif not haul['tot']:
        notes.append('운반 표에 총계 줄이 없어 전체 합계 검산을 하지 못했습니다.')
    if not wide['rows']:
        notes.append('횡무대 표를 읽지 못했습니다(없거나 서식이 다릅니다).')
    elif not wide['tot']:
        notes.append('횡무대 표에 누계·총계 줄이 없어 전체 합계 검산을 하지 못했습니다.')
    if unread:
        notes.append('읽지 못한 합계 줄: ' + ', '.join(f'p.{p} {t}' for p, t in unread[:4]))
    return {'recognized': True, 'kind': 'haul', 'name': name, 'pages': len(pages), 'findings': findings, 'excel': [],
            'stats': {'haul_rows': len(haul['rows']), 'wide_rows': len(wide['rows']), 'sums': n1 + n2, 'cross': 0},
            'notes': notes, '_haul': haul, '_wide': wide}


def section(r):
    out = [f'\n### {r["name"]} (토량운반계산서)']
    st = r['stats']
    out.append(f'- 검산한 것: 운반 구간 {st["haul_rows"]}개, 횡무대 측점 {st["wide_rows"]}개, 소계·누계·총계 {st["sums"]}건'
               + (f', 토공량계산서와 대조 {st["cross"]}건' if st.get('cross') else ''))
    fs = r['findings']
    if not fs and not st['haul_rows'] and not st['wide_rows']:
        out.append('- ⚠️ 검산할 표를 읽지 못해 확인하지 못했습니다(아래 안내 참고).')
    elif not fs:
        out.append('- ✅ 읽은 범위에서는 틀린 곳을 찾지 못했습니다(읽지 못한 부분은 아래 안내 참고).')
    else:
        out.append(f'- ⚠️ 숫자가 맞지 않는 곳 {len(fs)}건' + (f'(앞 {MAX_FINDINGS}건만 표시)' if len(fs) > MAX_FINDINGS else ''))
        for f in fs[:MAX_FINDINGS]:
            out.append(f'  - {f["text"]}')
    for n in r['notes']:
        out.append(f'- ℹ️ {n}')
    return out
