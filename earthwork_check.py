"""토공량계산서(글자 PDF)를 프로그램이 직접 검산한다. AI 를 쓰지 않는다.

토공량계산 프로그램이 뽑은 PDF 는 측점별 표(거리·면적·체적)와 소계·총계, 토공량집계표로 이뤄진다. 이 모듈은
  ① 각 줄의 체적이 평균단면적법((앞 단면적+이번 단면적)/2 × 거리)과 맞는지,
  ② 소계·총계가 줄들의 합과 맞는지,
  ③ 집계표의 값이 계산서 총계와 같은지, 집계표 상위 항목이 하위 항목의 합과 같은지,
  ④ 누가토량 표의 합계·차인토량·누가토량 흐름이 맞는지,
  ⑤ 집계표의 값이 같이 올린 물량산출서 엑셀 어딘가에 같은 값으로 적혀 있는지
를 확인한다. 사실(숫자 차이)만 적고 원인은 추측하지 않는다. 읽지 못한 표·열은 "확인하지 못함"으로 남긴다.
"""
import math
import re
import unicodedata

import haul_check

MAX_PAGES = 80
MAX_FINDINGS = 40
ROW_TOL_BASE = 0.01                 # 체적은 소수 둘째 자리까지 찍히므로 반올림 오차 하한
AREA_ROUND = 0.05                   # 면적은 소수 첫째 자리까지만 찍히므로 면적마다 최대 ±0.05
SUM_TOL = 0.02                      # 합계끼리 비교할 때 허용(찍힌 자리 반올림)

_NUM = re.compile(r'^-?\d+(?:\.\d+)?$')
_STATION = re.compile(r'^\d+\+\d+(?:\.\d+)?$')


def _sq(s):
    return re.sub(r'[\s\x00]+', '', s or '')


def _wide(line):
    """한글처럼 화면에서 두 칸을 차지하는 글자 뒤에 빈 표시(\0)를 끼워, 글자 위치 = 화면 칸 위치가 되게 한다.
    계산서는 글자 폭이 일정한 글꼴로 찍혀 있어 제목 글자와 숫자 열을 칸 위치로 맞춰야 한다."""
    return ''.join(c + '\x00' if unicodedata.east_asian_width(c) in 'WF' else c for c in line)


def _num(tok):
    return float(tok) if _NUM.match(tok) else None


# ------------------------------------------------------------------ 글자 읽기
# 글꼴에 따라 빈칸·줄표가 모양만 같은 다른 글자로 읽힌다. 줄표를 놓치면 '---- 토사 ----' 같은 묶음 이름과 음수를 못 읽는다(글자 수는 그대로 둔다)
_LOOKALIKE = str.maketrans({'\xa0': ' ', '\xad': '-', '\u2010': '-', '\u2011': '-', '\u2212': '-'})


def read_pdf_pages(path):
    """PDF -> (쪽별 글자 목록, 전체 쪽 수). 글자가 없는 쪽은 빈 문자열. 쪽 수가 한도(MAX_PAGES)를 넘으면 앞부분만 읽는다."""
    import pymupdf
    pages = []
    with pymupdf.open(path) as doc:
        total = len(doc)
        for i, pg in enumerate(doc):
            if i >= MAX_PAGES:
                break
            pages.append((pg.get_text() or '').translate(_LOOKALIKE))
    return pages, total


def looks_like_earthwork(pages):
    blob = ''.join(_sq(p) for p in pages[:3])
    return '토공량계산서' in blob or '토공량집계표' in ''.join(_sq(p) for p in pages) and any(
        '측점' in _sq(p) and '거리' in _sq(p) for p in pages)


# ------------------------------------------------------------------ 제목 줄에서 열 이름 찾기
def _spans_stars(line):
    return [(m.start(), m.end(), _sq(m.group(1))) for m in re.finditer(r'\*+\s*([^*]*?\S)\s*\*+', line)]


def _spans_dash(line):
    return [(m.start(), m.end(), _sq(m.group(1))) for m in re.finditer(r'-{2,}\s*([^-]*?\S)\s*-{2,}', line)]


def _spans_paren(line):
    out, depth, start = [], 0, None
    for i, ch in enumerate(line):
        if ch == '(':
            if depth == 0:
                start = i
            depth += 1
        elif ch == ')' and depth:
            depth -= 1
            if depth == 0:
                out.append((start, i + 1, _sq(line[start + 1:i])))
    return out


def _pick(spans, x, near=0):
    for a, b, t in spans:
        if a <= x <= b:
            return t
    if near:
        best = min(spans, key=lambda s: abs((s[0] + s[1]) / 2 - x), default=None)
        if best and abs((best[0] + best[1]) / 2 - x) <= near:
            return best[2]
    return ''


def _header_cols(line):
    """머리글 줄(_wide 처리한 것)에서 '면적/체적/길이' 낱말의 칸 위치. 측점·거리 뒤의 것만."""
    m0 = re.search(r'거\x00?리', line)
    off = m0.end() if m0 else 0
    return [(m.start() + off, m.end() + off, _sq(m.group())) for m in re.finditer(r'면\x00?적|체\x00?적|길\x00?이', line[off:])]


def _parse_header(lines, h):
    """머리글 줄 번호 h -> 열 묶음 목록 [{'kind', 'key'(조,이름,괄호)}] 또는 None."""
    cols = _header_cols(_wide(lines[h]))
    if len(cols) < 2 or len(cols) % 2:
        return None
    above = [_wide(lines[j]) if j >= 0 else '' for j in (h - 3, h - 2, h - 1)]
    g_sp = _spans_stars(above[0]) or _spans_stars(above[1]) or _spans_stars(above[2])
    n_sp = _spans_dash(above[1]) or _spans_dash(above[0])
    p_sp = _spans_paren(above[2])
    pairs = []
    for k in range(0, len(cols), 2):
        a, b = cols[k], cols[k + 1]
        kind = (a[2], b[2])
        if kind not in (('면적', '체적'), ('길이', '면적')):
            return None
        cx = (a[0] + b[1]) / 2
        key = tuple(t for t in (_pick(g_sp, cx), _pick(n_sp, cx), _pick(p_sp, cx, near=10)) if t)
        pairs.append({'kind': kind, 'key': key})
    return pairs


# ------------------------------------------------------------------ 표 읽기
def _split_nums(rest):
    toks = rest.split()
    vals = [_num(t) for t in toks]
    return None if any(v is None for v in vals) else vals


def _is_sum_line(line, word):
    return _sq(line).startswith(word)


def parse_tables(pages):
    """쪽 -> 측점표(평균단면적) 구간 목록. 각 구간 = {'pairs', 'pages', 'rows', 'subtotals', 'total'}."""
    sections, cur = [], None
    unread = []
    for pno, text in enumerate(pages, 1):
        lines = text.split('\n')
        h = next((i for i, ln in enumerate(lines) if '측' in ln and '점' in ln and '거리' in ln and re.search(r'면적|체적|길이', ln)), None)
        if h is None:
            cur = None
            continue
        pairs = _parse_header(lines, h)
        if pairs is None:
            cur = None
            continue
        sig = tuple((p['kind'], p['key']) for p in pairs)
        if cur is None or cur['sig'] != sig or cur['closed']:
            cur = {'sig': sig, 'pairs': pairs, 'pages': [], 'rows': [], 'subtotals': [], 'total': None, 'closed': False, 'block_start': 0}
            sections.append(cur)
        cur['pages'].append(pno)
        K = len(pairs)
        for j in range(h + 1, len(lines)):
            ln = lines[j]
            if not ln.strip() or set(ln.strip()) <= set('-= '):
                continue
            if _is_sum_line(ln, '소계') or _is_sum_line(ln, '총계'):
                word = '소계' if _is_sum_line(ln, '소계') else '총계'
                vals = _split_nums(re.sub(r'^\s*[소총]\s*계', '', re.sub(r'\s+', ' ', ln).replace('소 계', '소계').replace('총 계', '총계').replace(word, '', 1)))
                if vals is None or len(vals) != 2 * K:
                    unread.append((pno, ln.strip()[:60]))
                    continue
                if word == '소계':
                    cur['subtotals'].append({'page': pno, 'vals': vals, 'rows': (cur['block_start'], len(cur['rows']))})
                    cur['block_start'] = len(cur['rows'])
                else:
                    cur['total'] = {'page': pno, 'vals': vals}
                    cur['closed'] = True
                continue
            toks = ln.split()
            if toks and _STATION.match(toks[0]):
                vals = _split_nums(' '.join(toks[1:]))
                if vals is None or len(vals) != 1 + 2 * K:
                    unread.append((pno, ln.strip()[:60]))
                    continue
                cur['rows'].append({'page': pno, 'station': toks[0], 'dist': vals[0], 'vals': vals[1:]})
    return sections, unread


def parse_cumulative(pages):
    """누가토량 표 -> [{'page', 'names', 'rows'}]. 열 이름이 (토사)(리핑암)... 처럼 괄호로 적힌 표."""
    out = []
    for pno, text in enumerate(pages, 1):
        if '누가토량' not in _sq(text):
            continue
        lines = text.split('\n')
        h = next((i for i, ln in enumerate(lines) if '측' in ln and '점' in ln and '거리' in ln and '누가토량' in _sq(ln)), None)
        if h is None:
            continue
        names = [t for _a, _b, t in _spans_paren(lines[h])]
        if len(names) < 6:
            continue
        rows = []
        for ln in lines[h + 1:]:
            toks = ln.split()
            if toks and _STATION.match(toks[0]):
                vals = _split_nums(' '.join(toks[1:]))
                if vals is not None and len(vals) == 1 + len(names):
                    rows.append({'station': toks[0], 'dist': vals[0], 'vals': vals[1:]})
        if rows:
            out.append({'page': pno, 'names': names, 'rows': rows})
    return out


def parse_summary(pages):
    """토공량집계표 -> [{'path': (이름...), 'value', 'unit', 'page', 'text'}] 들여쓰기 순서대로."""
    out = []
    for pno, text in enumerate(pages, 1):
        if '토공량집계표' not in _sq(text) and not out:
            continue
        stack = {}
        for ln in text.split('\n'):
            m = re.match(r'^\s*([0-9]+\.|[0-9]+\)|[A-Za-z]\.|\*)\s*(.*?)\s*-{3,}\s*(-?[\d.]+)\s*([A-Za-z0-9]+)\s*$', ln)
            if not m:
                continue
            tag, name, val, unit = m.groups()
            lvl = 1 if re.match(r'^[0-9]+\.$', tag) else 2 if tag.endswith(')') else 3
            name = _sq(name)
            v = _num(val)
            if not name or v is None:
                continue
            stack[lvl] = name
            for deeper in [k for k in stack if k > lvl]:
                del stack[deeper]
            path = tuple(stack[k] for k in sorted(stack))
            out.append({'path': path, 'value': v, 'unit': unit.upper(), 'page': pno, 'text': ln.strip()})
    return out


# ------------------------------------------------------------------ 검산
def _fmt(v, d=2):
    return f'{v:,.{d}f}'


def _name(key):
    return '·'.join(key) if key else '(이름 못 읽음)'


def check_rows(sections):
    """① 줄마다 (앞 값 + 이번 값)/2 × 거리 = 둘째 값. ② 소계·총계 = 줄들의 합."""
    findings, n_rows, n_cols, n_sums = [], 0, 0, 0
    for sec in sections:
        rows = sec['rows']
        for k, pr in enumerate(sec['pairs']):
            first_name, second_name = pr['kind']
            for i, r in enumerate(rows):
                a, b = r['vals'][2 * k], r['vals'][2 * k + 1]
                prev = rows[i - 1]['vals'][2 * k] if i else 0.0
                expect = (prev + a) / 2 * r['dist']
                tol = AREA_ROUND * (r['dist']) + ROW_TOL_BASE
                n_cols += 1
                if abs(expect - b) > tol:
                    findings.append({'kind': 'row', 'page': r['page'], 'station': r['station'], 'name': _name(pr['key']),
                                     'text': f'p.{r["page"]} 측점 {r["station"]} {_name(pr["key"])}: {second_name} {_fmt(b)} / 평균단면적법 ({_fmt(prev, 1)}+{_fmt(a, 1)})/2×{r["dist"]:g} = {_fmt(expect)} (차이 {_fmt(b - expect)})'})
            n_rows += len(rows)
            blocks = [(s['rows'][0], s['rows'][1], s['vals'], s['page'], '소계') for s in sec['subtotals']]
            if sec['total'] is not None:
                blocks.append((0, len(rows), sec['total']['vals'], sec['total']['page'], '총계'))
            for lo, hi, vals, page, word in blocks:
                part = rows[lo:hi]
                for idx, (colname, tolbase) in enumerate(((first_name, AREA_ROUND), (second_name, 0.005))):
                    s = sum(r['vals'][2 * k + idx] for r in part)
                    got = vals[2 * k + idx]
                    tol = SUM_TOL + tolbase * len(part)
                    n_sums += 1
                    if abs(s - got) > tol:
                        findings.append({'kind': 'sum', 'page': page, 'name': _name(pr['key']),
                                         'text': f'p.{page} {word} {_name(pr["key"])} {colname}: 적힌 값 {_fmt(got)} / 줄 합계 {_fmt(s)} (차이 {_fmt(got - s)})'})
    return findings, {'rows': sum(len(s['rows']) for s in sections), 'cells': n_cols, 'sums': n_sums}


def check_cumulative(tables):
    findings, n = [], 0
    for t in tables:
        names, rows = t['names'], t['rows']
        if names.count('합계') < 2 or '누가토량' not in names or '차인토량' not in names:
            continue
        i1 = names.index('합계')
        i2 = names.index('합계', i1 + 1)
        ic, ia = names.index('차인토량'), names.index('누가토량')
        for i, r in enumerate(rows):
            v = r['vals']
            n += 1
            cut, fill = sum(v[:i1]), sum(v[i1 + 1:i2])
            checks = [('흙깎기 합계', v[i1], cut, 0.02 * (i1 + 1)), ('흙쌓기 합계', v[i2], fill, 0.02 * (i2 - i1)),
                      ('차인토량', v[ic], v[i1] - v[i2], 0.02)]
            prev = rows[i - 1]['vals'][ia] if i else 0.0
            checks.append(('누가토량', v[ia], prev + v[ic], 0.02))
            for label, got, exp, tol in checks:
                if abs(got - exp) > tol:
                    findings.append({'kind': 'cum', 'page': t['page'], 'name': label,
                                     'text': f'p.{t["page"]} 측점 {r["station"]} {label}: 적힌 값 {_fmt(got)} / 계산 {_fmt(exp)} (차이 {_fmt(got - exp)})'})
    return findings, n


def check_summary(summary, sections, cumulative):
    """집계표: ① 상위 = 하위 합 ② 계산서 총계와 같은지."""
    findings, matched, unmatched = [], 0, []
    by_path = {s['path']: s for s in summary}
    for s in summary:
        kids = [c for c in summary if len(c['path']) == len(s['path']) + 1 and c['path'][:len(s['path'])] == s['path']]
        if kids and s['path'][0] not in ('누가토량',) and all(c['unit'] == s['unit'] for c in kids):
            tot = sum(c['value'] for c in kids)
            if abs(tot - s['value']) > SUM_TOL + 0.005 * len(kids):
                findings.append({'kind': 'sumtab', 'page': s['page'], 'name': '·'.join(s['path']),
                                 'text': f'집계표 p.{s["page"]} {"·".join(s["path"])}: 적힌 값 {_fmt(s["value"])} / 하위 항목 합계 {_fmt(tot)} (차이 {_fmt(s["value"] - tot)})'})
    for sec in sections:
        tot = sec['total']                                  # 소계는 일부 구간의 합일 수 있어 총계가 있을 때만 집계표와 대조한다
        if tot is None:
            continue
        for k, pr in enumerate(sec['pairs']):
            v = tot['vals'][2 * k + 1]
            ent = by_path.get(pr['key'])
            if ent is None:
                if abs(v) > 1e-9:
                    unmatched.append(_name(pr['key']))
                continue
            matched += 1
            tol = SUM_TOL
            if abs(ent['value'] - v) > tol:
                findings.append({'kind': 'tab', 'page': ent['page'], 'name': _name(pr['key']),
                                 'text': f'{_name(pr["key"])}: 집계표 {_fmt(ent["value"])} / 계산서 p.{tot["page"]} 총계 {_fmt(v)} (차이 {_fmt(ent["value"] - v)})'})
    for t in cumulative:
        ent = by_path.get(('누가토량',))
        if ent and t['rows']:
            last = t['rows'][-1]['vals'][t['names'].index('누가토량')] if '누가토량' in t['names'] else None
            if last is not None and abs(ent['value'] - last) > SUM_TOL:
                findings.append({'kind': 'tab', 'page': ent['page'], 'name': '누가토량',
                                 'text': f'누가토량: 집계표 {_fmt(ent["value"])} / 누가토량 표 마지막 줄 {_fmt(last)} (차이 {_fmt(ent["value"] - last)})'})
    return findings, matched, sorted(set(unmatched))


# ------------------------------------------------------------------ 엑셀(물량산출서)에 같은 값이 있는지
def excel_value_index(grids):
    """read_grid 결과들 -> 소수 둘째 자리로 반올림한 값 -> [(파일, 시트, 줄)]."""
    idx = {}
    for fname, grid in grids:
        for sheet, rows, _trunc in grid:
            for rn, cells in rows:
                for v in cells.values():
                    if isinstance(v, float) and math.isfinite(v) and v != 0:
                        idx.setdefault(round(v, 2), []).append((fname, sheet, rn))
    return idx


def compare_excel(summary, index):
    """집계표의 0이 아닌 값마다 엑셀에 같은 값이 있는지. 상위(합계) 항목도 포함."""
    rows = []
    parents = {s['path'][:-1] for s in summary}
    for s in summary:
        if abs(s['value']) < 1e-9 or s['path'][0] == '누가토량' or s['path'] in parents:      # 상위 항목은 하위 합계로 이미 검산했다
            continue
        exact = index.get(round(s['value'], 2))
        verdict, where = '같은 값 없음', ''
        if exact:
            f, sh, rn = exact[0]
            verdict, where = '같은 값 있음', f'{f} "{sh}" {rn}행'
        elif abs(s['value']) >= 100:
            ir = index.get(round(round(s['value']), 2))
            if ir:
                f, sh, rn = ir[0]
                verdict, where = '반올림하면 같음', f'{f} "{sh}" {rn}행'
        rows.append({'path': '·'.join(s['path']), 'value': s['value'], 'unit': s['unit'], 'verdict': verdict, 'where': where})
    return rows


# ------------------------------------------------------------------ 전체
def analyze_pdf(path, name=None, grids=None):
    """PDF 한 개 -> analyze_pages 결과. 읽지 못하면 recognized=False 와 이유."""
    try:
        pages, total = read_pdf_pages(path)
    except Exception as e:
        return {'recognized': False, 'notes': [f'"{name or path}": PDF를 읽지 못했습니다({type(e).__name__}).']}
    return analyze_pages(pages, name or path, grids, total_pages=total)


def analyze_pages(pages, name, grids=None, total_pages=None):
    """쪽별 글자 -> {'recognized', 'findings', 'stats', 'excel', 'notes'}. 토공량계산서가 아니면 recognized=False."""
    notes = []
    if not any(p.strip() for p in pages):
        return {'recognized': False, 'notes': []}
    if haul_check.is_haul(pages):                                   # 토량운반계산서는 표 모양이 달라 따로 읽는다
        return haul_check.analyze_pages(pages, name, total_pages)
    if not looks_like_earthwork(pages):
        return {'recognized': False, 'notes': []}
    sections, unread = parse_tables(pages)
    cumulative = parse_cumulative(pages)
    summary = parse_summary(pages)
    findings, st = check_rows(sections)
    f2, ncum = check_cumulative(cumulative)
    f3, matched, unmatched = check_summary(summary, sections, cumulative)
    findings = findings + f2 + f3
    excel = compare_excel(summary, excel_value_index(grids)) if grids and summary else []
    if unread:
        notes.append(f'읽지 못한 줄 {len(unread)}개(형식이 달라서): ' + ', '.join(f'p.{p} "{t}"' for p, t in unread[:3]))
    if total_pages and total_pages > len(pages):
        notes.append(f'PDF가 {total_pages}쪽이라 앞 {len(pages)}쪽만 읽었습니다(뒤쪽의 표·총계·집계표는 검산하지 않았습니다).')
    if not sections:
        notes.append('측점별 표(면적·체적)를 찾지 못해 줄·소계·총계 검산을 하지 못했습니다.')
    elif any(sec['total'] is None for sec in sections):
        notes.append('총계 줄이 없는 표가 있어 그 표는 집계표와 대조하지 않았습니다.')
    if not cumulative:
        notes.append('누가토량 표를 읽지 못해(없거나 서식이 달라) 누가토량 검산은 하지 않았습니다.')
    if not summary:
        notes.append('토공량집계표를 찾지 못했습니다.')
    if unmatched:
        notes.append('집계표에서 짝을 찾지 못한 계산서 열: ' + ', '.join(unmatched[:8]))
    return {'recognized': True, 'kind': 'earth', 'name': name, 'pages': len(pages), 'findings': findings, 'excel': excel,
            'stats': dict(st, cum_rows=ncum, summary_items=len(summary), tab_matched=matched), 'notes': notes,
            '_summary': summary, '_cumulative': cumulative, '_sections': sections}


def cross_check_all(results):
    """토량운반계산서가 있으면 같이 올린 토공량계산서와 대조해 운반 결과에 덧붙인다(제자리에서 고친다)."""
    hauls = [r for r in results if r.get('kind') == 'haul']
    works = [r for r in results if r.get('kind') == 'earth']
    for h in hauls:
        if not works:
            h['notes'].append('토공량계산서를 같이 올리지 않아 총 운반량·횡무대·누적 운반량을 토공량계산서와 대조하지 못했습니다.')
            continue
        if len(works) > 1:
            h['notes'].append('토공량계산서가 여러 개라 어느 것과 대조할지 정할 수 없어 대조하지 않았습니다.')
            continue
        f, notes, n = haul_check.cross_check(h, works[0])
        h['findings'] = h['findings'] + f
        h['notes'] = h['notes'] + notes
        h['stats']['cross'] = n
    return results


def markdown(results):
    """analyze_pdf 결과들(recognized 만) -> 보고서 글."""
    out = ['## 🏗️ 토공량·토량운반 계산서 검산(프로그램이 직접 계산)',
           '토공량·토량운반 계산서 PDF의 글자를 그대로 읽어 줄별 체적·소계·총계·집계표를 계산해 대조했습니다(AI가 아닙니다). 적힌 숫자끼리의 일치만 확인하며, 단면적 값 자체가 횡단면도와 맞는지는 확인하지 않습니다.']
    for r in results:
        if r.get('kind') == 'haul':
            out.extend(haul_check.section(r))
            continue
        st = r['stats']
        out.append(f'\n### {r["name"]}')
        out.append(f'- 검산한 것: 측점 줄 {st["rows"]:,}개 × 열 {st["cells"]:,}칸, 소계·총계 {st["sums"]:,}건, 누가토량 줄 {st["cum_rows"]:,}개, 집계표 항목 {st["summary_items"]}개(계산서 총계와 짝지은 것 {st["tab_matched"]}개)')
        fs = r['findings']
        if not fs and not st['cells'] and not st['cum_rows']:
            out.append('- ⚠️ 검산할 표를 읽지 못해 확인하지 못했습니다(아래 안내 참고).')
        elif not fs:
            out.append('- ✅ 읽은 범위에서는 틀린 곳을 찾지 못했습니다(읽지 못한 부분은 아래 안내 참고).')
        else:
            out.append(f'- ⚠️ 숫자가 맞지 않는 곳 {len(fs)}건' + (f'(앞 {MAX_FINDINGS}건만 표시)' if len(fs) > MAX_FINDINGS else ''))
            for f in fs[:MAX_FINDINGS]:
                out.append(f'  - {f["text"]}')
        for n in r['notes']:
            out.append(f'- ℹ️ {n}')
        if r['excel']:
            miss = [x for x in r['excel'] if x['verdict'] == '같은 값 없음']
            out.append(f'- 집계표 값을 올린 물량산출서 엑셀과 대조: 0이 아닌 {len(r["excel"])}개 중 같은 숫자 {sum(1 for x in r["excel"] if x["verdict"] == "같은 값 있음")}개(항목 이름은 대조하지 않음), 반올림하면 같은 숫자 {sum(1 for x in r["excel"] if x["verdict"] == "반올림하면 같음")}개, 같은 숫자를 찾지 못함 {len(miss)}개')
            if miss:
                out.append('  | 집계표 항목 | 값 |')
                out.append('  |---|---|')
                for x in miss[:20]:
                    out.append(f'  | {x["path"]} | {_fmt(x["value"])} {x["unit"]} |')
                out.append('  (엑셀이 다른 단위·반올림·합산 방식으로 적혀 있으면 "찾지 못함"이 나올 수 있어 틀렸다는 뜻은 아닙니다.)')
    return '\n'.join(out)
