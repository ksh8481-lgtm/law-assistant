"""도면(PDF) 한 쪽을 이미지로 읽어 도면 안의 표(재료표·철근표·수량표)를 구조화하고, 표 안의 산술을 코드로 검산한다.

[왜 이미지로 읽나] CAD 에서 출력한 PDF 는 글자가 선(윤곽)으로 바뀌어 글자 추출이 안 된다(실측: 금천지구 도면 85쪽 전부 글자 수 0).
[역할 분담 - 원칙] AI 는 이미지의 글자를 표로 **옮겨 적기만** 한다(계산·추정 금지, 읽을 수 없으면 null). 길이 x 본수, 소계, 합계, 표끼리 대조는 모두 **코드**가 한다.
산술이 맞지 않으면 "판독 불확실 또는 도면 오류"로 표시하고 어느 줄인지 근거를 붙인다.

[숫자 표기] 도면의 "73,600"을 AI 가 "73.600"으로 옮기는 일이 실측에서 있었다(쉼표/마침표 혼동). 그래서 숫자는 한 가지로 단정하지 않고 산술로 맞는 쪽을 고른다(길이 단위 mm/m).
"""
import json
import math
import re

DEFAULT_DPI = 170
MAX_RENDER_PIXELS = 10_000_000       # 쪽 하나를 그릴 때 최대 화소(RGB 약 30MB). A0 도면을 230dpi 로 그리면 8천만 화소라 메모리 512MB 를 넘는다 -> 큰 쪽은 해상도를 낮춘다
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
JSON 으로만 답하세요: {"upright": true, "title": "...", "scale": "...", "structure": "...", "tables": [{"name": "표 이름", "columns": ["열 이름", ...], "rows": [["칸", ...], ...]}], "rebar_callouts": [{"mark": "1", "dia": "H13", "length": "5,800", "count": "10"}]}"""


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
def render_page_png(pdf_path, page_index=0, dpi=DEFAULT_DPI, rotation=270):
    """PDF 한 쪽을 PNG 바이트로. rotation 은 쪽을 시계 방향으로 돌릴 각도(270 = 반시계 90°)."""
    import pymupdf
    doc = pymupdf.open(pdf_path)
    try:
        pg = doc[page_index]
        pg.set_rotation(rotation)
        w_in, h_in = pg.rect.width / 72.0, pg.rect.height / 72.0
        if w_in * h_in * dpi * dpi > MAX_RENDER_PIXELS:                      # 큰 도면은 화소 수 상한에 맞춰 해상도를 낮춘다(작은 글자는 덜 또렷해질 수 있다)
            dpi = max(60, int((MAX_RENDER_PIXELS / (w_in * h_in)) ** 0.5))
        return pg.get_pixmap(dpi=dpi).tobytes('png')
    finally:
        doc.close()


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
    i_no, i_d, i_l, i_n = _find(cols, '번호'), _find(cols, '직경'), _find(cols, '길이'), _find(cols, '본수')
    i_t = None
    for i, c in enumerate(cols):                                    # '총길이' 가 '길이' 보다 우선
        if '총길이' in c:
            i_t = i
    if i_l is not None and i_l == i_t:                              # '길이' 로 '총길이' 를 잘못 잡지 않게
        for i, c in enumerate(cols):
            if c == '길이':
                i_l = i
    i_uw, i_w = _find(cols, '단위중량'), _find(cols, '총중량')
    findings, groups, cur, all_rows = [], [], [], []
    total_text, sum_text = None, None

    def get(row, i):
        return row[i] if i is not None and i < len(row) else None

    def where(row):
        return ' | '.join(str(c) for c in row if c not in (None, ''))

    for row in table.get('rows') or []:
        row_text = ' '.join(_norm(c) for c in row if c)
        if 'TOTAL' in row_text.upper():
            total_text = next((c for c in reversed(row) if c and re.search(r'\d', str(c))), None)
            continue
        if '합계' in row_text and '소계' not in row_text:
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
        cur.append({'직경': (str(d).strip() if d else ''), 'length_m': expected_m, 'text': t_text})
        all_rows.append({'mark': _norm(get(row, i_no)), 'dia': (str(d).strip() if d else ''), 'length_m': L_m, 'count': N, 'where': where(row)})
    out = _finish_rebar(groups, findings, total_text, sum_text)
    out['rows'] = all_rows
    return out


def _finish_rebar(groups, findings, total_text, sum_text=None):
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
        if computed is not None and weight is not None and abs(computed - weight) > WEIGHT_TOL:
            findings.append({'kind': '소계 중량 불일치', 'detail': f'{length_m:,.3f}m x {uw} kg/m = {computed:.4f}톤 인데 소계 중량은 {g["weight_text"]}톤', 'where': g['where']})
        if weight is not None:
            sub_weights.append(weight)
        out_groups.append({'diameters': diameters, 'length_m': length_m, 'unit_weight': uw, 'weight': weight, 'computed': computed})
    total = parse_number(total_text)
    for label, text in (('TOTAL', total_text), ('합계', sum_text)):                 # 표에 '합계' 줄과 'TOTAL' 줄이 둘 다 있으면 각각 소계의 합과 대조한다
        val = parse_number(text)
        if val is not None and sub_weights and abs(sum(sub_weights) - val) > WEIGHT_TOL:
            findings.append({'kind': '합계 중량 불일치', 'detail': f'소계 {" + ".join(f"{w:.3f}" for w in sub_weights)} = {sum(sub_weights):.3f}톤 인데 {label}는 {text}', 'where': '합계/TOTAL'})
    if total is None:
        total = parse_number(sum_text)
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
        clean.append({'name': str(t.get('name') or ''), 'columns': [str(c) if c is not None else '' for c in t['columns']],
                      'rows': [[c if isinstance(c, (str, int, float)) or c is None else str(c) for c in r] for r in rows]})
    return clean, dropped


def analyze_page(data):
    """read_pdf_page 결과 -> 검산 결과. 도면 안의 표만 사용한다."""
    tables, dropped = sanitize_tables(data)
    material_t = find_table(tables, '규격', '수량')
    rebar_t = find_table(tables, '직경', '본수')
    material = material_rows(material_t) if material_t else []
    result = {'title': data.get('title'), 'structure': data.get('structure'), 'scale': data.get('scale'),
              'material': material, 'rebar': None, 'findings': [], 'dropped_tables': dropped}
    if rebar_t:
        rebar = check_rebar_table(rebar_t)
        result['rebar'] = rebar
        result['findings'].extend(rebar['findings'])
        callouts = [c for c in (data.get('rebar_callouts') or []) if isinstance(c, dict)] if isinstance(data.get('rebar_callouts'), list) else []
        result['findings'].extend(check_callouts_vs_table(callouts, rebar))
        if material:
            result['findings'].extend(check_material_vs_rebar(material, rebar))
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
    import difflib
    mb = {_material_key(m): m for m in b['material']}
    used_b = set()
    for m in a['material']:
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
            out['disagreements'].append({'공종': m['공종'], '규격': m['규격'], '1차': m['수량'], '2차': None})
            continue
        used_b.add(_material_key(other))
        spec_diff = _norm(m['규격']).upper() != _norm(other['규격']).upper()
        qty_diff = (m['수량'] is None) != (other['수량'] is None) or (m['수량'] is not None and abs(m['수량'] - other['수량']) > 1e-9)
        if qty_diff or spec_diff:
            out['disagreements'].append({'공종': m['공종'], '규격': m['규격'], '1차': m['수량'], '2차': other['수량'], 'spec2': other['규격'] if spec_diff else None})
    return out

