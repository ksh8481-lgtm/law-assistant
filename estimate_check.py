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
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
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
ROUND_MAX_PCT = 5.0       # 반올림 차이로 따로 묶을 최대 차이율(%). 1 <-> 1.4 처럼 작은 수의 큰 차이는 '수량 차이'에 남긴다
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
    has_qty = any(('수량' in s or '물량' in s) and len(re.sub(r'\((?:ADD|NET)\)', '', s, flags=re.I)) <= 8 for s in t.values())
    return has_qty and (has_name or _nameless_header(t))


def _nameless_header(labels):
    """'규 격 | (빈 칸) | (빈 칸) | 단위 | 수량' 처럼 '공종' 글자 없이 규격이 품명 칸까지 병합된 머리글(항만 집계표)이면 (품명 칸, 규격 칸)."""
    if any(isinstance(c, tuple) for c in labels):                  # 두 줄로 나뉜 머리글을 겹쳐 본 것(칸 번호가 아니다)
        return None
    spec = next((c for c, v in labels.items() if v == '규격'), None)
    unit = next((c for c, v in labels.items() if v == '단위'), None)
    if spec is None or unit is None or unit - spec < 2 or any(c < spec or spec < c < unit for c, v in labels.items() if v):
        return None
    return spec, unit - 1


def _is_sub_header(cells, header):
    """머리글 바로 아래에서 수량을 다시 나누는 줄('기초공|상부공|합계', 'NET|ADD'). 수량 칸부터 오른쪽에만 글자가 있다."""
    t, h = _strings_of(cells), _strings_of(header)
    first = min((c for c, v in h.items() if '수량' in v or '물량' in v), default=None)
    return bool(t) and first is not None and _is_label_row(cells) and min(t) >= first and all(len(v) <= 12 for v in t.values())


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
        # 바로 아래 줄만으로 머리글이 되면 이 줄은 표 제목('수량집계표')이다. 합치면 '번호' 칸이 수량 칸으로 읽힌다
        split = (i < HEADER_SEARCH_ROWS and not _is_header_row(cells) and _is_label_row(cells) and not _is_title_row(cells) and i + 1 < len(rows)
                 and rows[i + 1][0] == rn + 1 and _is_label_row(rows[i + 1][1])
                 and _is_header_row({(k, c): v for k, row_cells in enumerate((cells, rows[i + 1][1])) for c, v in row_cells.items()}))
        if i < HEADER_SEARCH_ROWS and (_is_header_row(cells) or split):
            band = [i, i + 1] if split else [i]
            # 위 한 줄(묶음 머리글)과 아래 두 줄(단가/금액 머리글)까지 머리글로 본다
            if i > 0 and _is_label_row(rows[i - 1][1]) and rows[i - 1][0] >= rn - 2 and not _is_title_row(rows[i - 1][1]):
                band.insert(0, i - 1)
            for j in (band[-1] + 1, band[-1] + 2):
                if j < len(rows) and _is_label_row(rows[j][1]) and rows[j][0] <= rows[band[-1]][0] + 1 and \
                        (any(w in s for s in _strings_of(rows[j][1]).values() for w in ('단가', '금액', '합계'))
                         or (j == band[-1] + 1 and _is_sub_header(rows[j][1], cells))):
                    band.append(j)
            max_col = max(max(rows[b][1]) for b in band)
            labels = {c: '' for c in range(1, max_col + 1)}
            for b in band:
                cells_b = rows[b][1]
                filled = _forward_fill(cells_b, max_col)
                for c in range(1, max_col + 1):
                    if filled.get(c):
                        labels[c] += filled[c]
            found = [(part, _classify_columns(part)) for part in _side_by_side(labels)]
            found = [(part, cols) for part, cols in found if cols.get('name') and cols.get('qty')]
            if found:
                end = band[-1]
                tables += [{'header_index': i, 'data_start': end + 1, 'columns': cols, 'labels': part} for part, cols in found]
                i = end + 1
                continue
        i += 1
    return tables


def _side_by_side(labels):
    """'번호|공종|규격|단위|수량|비고|번호|공종|규격|단위|수량|비고' 처럼 같은 머리글이 옆으로 되풀이되는 표를 칸 묶음으로 나눈다. 단가·금액이 있는 표는 나누지 않는다."""
    names = [c for c, lab in sorted(labels.items()) if lab in NAME_WORDS]
    if len(names) < 2 or len({labels[c] for c in names}) > 1 or any('단가' in lab or '금액' in lab for lab in labels.values()):
        return [labels]
    cuts = [0] + names[1:] + [max(labels) + 1]
    parts = [{c: lab for c, lab in labels.items() if a <= c < b} for a, b in zip(cuts, cuts[1:])]
    if not all('단위' in part.values() and any(lab in ('수량', '물량') for lab in part.values()) for part in parts):
        return [labels]
    return parts


def _classify_columns(labels):
    cols = {'name': None, 'spec': None, 'unit': None, 'qty': None, 'price': {}, 'amount': {}}
    nameless = _nameless_header(labels)
    # '공종'(번호 칸)과 '품명'이 따로 있으면 품명 칸이 이름이다
    main = next((c for c, lab in sorted(labels.items()) if lab in ('품명', '품목', '명칭')), None)
    if nameless:
        cols['name'], cols['spec'] = nameless
    elif main is not None:
        cols['name'] = main
    for c, lab in sorted(labels.items()):
        if not lab or c in (cols['name'], cols['spec']) or (main is not None and c < main and lab == '공종'):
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
    _use_design_quantity(cols, labels)
    after = min((c for c, lab in labels.items() if lab and cols['name'] is not None and c > cols['name']), default=0)
    cols['sub'] = [c for c in range((cols['name'] or 0) + 1, min(after, cols['spec'] or after))]      # 품명 머리글이 병합된 오른쪽 칸('(해상수중)', 'TYPE-A')
    return cols


def _use_design_quantity(cols, labels):
    """할증 전(NET)·후(ADD) 수량이 함께 있으면 내역서에 쓰는 할증 후 수량을 고른다. 그 수량이 공종별로 나뉘어 있으면 합계 칸을 쓴다."""
    start = next((c for c, lab in sorted(labels.items()) if lab and re.search(r'ADD|설계수량', lab, re.I) and not re.search(r'단가|금액|할증', lab)), None)
    if start is None or cols['qty'] is None or cols['price']:
        return
    cols['qty'] = cols['qty_part'] = start
    for c in range(start + 1, max(labels) + 1):
        lab = labels.get(c) or ''
        if re.search(r'비고|할증|단위|단가|금액', lab):
            break
        if lab in ('합계', '계'):
            cols['qty'] = c
            break
    cols['amount'] = {g: c for g, c in cols['amount'].items() if c != cols['qty']}


def parse_table(rows, table):
    """표의 데이터 줄들을 dict 목록으로."""
    cols = table['columns']
    out = []
    last_name = last_unit = ''
    for rn, cells in rows[table['data_start']:]:
        if _is_header_row(cells):                                  # 다음 표의 머리글이 시작되면 여기서 끝
            break
        name = cells.get(cols['name'])
        name = str(name).strip() if name is not None else ''
        qty = to_number(cells.get(cols['qty'])) if cols['qty'] else None
        if qty is None and cols.get('qty_part'):
            qty = to_number(cells.get(cols['qty_part']))
        extra = ''
        if not cols['price']:                                      # 물량산출서: 병합된 품명 칸의 나머지와, 앞줄에서 이어지는 이름
            extra = ' '.join(str(cells[c]).strip() for c in cols.get('sub') or () if isinstance(cells.get(c), str) and str(cells[c]).strip())
            name, extra, last_name = _full_name(name, extra, last_name, cells.get(cols['spec']) if cols['spec'] else None, qty)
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
        if not cols['price']:
            if extra:
                row['spec'] = f'{extra} {row["spec"]}'.strip()
            if not row['unit'] and qty is not None and cells.get(cols['name']) is None and row['spec']:
                row['unit'] = last_unit                            # '철근 | D10 | ton' 다음 줄에 'D19' 만 적은 것
            last_unit = row['unit'] or last_unit
        row['is_total'] = bool(TOTAL_ROW_RE.search(_norm_label(name))) if name else False
        # 공종 제목·소계 줄: 단위와 수량이 없는데(또는 수량 0) 하위 항목의 합계 금액만 들어 있다(실제 내역서 '가.토 공', '1.횡 배 수 관' 등).
        # 항목이 아니므로 줄 검산·수량 대조에서 뺀다(2026-12-05 실제 내역서로 확인: 이 줄 때문에 오탐 330건이 났다).
        if not row['is_total'] and name and not row['unit'] and qty in (None, 0.0) and any((v or 0) != 0 for v in row['amount'].values()):
            row['is_total'] = True
            row['is_heading'] = True
        elif cols['price'] and not row['is_total'] and name and not row['unit'] and qty == 0.0 and not any(row['amount'].values()):
            row['is_total'] = row['is_heading'] = True             # '3) 벤치 <관급자설치>' 처럼 단위 없이 수량·금액이 0 인 제목 줄
        out.append(row)
    return out


PLACE_RE = re.compile(r'^[(\[]?\s*(?:해상|육상|수중|수상|좌|우|상부|하부|type|가거치)', re.I)      # 품명 옆 칸에서 품명을 나누는 말


def _full_name(name, extra, last, spec, qty):
    """(품명, 규격에 붙일 글, 다음 줄이 이어받을 품명)"""
    last = name or last
    if extra:
        if PLACE_RE.match(extra):
            return f'{last} {extra}'.strip(), '', last
        if name and NUMBERING_RE.match(name):
            return name, extra, last                               # '5. 워터홀 | pvc'
        if norm_text(last) in norm_text(extra):
            return extra, '', last                                 # '등부표 | 등부표(이설)': 앞 칸은 묶음 이름
        return last, extra, last                                   # 그 밖의 말은 품명을 바꾸지 않고 규격에 붙여 보여 준다
    if not name and spec is not None and str(spec).strip() and qty is not None:
        return last, '', last
    return name, '', last


def load_tables(path, states=None):
    """(표 목록, 건너뛴 시트 안내 목록). 표 = {'sheet', 'rows', 'columns'}
    states(목록)를 주면 시트마다 (이름, 'read'|'none'|'short'|'index'|'empty'|'blank')를 담는다(read_scope)."""
    tables, skipped = [], []
    states = [] if states is None else states
    for sheet, rows, truncated in read_grid(path):
        if truncated:
            states.append((sheet, 'cut'))                                # 아래에서 상태를 한 번 더 적는다(앞부분만 읽은 시트)
        if '목록' in sheet:                                            # '단가산출 목록' 같은 색인 시트(호표 목록)는 항목이 아니다
            states.append((sheet, 'index' if rows else 'blank'))
            continue
        found = find_tables(rows)
        if not found:
            states.append((sheet, 'blank' if not rows else 'none' if len(rows) >= 5 else 'short'))
            if rows and len(rows) >= 5:
                skipped.append(f'{sheet}(품명·수량 머리글을 찾지 못함)')
            continue
        before = len(tables)
        for t in found:
            parsed = parse_table(rows, t)
            if _is_unit_cost_sheet(sheet):                         # '제1호표 콘크리트깨기 ㎥ 49,018': 호표 제목 줄은 단가만 있고 수량이 없는 것이 정상이다
                for r in parsed:
                    if r['qty'] is None and r['unit'] and not any(r['price'].values()):
                        r['is_total'] = True
            data = [r for r in parsed if not r['is_total']]
            if len(data) >= 1:
                head = [x for x in rows[:min(3, t['data_start'])] if len(_strings_of(x[1])) <= 2]      # 제목 줄(머리글 줄은 칸이 많다). 시트 이름이 '2.2.2' 뿐이어도 위쪽 제목에 '산출근거'라고 적혀 있다
                title = ' '.join(_norm_label(v) for _rn, c in head for v in c.values() if isinstance(v, str))
                tables.append({'sheet': sheet, 'rows': parsed, 'columns': t['columns'], 'truncated': truncated, 'title': title})
        states.append((sheet, 'read' if len(tables) > before else 'empty'))
    return tables, skipped


# ------------------------------------------------------------------ 내역서 검산
# 바로 위 제목이 말하는 일의 종류. '폐기물 운반비' 아래와 '폐기물 처리비' 아래의 '폐콘크리트'는 이름이 같아도 다른 일이라 단가가 다른 것이 정상이다.
WORK_KINDS = (('운반', r'운반'), ('처리', r'처리'), ('상차', r'상차'), ('설치', r'(?<!재)설치'), ('재설치', r'재설치'), ('철거', r'철거|해체'),
              ('제작', r'제작'), ('자재', r'자재|재료|구입'), ('파쇄', r'파쇄'))


def _work_kinds(heading):
    t = _norm_label(heading)
    return frozenset(k for k, rx in WORK_KINDS if re.search(rx, t))


def _price_conflict(items):
    """같은 품목 [(줄, 단가, 일의 종류)] 중 단가가 다른 것. 제목의 일의 종류가 서로 겹치지 않는 줄끼리는 비교하지 않는다(제목에서 종류를 모르면 비교한다)."""
    groups = {}
    for it in items:
        groups.setdefault(it[2], []).append(it)
    bad = set()
    kinds = list(groups)
    for i, a in enumerate(kinds):
        for b in kinds[i:]:
            if a is not b and a and b and not a & b:
                continue
            prices = [p for g in {a, b} for _, p, _ in groups[g]]
            hi = max(prices)
            if len(prices) >= 2 and hi > 0 and (hi - min(prices)) / hi > PRICE_REL_TOL:
                bad |= {a, b}
    return [it for it in items if it[2] in bad]


def _nonzero_costs(r):
    return frozenset(g for g in ('재료비', '노무비', '경비') if (r.get('price') or {}).get(g))


def _split_supply(items):
    """자재값만 있는 줄과 설치비(노무비·경비)만 있는 줄은 같은 이름이어도 단가가 다른 것이 정상이다 -> 따로 비교할 묶음들."""
    costs = [_nonzero_costs(it[0]) for it in items]
    supply = [it for it, c in zip(items, costs) if c == {'재료비'}]
    work = [it for it, c in zip(items, costs) if (c and '재료비' not in c) or (not c and it[3])]      # 단가 0원은 제목에 '관급'이 있을 때만 정상으로 본다
    return [supply, work] if supply and work and len(supply) + len(work) == len(items) else [items]


def check_estimate(tables):
    """내역서 안에서 코드로 확인 가능한 오류 목록(사실만)."""
    findings = []
    for t in tables:
        by_key = {}
        kinds, owner = frozenset(), False
        for r in t['rows']:
            if r['name'] and (r.get('is_heading') or (not r['is_total'] and not r['unit'] and not r['qty'])):
                kinds, owner = _work_kinds(r['name']), '관급' in _norm_label(r['name'] + r['spec'])
            if r['is_total']:
                continue
            q, pr, am = r['qty'], r['price'], r['amount']
            where = {'file': t.get('file', ''), 'sheet': t['sheet'], 'row': r['row'], 'name': r['name'], 'spec': r['spec']}
            if q is not None and pr.get('합계') and am.get('합계') is not None and abs(q * pr['합계'] * (0.01 if r['unit'].strip() in ('%', '％') else 1.0) - am['합계']) <= SUM_TOL:
                where['settled'] = True                                # 합계는 맞으니 비목을 고쳐도 그 줄의 금액은 그대로다
            comps = [g for g in ('재료비', '노무비', '경비') if pr.get(g) is not None and am.get(g) is not None]
            factor = 0.01 if r['unit'].strip() in ('%', '％') else 1.0         # 요율 줄(부가가치세·조달수수료 등)은 수량 칸이 % 값이다(10 = 10%)
            note = ' x 1/100(요율)' if factor != 1.0 else ''
            tail = ''                                                  # 관급자재 총액을 만 원 단위로 맞추려고 수수료 줄에서 끝수를 조정한 것
            if factor != 1.0 and pr.get('합계') and am.get('합계') and (pr['합계'] + am['합계']) % 10000 == 0:
                tail = '. 기준 금액과 더하면 만 원 단위로 떨어져, 총액을 맞추려고 조정한 금액일 수 있음'
            if q is not None:
                for g in comps:
                    if not pr[g]:                                     # 단가가 0·빈 칸: 금액만 적은 집계 줄(총공사비집계표 등) - 검산 대상이 아니다
                        continue
                    exp = q * pr[g] * factor
                    if abs(exp - am[g]) > LINE_TOL:
                        findings.append({**where, 'gap': exp - am[g], 'kind': '금액 불일치', 'detail': f'{g}: 수량 {fmt(q)} x 단가 {fmt(pr[g])}{note} = {fmt(exp)}, 기재 금액 {fmt(am[g])} (차이 {fmt(am[g] - exp)}원){tail}'})
                tp, ta = pr.get('합계'), am.get('합계')
                if tp and ta is not None:
                    exp = q * tp * factor
                    if abs(exp - ta) > SUM_TOL:
                        findings.append({**where, 'gap': exp - ta, 'whole': True, 'kind': '금액 불일치', 'detail': f'합계: 수량 {fmt(q)} x 합계단가 {fmt(tp)}{note} = {fmt(exp)}, 기재 금액 {fmt(ta)} (차이 {fmt(ta - exp)}원){tail}'})
            parts = [am[g] for g in ('재료비', '노무비', '경비') if am.get(g) is not None]
            if len(parts) >= 2 and am.get('합계') is not None and any(parts) and abs(sum(parts) - am['합계']) > SUM_TOL:
                findings.append({**where, 'gap': sum(parts) - am['합계'], 'whole': True, 'kind': '합계 불일치', 'detail': f'재료비+노무비+경비 = {fmt(sum(parts))}, 기재 합계 {fmt(am["합계"])} (차이 {fmt(am["합계"] - sum(parts))}원)'})
            total_amount = am.get('합계')
            if (q is None or q == 0) and total_amount not in (None, 0.0) and r['name']:
                findings.append({**where, 'kind': '수량 없음', 'detail': f'수량이 비어 있거나 0인데 금액 {fmt(total_amount)}이(가) 있습니다.'})
            if q is not None and q < 0 and factor == 1.0:              # '잔존율 -10 %' 같은 공제 비율은 정상
                findings.append({**where, 'kind': '음수 수량', 'detail': f'수량 {fmt(q)}'})
            tprice = pr.get('합계')
            if tprice is None and comps:
                tprice = sum(pr[g] for g in comps)
            # 같은 이름이어도 '식'(일식)·'%'(요율) 줄은 줄마다 금액·기준 금액이 다른 것이 정상이라 단가 일치 검사에서 뺀다
            if r['name'] and tprice is not None and q and r['unit'].strip() not in ('식', '%', '％'):
                by_key.setdefault(norm_key(r), []).append((r, tprice, kinds, owner))
        for items in (part for rows in by_key.values() for part in _split_supply(rows)):
            items = _price_conflict([it[:3] for it in items])
            if items:
                r0 = items[0][0]
                rows_txt = ', '.join(f'{r["row"]}행 {fmt(p)}원' for r, p, _ in items[:6])
                findings.append({'sheet': t['sheet'], 'row': r0['row'], 'name': r0['name'], 'spec': r0['spec'],
                                 'kind': '같은 품목 단가 다름', 'detail': f'같은 품명·규격·단위인데 단가가 서로 다릅니다: {rows_txt}'})
    return findings


INCLUDED_RE = re.compile(r'([가-힣][가-힣,·및/+ ]*?)\s*포함')


def find_included(tables):
    """'쌓기(만들기 포함)'라고 적은 줄과 '…만들기' 줄이 한 내역서에 따로 있는 것 -> [{'sheet','row','name','spec','work','other': 줄}]. 두 번 센 것인지는 사람이 본다."""
    out = []
    for t in tables:
        if _is_unit_cost_sheet(t['sheet']):
            continue
        rows = [r for r in t['rows'] if not r['is_total'] and r['name'] and r['qty'] and (any((r['price'] or {}).values()) or any((r['amount'] or {}).values()))]
        for r in rows:
            full = norm_text(r['name'])
            works = {norm_text(w) for m in INCLUDED_RE.finditer(f'{r["name"]} | {r["spec"]}') if not re.search(r'[미불]\s*$', m.group(1)) for w in re.split(r'[,·/+ ]|및', m.group(1))}
            for w in sorted(x for x in works if len(x) >= 2):
                for o in rows:
                    name = norm_text(o['name'])
                    thing = norm_text(re.sub(r'\([^)]*\)', '', o['name'])).replace(w, '', 1)      # '포대만들기' - '만들기' = '포대'
                    if o is not r and w in name and len(thing) >= 2 and full.startswith(thing) and '포함' not in name + norm_text(o['spec']):
                        out.append({'sheet': t['sheet'], 'row': r['row'], 'name': r['name'], 'spec': r['spec'], 'qty': r['qty'], 'unit': r['unit'], 'work': w, 'other': o})
    return out


def find_swapped(pairs):
    """짝지은 항목 가운데 두 줄의 수량이 서로 바뀐 것: 가의 내역서 수량 = 나의 산출서 수량이고 나의 내역서 수량 = 가의 산출서 수량 -> [(가, 나)]"""
    def same(p, q):                                                 # p 의 내역서 수량과 q 의 산출서 수량
        return _qty_equal(p['qty_est'], q['qty_qty']) or _is_rounding({**p, 'qty_qty': q['qty_qty'], 'diff': p['qty_est'] - q['qty_qty'],
                                                                      'diff_pct': (p['qty_est'] - q['qty_qty']) / (max(abs(p['qty_est']), abs(q['qty_qty'])) or 1.0) * 100.0})
    pairs = [p for p in pairs if not same(p, p)]
    out = []
    for i, a in enumerate(pairs):
        for b in pairs[i + 1:]:
            if norm_text(a['unit_est']) == norm_text(b['unit_est']) and same(a, b) and same(b, a):
                out.append((a, b))
    return out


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
ROMAN = str.maketrans('ⅰⅱⅲⅳⅴ', '12345')


def norm_text(s):
    s = str(s or '').lower()
    s = (s.replace('㎥', 'm3').replace('㎡', 'm2').replace('m³', 'm3').replace('m²', 'm2')
          .replace('㎏', 'kg').replace('㎜', 'mm').replace('㎝', 'cm').replace('㎞', 'km'))
    s = s.translate(ROMAN)                                             # TYPE-Ⅱ = TYPE-2
    s = re.sub(r'(?<=\d)\s*[×*ⅹ]\s*(?=\d)', 'x', s)                      # 300×300 = 300*300 = 300x300
    # 숫자 사이의 점은 소수점이라 남긴다. 지우면 t=1.5 와 t=15 가 같은 품목으로 합산돼 서로 상쇄된 차이가 '일치'로 나온다
    return re.sub(r'[\s()\[\]{}「」『』·ㆍ,\-_/*]|(?<!\d)\.|\.(?!\d)', '', s)


NUMBERING_RE = re.compile(r'^\s*(?:[a-z가나다라마바사아자차카타파하](?:-\d+)?[.)]\s+|[a-z]-\d+\s+|\d+(?:-\d+)?[.)](?!\d)\s*)')     # 소문자·가나다 순번 글자 뒤에는 공백이 있어야 번호다(대문자 코드 'P.C관'·'A-1 옹벽'·'H-100'은 이름의 일부)


def strip_numbering(name):
    """항목 이름 앞의 순번('a. ', 'b-2 ', '1) ')을 뗀다. 내역서는 번호를 붙이고 물량산출서는 안 붙여 같은 항목이 짝지어지지 않았다(2026-12-07 사항지구)."""
    n = NUMBERING_RE.sub('', str(name or ''), count=1)
    return n if n.strip() else str(name or '')


def norm_key(r):
    return (norm_text(r['name']), norm_text(r['spec']), norm_text(r['unit']))


def _bare_key(item):
    """순번을 뗀 키(같은 이름으로 못 짝지은 것만 이 키로 다시 짝짓는다. 처음부터 쓰면 번호만 다른 같은 이름 줄이 합산된다)."""
    return (norm_text(strip_numbering(item['name'])), _plain_spec(item['spec']), norm_text(item['unit']))


def _plain_spec(spec):
    """돌·블록 크기의 표기 차이를 없앤다: '0.5㎥급' = '0.5㎥/EA' = '0.5㎥급이하', '16톤급' = '16.0Ton급', 'Ø100' = 'Φ100'."""
    s = norm_text(spec).replace('ø', 'φ').replace('∅', 'φ')
    s = re.sub(r'(?<=m3)(?:ea)?(?:급이하|급)?(?![a-z가-힣])', '', s)
    s = re.sub(r'(?<=\d)(?:톤|ton)급?(?![a-z가-힣])', 'ton', s)
    return re.sub(r'(\d+\.\d*?)0+(?=ton)', lambda m: m.group(1).rstrip('.'), s)


def _different_part(a, b):
    """시트 이름이 서로 다른 구간·위치를 가리키는가('1구간 집계' <-> '2구간', '좌측' <-> '우측')."""
    return any(x and y and x != y for x, y in ((_numbers(a), _numbers(b)), (set(DISTINCT_RE.findall(a)), set(DISTINCT_RE.findall(b)))))


def _copied_sheets(sheets):
    """한 파일 안의 {시트: 수량} 에서 다른 시트의 수량을 옮겨 적은 것으로 볼 시트들(더하지 않는다).
    (1) 집계 시트의 수량 = 나머지 산출 시트들의 합  (2) '○○공 수량집계'와 '○○공 자재집계'처럼 같은 공종의 두 집계가 같은 수량.
    구간이 다른 두 집계처럼 우연히 같을 수 있는 것은 빼지 않는다."""
    def same(a, b):
        return abs(a - b) <= 1e-6 * max(abs(a), abs(b))

    def base(n):
        return re.sub(r'수량|자재|재료|총괄|집계|표|\s', '', n)
    live = {n: q for n, q in sheets.items() if q}
    drop = set()
    summary = [n for n in live if '집계' in n]
    for i, a in enumerate(summary):
        for b in summary[i + 1:]:
            if b not in drop and base(a) and base(a) == base(b) and same(live[a], live[b]):
                drop.add(b)
    summary = [n for n in summary if n not in drop]
    detail = [n for n in live if '집계' not in n]
    if len(summary) == 1 and detail and not any(_different_part(summary[0], n) for n in detail) and same(live[summary[0]], sum(live[n] for n in detail)):
        drop |= set(detail)
    # (3) '2.3 호안공' 집계표의 값이 '2.3.2 기초공', '2.3.3 상부공' 값의 합이면 하위 시트를 뺀다
    number = {n: m.group(1) for n in live for m in [re.match(r'\s*(\d+(?:\.\d+)*)(?!\d)', n)] if m}
    for n, no in number.items():
        kids = [k for k, v in number.items() if v.startswith(no + '.') and k not in drop]
        if n not in drop and kids and same(live[n], sum(live[k] for k in kids)):
            drop |= set(kids)
    # (4) '3.2 수량집계표' 의 값이 같은 장의 '3.3 기초공', '3.4 구체공' 값의 합이면 뒤의 시트들을 뺀다
    for n, no in number.items():
        if n in drop or base(re.sub(r'[\d.]', '', n)) or '집계' not in n:
            continue
        rest = [k for k, v in number.items() if k != n and k not in drop and v.split('.')[0] == no.split('.')[0]]
        if rest and same(live[n], sum(live[k] for k in rest)):
            drop |= set(rest)
    return drop


def aggregate(tables, skip_copies=False):
    """품목(이름·규격·단위)별 수량 합계. 같은 품목이 여러 줄이면 합산하고 줄 수를 기록한다.
    skip_copies: 산출 시트의 값을 집계 시트에 옮겨 적은 것은 한 번만 센다(물량산출서용)."""
    copied, seen = {}, {}
    if skip_copies:
        for t in tables:
            for r in t['rows']:
                if not r['is_total'] and r['name'] and r['qty'] is not None:
                    by = seen.setdefault((_bare_key(r), t.get('file', '')), {})
                    by[t['sheet']] = by.get(t['sheet'], 0.0) + r['qty']
        copied = {k: d for k, by in seen.items() if len(by) > 1 for d in [_copied_sheets(by)] if d}
    by_bare = {}
    for k, sheets in copied.items():
        by_bare.setdefault(k[0], []).append((k, sheets))
    agg = {}
    for t in tables:
        for r in t['rows']:
            if r['is_total'] or not r['name'] or r['qty'] is None or r['unit'].strip() in ('%', '％'):      # 요율 줄은 수량이 아니라 % 값이다
                continue
            k = norm_key(r)
            if t['sheet'] in copied.get((_bare_key(r), t.get('file', '')), ()):
                continue
            a = agg.setdefault(k, {'name': r['name'], 'spec': r['spec'], 'unit': r['unit'], 'qty': 0.0, 'lines': 0, 'where': f'{t["sheet"]} {r["row"]}행'})
            a['qty'] += r['qty']
            a['lines'] += 1
            a.setdefault('parts', []).append({'name': r['name'], 'spec': r['spec'], 'unit': r['unit'], 'qty': r['qty'], 'lines': 1, 'where': f'{t["sheet"]} {r["row"]}행', 'costs': _nonzero_costs(r), 'amount': (r.get('amount') or {}).get('합계'), 'split': {g: (r.get('amount') or {}).get(g) for g in ('재료비', '노무비', '경비')}, 'file': t.get('file', '')})
    marked = set()
    for a in agg.values():
        for bk, sheets in ((k, v) for k, v in by_bare.get(_bare_key(a), ()) if k not in marked):
            marked.add(bk)
            a.setdefault('copied', []).extend(sorted(sheets))
    return agg


def _count_supply_once(agg):
    """내역서에서 설치비 줄과 자재비(관급자재) 줄로 나눠 적은 같은 품목은 수량을 한 번만 센다. -> 그렇게 센 품목 이름"""
    names = []
    for a in agg.values():
        ps = a.get('parts') or []
        if len(ps) == 2 and ps[0]['qty'] and ps[0]['qty'] == ps[1]['qty'] and {'재료비'} in (ps[0]['costs'], ps[1]['costs']) and not ps[0]['costs'] & ps[1]['costs']:
            a['qty'], a['lines'] = ps[0]['qty'], 1
            names.append(a['name'])
    return names


def _qty_equal(a, b):
    d = abs(a - b)
    return d <= QTY_ABS_TOL or d <= QTY_REL_TOL * max(abs(a), abs(b))


# 한 글자만 달라도 다른 품목인 말. 이름이 길면 글자 유사도로는 걸러지지 않는다('옹벽 콘크리트 타설(좌측)' <-> '(우측)' 0.94)
DISTINCT_RE = re.compile(r'좌측|우측|좌안|우안|상부|하부|상행|하행|상류|하류|내측|외측|내부|외부|전면|후면|재설치|설치|철거|해체')
TYPE_RE = re.compile(r'(?:type|타입)[\s\-_]*([a-z0-9]+)|(?<![a-z0-9])([a-z])[\s\-]*(?:형|type|타입)', re.I)


def _numbers(text):
    t = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', str(text or ''))
    return tuple(float(n) for n in re.findall(r'\d+(?:\.\d+)?', t))


def _identity(item):
    """비슷한 이름끼리 짝지을 때 반드시 같아야 하는 것: 이름·규격 속 숫자, TYPE 글자, 좌우·상하·설치/철거 같은 구별 말."""
    text = f'{strip_numbering(item["name"])} {item["spec"] or ""}'
    return (_numbers(text), tuple((a or b).lower() for a, b in TYPE_RE.findall(text)), tuple(sorted(DISTINCT_RE.findall(re.sub(r'\s+', '', text)))))


def _spec_relation(p):
    """이름은 같고 규격이 다른 짝의 규격 비교: 숫자·TYPE 이 다르면 다른 규격, 같으면 표기 차이로 본다."""
    a, b = str(p['spec'] or '').strip(), str(p['spec_qty'] or '').strip()
    if not a or not b:
        return '한쪽이 빈 칸'
    if _identity({'name': '', 'spec': a}) != _identity({'name': '', 'spec': b}):
        return '**규격이 다름**'
    wa, wb = (set(re.findall(r'[가-힣]{2,}', v)) for v in (a, b))
    return '**규격이 다를 수 있음**' if wa and wb and not wa & wb else '표기만 다름'          # '도장'과 '아연도금'처럼 숫자 없이 말이 다른 규격


def _is_rounding(p):
    """산출서 수량을 내역서에 적힌 소수 자릿수로 반올림하면 내역서 수량과 똑같은가(36 <-> 36.06). 내역서가 0이거나 여러 줄 합산이면 판단하지 않는다."""
    e, q = p['qty_est'], p['qty_qty']
    if p['lines_est'] != 1 or not e or not q or (e < 0) != (q < 0) or abs(p['diff_pct']) > ROUND_MAX_PCT + 1e-6:
        return False
    de = Decimal(repr(round(abs(e), 6))).normalize()
    dq = Decimal(repr(round(abs(q), 6)))
    places = max(0, -de.as_tuple().exponent)
    return dq.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) == de


# ---- 이름은 다르지만 수량이 같은 항목(추정)
SAME_WORDS = (('rockbolt', '락볼트'), ('록볼트', '락볼트'), ('윙카', '윙커'), ('방진막', '방진망'), ('판넬', '판'), ('패널', '판'), ('깍기', '깎기'))
COMMON_WORDS_RE = re.compile(r'재설치|설치|해체|철거|제작|운반|타설|구입|이동|시공|현장|보통|및|기타')      # 어느 공종에나 붙는 말은 같은 항목이라는 근거가 되지 않는다
# 양쪽에 다 적혀 있는데 겹치는 것이 없으면 다른 항목인 말의 묶음
CONFLICT_RES = tuple(re.compile(p) for p in (r'(?<!→)(?<!\()수중|(?<!→)(?<!\()수상', r'토사|풍화암|리핑암|발파암|연암|경암', r'운반|타설|천공|상차|파쇄|구입|깨기|깎기|터파기|되메우기|쌓기', r'좌측|우측|좌안|우안|상부|하부|상행|하행|상류|하류|내측|외측|내부|외부|전면|후면',
                                             r'기초|옹벽|측구|집수정|맨홀|암거|교대|교각', r'(?<![\d.x])\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)+',
                                             r'(?<!\d)\d{2}-\d{2}-\d{1,3}(?!\d)', r'(?<![a-z])[dh]\d{2}(?!\d)', r'type-?[a-z0-9]+'))
UNIT_GROUPS = {'m3': 'm3', 'm2': 'm2', 'm': 'm', 'ton': 'ton', 't': 'ton', '톤': 'ton', 'kg': 'kg', **{u: '개수' for u in ('ea', '개', '개소', '본', '주', '대', '포', '포대', '조', '경간', '공', '매')}}


def _words(item):
    t = norm_text(f'{strip_numbering(item["name"])} {item["spec"] or ""}')
    for a, b in SAME_WORDS:
        t = t.replace(a, b)
    return t


def _conflict_marks(item):
    t = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', f'{strip_numbering(item["name"])}|{item["spec"] or ""}')      # 빈칸을 지우기 전에: '#6, 150×150' 의 쉼표는 천 단위 쉼표가 아니다
    t = re.sub(r'(?<=\d)[×*](?=\d)', 'x', re.sub(r'\s+', '', t).lower().replace('깍기', '깎기'))
    return [{re.sub(r'-0+(?=\d)', '-', m) for m in rx.findall(t)} for rx in CONFLICT_RES]


def _pair_by_quantity(ests, qtys):
    """짝이 없는 항목 가운데 수량이 같고(반올림 포함) 단위 종류가 같고 이름에 같은 말이 있는 것 -> [(내역서 번호, 산출서 번호)].
    내역서 항목마다 가장 좋은 산출서 후보가 하나뿐이고, 그 산출서 항목에게도 가장 좋은 후보일 때만 짝짓는다. 산출서 한 줄을 내역서가 '구입'과 '설치'로
    나눠 적는 일이 흔해, 똑같이 좋은 내역서 항목이 여럿이면 모두 그 줄과 짝짓는다. 수량이 같은 것만 찾으므로 수량이 틀린 항목은 목록에 그대로 남는다."""
    def info(it):
        return UNIT_GROUPS.get(norm_text(it['unit'])), _words(it), _conflict_marks(it)
    ie, iq = [info(e) for e in ests], [info(q) for q in qtys]
    score = {}
    for i, e in enumerate(ests):
        if ie[i][0] is None or (abs(e['qty']) <= 1 and e['qty'] == round(e['qty'])):      # 1개소 같은 수량은 우연히 같을 수 있어 근거가 되지 않는다
            continue
        for j, q in enumerate(qtys):
            if ie[i][0] != iq[j][0] or not (_qty_equal(e['qty'], q['qty']) or _is_rounding(_pair(e, q))):
                continue
            if any(a and b and not a & b for a, b in zip(ie[i][2], iq[j][2])):
                continue
            # 흔한 말과 숫자를 뺀 자리는 서로 다른 글자로 끊는다: 떨어져 있던 말이 붙지 않고, '1.0x1.0' 같은 숫자가 이름보다 길게 잡히지 않는다
            a, b = (re.sub(r'[^가-힣a-z]+', cut, COMMON_WORDS_RE.sub(cut, w)) for w, cut in ((ie[i][1], '\x01'), (iq[j][1], '\x02')))
            m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
            common = a[m.a:m.a + m.size]
            letters = len(re.findall(r'[가-힣a-z]', common))
            if letters < (3 if abs(e['qty']) < 10 else 2) or not re.search(r'[가-힣]{2}|[a-z]{3}', common):
                continue
            score[i, j] = (letters, len(set(_numbers(e['spec'])) & set(_numbers(q['spec']))), bool(q.get('applied')))
    pairs = []
    while True:
        best_e, best_q = {}, {}
        for (i, j), sc in score.items():
            best_e.setdefault(i, []).append((sc, j))
            best_q.setdefault(j, []).append((sc, i))
        def top(lst):
            lst = sorted(lst, reverse=True)
            return lst[0][1] if len(lst) == 1 or lst[0][0] > lst[1][0] else None
        new = [(i, top(l)) for i, l in best_e.items()]
        new = [(i, j) for i, j in new if j is not None and score[i, j] == max(best_q[j])[0]]
        if not new:
            return sorted(pairs)
        pairs += new
        ue, uq = {i for i, _ in new}, {j for _, j in new}
        score = {k: v for k, v in score.items() if k[0] not in ue and k[1] not in uq}


def _is_unit_cost_sheet(name):
    """단가를 만드는 시트(일위대가·중기사용료·노임 등)인가. 이 시트의 수량은 품셈 수량이라 공사 물량과 비교하면 안 된다."""
    n = _norm_label(name)
    return '내역' not in n and re.search(r'일위대가|중기|노임|단가|산근', n) is not None


def _pair_lines(res, qty, used_q):
    """공구·시설마다 같은 공종이 되풀이되는 내역서: 합산하면 짝이 맞지 않으므로, 남은 항목을 줄로 풀어 수량이 같은 줄끼리 짝짓는다(추정).
    짝지은 줄은 res['same_qty'] 에 넣고, 남은 줄만 '한쪽에만 있음'에 남긴다."""
    left_q = [(k, q) for k, q in qty.items() if k not in used_q]
    e_lines = [(i, p) for i, e in enumerate(res['only_estimate']) for p in e.get('parts', [e])]
    q_lines = [(k, dict(p, applied=q.get('applied'))) for k, q in left_q for p in q.get('parts', [q])]
    if not e_lines or not q_lines or len(e_lines) * len(q_lines) > FUZZY_MAX_PAIRS or (len(e_lines) == len(res['only_estimate']) and len(q_lines) == len(left_q)):
        return
    found = _pair_by_quantity([p for _, p in e_lines], [p for _, p in q_lines])
    if not found:
        return
    res['same_qty'] += [_pair(e_lines[i][1], q_lines[j][1]) for i, j in found]
    done_e, done_q = {i for i, _ in found}, {j for _, j in found}
    touched = {e_lines[i][0] for i in done_e}
    rest = []
    for i, e in enumerate(res['only_estimate']):
        rest += [p for n, (own, p) in enumerate(e_lines) if own == i and n not in done_e] if i in touched else [e]
    res['only_estimate'] = rest
    for k in {q_lines[j][0] for j in done_q}:
        qty[k]['rest'] = [p for n, (own, p) in enumerate(q_lines) if own == k and n not in done_q]


def compare_quantities(est_tables, qty_tables):
    """내역서(est)와 물량산출서(qty)의 수량 대조. 결과는 분류별 목록."""
    main_tables = [t for t in est_tables if not _is_unit_cost_sheet(t['sheet'])]
    skipped_sheets = sorted({t['sheet'].strip() for t in est_tables if _is_unit_cost_sheet(t['sheet'])}) if main_tables else []
    est = aggregate(main_tables or est_tables)
    once = _count_supply_once(est)
    # 단위수량·산출근거 시트는 1개소·1m당 수량이나 계산 과정이라 총 물량과 비교하지 않는다(다른 시트가 있을 때만 뺀다)
    totals = [t for t in qty_tables if not re.search(r'단위수량|산출근거', _norm_label(t['sheet'])) and not re.search(r'산출근거|입적외', t.get('title', ''))]
    skipped_qty = sorted({t['sheet'].strip() for t in qty_tables if t not in totals}) if totals else []
    qty_tables = totals or qty_tables
    others = [t for t in qty_tables if '주요자재' not in _norm_label(t['sheet']) + t.get('title', '')]      # 주요자재 집계표는 공종 집계표의 자재만 다시 모은 표라 더하면 두 번 센다
    if others and len(others) < len(qty_tables):
        skipped_qty = sorted(set(skipped_qty) | {t['sheet'].strip() for t in qty_tables if t not in others})
        qty_tables = others
    applied = [t for t in qty_tables if APPLIED_SHEET_RE.search(t['sheet'])]
    applied_info = None
    if applied:
        # '내역서 적용수량' 시트는 각 공종 집계표 수량을 내역서용으로 옮겨 적은 시트다. 그 시트에 있는 품목은 그 시트 값만 쓰고
        # 원본 집계표와 더하지 않는다(같은 수량이 두 번 합산돼 2배·3배 차이로 나왔다).
        qa = aggregate(applied)
        for a in qa.values():
            a['applied'] = True
        qo = aggregate([t for t in qty_tables if not APPLIED_SHEET_RE.search(t['sheet'])], skip_copies=True)
        qty = dict(qo)
        qty.update(qa)
        applied_info = {'sheets': sorted({f'{t.get("file", "")} / {t["sheet"]}' for t in applied}), 'items': len(qa), 'replaced': len(set(qa) & set(qo))}
    else:
        qty = aggregate(qty_tables, skip_copies=True)
    res = {'equal': [], 'diff': [], 'rounding': [], 'unit_diff': [], 'spec_diff': [], 'similar': [], 'only_estimate': [], 'only_quantity': [], 'lump': [], 'copied': [q for q in qty.values() if q.get('copied')], 'applied': applied_info, 'skipped_sheets': skipped_sheets, 'skipped_qty_sheets': skipped_qty, 'same_qty': [], 'supply_once': once, 'items': (list(est.values()), list(qty.values()))}

    def put(e, q):
        p = _pair(e, q)
        res['equal' if _qty_equal(e['qty'], q['qty']) else 'rounding' if _is_rounding(p) else 'diff'].append(p)

    used_q = set()
    est_rest = []
    for k, e in est.items():
        q = qty.get(k)
        if q is not None:
            used_q.add(k)
            put(e, q)
        else:
            est_rest.append((k, e))
    # 내역서만 순번('a. ', 'b-2 ')을 붙이는 서식: 같은 이름으로 못 짝지은 것 중, 순번을 떼면 양쪽에 정확히 하나씩일 때만 짝짓는다
    bare_e, bare_q = {}, {}
    for k, e in est_rest:
        bare_e.setdefault(_bare_key(e), []).append((k, e))
    for k, q in qty.items():
        if k not in used_q:
            bare_q.setdefault(_bare_key(q), []).append((k, q))
    est_rest2, summed = [], set()
    for k, e in est_rest:
        bk = _bare_key(e)
        if len(bare_e[bk]) == 1 and len(bare_q.get(bk, [])) == 1 and bare_q[bk][0][0] not in used_q:
            kq, q = bare_q[bk][0]
            used_q.add(kq)
            put(e, q)
        else:
            # 표기만 다른 줄이 여러 공구에 나뉘어 있으면 합계끼리 비교한다. 합계가 같을 때만 짝짓는다(다르면 아래에서 줄별로 본다)
            mine, theirs = bare_e[bk], [x for x in bare_q.get(bk, []) if x[0] not in used_q]
            same_name = len({norm_text(x['name']) for _, x in mine}) == 1      # 내역서에서 번호만 다른 두 줄은 다른 항목일 수 있어 합치지 않는다
            if len(mine) + len(theirs) > 2 and theirs and same_name and k == mine[0][0] and _qty_equal(sum(x['qty'] for _, x in mine), sum(x['qty'] for _, x in theirs)):
                used_q.update(x[0] for x in theirs)
                summed.add(bk)
                put(*(dict(g[0][1], qty=sum(x['qty'] for _, x in g), lines=sum(x['lines'] for _, x in g)) for g in (mine, theirs)))
            elif bk not in summed:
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
    # 이름·단위는 같고 규격 표기만 다른 경우: 그 이름·단위가 양쪽 문서 전체에 하나씩뿐일 때만 '추정'으로 짝짓는다.
    # (이미 짝지은 품목까지 세어야 한다. D300 이 짝지어진 뒤 남은 D400 과 D500 을 같은 품목으로 보면 안 된다)
    def name_unit(item):
        b = _bare_key(item)
        return (b[0], b[2])
    # 먼저 규격 속 숫자가 똑같고 양쪽에 하나씩뿐인 것: '장비사용, 무근구조물(25-18-8)' <-> '25-18-8' (같은 이름이 여러 개여도 어느 줄인지 정해진다)
    def spec_id(item):
        ident = _identity({'name': '', 'spec': item['spec']})
        return name_unit(item) + ident if ident[0] else None
    ids_e = Counter(spec_id(e) for e in est.values())
    ids_all_q = Counter(spec_id(q) for q in qty.values())
    q_by_id = {spec_id(q): (kq, q) for kq, q in qty.items() if kq not in used_q}
    rest = []
    for k, e in still:
        i = spec_id(e)
        if i and i[0] and ids_e[i] == 1 and ids_all_q[i] == 1 and i in q_by_id:
            kq, q = q_by_id[i]
            used_q.add(kq)
            res['spec_diff'].append(_pair(e, q))
        else:
            rest.append((k, e))
    still = rest
    count_e = Counter(name_unit(e) for e in est.values())
    count_q = Counter(name_unit(q) for q in qty.values())
    q_by_name = {name_unit(q): (kq, q) for kq, q in qty.items() if kq not in used_q}
    rest = []
    for k, e in still:
        nu = name_unit(e)
        if nu[0] and count_e[nu] == 1 and count_q[nu] == 1 and nu in q_by_name:
            kq, q = q_by_name[nu]
            used_q.add(kq)
            res['spec_diff'].append(_pair(e, q))
        else:
            rest.append((k, e))
    still = rest
    # 비슷한 이름(오타·표기 차이) - 확신하지 않는다: '추정'으로만 표시
    # 단위가 같을 때만 짝짓고(단위가 다르면 서로 다른 항목으로 남겨 보여 준다), 입력 순서와 무관하게 유사도가 가장 높은 쌍부터 1:1 로 짝짓는다.
    rest_q = [(kq, q) for kq, q in qty.items() if kq not in used_q]
    res['fuzzy_skipped'] = False
    if len(still) * len(rest_q) > FUZZY_MAX_PAIRS:                 # 항목이 아주 많으면 비교 횟수가 폭발하므로 건너뛰고 알린다
        res['fuzzy_skipped'] = bool(still and rest_q)
        res['only_estimate'] = [e for _k, e in still]
    else:
        cands = []
        ids_q = [_identity(q) for _kq, q in rest_q]
        for ei, (k, e) in enumerate(still):
            id_e = _identity(e)
            for qi, (kq, q) in enumerate(rest_q):
                if k[2] != kq[2] or id_e != ids_q[qi]:               # 숫자·TYPE·좌우가 다르면 글자가 아무리 비슷해도 다른 품목이다(D300 <-> D800)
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
    rest_q = [(kq, q) for kq, q in qty.items() if kq not in used_q]
    if len(res['only_estimate']) * len(rest_q) <= FUZZY_MAX_PAIRS:
        found = _pair_by_quantity(res['only_estimate'], [q for _k, q in rest_q])
        res['same_qty'] = [_pair(res['only_estimate'][i], rest_q[j][1]) for i, j in found]
        used_q.update(rest_q[j][0] for _i, j in found)
        gone = {i for i, _j in found}
        res['only_estimate'] = [e for i, e in enumerate(res['only_estimate']) if i not in gone]
        _pair_lines(res, qty, used_q)
    # 짝이 없는 '식' 줄(공종 제목·보험료·이윤 등)은 물량산출서에 나오지 않는 것이 보통이라 목록에 섞지 않고 개수만 알린다
    res['lump'] = [e for e in res['only_estimate'] if _norm_label(e['unit']) in ('식', '일식')]
    res['only_estimate'] = [e for e in res['only_estimate'] if _norm_label(e['unit']) not in ('식', '일식')]
    res['only_quantity'] = sorted((x for k, q in qty.items() if k not in used_q for x in q.get('rest', [q])), key=lambda q: not q.get('applied'))      # 내역서로 옮길 '적용수량' 시트의 항목을 먼저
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
    sheets = {(c, _path_name(p)): 'same' for c, ps in (('file_estimate', estimate_paths), ('file_quantity', quantity_paths)) for p in ps}      # 아래에서 읽은 파일은 시트 상태로 바뀐다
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
                key, states = ('file_estimate' if label == '내역서' else 'file_quantity', name), []
                sheets[key] = None
                tabs, skipped = load_tables(path, states)
                sheets[key] = states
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
                notes.append(f'{label} "{name}": 다음 시트는 표를 찾지 못해 건너뛰었습니다 - ' + ', '.join(skipped[:6]) + (f' 외 {len(skipped) - 6}개(보고서 맨 앞의 📂에 모두 적음)' if len(skipped) > 6 else ''))
            if not tabs:
                notes.append(f'{label} "{name}": 품명·규격·단위·수량 머리글이 있는 표를 찾지 못했습니다.')
    for label, tabs in (('내역서', est_tables), ('물량산출서', qty_tables)):
        for t in tabs:
            if t.get('truncated'):
                notes.append(f'{label} "{t.get("file", "")}" 시트 "{t["sheet"]}": 줄이 {MAX_ROWS_PER_SHEET:,}줄을 넘어 앞부분만 읽었습니다(뒤쪽 항목은 검산·대조에서 빠졌습니다).')
    result = {'notes': notes, 'estimate_tables': len(est_tables), 'quantity_tables': len(qty_tables),
              'estimate_findings': [], 'coverage': None, 'compare': None, 'matrix': None, 'errors': [], 'errors_truncated': False, 'sheets': sheets, 'matrix_sheets': []}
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
        try:
            import anchor_check
            result['anchor'] = anchor_check.scan(qgrids)
        except Exception as e:
            notes.append(f'앵커 접착제 주입량 점검 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
        result['matrix'] = quantity_matrix.analyze(qgrids) if qgrids else None
        result['matrix_sheets'] = [('file_quantity', f, s) for f, s in (result['matrix'] or {}).get('where', [])]
    except Exception as e:
        notes.append(f'물량산출서 펼친 집계표 검산 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    try:                                                            # 어떤 값이 들어와도 검토 전체가 아니라 이 단계만 건너뛰고 이유를 알린다
        if est_tables:
            result['estimate_findings'] = check_estimate(est_tables)
            result['coverage'] = estimate_coverage(est_tables)
            result['included'] = find_included(est_tables)
        if est_tables and qty_tables:
            result['compare'] = compare_quantities(est_tables, qty_tables)
            try:                                                    # 짝을 못 찾은 항목을 한 번 더 맞춰 본다. 실패하면 위의 대조 결과를 그대로 쓴다
                import estimate_pairing
                result['compare'] = estimate_pairing.refine(result['compare'])
            except Exception as e:
                notes.append(f'짝을 찾지 못한 항목을 다시 맞춰 보는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    except Exception as e:
        notes.append(f'검산·대조 계산 중 오류가 나 일부 결과가 빠졌습니다({type(e).__name__}).')
    try:
        result['markdown'] = to_markdown(result)
    except Exception as e:
        result['markdown'] = '- ⚠️ 검산·대조 결과를 표로 만드는 중 오류가 나 표시하지 못했습니다(' + type(e).__name__ + '). AI 검토 결과만 제공합니다.'
    return result


def to_markdown(res, limit=LIST_LIMIT):
    lines = []
    if not res['estimate_tables'] and not res['quantity_tables'] and not res.get('matrix') and not res.get('errors') and not res.get('anchor'):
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
    if res.get('included'):
        lines += ['', '"포함"이라고 적힌 작업이 따로 또 있는 항목(두 번 센 것인지 단가 내용을 확인하십시오):', '', '| 시트/행 | 품명(규격) | 포함된 작업 | 따로 있는 줄 | 따로 있는 줄의 금액 |', '|---|---|---|---|--:|']
        for x in res['included'][:limit]:
            o = x['other']
            lines.append(f'| {_md_cell(x["sheet"])} {x["row"]}행 | {_md_cell(x["name"])} ({_md_cell(x["spec"])}) {fmt(x["qty"])}{_md_cell(x["unit"])} | {_md_cell(x["work"])} | 🟡 {o["row"]}행 {_md_cell(o["name"])} {fmt(o["qty"])}{_md_cell(o["unit"])} | {fmt(o["amount"].get("합계"))} |')
        if len(res['included']) > limit:
            lines.append(f'\n(앞의 {limit}개만 표시, {len(res["included"]) - limit}개 더 있음)')
    # 2) 물량산출서 대조
    c = res['compare']
    if c is not None:
        lines.append('')
        lines.append('**② 물량산출서 ↔ 내역서 수량 대조** (품명·규격·단위가 같은 항목끼리 비교)')
        lines.append(f'- 일치 {len(c["equal"])}개 · 수량 차이 {len(c["diff"])}개 · 반올림 차이로 보임 {len(c["rounding"])}개 · 단위만 다름 {len(c["unit_diff"])}개 · 이름은 같고 규격이 다름(확인 필요) {len(c["spec_diff"])}개 · 이름이 비슷해 짝지은 것(확인 필요) {len(c["similar"])}개 · 이름은 다르지만 수량이 같은 것(추정) {len(c["same_qty"])}개 · 내역서에만 있음 {len(c["only_estimate"])}개 · 물량산출서에만 있음 {len(c["only_quantity"])}개')
        if c.get('applied'):
            ap = c['applied']
            more = ' 외 %d개' % (len(ap['sheets']) - 3) if len(ap['sheets']) > 3 else ''
            lines.append(f'- 물량산출서에 "내역서 적용수량" 시트({_md_cell(", ".join(ap["sheets"][:3]))}{more})가 있어, 그 시트에 있는 품목 {ap["items"]:,}개는 그 시트 값만 내역서와 비교했습니다(다른 시트의 같은 품목 {ap["replaced"]:,}개는 더하지 않음). 그 시트에 없는 품목은 다른 시트의 값으로 비교합니다.')
        if c.get('skipped_sheets'):
            lines.append(f'- 내역서 파일의 단가 시트({_md_cell(", ".join(c["skipped_sheets"][:6]))})는 공사 물량이 아니라서 이 대조에서 뺐습니다.')
        if c.get('skipped_qty_sheets'):
            lines.append(f'- 물량산출서의 단위수량·산출근거 시트({_md_cell(", ".join(c["skipped_qty_sheets"][:6]))})는 총 물량이 아니라서 이 대조에서 뺐습니다.')
        if c.get('supply_once'):
            lines.append(f'- 내역서에 설치비와 자재비 두 줄로 나뉘어 있고 수량이 같은 품목은 수량을 한 번만 셌습니다: {_md_cell(", ".join(re.sub(r"(?<=[가-힣]) (?=[가-힣])", "", n) for n in c["supply_once"][:6]))}')
        if c.get('lump'):
            lines.append(f'- 물량산출서에서 짝을 찾지 못한 "식" 단위 항목 {len(c["lump"])}개(공종 제목·보험료·이윤·검토비 등)는 아래 목록에 싣지 않았습니다.')
        multi = [p for p in c['equal'] + c['diff'] + c['rounding'] if p['lines_qty'] > 1]
        if multi:
            lines.append(f'- 참고: 물량산출서에서 같은 품목이 여러 줄이라 합산한 항목이 {len(multi)}개입니다(줄마다 "계"가 따로 있는 서식이면 이중 합산으로 보일 수 있으니 차이가 큰 항목은 원본을 확인하세요).')
        if c.get('copied'):
            names = ', '.join(f'{q["name"]} {fmt(q["qty"])}{q["unit"]}({q["where"]}, 뺀 시트: {"·".join(n.strip() for n in q["copied"][:3])})' for q in c['copied'][:6])
            more = f' 외 {len(c["copied"]) - 6}개' if len(c['copied']) > 6 else ''
            lines.append(f'- 참고: 같은 수량이 한 파일의 집계 시트와 다른 시트에 똑같이 있어 옮겨 적은 것으로 보고 **한 번만 센** 항목: {_md_cell(names)}{more}. 서로 다른 물량이면 더해야 하니 확인하세요.')
        swapped = find_swapped(c['diff'] + c['spec_diff'] + c['similar'])
        if swapped:
            lines += ['', '🟡 두 항목의 수량이 **서로 바뀐 것으로 보임**(원본 확인 필요):', '', '| 품명(규격) | 단위 | 내역서 | 물량산출서 | 위치 |', '|---|---|---|---|---|']
            for p in [p for pair in swapped[:limit] for p in pair]:
                nm = p['name'] + (f' ({p["spec"]})' if p['spec'] else '')
                lines.append(f'| {_md_cell(nm)} | {_md_cell(p["unit_est"])} | {fmt(p["qty_est"])} | {fmt(p["qty_qty"])} | 내역서 {_md_cell(p["where_est"])} / 산출서 {_md_cell(p["where_qty"])} |')
        if c.get('pairing'):
            import estimate_pairing
            lines += estimate_pairing.important_lines(c['pairing'], limit)
        if c['diff']:
            rows = sorted(c['diff'], key=lambda p: -abs(p['diff_pct']))
            lines += ['', '수량 차이(차이율 큰 순):', '', '| 품명(규격) | 단위 | 내역서 | 물량산출서 | 차이 | 위치 |', '|---|---|---|---|---|---|']
            for p in rows[:limit]:
                nm = p['name'] + (f' ({p["spec"]})' if p['spec'] else '')
                lines.append(f'| {_md_cell(nm)} | {_md_cell(p["unit_est"])} | {fmt(p["qty_est"])} | {fmt(p["qty_qty"])} | {fmt(p["diff"])} ({p["diff_pct"]:+.1f}%) | 내역서 {p["where_est"]} / 산출서 {p["where_qty"]} |')
            if len(rows) > limit:
                lines.append(f'\n(앞의 {limit}개만 표시, {len(rows) - limit}개 더 있음)')
        if c['rounding']:
            lines += ['', '반올림 차이로 보이는 항목(산출서 수량을 내역서의 소수 자릿수로 반올림하면 같음):', '', '| 품명(규격) | 단위 | 내역서 | 물량산출서 | 위치 |', '|---|---|---|---|---|']
            for p in c['rounding'][:limit]:
                nm = p['name'] + (f' ({p["spec"]})' if p['spec'] else '')
                lines.append(f'| {_md_cell(nm)} | {_md_cell(p["unit_est"])} | {fmt(p["qty_est"])} | {fmt(p["qty_qty"])} | 내역서 {_md_cell(p["where_est"])} / 산출서 {_md_cell(p["where_qty"])} |')
            if len(c['rounding']) > limit:
                lines.append(f'\n(앞의 {limit}개만 표시, {len(c["rounding"]) - limit}개 더 있음)')
        if c['unit_diff']:
            lines += ['', '이름·규격은 같은데 단위가 다른 항목:', '', '| 품명(규격) | 내역서 | 물량산출서 |', '|---|---|---|']
            for p in c['unit_diff'][:limit]:
                nm = p['name'] + (f' ({p["spec"]})' if p['spec'] else '')
                lines.append(f'| {_md_cell(nm)} | {fmt(p["qty_est"])} {_md_cell(p["unit_est"])} | {fmt(p["qty_qty"])} {_md_cell(p["unit_qty"])} |')
        if c['spec_diff']:
            rows = sorted(c['spec_diff'], key=lambda p: (_qty_equal(p['qty_est'], p['qty_qty']), -abs(p['diff_pct'])))      # 수량까지 다른 것을 먼저
            lines += ['', '이름·단위는 같은데 규격이 달라 짝을 **추정**한 것("규격이 다름"은 어느 한쪽의 규격 오기이거나 서로 다른 품목일 수 있으니 원본 확인 필요):', '', '| 품명 | 규격(내역서 / 산출서) | 규격 비교 | 수량(내역서 / 산출서) | 수량 비교 | 위치 |', '|---|---|---|---|---|---|']
            for p in rows[:limit]:
                same = '같음' if _qty_equal(p['qty_est'], p['qty_qty']) else '반올림 차이로 보임' if _is_rounding(p) else '다름'
                lines.append(f'| {_md_cell(p["name"])} | {_md_cell(p["spec"]) or "(빈 칸)"} / {_md_cell(p["spec_qty"]) or "(빈 칸)"} | {_spec_relation(p)} | {fmt(p["qty_est"])} / {fmt(p["qty_qty"])} ({_md_cell(p["unit_est"])}) | {same} | 내역서 {_md_cell(p["where_est"])} / 산출서 {_md_cell(p["where_qty"])} |')
            if len(rows) > limit:
                lines.append(f'\n(앞의 {limit}개만 표시, {len(rows) - limit}개 더 있음)')
        if c['similar']:
            lines += ['', '이름이 약간 달라 같은 항목으로 **추정**한 것(사람이 확인 필요):', '', '| 내역서 품명(규격) | 물량산출서 품명(규격) | 수량(내역서 / 산출서) | 유사도 |', '|---|---|---|---|']
            for p in c['similar'][:limit]:
                lines.append(f'| {_md_cell(p["name"])} {_md_cell(p["spec"])} | {_md_cell(p["name_qty"])} {_md_cell(p["spec_qty"])} | {fmt(p["qty_est"])} / {fmt(p["qty_qty"])} ({_md_cell(p["unit_est"])}) | {p["similarity"]} |')
        if c['same_qty']:
            lines += ['', '이름은 다르지만 수량이 같고 이름에 같은 말이 있어 같은 항목으로 **추정**한 것(수량이 우연히 같은 다른 항목일 수 있음):', '', '| 내역서 품명(규격) | 물량산출서 품명(규격) | 수량(내역서 / 산출서) | 위치 |', '|---|---|---|---|']
            for p in c['same_qty'][:limit]:
                lines.append(f'| {_md_cell(p["name"])} {_md_cell(p["spec"])} | {_md_cell(p["name_qty"])} {_md_cell(p["spec_qty"])} | {fmt(p["qty_est"])} {_md_cell(p["unit_est"])} / {fmt(p["qty_qty"])} {_md_cell(p["unit_qty"])} | 내역서 {_md_cell(p["where_est"])} / 산출서 {_md_cell(p["where_qty"])} |')
            if len(c['same_qty']) > limit:
                lines.append(f'\n(앞의 {limit}개만 표시, {len(c["same_qty"]) - limit}개 더 있음)')
        if c.get('fuzzy_skipped'):
            lines += ['', f'- ⚠️ 짝이 없는 항목이 너무 많아 이름이 비슷한 항목 찾기는 건너뛰었습니다. 아래 "한쪽에만 있음" 목록에 오타·표기 차이로 짝이 안 맞은 항목이 섞여 있을 수 있습니다.']
        if c.get('pairing'):
            lines += estimate_pairing.rest_lines(c['pairing'], c, limit)
        for key, title in () if c.get('pairing') else (('only_estimate', '내역서에만 있고 물량산출서에서 찾지 못한 항목'), ('only_quantity', '물량산출서에만 있고 내역서에서 찾지 못한 항목')):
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
    if res.get('anchor'):
        import anchor_check
        lines += anchor_check.to_lines(res['anchor'])
    if res.get('errors'):
        try:
            import formula_errors
            lines.append(formula_errors.markdown(res['errors'], limit, res.get('errors_truncated')) + ('\n- ⚠️ 오류 칸이 아주 많아 파일마다 앞부분만 모았습니다.' if res.get('errors_truncated') else ''))
        except Exception as e:
            lines.append('- ⚠️ 엑셀 수식 오류 칸 결과를 표로 만드는 중 오류가 나 표시하지 못했습니다(' + type(e).__name__ + ').')
    return '\n'.join(lines)
