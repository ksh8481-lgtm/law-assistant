"""도면(PDF) 한 쪽을 이미지로 읽어 도면 안의 표(재료표·철근표·수량표)를 구조화하고, 표 안의 산술을 코드로 검산한다.

[왜 이미지로 읽나] CAD 에서 출력한 PDF 는 글자가 선(윤곽)으로 바뀌어 글자 추출이 안 된다(실측: 금천지구 도면 85쪽 전부 글자 수 0).
[역할 분담 - 원칙] AI 는 이미지의 글자를 표로 **옮겨 적기만** 한다(계산·추정 금지, 읽을 수 없으면 null). 길이 x 본수, 소계, 합계, 표끼리 대조는 모두 **코드**가 한다.
산술이 맞지 않으면 "판독 불확실 또는 도면 오류"로 표시하고 어느 줄인지 근거를 붙인다.

[숫자 표기] 도면의 "73,600"을 AI 가 "73.600"으로 옮기는 일이 실측에서 있었다(쉼표/마침표 혼동). 그래서 숫자는 한 가지로 단정하지 않고 산술로 맞는 쪽을 고른다(길이 단위 mm/m).
"""
import json
import math
import re
import threading

DEFAULT_DPI = 170
MAX_RENDER_PIXELS = 10_000_000       # 쪽 하나를 그릴 때 최대 화소(RGB 약 30MB). A0 도면을 230dpi 로 그리면 8천만 화소라 메모리 512MB 를 넘는다 -> 큰 쪽은 해상도를 낮춘다
MAX_PNG_BYTES = 4_000_000                 # 쪽 이미지(PNG) 하나의 최대 크기. 실제 도면 표는 0.3MB 안팎인데, 압축이 안 되는 쪽(스캔 노이즈)은 12MB 라 3개 병렬 x 2번 읽기 x 복사본이 운영 메모리 512MB 를 넘겼다(2026-12-07 운영 실측)
ROTATIONS = (270, 0, 90, 180)         # 실측: 이 공사 도면은 가로 도면이 세로 용지에 90° 돌아가 있어 270 으로 세운다. 다르면 AI 가 알려 주는 대로 다시 시도한다.
WEIGHT_TOL = 0.0011                   # 톤. 도면의 중량은 소수 셋째 자리까지 적는다(예: 0.1445 -> 0.145). 반올림 차이만 허용
LENGTH_TOL_M = 0.0006                 # 미터. 도면은 길이를 mm 또는 소수 셋째 자리(m)까지 적는다

PROMPT = """이 이미지는 건설 설계 도면 한 장입니다. 도면 안의 **표(재료표, 철근표, 수량표, 집계표 등)만** 그대로 옮겨 적으세요.
규칙:
- 계산하거나 합계를 새로 만들지 마세요. 도면에 적힌 글자·숫자를 보이는 그대로 옮깁니다(쉼표와 마침표도 보이는 그대로).
- 읽을 수 없거나 불확실한 칸은 null 로 두세요. 추측해서 채우지 마세요.
- 병합된 칸은 첫 칸에만 값을 쓰고 나머지는 빈 문자열로 둡니다.
- 도면 제목, 축척, 구조물 규격(예: 1.0 X 0.8 X 3.2)도 함께 적으세요.
- 이미지가 옆으로 돌아가 있거나 거꾸로라서 글자가 똑바로 읽히지 않으면 "upright" 를 false 로 하고 tables 는 비워 두세요.
- 철근 상세도에 적힌 철근 표기(예: "① H13 L=5,800 N=10")가 있으면 rebar_callouts 에 번호·직경·길이·본수를 보이는 그대로 옮기세요(없으면 빈 목록).
- 한 장에 표가 여러 개이거나 구조물이 여러 종류이면, 표마다 "structure" 에 그 표가 속한 그림 묶음의 제목을 보이는 그대로 적으세요(예: "J형측구 상세 TYPE-A", "U형수로(0.5×0.5)", "집수정 ( 1.0 X 0.8 X 3.2 )"). 표 가까이에 그런 제목이 없으면 빈 문자열로 둡니다. 표 옆에 "(개소당)", "(1m당)" 같은 기준 글자가 있으면 "basis" 에 그대로 적으세요(없으면 빈 문자열).
- 표 이름(name)은 도면에 적힌 그대로 적으세요(재료표, 철근표, 철근집계표 등). 제품 규격표·치수표(관 종류별 치수 등)도 있으면 같은 방식으로 옮기되, 수량과 관계없는 표라고 판단해도 지우지 마세요.
JSON 으로만 답하세요: {"upright": true, "title": "...", "scale": "...", "structure": "...", "tables": [{"name": "표 이름", "structure": "표가 속한 구조물 제목", "basis": "(개소당)", "columns": ["열 이름", ...], "rows": [["칸", ...], ...]}], "rebar_callouts": [{"mark": "1", "dia": "H13", "length": "5,800", "count": "10"}]}"""


# ------------------------------------------------------------------ 숫자
def parse_number(s):
    """'73,600' / '73.600' / '0.218 Ton' / '1.00' -> float. 쉼표·마침표는 일단 소수점이 아닌 천 단위 구분으로도 읽을 수 있게 후보를 따로 돌려준다."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s) if math.isfinite(float(s)) else None
    m = re.search(r'-?\d[\d,]*\.?\d*|-?\.\d+', str(s))
    if not m:
        return None
    t = m.group(0)
    try:
        return float(t.replace(',', ''))
    except ValueError:
        return None


def number_candidates(s):
    """쉼표/마침표 표기 혼동에 대비한 후보값들. '73.600' -> [73.6, 73600.0], '4,600' -> [4600.0], '0.073' -> [0.073]."""
    if s is None:
        return []
    t = re.sub(r'[^\d.,\-]', '', str(s))
    if not t or not re.search(r'\d', t):
        return []
    out = []
    try:
        out.append(float(t.replace(',', '')))
    except ValueError:
        return []
    m = re.fullmatch(r'(\d{1,3})\.(\d{3})', t)                      # '73.600' 은 73,600 일 수도 있다
    if m:
        out.append(float(m.group(1) + m.group(2)))
    return out


def meter_candidates(text):
    """도면에 적힌 길이 글자를 미터로 환산한 후보들. 도면마다 mm('4,600')와 m('4.600')가 섞이고 쉼표/마침표도 혼동되므로
    값 c 를 '미터 그대로(c)'와 '밀리미터(c/1000)' 두 가지로 본다. 비교는 이 후보끼리 맞는지로 한다."""
    out = []
    for c in number_candidates(text):
        out.extend([c, c / 1000.0])
    return out


def length_matches(expected_m, observed_text):
    """도면에 적힌 총길이(observed_text)가 계산값(미터)과 맞는지. mm/m 표기를 모두 인정한다. 칸이 비었으면 None."""
    cands = meter_candidates(observed_text)
    if not cands:
        return None
    return any(abs(c - expected_m) <= LENGTH_TOL_M for c in cands)


def plausible_length_m(text):
    """길이 글자를 미터로 읽은 값(철근 한 가닥은 보통 0.01m~100m 사이). 없으면 None."""
    for c in meter_candidates(text):
        if 0.01 <= c <= 100:
            return c
    return None


# ------------------------------------------------------------------ 이미지 만들기·AI 읽기
_RENDER_LOCK = threading.Lock()     # 쪽을 그리는 순간(그림 해독 + 화소 버퍼 + PNG 인코딩)은 프로세스 전체에서 하나씩만. 2200x1500 그림이 든 3쪽을 3개 병렬로 그리면 운영(512MB)이 죽었다(2026-12-07 실측). AI 호출(9초)은 병렬 그대로라 전체 시간은 거의 안 늘어난다(그리기는 쪽당 약 1초)


def render_page_png(pdf_path, page_index=0, dpi=DEFAULT_DPI, rotation=270):
    """PDF 한 쪽을 PNG 바이트로. rotation 은 쪽을 시계 방향으로 돌릴 각도(270 = 반시계 90°)."""
    with _RENDER_LOCK:
        return _render_page_png(pdf_path, page_index, dpi, rotation)


def _render_page_png(pdf_path, page_index, dpi, rotation):
    import pymupdf
    doc = pymupdf.open(pdf_path)
    try:
        pg = doc[page_index]
        pg.set_rotation(rotation)
        w_in, h_in = pg.rect.width / 72.0, pg.rect.height / 72.0
        if w_in * h_in * dpi * dpi > MAX_RENDER_PIXELS:                      # 큰 도면은 화소 수 상한에 맞춰 해상도를 낮춘다(작은 글자는 덜 또렷해질 수 있다)
            dpi = max(60, int((MAX_RENDER_PIXELS / (w_in * h_in)) ** 0.5))
        while True:
            png = pg.get_pixmap(dpi=dpi).tobytes('png')
            if len(png) <= MAX_PNG_BYTES or dpi <= 60:
                return png
            png = None                                                       # 다음 그리기 전에 이전 PNG 를 놓는다
            dpi = max(60, int(dpi * 0.7))                                    # 사진·스캔 노이즈처럼 거의 안 줄어드는 쪽은 PNG 가 10MB 를 넘는다 -> 해상도를 낮춘다
    finally:
        doc.close()
        release_render_cache()


def release_render_cache():
    """MuPDF 는 풀어 놓은 그림·화소 버퍼를 전역 캐시에 쌓아 두고(기본 상한 256MB), 쪽을 하나 그릴 때마다 실측으로 약 20MB 씩 늘었다(2200x1500 그림이 든 쪽). 운영 메모리 512MB 에서 3쪽 병렬로 읽다 서버가 죽었다 -> 그린 직후 비운다(비운 뒤 3쪽 연속 48MB 로 일정)."""
    try:
        import pymupdf
        pymupdf.TOOLS.store_shrink(100)
    except Exception:
        pass


def read_tables(png_bytes, generate=None, model=None, thinking_level='low'):
    """이미지에서 표를 옮겨 적는다. 돌려주는 값: AI 가 준 dict(검증 전). generate 는 시험용 가짜 주입.
    비용·시간 실측(gemini-3.8-flash, 2813x1989 PNG 283KB, thinking low): 약 7초, 입력 1.3k 출력 0.6k 토큰."""
    if generate is None:
        import gemini_client as gc
        from google.genai import types

        def generate(png, prompt):
            r = gc.generate([types.Part.from_bytes(data=png, mime_type='image/png'), prompt], model=model or gc.main_model(),
                            json_mode=True, temperature=0, label='도면 표 판독', thinking_level=thinking_level)
            return r.text
    raw = generate(png_bytes, PROMPT)
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise DrawingReadError('AI 가 표를 JSON 으로 돌려주지 않았습니다.')
    if not isinstance(data, dict):
        raise DrawingReadError('AI 응답 형식이 올바르지 않습니다.')
    return data


class DrawingReadError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 말."""


def read_pdf_page(pdf_path, page_index=0, generate=None, rotations=ROTATIONS, dpi=DEFAULT_DPI, thinking_level='low'):
    """PDF 한 쪽을 세워서 읽는다. AI 가 '똑바로 안 읽힌다(upright=false)'고 하면 다른 각도로 한 번씩 다시 시도한다(최대 len(rotations)번)."""
    last = None
    for rot in rotations:
        data = read_tables(render_page_png(pdf_path, page_index, dpi=dpi, rotation=rot), generate=generate, thinking_level=thinking_level)
        last = data
        if data.get('upright', True) is not False and data.get('tables'):
            data['rotation_used'] = rot
            return data
    if last is not None:
        last['rotation_used'] = None
        return last
    raise DrawingReadError('도면 쪽을 읽지 못했습니다.')


# ------------------------------------------------------------------ 표 찾기
def _norm(s):
    return re.sub(r'\s+', '', str(s or ''))


def find_table(tables, *needles):
    """열 이름·표 이름에 needles 가 모두 들어 있는 첫 표."""
    for t in tables or []:
        head = _norm(t.get('name', '')) + ''.join(_norm(c) for c in (t.get('columns') or []))
        if all(_norm(n) in head for n in needles):
            return t
    return None


def material_rows(table):
    """재료표 -> [{'공종','규격','단위','수량'(float),'원문수량'}]. 공종이 비어 있으면(병합) 위 줄의 공종을 잇는다."""
    cols = [_norm(c) for c in (table.get('columns') or [])]

    def idx(*names):
        for i, c in enumerate(cols):
            if any(n in c for n in names):
                return i
        return None
    i_g, i_s, i_u, i_q = idx('공종', '품명'), idx('규격'), idx('단위'), idx('수량')
    out, cur = [], ''
    for row in table.get('rows') or []:
        def cell(i):
            return row[i] if i is not None and i < len(row) else None
        g = (cell(i_g) or '').strip() if isinstance(cell(i_g), str) else ''
        cur = g or cur
        q = parse_number(cell(i_q))
        if q is None and not (cell(i_s) or '').strip():
            continue
        out.append({'공종': cur, '규격': (cell(i_s) or '').strip() if isinstance(cell(i_s), str) else str(cell(i_s) or ''),
                    '단위': (cell(i_u) or '').strip() if isinstance(cell(i_u), str) else '', '수량': q, '원문수량': cell(i_q)})
    return out


# ------------------------------------------------------------------ 철근표 검산
def _find(cols, *names):
    for i, c in enumerate(cols):
        if any(n in c for n in names):
            return i
    return None


def check_rebar_table(table):
    """철근표(번호·직경·길이·본수·총길이·단위중량·총중량) 안의 산술을 검산한다.
    돌려주는 값: {'groups': [{'diameters': [...], 'length_m': 총길이(m), 'unit_weight': kg/m, 'weight': 표의 소계 중량(톤), 'computed': 계산 중량(톤)}], 'total': 표의 합계, 'findings': [...]}"""
    cols = [_norm(c) for c in (table.get('columns') or [])]
    i_no, i_d, i_l, i_n = _find(cols, '번호', '기호'), _find(cols, '직경'), _find(cols, '길이'), _find(cols, '본수', '수량')       # 서식에 따라 번호/기호, 본수/수량
    i_t = None
    for i, c in enumerate(cols):                                    # '총길이' 가 '길이' 보다 우선
        if '총길이' in c:
            i_t = i
    if i_l is not None and i_l == i_t:                              # '길이' 로 '총길이' 를 잘못 잡지 않게
        for i, c in enumerate(cols):
            if c == '길이':
                i_l = i
    i_uw, i_w = _find(cols, '단위중량'), _find(cols, '총중량', '총무게')
    w_head = cols[i_w].lower() if i_w is not None else ''
    w_kg = 'kg' in w_head or '㎏' in w_head                          # 총중량 열 머리글이 kg 이면 값을 톤으로 바꿔서 비교한다(실측: 패널식 옹벽 철근재료표는 kg)
    findings, groups, cur, all_rows, printed = [], [], [], [], []
    total_text, sum_text = None, None

    def get(row, i):
        return row[i] if i is not None and i < len(row) else None

    def where(row):
        return ' | '.join(str(c) for c in row if c not in (None, ''))

    for row in table.get('rows') or []:
        row_text = ''.join(_norm(c) for c in row if c)             # 글자 사이를 띄운 '소 계'·'합 계' 가 칸마다 나뉘어 읽혀도 붙여서 본다(실측: 저류조 상세도 철근집계표)
        first = next((_norm(c) for c in row if c), '')
        if 'TOTAL' in row_text.upper():
            tw = get(row, i_w)
            total_text = tw if tw not in (None, '') and re.search(r'\d', str(tw)) else next((c for c in reversed(row) if c and re.search(r'\d', str(c))), None)       # 총중량 열 값 우선('3%할증 0.097 TON' 같은 비고 칸을 합계로 읽지 않게)
            continue
        if ('합계' in row_text and '소계' not in row_text) or first == '계':
            tw = get(row, i_w) or next((c for c in reversed(row) if c and re.search(r'\d', str(c))), None)
            sum_text = tw if tw is not None else sum_text
            groups.append({'합계행': True, 'text': tw, 'where': where(row)})
            continue
        if '소계' in row_text:
            t_text, uw, w = get(row, i_t), parse_number(get(row, i_uw)), get(row, i_w)
            if t_text is None:                                      # 열이 밀려 읽힌 경우: 숫자 칸을 앞에서부터 총길이·단위중량·총중량으로 본다
                nums = [c for c in row if c and re.search(r'\d', str(c))]
                if len(nums) >= 3:
                    t_text, uw, w = nums[0], parse_number(nums[1]), nums[2]
            groups.append({'소계행': True, 'rows': cur, 'length_text': t_text, 'unit_weight': uw, 'weight_text': w, 'where': where(row)})
            cur = []
            continue
        d, l_text, n_text, t_text = get(row, i_d), get(row, i_l), get(row, i_n), get(row, i_t)
        pw = parse_number(get(row, i_w)) if i_w is not None else None
        if pw is not None and parse_number(get(row, i_uw)) is not None:          # 줄마다 중량이 적힌 서식: 검산하지 못하는 줄(길이 여러 개, '각1개')도 합계 비교에는 적힌 값 그대로 넣는다
            printed.append(pw)
        N = parse_number(n_text)
        l_cands = [c for c in meter_candidates(l_text) if 0.01 <= c <= 100]
        if N is None or not l_cands:
            continue
        t_cands = meter_candidates(t_text)
        matched = [l for l in l_cands if any(abs(l * N - t) <= LENGTH_TOL_M for t in t_cands)] if t_cands else []
        L_m = matched[0] if matched else l_cands[0]                  # 맞는 해석이 있으면 그것, 없으면 가장 그럴듯한(0.01~100m) 해석
        expected_m = L_m * N
        if t_cands and not matched:
            findings.append({'kind': '길이x본수 불일치', 'detail': f'길이 {l_text} x 본수 {n_text} = {expected_m:,.3f}m 인데 총길이는 {t_text}', 'where': where(row)})
        row_uw, row_w = parse_number(get(row, i_uw)), get(row, i_w)
        if row_uw is not None and parse_number(row_w) is not None:            # 줄마다 단위중량·총중량이 있는 서식(소계 줄 없음): 줄 하나가 곧 한 묶음이다
            groups.append({'소계행': True, 'rows': [{'직경': (str(d).strip() if d else ''), 'length_m': expected_m, 'text': t_text}], 'length_text': t_text, 'unit_weight': row_uw,
                           'weight_text': row_w, 'where': where(row)})
        else:
            cur.append({'직경': (str(d).strip() if d else ''), 'length_m': expected_m, 'text': t_text})
        all_rows.append({'mark': _norm(get(row, i_no)), 'dia': (str(d).strip() if d else ''), 'length_m': L_m, 'count': N, 'where': where(row)})
    out = _finish_rebar(groups, findings, total_text, sum_text, w_kg, printed)
    out['rows'] = all_rows
    return out


def _finish_rebar(groups, findings, total_text, sum_text=None, w_kg=False, printed=None):
    """w_kg: 표의 총중량이 kg 으로 적혀 있으면 True(톤으로 바꿔 비교하고 소수 둘째 자리 반올림 허용 범위를 좁게 쓴다)."""
    scale, tol, unit = (0.001, 0.000011, 'kg') if w_kg else (1.0, WEIGHT_TOL, '톤')
    out_groups, sub_weights = [], []
    for g in groups:
        if not g.get('소계행'):
            continue
        rows = g['rows']
        length_m = sum(r['length_m'] for r in rows)
        diameters = sorted({r['직경'] for r in rows if r['직경']})
        if length_matches(length_m, g['length_text']) is False:
            findings.append({'kind': '소계 총길이 불일치', 'detail': f'위 줄들의 총길이 합 {length_m:,.3f}m 인데 소계는 {g["length_text"]}', 'where': g['where']})
        uw = g['unit_weight']
        computed = (length_m * uw / 1000.0) if uw is not None else None          # 총길이(m) x 단위중량(kg/m) / 1000 = 톤
        weight = parse_number(g['weight_text'])
        weight = weight * scale if weight is not None else None
        if computed is not None and weight is not None and abs(computed - weight) > tol:
            findings.append({'kind': '소계 중량 불일치', 'detail': f'{length_m:,.3f}m x {uw} kg/m = {computed / scale:.{4 if not w_kg else 3}f}{unit} 인데 소계 중량은 {g["weight_text"]}{unit}', 'where': g['where']})
        if weight is not None:
            sub_weights.append(weight)
        out_groups.append({'diameters': diameters, 'length_m': length_m, 'unit_weight': uw, 'weight': weight, 'computed': computed})
    tol_total = tol
    if printed and not any(len(g['rows']) > 1 for g in groups if g.get('소계행')):          # 줄마다 중량이 적힌 표(여러 줄을 묶는 소계가 없는 표)는 적힌 줄 중량 전부의 합을 합계와 비교한다
        sub_weights = [w * scale for w in printed]
        tol_total = tol * max(1.0, (len(printed) + 1) / 2.0)           # 줄마다 반올림된 값을 더하므로 줄 수만큼 반올림 오차가 쌓일 수 있다
    total = parse_number(total_text)
    total = total * scale if total is not None else None
    for label, text in (('TOTAL', total_text), ('합계', sum_text)):                 # 표에 '합계' 줄과 'TOTAL' 줄이 둘 다 있으면 각각 소계의 합과 대조한다
        val = parse_number(text)
        val = val * scale if val is not None else None
        if val is not None and sub_weights and abs(sum(sub_weights) - val) > tol_total:
            f3 = (lambda w: f'{w / scale:.2f}') if w_kg else (lambda w: f'{w:.3f}')
            findings.append({'kind': '합계 중량 불일치', 'detail': f'소계 {" + ".join(f3(w) for w in sub_weights)} = {f3(sum(sub_weights))}{unit} 인데 {label}는 {text}', 'where': '합계/TOTAL'})
    if total is None:
        total = parse_number(sum_text)
        total = total * scale if total is not None else None
    return {'groups': out_groups, 'total': total, 'findings': findings}


# ------------------------------------------------------------------ 철근 상세도 표기 <-> 철근표
def check_callouts_vs_table(callouts, rebar):
    """도면의 철근 표기(① H13 L=5,800 N=10)와 철근표의 같은 번호 줄(직경·길이·본수)을 대조한다."""
    findings = []
    rows = {r['mark']: r for r in (rebar or {}).get('rows', []) if r['mark']}
    for c in callouts or []:
        mark = _norm(c.get('mark'))
        r = rows.get(mark)
        if r is None:
            continue                                                      # 철근표에 그 번호가 없으면 다른 검사 영역이므로 여기서는 말하지 않는다
        diffs = []
        if c.get('dia') and r['dia'] and _norm(c['dia']).upper() != _norm(r['dia']).upper():
            diffs.append(f'직경 표기 {c["dia"]} / 표 {r["dia"]}')
        cl = meter_candidates(c.get('length'))
        if cl and not any(abs(a - r['length_m']) <= LENGTH_TOL_M for a in cl):
            diffs.append(f'길이 표기 {c["length"]} / 표 {r["length_m"] * 1000:,.0f}mm')
        cn = parse_number(c.get('count'))
        if cn is not None and abs(cn - r['count']) > 1e-9:
            diffs.append(f'본수 표기 {c["count"]} / 표 {r["count"]:g}')
        if diffs:
            findings.append({'kind': '철근 상세도 표기 != 철근표', 'detail': f'번호 {mark}: ' + ', '.join(diffs), 'where': r['where']})
    return findings


def check_unmarked_callouts_vs_table(callouts, rebar):
    """번호(①)가 없는 철근 표기('H16 L=5,200 N=14')와 철근표 줄을 직경·길이·본수로 짝지어 대조한다(DXF 도면: 번호가 도형 안에 있어 글자로 읽히지 않음).
    - 직경·길이·본수가 모두 같은 철근표 줄이 있으면 일치.
    - 일치하지 않는 표기는, 아직 짝이 없는 줄 중 '직경·길이·본수 중 하나만 다른' 줄이 **딱 하나**이고 그 줄도 다른 표기의 후보가 아닐 때만 불일치로 지적한다.
    - 그 밖에는 어느 줄의 표기인지 정할 수 없으므로 지적하지 않고 개수만 알린다(확인 불가).
    반환: (지적 목록, 확인하지 못한 표기 수)."""
    rows = [r for r in (rebar or {}).get('rows', []) if r.get('dia') and r.get('length_m') is not None and r.get('count') is not None]
    cs, seen = [], set()
    for c in callouts or []:
        if _norm(c.get('mark')):
            continue                                                       # 번호가 있는 표기는 check_callouts_vs_table 이 본다
        key = (_norm(c.get('dia')).upper(), _norm(c.get('length')), _norm(c.get('count')))
        cl, cn = meter_candidates(c.get('length')), parse_number(c.get('count'))
        if not key[0] or not cl or cn is None or key in seen:
            continue
        seen.add(key)
        cs.append({'dia': key[0], 'cl': cl, 'cn': cn, 'length': c.get('length'), 'count': c.get('count')})
    if not cs:
        return [], 0
    if not rows:
        return [], len(cs)                                                 # 비교할 철근표 줄이 없다: 대조하지 못했음을 알린다

    def diff(c, r):
        d = _norm(r['dia']).upper() != c['dia']
        l = not any(abs(a - r['length_m']) <= LENGTH_TOL_M for a in c['cl'])
        n = abs(c['cn'] - r['count']) > 1e-9
        return d, l, n

    used, rest = set(), []
    for c in cs:
        ex = [i for i, r in enumerate(rows) if not any(diff(c, r))]
        if ex:
            used.update(ex)
        else:
            rest.append(c)
    cand = {}
    for ci, c in enumerate(rest):
        cand[ci] = [(i, diff(c, rows[i])) for i in range(len(rows)) if i not in used and sum(diff(c, rows[i])) == 1]
    findings, unresolved = [], 0
    for ci, c in enumerate(rest):
        if len(cand[ci]) != 1:
            unresolved += 1
            continue
        i, (d, l, n) = cand[ci][0]
        if sum(1 for cj in cand if any(k == i for k, _ in cand[cj])) != 1:
            unresolved += 1
            continue
        r = rows[i]
        what = []
        if d:
            what.append(f'직경 표기 {c["dia"]} / 표 {r["dia"]}')
        if l:
            what.append(f'길이 표기 {c["length"]} / 표 {r["length_m"] * 1000:,.0f}mm')
        if n:
            what.append(f'본수 표기 {c["count"]} / 표 {r["count"]:g}')
        findings.append({'kind': '철근 상세도 표기 != 철근표', 'detail': f'표기 {c["dia"]} L={c["length"]} N={c["count"]} (번호가 없어 나머지 값이 같은 철근표 줄로 짝지음): ' + ', '.join(what)
                         + (f' [번호 {r["mark"]}]' if r.get('mark') else ''), 'where': r['where']})
    return findings, unresolved


# ------------------------------------------------------------------ 표끼리 대조(재료표 철근 <-> 철근표)
def check_material_vs_rebar(material, rebar):
    """재료표의 철근 수량(톤)을 철근표 소계(직경별)와 대조한다. 직경 하나로 된 묶음만 직접 비교한다(여러 직경이 섞인 소계는 비교하지 않고 알린다)."""
    findings = []
    by_dia = {}
    for g in rebar.get('groups', []):
        if len(g['diameters']) == 1 and g['weight'] is not None:
            by_dia[_norm(g['diameters'][0]).upper()] = g['weight']
    for r in material:
        if '철근' not in _norm(r['공종']) or r['수량'] is None or _norm(r['단위']).upper() not in ('TON', '톤', 'T'):
            continue
        key = _norm(r['규격']).upper()
        if key not in by_dia:
            continue
        if abs(by_dia[key] - r['수량']) > WEIGHT_TOL:
            findings.append({'kind': '재료표 철근량 != 철근표', 'detail': f'재료표 {r["규격"]} {r["원문수량"]}톤, 철근표 소계 {by_dia[key]:.3f}톤 (차이 {by_dia[key] - r["수량"]:+.3f}톤)',
                             'where': f'재료표 {r["공종"]} {r["규격"]}'})
    return findings


def sanitize_tables(data):
    """AI 가 준 구조가 약속과 다를 수 있다(열이 문자열 목록이 아님, 줄이 목록이 아님 등). 형식이 맞는 표만 남기고 버린 개수를 센다."""
    clean, dropped = [], 0
    raw = data.get('tables') if isinstance(data, dict) else None
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict) or not isinstance(t.get('rows'), list) or not isinstance(t.get('columns'), list):
            dropped += 1
            continue
        rows = [r for r in t['rows'] if isinstance(r, list)]
        if len(rows) != len(t['rows']):
            dropped += 1
            continue
        clean.append({'name': str(t.get('name') or ''), 'structure': str(t.get('structure') or '').strip(), 'basis': str(t.get('basis') or '').strip(), 'columns': [str(c) if c is not None else '' for c in t['columns']],
                      'rows': [[c if isinstance(c, (str, int, float)) or c is None else str(c) for c in r] for r in rows]})
    return clean, dropped


def _head(t):
    return _norm(t.get('name', '')) + ''.join(_norm(c) for c in (t.get('columns') or []))


def is_rebar_table(t):
    """철근표: 직경·길이와 본수(또는 수량) 열이 있는 표. 서식에 따라 열 이름이 번호/기호, 본수/수량, 총중량/총무게로 다르다."""
    h = _head(t)
    return '직경' in h and '길이' in h and ('본수' in h or '수량' in h)


def is_material_table(t):
    """재료표: 규격과 수량 열이 있고 철근표가 아닌 표."""
    h = _head(t)
    return '규격' in h and '수량' in h and not is_rebar_table(t)


def analyze_page(data):
    """read_pdf_page 결과 -> 검산 결과. 도면 안의 표만 사용한다.
    한 장에 재료표가 여러 개일 수 있다(실측: 금천지구 배수구조물 상세도 2-1 은 J형측구 TYPE-A·TYPE-B·U형수로 재료표 3개). 표마다 blocks 에 따로 담고,
    material 은 첫 표(표가 하나인 쪽과 같은 형태 유지)다. 철근표는 철근 규격 구성이 같은 재료표 하나에만 짝지어 대조한다(짝이 하나로 정해지지 않으면 대조하지 않는다)."""
    tables, dropped = sanitize_tables(data)
    material_ts = [t for t in tables if is_material_table(t)]
    rebar_t = next((t for t in tables if is_rebar_table(t)), None)
    blocks = [{'structure': t.get('structure', ''), 'basis': t.get('basis', ''), 'name': t.get('name', ''), 'material': material_rows(t)} for t in material_ts]
    material = blocks[0]['material'] if blocks else []
    result = {'title': data.get('title'), 'structure': data.get('structure'), 'scale': data.get('scale'),
              'material': material, 'blocks': blocks, 'rebar': None, 'rebar_block': None, 'findings': [], 'dropped_tables': dropped,
              'other_tables': [t.get('name', '') for t in tables if t not in material_ts and t is not rebar_t]}
    if not rebar_t and data.get('source') == 'dxf':
        _, result['callouts_unresolved'] = check_unmarked_callouts_vs_table(data.get('rebar_callouts') if isinstance(data.get('rebar_callouts'), list) else [], None)
    if rebar_t:
        rebar = check_rebar_table(rebar_t)
        result['rebar'] = rebar
        result['findings'].extend(rebar['findings'])
        callouts = [c for c in (data.get('rebar_callouts') or []) if isinstance(c, dict)] if isinstance(data.get('rebar_callouts'), list) else []
        result['findings'].extend(check_callouts_vs_table(callouts, rebar))
        if data.get('source') == 'dxf':                                     # 번호가 글자로 읽히지 않는 DXF 에서만(PDF 는 AI 가 번호까지 읽어 위의 검사를 쓴다)
            unmarked, unresolved = check_unmarked_callouts_vs_table(callouts, rebar)
            result['findings'].extend(unmarked)
            result['callouts_unresolved'] = unresolved
        pick = None
        if len(blocks) == 1:
            pick = 0
        elif len(blocks) > 1:
            dias = {_norm(r['dia']).upper() for r in rebar.get('rows', []) if r['dia']}
            same = [i for i, b in enumerate(blocks)
                    if dias and {_norm(m['규격']).upper() for m in b['material'] if '철근' in _norm(m['공종'])} == dias]
            if len(same) == 1:
                pick = same[0]
        result['rebar_block'] = pick
        if pick is not None and blocks[pick]['material']:
            result['findings'].extend(check_material_vs_rebar(blocks[pick]['material'], rebar))
    return result


# ------------------------------------------------------------------ 이중 읽기와 합의
SECOND_DPI = 230
SECOND_LEVEL = 'medium'


def read_page_twice(pdf_path, page_index=0, generate=None, generate_b=None):
    """같은 쪽을 두 번 읽는다(1차: 170dpi·사고 low, 2차: 230dpi·사고 medium). 돌려주는 값: (1차 결과, 2차 결과 또는 None, 2차 실패 이유 또는 None).
    실측(금천지구 집수정 상세도 9-5): 1차 설정으로는 재료표 H16 0.163 을 0.183 으로 두 번 연속 잘못 읽었다(같은 이미지라 같은 오류).
    그래서 해상도와 설정을 바꿔 한 번 더 읽고, 두 번 모두 같은 값만 확정으로 본다."""
    a = read_pdf_page(pdf_path, page_index, generate=generate)
    rot = a.get('rotation_used')
    try:
        b = read_pdf_page(pdf_path, page_index, generate=generate_b or generate, rotations=(rot,) if rot is not None else ROTATIONS, dpi=SECOND_DPI, thinking_level=SECOND_LEVEL)
        return a, b, None
    except Exception as e:                                           # 2차가 실패해도 1차 결과는 쓰되 '확정 아님'으로 표시한다
        if getattr(e, 'kind', None) in ('credits', 'key'):
            raise
        return a, None, (getattr(e, 'user_message', None) or type(e).__name__)


def _material_key(m):
    return (_norm(m['공종']), _norm(m['규격']).upper())


def _item_keys(block):
    return {_material_key(m) for m in block['material']}


def _jaccard(x, y):
    return len(x & y) / len(x | y) if (x | y) else 1.0


def _pair_blocks(ba, bb):
    """두 번 읽은 재료표 목록을 서로 짝짓는다 -> [(첫 읽기 번호, 둘째 읽기 번호)] 또는 None(짝지을 수 없음).
    같은 쪽을 두 번 읽으면 AI 가 표 제목을 조금씩 다르게 적는다('집수정상세도 (9-2)' / '( 1.0 X 1.0 X 0.9)')는 것을 실측했으므로 제목에만 기대지 않는다. 순서:
    1) 표 개수가 다르면 None  2) 표가 하나면 그 둘  3) 제목이 모두 있고 겹치지 않으며 같은 집합이면 제목으로
    4) 위치마다 항목 구성(공종·규격)이 충분히 비슷하면(Jaccard 0.5 이상) 위치로  5) 그렇지 않으면 항목 구성이 가장 비슷한 쪽으로 일대일 짝짓기(모호하면 None)."""
    if len(ba) != len(bb):
        return None
    n = len(ba)
    if n == 1:
        return [(0, 0)]
    la = [_norm(b.get('structure', '')).lower() for b in ba]
    lb = [_norm(b.get('structure', '')).lower() for b in bb]
    if all(la) and all(lb) and len(set(la)) == n and len(set(lb)) == n and set(la) == set(lb):
        return [(i, lb.index(la[i])) for i in range(n)]
    ka, kb = [_item_keys(b) for b in ba], [_item_keys(b) for b in bb]
    if all(_jaccard(ka[i], kb[i]) >= 0.5 for i in range(n)):
        return [(i, i) for i in range(n)]
    pairs, used = [], set()
    for i in range(n):
        scores = sorted(((_jaccard(ka[i], kb[j]), j) for j in range(n) if j not in used), reverse=True)
        if not scores or scores[0][0] < 0.5 or (len(scores) > 1 and scores[1][0] >= scores[0][0]):
            return None                                                  # 가장 비슷한 표가 하나로 정해지지 않으면 서로 다른 표를 비교하지 않는다
        pairs.append((i, scores[0][1]))
        used.add(scores[0][1])
    return pairs


def _diff_material(ma, mb_rows):
    """재료표 한 개를 두 번 읽은 결과(항목 목록 둘)에서 수량·규격이 서로 다른 항목."""
    import difflib
    out = []
    mb = {_material_key(m): m for m in mb_rows}
    used_b = set()
    for m in ma:
        other = mb.get(_material_key(m))
        if other is None:                                            # 규격 글자가 읽을 때마다 조금 달라지는 경우: 같은 공종에서 가장 비슷한 규격
            best, best_r = None, 0.0
            for k, cand in mb.items():
                if k in used_b or k[0] != _norm(m['공종']):
                    continue
                r = difflib.SequenceMatcher(None, k[1], _norm(m['규격']).upper()).ratio()
                if r > best_r:
                    best, best_r = cand, r
            other = best if best_r >= 0.8 else None
        if other is None:
            out.append({'공종': m['공종'], '규격': m['규격'], '1차': m['수량'], '2차': None})
            continue
        used_b.add(_material_key(other))
        spec_diff = _norm(m['규격']).upper() != _norm(other['규격']).upper()
        qty_diff = (m['수량'] is None) != (other['수량'] is None) or (m['수량'] is not None and abs(m['수량'] - other['수량']) > 1e-9)
        if qty_diff or spec_diff:
            out.append({'공종': m['공종'], '규격': m['규격'], '1차': m['수량'], '2차': other['수량'], 'spec2': other['규격'] if spec_diff else None})
    for k, cand in mb.items():                                       # 둘째 읽기에만 나온 항목(첫 읽기가 놓친 줄)도 불확실로 알린다
        if k not in used_b:
            out.append({'공종': cand['공종'], '규격': cand['규격'], '1차': None, '2차': cand['수량'], 'only_second': True})
    return out


def consensus(data_a, data_b):
    """두 번 읽은 결과를 합친다. 1차 분석을 기본으로 하고:
    - confirmed: 두 번 모두 같은 지적(구분·내용 같음)
    - uncertain: 한 번만 나온 지적(읽은 값이 달라서 생긴 것일 수 있음)
    - disagreements: 재료표에서 두 번 읽은 수량이 서로 다른 항목(이 항목은 다른 표와의 불일치 판정에서 믿지 않는다)
    data_b 가 None 이면 확정할 수 없으므로 모든 지적을 uncertain 으로 둔다."""
    a = analyze_page(data_a)
    out = {'analysis': a, 'second_read': data_b is not None, 'confirmed': [], 'uncertain': [], 'disagreements': []}
    if data_b is None:
        out['uncertain'] = [{**f, 'why': '두 번째 읽기를 하지 못해 확인되지 않음'} for f in a['findings']]
        return out
    b = analyze_page(data_b)
    key = lambda f: (f['kind'], re.sub(r'(?<=\d)[.,](?=\d{3}(?!\d))', '', re.sub(r'\s+', '', f['detail'])))      # 5,200 과 5.200 은 같은 숫자(AI 가 쉼표/마침표를 다르게 옮김)
    keys_b = {key(f) for f in b['findings']}
    keys_a = {key(f) for f in a['findings']}
    for f in a['findings']:
        (out['confirmed'] if key(f) in keys_b else out['uncertain']).append(f if key(f) in keys_b else {**f, 'why': '두 번째 읽기에서는 나오지 않음(읽은 값이 달랐음)'})
    for f in b['findings']:
        if key(f) not in keys_a:
            out['uncertain'].append({**f, 'why': '두 번째 읽기에서만 나옴(읽은 값이 달랐음)'})
    pairing = _pair_blocks(a['blocks'], b['blocks'])
    if pairing is not None:
        for i, j in pairing:
            for d in _diff_material(a['blocks'][i]['material'], b['blocks'][j]['material']):
                out['disagreements'].append({**d, 'block': i})
    else:                                                              # 두 번 읽은 표를 짝지을 수 없으면(개수가 다르거나 제목으로 구별되지 않는 순서 변화) 첫 읽기의 모든 재료표 항목을 불확실로 둔다
        for i, ba in enumerate(a['blocks']):
            for m in ba['material']:
                out['disagreements'].append({'공종': m['공종'], '규격': m['규격'], '1차': m['수량'], '2차': None, 'block': i})
    return out

