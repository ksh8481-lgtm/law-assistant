"""내역서·물량산출서(.xlsx)를 코드로 읽어 검산·대조한다(설계도서 검토용). AI가 숫자를 만들지 않는다.

[하는 일]
1. 엑셀의 표를 찾는다: '품명/공종·규격·단위·수량'이 있는 머리줄을 찾고, 재료비·노무비·경비·합계 아래의 단가·금액 칸까지 두 줄 머리글도 읽는다.
2. 내역서 검산(같은 파일 안): 수량 x 단가 = 금액, 재료비+노무비+경비 = 합계, 같은 품목의 단가 불일치, 수량이 없는데 금액이 있는 줄 등.
3. 물량산출서 <-> 내역서 대조: 품명·규격·단위가 같은 항목끼리 수량을 비교(일치 / 차이 / 한쪽에만 있음 / 단위 다름 / 비슷한 이름 추정).
결과는 사실 목록(dict)과 마크다운 표로 돌려주고, 설계도서 검토 보고서에는 AI가 고치지 않은 채로 그대로 붙인다.

[한계 - 화면과 보고서에도 알린다]
- .xls(옛 엑셀)는 읽지 않는다(.xlsx 로 저장 안내). 머리줄을 못 찾은 시트는 건너뛰고 어느 시트를 건너뛰었는지 알린다.
- 내역서는 서식이 제각각이라 머리글 이름으로 칸을 찾는다. 이름이 특이하면 못 찾을 수 있다(그 시트는 '읽지 못함'으로 표시).
- 합계·소계 줄은 계산에서 빼고, 물량산출서에서 같은 품목이 여러 줄이면 수량을 합산한다(줄마다 '계'가 따로 있는 서식은 이중 합산으로 보일 수 있어 결과에 '여러 줄 합산'을 표시한다).
- 법정 경비 요율(산재·고용보험료, 안전관리비 등)은 해마다 고시가 바뀌므로 여기서 판정하지 않는다(숫자를 기억에 의존해 쓰지 않는다).
"""
import difflib
import hashlib
import math
import os
import re
import xml.etree.ElementTree as ET
import zipfile

import project_docs as pd

MAX_ROWS_PER_SHEET = 20000
HEADER_SEARCH_ROWS = 60
LINE_TOL = 1.5          # 줄 금액: 원 단위 절사·반올림 차이 허용(원)
SUM_TOL = 3.5           # 재료비+노무비+경비 = 합계: 세 칸의 절사 차이 허용(원)
PRICE_REL_TOL = 0.005   # 같은 품목 단가 불일치 허용 비율
QTY_ABS_TOL = 0.005     # 수량 일치 허용(소수 둘째 자리 반올림 차이)
QTY_REL_TOL = 0.001
FUZZY_MIN = 0.92        # 비슷한 이름으로 볼 최소 유사도
FUZZY_MAX_PAIRS = 250000  # 짝이 없는 항목끼리 이름 유사도를 비교할 최대 쌍 수(넘으면 건너뛰고 알린다)
LIST_LIMIT = 40         # 마크다운 표에 싣는 줄 수(나머지는 개수만)
MAX_ERROR_CELLS = 1000  # 수식 오류 칸을 모으는 전체 상한(파일이 많아도 메모리·시간이 늘지 않게)
APPLIED_SHEET_RE = re.compile(r'^\s*내역서\s*적용\s*수량\s*$')   # 총괄 파일의 '내역서 적용수량' 시트: 각 공종 집계표의 수량을 내역서용으로 옮겨 적은 시트(2026-12-08 사항지구)

NAME_WORDS = ('품명', '품목', '공종', '명칭', '항목')
GROUP_WORDS = ('재료비', '노무비', '경비', '합계')
TOTAL_ROW_RE = re.compile(r'^(?:소|합|총|중|누|공종별)?계$|합계|소계|총계')


class EstimateError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 말."""


# ------------------------------------------------------------------ 엑셀 읽기(표준 라이브러리)
def _cell_value(c, strings):
    t = c.get('t')
    v = c.find(pd.NS_MAIN + 'v')
    if t == 's':
        idx = int(v.text) if v is not None and (v.text or '').isdigit() else -1
        val = strings[idx] if 0 <= idx < len(strings) else ''
    elif t == 'inlineStr':
        val = ''.join(x.text or '' for x in c.iter(pd.NS_MAIN + 't'))
    elif t == 'str':
        val = (v.text or '') if v is not None else ''
    elif t in ('b', 'e'):
        val = None
    else:
        try:
            f = float(v.text) if v is not None and v.text not in (None, '') else None
        except ValueError:
            f = None
        val = f if f is not None and math.isfinite(f) else None        # NaN·inf 는 숫자로 받지 않는다(계산·표시 중 오류 방지)
    if isinstance(val, str):
        val = re.sub(r'\s+', ' ', val).strip() or None
    return val


def iter_grid(path):
    """[(시트 이름, [(줄 번호, {열 번호: 값})], 줄 수 제한으로 잘렸는지)]. 문자는 str, 숫자는 float. 수식 셀은 저장된 계산값.
    시트 XML 은 한 줄씩 읽고(메모리 절약), 압축을 푼 크기가 한도(project_docs.MAX_XML_BYTES)를 넘으면 읽지 않는다(압축 폭탄 방지)."""
    if str(path).lower().endswith('.xls'):
        raise EstimateError('옛 엑셀(.xls)은 읽지 못합니다. 엑셀에서 [다른 이름으로 저장] -> .xlsx 로 저장해 올려 주세요.')
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise EstimateError('엑셀(.xlsx) 파일이 아니거나 손상되어 읽지 못했습니다.')
    try:
        with z:
            strings = pd._shared_strings(z)
            for name, spath in pd._sheet_list(z):
                if z.getinfo(spath).file_size > pd.MAX_XML_BYTES:
                    raise pd.UnsupportedDoc(f'시트 "{name}"의 데이터가 너무 커서(압축을 풀면 {pd.MAX_XML_BYTES // (1024 * 1024)}MB 초과) 읽지 못했습니다.')
                rows, truncated = [], False
                with z.open(spath) as raw:
                    stream = pd.LimitedStream(raw)
                    for _event, row in ET.iterparse(stream, events=('end',)):
                        if row.tag != pd.NS_MAIN + 'row':
                            continue
                        cells = {}
                        for c in row.findall(pd.NS_MAIN + 'c'):
                            col = pd._col_index(c.get('r'))
                            val = _cell_value(c, strings)
                            if val is not None and col:
                                cells[col] = val
                        try:
                            rn = int(row.get('r'))
                        except (TypeError, ValueError):
                            rn = len(rows) + 1
                        if cells:
                            rows.append((rn, cells))
                        row.clear()                                     # 읽은 줄은 바로 비운다
                        if len(rows) >= MAX_ROWS_PER_SHEET:
                            truncated = True
                            break
                yield name, rows, truncated                        # 시트 하나씩 내보낸다(중복 파일 비교가 앞 시트에서 멈출 수 있게)
    except pd.UnsupportedDoc as e:
        raise EstimateError(str(e))
    except ET.ParseError:
        raise EstimateError('엑셀 안의 데이터를 읽지 못했습니다(파일이 손상됐을 수 있습니다).')


def read_grid(path):
    return list(iter_grid(path))


def to_number(v):
    """셀 값 -> 유한한 float 또는 None. '1,234' / '(500)'(음수) / '-' 를 처리한다. NaN·inf 는 None."""
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    if not isinstance(v, str):
        return None
    s = v.replace(',', '').replace(' ', '').strip()
    if s in ('', '-', '--'):
        return None
    neg = s.startswith('(') and s.endswith(')')
    s = s.strip('()')
    try:
        f = float(s)
    except ValueError:
        return None
    if not math.isfinite(f):
        return None
    return -f if neg else f


# ------------------------------------------------------------------ 표 찾기
def _norm_label(s):
    return re.sub(r'\s+', '', str(s))


def _strings_of(cells):
    return {c: _norm_label(v) for c, v in cells.items() if isinstance(v, str)}


def _is_header_row(cells):
    t = _strings_of(cells)
    has_name = any(any(w in s for w in NAME_WORDS) and len(s) <= 8 for s in t.values())
    has_qty = any(('수량' in s or '물량' in s) and len(s) <= 8 for s in t.values())
    return has_name and has_qty


def _is_label_row(cells):
    """머리글에 속할 수 있는 줄(문자만 있고 숫자 칸이 없다)."""
    return bool(_strings_of(cells)) and not any(isinstance(v, float) for v in cells.values())


HEADER_LABELS = set(NAME_WORDS) | {'규격', '단위', '수량', '물량', '단가', '금액', '비고', '구분'}


def _is_group_word(v):
    return any(v == g or (v.startswith(g) and len(v) <= len(g) + 1) for g in GROUP_WORDS)


def _is_title_row(cells):
    """표 제목 줄('수량집계표', '(단위: 원)' 같은 글자만 있고 묶음 머리글(재료비 등)도, 머리글 이름 그 자체('규격' 등)도 없다).
    머리글 위 줄로 합치면 '수량집계표공종'처럼 품명 칸 이름에 '수량'이 섞여 표를 못 찾는다(2026-12-07 사항지구 물량산출서 집계표에서 확인)."""
    t = list(_strings_of(cells).values())
    return bool(t) and not any(_is_group_word(v) or v in HEADER_LABELS for v in t)


def _forward_fill(cells, max_col):
    """묶음 머리글(재료비·노무비·경비·합계)은 병합 칸이라 첫 칸에만 값이 있다 -> 다음 글자가 나올 때까지 오른쪽의 빈 칸에 이어 붙인다.
    같은 줄에 '품명·수량' 같은 다른 머리글이 있어도 묶음 이름만 이어 붙인다."""
    out, group = {}, None
    for c in range(1, max_col + 1):
        v = _norm_label(cells[c]) if c in cells and isinstance(cells[c], str) else None
        if v:
            group = v if any(v == g or v.startswith(g) for g in GROUP_WORDS) and len(v) <= 6 else None
            out[c] = v
        else:
            out[c] = group                                          # 빈 칸: 앞의 묶음 이름을 이어받는다(없으면 None)
    return out


def find_tables(rows):
    """한 시트에서 머리줄 위치를 찾아 칸 대응을 만든다. 못 찾으면 []."""
    tables = []
    i = 0
    while i < min(len(rows), HEADER_SEARCH_ROWS + 200):
        rn, cells = rows[i]
        # 머리글이 한 줄에 다 있는 경우 + '품명'과 '수량'이 서로 붙어 있는 두 줄에 나뉘어 있는 경우(병합하지 않은 서식)
        split = (i < HEADER_SEARCH_ROWS and not _is_header_row(cells) and _is_label_row(cells) and i + 1 < len(rows)
                 and rows[i + 1][0] == rn + 1 and _is_label_row(rows[i + 1][1])
                 and _is_header_row({(k, c): v for k, row_cells in enumerate((cells, rows[i + 1][1])) for c, v in row_cells.items()}))
        if i < HEADER_SEARCH_ROWS and (_is_header_row(cells) or split):
            band = [i, i + 1] if split else [i]
            # 위 한 줄(묶음 머리글)과 아래 두 줄(단가/금액 머리글)까지 머리글로 본다
            if i > 0 and _is_label_row(rows[i - 1][1]) and rows[i - 1][0] >= rn - 2 and not _is_title_row(rows[i - 1][1]):
                band.insert(0, i - 1)
            for j in (band[-1] + 1, band[-1] + 2):
                if j < len(rows) and _is_label_row(rows[j][1]) and rows[j][0] <= rows[band[-1]][0] + 1 and \
                        any(w in s for s in _strings_of(rows[j][1]).values() for w in ('단가', '금액', '합계')):
                    band.append(j)
            max_col = max(max(rows[b][1]) for b in band)
            labels = {c: '' for c in range(1, max_col + 1)}
            for b in band:
                cells_b = rows[b][1]
                filled = _forward_fill(cells_b, max_col)
                for c in range(1, max_col + 1):
                    if filled.get(c):
                        labels[c] += filled[c]
            cols = _classify_columns(labels)
            if cols.get('name') and cols.get('qty'):
                end = band[-1]
                tables.append({'header_index': i, 'data_start': end + 1, 'columns': cols, 'labels': labels})
                i = end + 1
                continue
        i += 1
    return tables


def _classify_columns(labels):
    cols = {'name': None, 'spec': None, 'unit': None, 'qty': None, 'price': {}, 'amount': {}}
    for c, lab in sorted(labels.items()):
        if not lab:
            continue
        if cols['name'] is None and any(w in lab for w in NAME_WORDS) and '수량' not in lab and '단가' not in lab and '금액' not in lab:
            cols['name'] = c
        elif cols['spec'] is None and '규격' in lab:
            cols['spec'] = c
        elif cols['unit'] is None and '단위' in lab:
            cols['unit'] = c
        elif cols['qty'] is None and ('수량' in lab or '물량' in lab) and '단가' not in lab and '금액' not in lab:
            cols['qty'] = c
        else:
            group = next((g for g in GROUP_WORDS if g in lab), None)
            if '단가' in lab:
                cols['price'].setdefault(group or '합계', c)
            elif '금액' in lab:
                cols['amount'].setdefault(group or '합계', c)
            elif lab in GROUP_WORDS and group:                     # '합계' 한 칸뿐인 단순 서식
                cols['amount'].setdefault(group, c)
    return cols


def parse_table(rows, table):
    """표의 데이터 줄들을 dict 목록으로."""
    cols = table['columns']
    out = []
    for rn, cells in rows[table['data_start']:]:
        if _is_header_row(cells):                                  # 다음 표의 머리글이 시작되면 여기서 끝
            break
        name = cells.get(cols['name'])
        name = str(name).strip() if name is not None else ''
        qty = to_number(cells.get(cols['qty'])) if cols['qty'] else None
        if not name and qty is None:
            continue
        row = {
            'row': rn, 'name': name,
            'spec': str(cells.get(cols['spec'])).strip() if cols['spec'] and cells.get(cols['spec']) is not None else '',
            'unit': str(cells.get(cols['unit'])).strip() if cols['unit'] and cells.get(cols['unit']) is not None else '',
            'qty': qty,
            'price': {g: to_number(cells.get(c)) for g, c in cols['price'].items()},
            'amount': {g: to_number(cells.get(c)) for g, c in cols['amount'].items()},
        }
        row['is_total'] = bool(TOTAL_ROW_RE.search(_norm_label(name))) if name else False
        # 공종 제목·소계 줄: 단위와 수량이 없는데(또는 수량 0) 하위 항목의 합계 금액만 들어 있다(실제 내역서 '가.토 공', '1.횡 배 수 관' 등).
        # 항목이 아니므로 줄 검산·수량 대조에서 뺀다(2026-12-05 실제 내역서로 확인: 이 줄 때문에 오탐 330건이 났다).
        if not row['is_total'] and name and not row['unit'] and qty in (None, 0.0) and any((v or 0) != 0 for v in row['amount'].values()):
            row['is_total'] = True
            row['is_heading'] = True
        out.append(row)
    return out


def load_tables(path):
    """(표 목록, 건너뛴 시트 안내 목록). 표 = {'sheet', 'rows', 'columns'}"""
    tables, skipped = [], []
    for sheet, rows, truncated in read_grid(path):
        if '목록' in sheet:                                            # '단가산출 목록' 같은 색인 시트(호표 목록)는 항목이 아니다
            continue
        found = find_tables(rows)
        if not found:
            if rows and len(rows) >= 5:
                skipped.append(f'{sheet}(품명·수량 머리글을 찾지 못함)')
            continue
        for t in found:
            parsed = parse_table(rows, t)
            data = [r for r in parsed if not r['is_total']]
            if len(data) >= 1:
                tables.append({'sheet': sheet, 'rows': parsed, 'columns': t['columns'], 'truncated': truncated})
    return tables, skipped


# ------------------------------------------------------------------ 내역서 검산
def check_estimate(tables):
    """내역서 안에서 코드로 확인 가능한 오류 목록(사실만)."""
    findings = []
    for t in tables:
        by_key = {}
        for r in t['rows']:
            if r['is_total']:
                continue
            q, pr, am = r['qty'], r['price'], r['amount']
            where = {'sheet': t['sheet'], 'row': r['row'], 'name': r['name'], 'spec': r['spec']}
            comps = [g for g in ('재료비', '노무비', '경비') if pr.get(g) is not None and am.get(g) is not None]
            factor = 0.01 if r['unit'].strip() == '%' else 1.0         # 요율 줄(부가가치세·조달수수료 등)은 수량 칸이 % 값이다(10 = 10%)
            note = ' x 1/100(요율)' if factor != 1.0 else ''
            if q is not None:
                for g in comps:
                    if not pr[g]:                                     # 단가가 0·빈 칸: 금액만 적은 집계 줄(총공사비집계표 등) - 검산 대상이 아니다
                        continue
                    exp = q * pr[g] * factor
                    if abs(exp - am[g]) > LINE_TOL:
                        findings.append({**where, 'kind': '금액 불일치', 'detail': f'{g}: 수량 {fmt(q)} x 단가 {fmt(pr[g])}{note} = {fmt(exp)}, 기재 금액 {fmt(am[g])} (차이 {fmt(am[g] - exp)}원)'})
                tp, ta = pr.get('합계'), am.get('합계')
                if tp and ta is not None:
                    exp = q * tp * factor
                    if abs(exp - ta) > SUM_TOL:
                        findings.append({**where, 'kind': '금액 불일치', 'detail': f'합계: 수량 {fmt(q)} x 합계단가 {fmt(tp)}{note} = {fmt(exp)}, 기재 금액 {fmt(ta)} (차이 {fmt(ta - exp)}원)'})
            parts = [am[g] for g in ('재료비', '노무비', '경비') if am.get(g) is not None]
            if len(parts) >= 2 and am.get('합계') is not None and any(parts) and abs(sum(parts) - am['합계']) > SUM_TOL:
                findings.append({**where, 'kind': '합계 불일치', 'detail': f'재료비+노무비+경비 = {fmt(sum(parts))}, 기재 합계 {fmt(am["합계"])} (차이 {fmt(am["합계"] - sum(parts))}원)'})
            total_amount = am.get('합계')
            if (q is None or q == 0) and total_amount not in (None, 0.0) and r['name']:
                findings.append({**where, 'kind': '수량 없음', 'detail': f'수량이 비어 있거나 0인데 금액 {fmt(total_amount)}이(가) 있습니다.'})
            if q is not None and q < 0:
                findings.append({**where, 'kind': '음수 수량', 'detail': f'수량 {fmt(q)}'})
            tprice = pr.get('합계')
            if tprice is None and comps:
                tprice = sum(pr[g] for g in comps)
            # 같은 이름이어도 '식'(일식)·'%'(요율) 줄은 줄마다 금액·기준 금액이 다른 것이 정상이라 단가 일치 검사에서 뺀다
            if r['name'] and tprice is not None and q and r['unit'].strip() not in ('식', '%'):
                by_key.setdefault(norm_key(r), []).append((r, tprice))
        for key, items in by_key.items():
            prices = [p for _, p in items]
            lo, hi = min(prices), max(prices)
            if len(items) >= 2 and hi > 0 and (hi - lo) / hi > PRICE_REL_TOL:
                r0 = items[0][0]
                rows_txt = ', '.join(f'{r["row"]}행 {fmt(p)}원' for r, p in items[:6])
                findings.append({'sheet': t['sheet'], 'row': r0['row'], 'name': r0['name'], 'spec': r0['spec'],
                                 'kind': '같은 품목 단가 다름', 'detail': f'같은 품명·규격·단위인데 단가가 서로 다릅니다: {rows_txt}'})
    return findings


def estimate_coverage(tables):
    """검산이 실제로 얼마나 가능했는지(열을 못 찾아 검산하지 못한 것을 '이상 없음'으로 오해하지 않게)."""
    rows = line_checked = sum_checked = 0
    unpriced_sheets = []
    for t in tables:
        t_rows = t_checked = 0
        for r in t['rows']:
            if r['is_total'] or not r['name']:
                continue
            rows += 1
            t_rows += 1
            q, pr, am = r['qty'], r['price'], r['amount']
            comps = [g for g in ('재료비', '노무비', '경비') if pr.get(g) and am.get(g) is not None]
            if q is not None and (comps or (pr.get('합계') and am.get('합계') is not None)):
                line_checked += 1
                t_checked += 1
            parts = [am[g] for g in ('재료비', '노무비', '경비') if am.get(g) is not None]
            if len(parts) >= 2 and am.get('합계') is not None and any(parts):
                sum_checked += 1
        if t_rows and not t_checked:
            unpriced_sheets.append(t['sheet'])
    return {'rows': rows, 'line_checked': line_checked, 'sum_checked': sum_checked, 'unpriced_sheets': unpriced_sheets}


# ------------------------------------------------------------------ 물량산출서 <-> 내역서 대조
def norm_text(s):
    s = str(s or '').lower()
    s = (s.replace('㎥', 'm3').replace('㎡', 'm2').replace('m³', 'm3').replace('m²', 'm2')
          .replace('㎏', 'kg').replace('㎜', 'mm').replace('㎝', 'cm').replace('㎞', 'km'))
    return re.sub(r'[\s()\[\]{}「」『』·ㆍ,\.\-_/*]', '', s)


NUMBERING_RE = re.compile(r'^\s*(?:[a-z가나다라마바사아자차카타파하](?:-\d+)?[.)]\s+|[a-z]-\d+\s+|\d+(?:-\d+)?[.)](?!\d)\s*)')     # 소문자·가나다 순번 글자 뒤에는 공백이 있어야 번호다(대문자 코드 'P.C관'·'A-1 옹벽'·'H-100'은 이름의 일부)


def strip_numbering(name):
    """항목 이름 앞의 순번('a. ', 'b-2 ', '1) ')을 뗀다. 내역서는 번호를 붙이고 물량산출서는 안 붙여 같은 항목이 짝지어지지 않았다(2026-12-07 사항지구)."""
    n = NUMBERING_RE.sub('', str(name or ''), count=1)
    return n if n.strip() else str(name or '')


def norm_key(r):
    return (norm_text(r['name']), norm_text(r['spec']), norm_text(r['unit']))


def _bare_key(item):
    """순번을 뗀 키(같은 이름으로 못 짝지은 것만 이 키로 다시 짝짓는다. 처음부터 쓰면 번호만 다른 같은 이름 줄이 합산된다)."""
    return (norm_text(strip_numbering(item['name'])), norm_text(item['spec']), norm_text(item['unit']))


def aggregate(tables):
    """품목(이름·규격·단위)별 수량 합계. 같은 품목이 여러 줄이면 합산하고 줄 수를 기록한다."""
    agg = {}
    for t in tables:
        for r in t['rows']:
            if r['is_total'] or not r['name'] or r['qty'] is None or r['unit'].strip() == '%':      # 요율 줄은 수량이 아니라 % 값이다
                continue
            k = norm_key(r)
            a = agg.setdefault(k, {'name': r['name'], 'spec': r['spec'], 'unit': r['unit'], 'qty': 0.0, 'lines': 0, 'where': f'{t["sheet"]} {r["row"]}행'})
            a['qty'] += r['qty']
            a['lines'] += 1
    return agg


def _qty_equal(a, b):
    d = abs(a - b)
    return d <= QTY_ABS_TOL or d <= QTY_REL_TOL * max(abs(a), abs(b))


def compare_quantities(est_tables, qty_tables):
    """내역서(est)와 물량산출서(qty)의 수량 대조. 결과는 분류별 목록."""
    est = aggregate(est_tables)
    applied = [t for t in qty_tables if APPLIED_SHEET_RE.search(t['sheet'])]
    applied_info = None
    if applied:
        # '내역서 적용수량' 시트는 각 공종 집계표 수량을 내역서용으로 옮겨 적은 시트다. 그 시트에 있는 품목은 그 시트 값만 쓰고
        # 원본 집계표와 더하지 않는다(같은 수량이 두 번 합산돼 2배·3배 차이로 나왔다).
        qa = aggregate(applied)
        qo = aggregate([t for t in qty_tables if not APPLIED_SHEET_RE.search(t['sheet'])])
        qty = dict(qo)
        qty.update(qa)
        applied_info = {'sheets': sorted({f'{t.get("file", "")} / {t["sheet"]}' for t in applied}), 'items': len(qa), 'replaced': len(set(qa) & set(qo))}
    else:
        qty = aggregate(qty_tables)
    res = {'equal': [], 'diff': [], 'unit_diff': [], 'similar': [], 'only_estimate': [], 'only_quantity': [], 'applied': applied_info}
    used_q = set()
    est_rest = []
    for k, e in est.items():
        q = qty.get(k)
        if q is not None:
            used_q.add(k)
            (res['equal'] if _qty_equal(e['qty'], q['qty']) else res['diff']).append(_pair(e, q))
        else:
            est_rest.append((k, e))
    # 내역서만 순번('a. ', 'b-2 ')을 붙이는 서식: 같은 이름으로 못 짝지은 것 중, 순번을 떼면 양쪽에 정확히 하나씩일 때만 짝짓는다
    bare_e, bare_q = {}, {}
    for k, e in est_rest:
        bare_e.setdefault(_bare_key(e), []).append((k, e))
    for k, q in qty.items():
        if k not in used_q:
            bare_q.setdefault(_bare_key(q), []).append((k, q))
    est_rest2 = []
    for k, e in est_rest:
        bk = _bare_key(e)
        if len(bare_e[bk]) == 1 and len(bare_q.get(bk, [])) == 1 and bare_q[bk][0][0] not in used_q:
            kq, q = bare_q[bk][0]
            used_q.add(kq)
            (res['equal'] if _qty_equal(e['qty'], q['qty']) else res['diff']).append(_pair(e, q))
        else:
            est_rest2.append((k, e))
    est_rest = est_rest2
    # 단위만 다른 경우(이름+규격 같음)
    by_ns = {}
    for k, q in qty.items():
        if k not in used_q:
            by_ns.setdefault(k[:2], []).append((k, q))
    still = []
    for k, e in est_rest:
        cand = [(kq, q) for kq, q in by_ns.get(k[:2], []) if kq not in used_q]
        if len(cand) == 1:
            used_q.add(cand[0][0])
            res['unit_diff'].append(_pair(e, cand[0][1]))
        else:
            still.append((k, e))
    # 비슷한 이름(오타·표기 차이) - 확신하지 않는다: '추정'으로만 표시
    # 단위가 같을 때만 짝짓고(단위가 다르면 서로 다른 항목으로 남겨 보여 준다), 입력 순서와 무관하게 유사도가 가장 높은 쌍부터 1:1 로 짝짓는다.
    rest_q = [(kq, q) for kq, q in qty.items() if kq not in used_q]
    res['fuzzy_skipped'] = False
    if len(still) * len(rest_q) > FUZZY_MAX_PAIRS:                 # 항목이 아주 많으면 비교 횟수가 폭발하므로 건너뛰고 알린다
        res['fuzzy_skipped'] = bool(still and rest_q)
        res['only_estimate'] = [e for _k, e in still]
    else:
        cands = []
        for ei, (k, e) in enumerate(still):
            for qi, (kq, q) in enumerate(rest_q):
                if k[2] != kq[2]:
                    continue
                sm = difflib.SequenceMatcher(None, k[0] + '|' + k[1], kq[0] + '|' + kq[1])
                if sm.real_quick_ratio() < FUZZY_MIN or sm.quick_ratio() < FUZZY_MIN:
                    continue
                r = sm.ratio()
                if r >= FUZZY_MIN:
                    cands.append((-r, ei, qi))
        cands.sort()
        taken_e, taken_q = set(), set()
        for neg_r, ei, qi in cands:
            if ei in taken_e or qi in taken_q:
                continue
            taken_e.add(ei)
            taken_q.add(qi)
            p = _pair(still[ei][1], rest_q[qi][1])
            p['similarity'] = round(-neg_r, 2)
            res['similar'].append(p)
            used_q.add(rest_q[qi][0])
        res['only_estimate'] = [e for ei, (_k, e) in enumerate(still) if ei not in taken_e]
    res['only_quantity'] = [q for k, q in qty.items() if k not in used_q]
    return res


def _pair(e, q):
    diff = e['qty'] - q['qty']
    base = max(abs(e['qty']), abs(q['qty'])) or 1.0
    return {'name': e['name'], 'spec': e['spec'], 'name_qty': q['name'], 'spec_qty': q['spec'], 'unit_est': e['unit'], 'unit_qty': q['unit'],
            'qty_est': e['qty'], 'qty_qty': q['qty'], 'diff': diff, 'diff_pct': diff / base * 100.0,
            'lines_est': e['lines'], 'lines_qty': q['lines'], 'where_est': e['where'], 'where_qty': q['where']}


# ------------------------------------------------------------------ 보고서 글
def fmt(n):
    if n is None or not math.isfinite(n):
        return '-'
    if abs(n - round(n)) < 1e-9:
        return f'{int(round(n)):,}'
    return f'{n:,.3f}'.rstrip('0').rstrip('.')


def _md_cell(s):
    return str(s).replace('|', '/').replace('\n', ' ').strip()


def _path_name(p):
    path = p['path'] if isinstance(p, dict) else p
    return (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(path))


def _path_of(p):
    return p['path'] if isinstance(p, dict) else p


def _sheet_names(path):
    with zipfile.ZipFile(path) as z:
        return tuple(n for n, _ in pd._sheet_list(z))


def _sheet_hashes(path):
    """시트 하나씩 (이름, 값 해시, 줄 수 제한으로 잘렸는지)를 내보낸다. 한 번에 시트 하나만 메모리에 둔다(해시를 줄마다 흘려 넣는다)."""
    for name, rows, truncated in iter_grid(path):
        h = hashlib.sha1(repr((name, truncated)).encode('utf-8', 'surrogatepass'))
        for rn, cells in rows:
            blob = repr((rn, sorted(cells.items()))).encode('utf-8', 'surrogatepass')
            h.update(len(blob).to_bytes(8, 'big') + blob)                              # 길이를 붙여 줄 경계가 섞이지 않게
        yield name, h.hexdigest(), truncated


def _same_content(path_a, path_b):
    """두 엑셀의 모든 시트(이름·줄 번호·칸 값)가 같으면 True. 첫 번째로 다른 시트에서 멈춘다(서로 다른 파일은 보통 첫 시트 하나만 읽는다).
    줄 수 제한으로 잘린 시트가 있으면(뒤쪽을 비교하지 못했으므로) 같다고 하지 않는다."""
    ga, gb = _sheet_hashes(path_a), _sheet_hashes(path_b)
    try:
        for a, b in zip(ga, gb):
            if a[2] or b[2] or a[:2] != b[:2]:
                return False
        return True
    finally:
        ga.close()
        gb.close()


def drop_duplicate_files(label, paths, notes):
    """내용이 완전히 같은 엑셀(같은 파일의 .xlsx·.xlsm 두 벌, 복사본)은 한 번만 읽는다. 둘 다 읽으면 수량이 두 배로 합산되고 수식 오류 칸도 두 번 나온다
    (2026-12-08 사항지구: .xlsm 과 .xlsx 를 함께 올려 수량 차이가 2배·4배로 나왔다). 시트 이름 목록이 같은 파일끼리만 값을 비교한다.
    같은 이름(확장자만 다름)인데 값이 달라 둘 다 읽는 경우는 알린다."""
    cand = {}
    for i, p in enumerate(paths):
        path, name = _path_of(p), _path_name(p)
        if not (name.lower().endswith(('.xlsx', '.xlsm')) or str(path).lower().endswith(('.xlsx', '.xlsm'))):
            continue
        try:
            cand.setdefault(_sheet_names(path), []).append(i)
        except Exception:
            continue                                                # 못 읽는 파일은 여기서 판단하지 않는다(뒤에서 사유를 알린다)
    drop = {}
    for idxs in cand.values():
        kept = []
        for i in idxs:
            first = None
            for k in kept:
                try:
                    if _same_content(_path_of(paths[k]), _path_of(paths[i])):
                        first = k
                        break
                except Exception as e:
                    notes.append(f'{label} "{_path_name(paths[i])}": 같은 내용의 파일인지 확인하지 못했습니다({type(e).__name__}). 같은 파일을 두 번 올렸다면 수량이 두 배로 보일 수 있습니다.')
            if first is None:
                kept.append(i)
            else:
                drop[i] = first
    for i, first in sorted(drop.items()):
        notes.append(f'{label} "{_path_name(paths[i])}": 이미 읽은 "{_path_name(paths[first])}"와 내용이 완전히 같아 한 번만 읽었습니다(같은 파일을 두 번 읽으면 수량이 두 배로 합산됩니다).')
    out = [p for i, p in enumerate(paths) if i not in drop]
    stems = {}
    for p in out:
        nm = _path_name(p)
        if nm.lower().endswith(('.xlsx', '.xlsm')):
            stems.setdefault(os.path.splitext(nm)[0].strip().lower(), []).append(nm)
    for names in stems.values():
        if len(names) >= 2:
            notes.append(f'{label} "{names[0]}" 과 "{names[1]}"는 이름이 같고 확장자만 다른데 내용이 달라 둘 다 읽었습니다. 같은 파일을 두 번 올린 것이라면 수량이 합산돼 두 배로 보이니 한 벌만 올려 주세요.')
    return out


def analyze(estimate_paths, quantity_paths):
    """내역서·물량산출서 엑셀 경로 목록 -> 결과 dict. 읽을 수 있는 표가 없으면 notes 에 이유만 담는다."""
    notes, est_tables, qty_tables, unreadable = [], [], [], set()
    try:
        estimate_paths = drop_duplicate_files('내역서', estimate_paths, notes)
    except Exception as e:                                          # 중복 찾기가 실패해도 검토는 계속한다(중복이 그대로 읽힐 수 있음)
        notes.append(f'내역서에서 같은 내용의 파일 찾기 중 오류가 나 건너뛰었습니다({type(e).__name__}). 같은 파일을 두 번 올렸다면 수량이 두 배로 보일 수 있습니다.')
    try:
        quantity_paths = drop_duplicate_files('물량산출서', quantity_paths, notes)
    except Exception as e:
        notes.append(f'물량산출서에서 같은 내용의 파일 찾기 중 오류가 나 건너뛰었습니다({type(e).__name__}). 같은 파일을 두 번 올렸다면 수량이 두 배로 보일 수 있습니다.')
    for label, paths, bucket in (('내역서', estimate_paths, est_tables), ('물량산출서', quantity_paths, qty_tables)):
        for p in paths:
            path = p['path'] if isinstance(p, dict) else p
            name = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(path))
            if not name.lower().endswith(('.xlsx', '.xlsm')) and not str(path).lower().endswith(('.xlsx', '.xlsm')):
                if name.lower().endswith('.xls'):
                    notes.append(f'{label} "{name}": 옛 엑셀(.xls)이라 코드 대조를 하지 못했습니다(.xlsx 로 저장해 올리면 대조합니다).')
                continue
            try:
                tabs, skipped = load_tables(path)
            except EstimateError as e:
                notes.append(f'{label} "{name}": {e}')
                unreadable.add(name)
                continue
            except Exception as e:                                  # 손상·특이 서식은 검토 전체를 막지 않는다
                notes.append(f'{label} "{name}": 엑셀을 읽는 중 오류가 나 코드 대조를 건너뜁니다({type(e).__name__}).')
                unreadable.add(name)
                continue
            for t in tabs:
                t['file'] = name
            bucket.extend(tabs)
            if skipped:
                notes.append(f'{label} "{name}": 다음 시트는 표를 찾지 못해 건너뛰었습니다 - ' + ', '.join(skipped[:6]))
            if not tabs:
                notes.append(f'{label} "{name}": 품명·규격·단위·수량 머리글이 있는 표를 찾지 못했습니다.')
    for label, tabs in (('내역서', est_tables), ('물량산출서', qty_tables)):
        for t in tabs:
            if t.get('truncated'):
                notes.append(f'{label} "{t.get("file", "")}" 시트 "{t["sheet"]}": 줄이 {MAX_ROWS_PER_SHEET:,}줄을 넘어 앞부분만 읽었습니다(뒤쪽 항목은 검산·대조에서 빠졌습니다).')
    result = {'notes': notes, 'estimate_tables': len(est_tables), 'quantity_tables': len(qty_tables),
              'estimate_findings': [], 'coverage': None, 'compare': None, 'matrix': None, 'errors': [], 'errors_truncated': False}
    try:                                                            # 엑셀이 #REF! 등으로 저장한 수식 오류 칸(내역서·물량산출서 모두, 표로 못 읽은 시트 포함)
        import formula_errors
        for label, paths in (('내역서', estimate_paths), ('물량산출서', quantity_paths)):
            for p in paths:
                epath = p['path'] if isinstance(p, dict) else p
                ename = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(epath))      # 서버 임시 경로가 보고서에 나오지 않게 이름만
                if not (ename.lower().endswith(('.xlsx', '.xlsm')) or str(epath).lower().endswith(('.xlsx', '.xlsm'))):
                    continue
                if ename in unreadable:
                    continue                                        # 읽지 못한 사유는 위에서 이미 알렸다
                if len(result['errors']) >= MAX_ERROR_CELLS:
                    result['errors_truncated'] = True
                    break
                try:
                    cells, cut, big = formula_errors.find_error_cells(epath)
                except Exception as e:
                    notes.append(f'{label} "{ename}": 수식 오류 칸을 찾지 못했습니다({type(e).__name__}).')
                    continue
                result['errors'] += [dict(x, file=ename) for x in cells]
                result['errors_truncated'] = result['errors_truncated'] or cut
                if big:
                    notes.append(f'{label} "{ename}": 다음 시트는 너무 커서 수식 오류 칸을 찾지 못했습니다 - ' + ', '.join(big[:6]))
    except Exception as e:
        notes.append(f'엑셀 수식 오류 칸 찾기 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    try:                                                            # 공종 세부를 열로 펼친 집계표(품명·수량 표가 아니라서 위에서 못 읽은 시트)의 칸 합계·할증·시트 간 이월 검산
        import quantity_matrix
        qgrids = []
        for p in quantity_paths:
            qpath = p['path'] if isinstance(p, dict) else p
            qname = (p.get('name') if isinstance(p, dict) else None) or os.path.basename(str(qpath))
            if qname.lower().endswith(('.xlsx', '.xlsm')) or str(qpath).lower().endswith(('.xlsx', '.xlsm')):
                try:
                    qgrids.append((qname, read_grid(qpath)))
                except Exception:
                    pass                                            # 읽지 못한 사유는 위에서 이미 알렸다
        result['matrix'] = quantity_matrix.analyze(qgrids) if qgrids else None
    except Exception as e:
        notes.append(f'물량산출서 펼친 집계표 검산 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    try:                                                            # 어떤 값이 들어와도 검토 전체가 아니라 이 단계만 건너뛰고 이유를 알린다
        if est_tables:
            result['estimate_findings'] = check_estimate(est_tables)
            result['coverage'] = estimate_coverage(est_tables)
        if est_tables and qty_tables:
            result['compare'] = compare_quantities(est_tables, qty_tables)
    except Exception as e:
        notes.append(f'검산·대조 계산 중 오류가 나 일부 결과가 빠졌습니다({type(e).__name__}).')
    try:
        result['markdown'] = to_markdown(result)
    except Exception as e:
        result['markdown'] = '- ⚠️ 검산·대조 결과를 표로 만드는 중 오류가 나 표시하지 못했습니다(' + type(e).__name__ + '). AI 검토 결과만 제공합니다.'
    return result


def to_markdown(res, limit=LIST_LIMIT):
    lines = []
    if not res['estimate_tables'] and not res['quantity_tables'] and not res.get('matrix') and not res.get('errors'):
        if res['notes']:
            return '\n'.join('- ' + n for n in res['notes'])
        return ''
    lines.append('내역서·물량산출서를 **프로그램이 직접 계산·대조**한 결과입니다(AI 추정이 아님). 엑셀에 적힌 값 그대로를 비교했고, 서식이 특이하면 항목을 놓칠 수 있습니다.')
    for n in res['notes']:
        lines.append('- ⚠️ ' + n)
    # 1) 내역서 검산
    if res['estimate_tables']:
        f = res['estimate_findings']
        cov = res.get('coverage') or {'rows': 0, 'line_checked': 0, 'sum_checked': 0, 'unpriced_sheets': []}
        lines.append('')
        lines.append(f'**① 내역서 검산** (표 {res["estimate_tables"]}개, 품목 {cov["rows"]:,}줄)')
        if cov['rows'] and not cov['line_checked']:
            lines.append('- ⚠️ **금액 검산을 하지 못했습니다.** 수량·단가·금액 칸을 짝지어 읽지 못했습니다(머리글에 "단가"·"금액"이 들어 있어야 합니다). 아래 "이상 없음"이 아니라 "검산 못 함"입니다.')
        elif cov['unpriced_sheets']:
            lines.append('- ⚠️ 다음 시트는 단가·금액 칸을 읽지 못해 금액 검산에서 빠졌습니다: ' + ', '.join(cov['unpriced_sheets'][:6]))
        if cov['rows'] and cov['line_checked']:
            lines.append(f'- 금액(수량×단가) 검산 {cov["line_checked"]:,}줄 · 재료비+노무비+경비=합계 검산 {cov["sum_checked"]:,}줄 / 전체 {cov["rows"]:,}줄' +
                         (' (절반 미만만 검산할 수 있었습니다 - 나머지는 단가 칸이 비어 있거나 열 이름을 읽지 못한 줄입니다)' if cov['line_checked'] * 2 < cov['rows'] else ''))
        if not f:
            if cov['line_checked']:
                lines.append('- 검산할 수 있었던 줄에서 수량 x 단가 = 금액, 재료비+노무비+경비 = 합계, 같은 품목 단가 일치를 확인했고 어긋난 줄은 없습니다.')
        else:
            kinds = {}
            for x in f:
                kinds[x['kind']] = kinds.get(x['kind'], 0) + 1
            lines.append('- 발견: ' + ', '.join(f'{k} {v}건' for k, v in kinds.items()))
            lines.append('')
            lines.append('| 구분 | 시트/행 | 품명(규격) | 내용 |')
            lines.append('|---|---|---|---|')
            for x in f[:limit]:
                nm = x['name'] + (f' ({x["spec"]})' if x['spec'] else '')
                lines.append(f'| {x["kind"]} | {_md_cell(x["sheet"])} {x["row"]}행 | {_md_cell(nm)} | {_md_cell(x["detail"])} |')
            if len(f) > limit:
                lines.append(f'\n(위는 앞의 {limit}건이고, 같은 종류의 지적이 {len(f) - limit}건 더 있습니다.)')
    # 2) 물량산출서 대조
    c = res['compare']
    if c is not None:
        lines.append('')
        lines.append('**② 물량산출서 ↔ 내역서 수량 대조** (품명·규격·단위가 같은 항목끼리 비교)')
        lines.append(f'- 일치 {len(c["equal"])}개 · 수량 차이 {len(c["diff"])}개 · 단위만 다름 {len(c["unit_diff"])}개 · 이름이 비슷해 짝지은 것(확인 필요) {len(c["similar"])}개 · 내역서에만 있음 {len(c["only_estimate"])}개 · 물량산출서에만 있음 {len(c["only_quantity"])}개')
        if c.get('applied'):
            ap = c['applied']
            more = ' 외 %d개' % (len(ap['sheets']) - 3) if len(ap['sheets']) > 3 else ''
            lines.append(f'- 물량산출서에 "내역서 적용수량" 시트({_md_cell(", ".join(ap["sheets"][:3]))}{more})가 있어, 그 시트에 있는 품목 {ap["items"]:,}개는 그 시트 값만 내역서와 비교했습니다(다른 시트의 같은 품목 {ap["replaced"]:,}개는 더하지 않음). 그 시트에 없는 품목은 다른 시트의 값으로 비교합니다.')
        multi = [p for p in c['equal'] + c['diff'] if p['lines_qty'] > 1]
        if multi:
            lines.append(f'- 참고: 물량산출서에서 같은 품목이 여러 줄이라 합산한 항목이 {len(multi)}개입니다(줄마다 "계"가 따로 있는 서식이면 이중 합산으로 보일 수 있으니 차이가 큰 항목은 원본을 확인하세요).')
        if c['diff']:
            rows = sorted(c['diff'], key=lambda p: -abs(p['diff_pct']))
            lines += ['', '수량 차이(차이율 큰 순):', '', '| 품명(규격) | 단위 | 내역서 | 물량산출서 | 차이 | 위치 |', '|---|---|---|---|---|---|']
            for p in rows[:limit]:
                nm = p['name'] + (f' ({p["spec"]})' if p['spec'] else '')
                lines.append(f'| {_md_cell(nm)} | {_md_cell(p["unit_est"])} | {fmt(p["qty_est"])} | {fmt(p["qty_qty"])} | {fmt(p["diff"])} ({p["diff_pct"]:+.1f}%) | 내역서 {p["where_est"]} / 산출서 {p["where_qty"]} |')
            if len(rows) > limit:
                lines.append(f'\n(앞의 {limit}개만 표시, {len(rows) - limit}개 더 있음)')
        if c['unit_diff']:
            lines += ['', '이름·규격은 같은데 단위가 다른 항목:', '', '| 품명(규격) | 내역서 | 물량산출서 |', '|---|---|---|']
            for p in c['unit_diff'][:limit]:
                nm = p['name'] + (f' ({p["spec"]})' if p['spec'] else '')
                lines.append(f'| {_md_cell(nm)} | {fmt(p["qty_est"])} {_md_cell(p["unit_est"])} | {fmt(p["qty_qty"])} {_md_cell(p["unit_qty"])} |')
        if c['similar']:
            lines += ['', '이름이 약간 달라 같은 항목으로 **추정**한 것(사람이 확인 필요):', '', '| 내역서 품명(규격) | 물량산출서 품명(규격) | 수량(내역서 / 산출서) | 유사도 |', '|---|---|---|---|']
            for p in c['similar'][:limit]:
                lines.append(f'| {_md_cell(p["name"])} {_md_cell(p["spec"])} | {_md_cell(p["name_qty"])} {_md_cell(p["spec_qty"])} | {fmt(p["qty_est"])} / {fmt(p["qty_qty"])} ({_md_cell(p["unit_est"])}) | {p["similarity"]} |')
        if c.get('fuzzy_skipped'):
            lines += ['', f'- ⚠️ 짝이 없는 항목이 너무 많아 이름이 비슷한 항목 찾기는 건너뛰었습니다. 아래 "한쪽에만 있음" 목록에 오타·표기 차이로 짝이 안 맞은 항목이 섞여 있을 수 있습니다.']
        for key, title in (('only_estimate', '내역서에만 있고 물량산출서에서 찾지 못한 항목'), ('only_quantity', '물량산출서에만 있고 내역서에서 찾지 못한 항목')):
            items = c[key]
            if items:
                lines += ['', f'{title} ({len(items)}개):', '']
                for it in items[:limit]:
                    nm = it['name'] + (f' ({it["spec"]})' if it['spec'] else '')
                    lines.append(f'- {_md_cell(nm)} - {fmt(it["qty"])} {_md_cell(it["unit"])} ({it["where"]})')
                if len(items) > limit:
                    lines.append(f'- ... 외 {len(items) - limit}개')
    elif res['estimate_tables'] and not res['quantity_tables']:
        lines += ['', '**② 물량산출서 대조**: 읽을 수 있는 물량산출서(.xlsx) 표가 없어 수량 대조를 하지 않았습니다.']
    elif res['quantity_tables'] and not res['estimate_tables']:
        lines += ['', '**② 물량산출서 대조**: 읽을 수 있는 내역서(.xlsx) 표가 없어 수량 대조를 하지 않았습니다.']
    if res.get('matrix'):
        try:
            import quantity_matrix
            lines.append(quantity_matrix.markdown(res['matrix'], limit))
        except Exception as e:
            lines.append('- ⚠️ 물량산출서 펼친 집계표 검산 결과를 표로 만드는 중 오류가 나 표시하지 못했습니다(' + type(e).__name__ + ').')
    if res.get('errors'):
        try:
            import formula_errors
            lines.append(formula_errors.markdown(res['errors'], limit, res.get('errors_truncated')) + ('\n- ⚠️ 오류 칸이 아주 많아 파일마다 앞부분만 모았습니다.' if res.get('errors_truncated') else ''))
        except Exception as e:
            lines.append('- ⚠️ 엑셀 수식 오류 칸 결과를 표로 만드는 중 오류가 나 표시하지 못했습니다(' + type(e).__name__ + ').')
    return '\n'.join(lines)
