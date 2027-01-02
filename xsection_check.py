"""횡단면도의 측점별 수량 표 ↔ 토공량계산서의 측점별 단면적 대조.

횡단면도는 단면마다 작은 표(NO. 0+1.50, 지반고·계획고, 흙깎기 토사 5.43 ...)가 붙어 있다. 이 표의 글자는 글자 정보가 없는
그림(벡터 도형)이라 AI 가 이미지에서 **옮겨 적기만** 하고(표마다 두 번, 해상도·설정을 바꿔), 두 번 모두 같은 값만 확정으로 본다.
비교는 프로그램이 한다: 같은 측점의 토공량계산서 단면적(또는 길이)과 허용 오차 안에서 같은지.
원인은 추측하지 않고 숫자 차이만 보고한다. 읽지 못하거나 두 번이 다른 값은 "확인하지 못함"으로 남긴다.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import haul_check

WORKERS = 3
MAX_TABLES = 150                    # 한 번에 읽을 표 상한(AI 호출 2회씩)
FRAME_W = (113.0, 121.0)            # 표 바깥틀 크기(pt). 금천지구 횡단면도 63개 모두 117 x 191(124x178·130x190 도형은 표가 아니었다)
FRAME_H = (187.0, 195.0)
PAD = 4.0
READ_A = (220, 'low')               # (dpi, 사고 수준) 1차
READ_B = (300, 'medium')            # 2차: 해상도와 설정을 바꿔 같은 오독이 반복되지 않게
ROTATIONS = (270, 90, 180, 0)
TOL = 0.06                          # 도면은 소수 둘째 자리, 계산서는 첫째 자리까지 찍는다(0.005 + 0.05)

# 도면 표의 칸 -> 토공량계산서 열(경로, 첫째 열 = 면적 또는 길이)
FIELDS = [
    ('벌개제근', ('벌개제근',), '길이'),
    ('흙깎기·토사', ('흙깎기', '토사'), '면적'),
    ('흙깎기·리핑암', ('흙깎기', '리핑암'), '면적'),
    ('흙쌓기·노체', ('흙쌓기', '노체'), '면적'),
    ('흙쌓기·노상', ('흙쌓기', '노상'), '면적'),
    ('되메우기', ('되메우기',), '면적'),
    ('층따기·노체', ('층따기', '노체'), '면적'),
    ('층따기·노상', ('층따기', '노상'), '면적'),
    ('측구터파기·토사', ('측구터파기', '토사'), '면적'),
    ('측구터파기·리핑암', ('측구터파기', '리핑암'), '면적'),
]
KEYS = [f[0] for f in FIELDS]

PROMPT = """이 이미지는 횡단면도에 붙은 **수량 표 한 개**입니다(맨 위 줄 'NO. 0 + 1.50' 같은 측점, 아래에 칸마다 이름과 숫자). 숫자를 **보이는 그대로** 옮겨 적으세요. 계산·추정·보정 금지.
- 표가 똑바로 서 있지 않으면(글자가 옆으로 눕거나 뒤집혀 있으면) upright 를 false 로 하세요.
- station: 맨 위 줄의 측점을 그대로(예: "0+1.50", 공백 없이).
- values: 아래 이름의 칸 **오른쪽에 적힌 숫자**. 칸이 비어 있으면 빈 문자열 "". 숫자가 아닌 것은 적지 마세요.
  - "벌개제근": 가운데 왼쪽 '벌개제근' 칸 오른쪽의 숫자
  - "흙깎기·토사", "흙깎기·리핑암": 왼쪽 아래 큰 묶음 '흙깎기' 안의 '토사', '리핑암' 칸 숫자
  - "흙쌓기·노체", "흙쌓기·노상": 가운데 위 큰 묶음 '흙쌓기' 안의 '노체', '노상' 칸 숫자
  - "되메우기": '되메우기 및 다짐공' 칸 숫자
  - "층따기·노체", "층따기·노상": 오른쪽 아래 묶음 '층따기' 안의 '노체', '노상' 칸 숫자
  - "측구터파기·토사", "측구터파기·리핑암": 오른쪽 맨 아래 묶음 '측구터파기' 안의 '토사', '리핑암' 칸 숫자
- 위 이름 외의 칸(지반고, 계획고, 표토제거, 발파암 등)은 적지 마세요.
JSON 만 답하세요: {"upright": true, "station": "0+1.50", "values": {"벌개제근": "5.99", "흙깎기·토사": "5.43", ...}}
모든 이름(%s)을 values 에 넣고, 빈 칸은 ""."""  % ', '.join(KEYS)


def _skipped(note):
    return {'recognized': True, 'skipped': True, 'notes': [note],
            'markdown': '## 📐 횡단면도 수량 표 ↔ 토공량계산서 단면적 대조\n- ℹ️ ' + note}


class XSectionError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 말."""


# ------------------------------------------------------------------ 표 찾기·그리기
def find_frames(pdf_path, max_pages=None):
    """PDF 에서 수량 표의 바깥틀(벡터 사각형)을 찾는다 -> [(쪽 번호, (x0, y0, x1, y1))]. 위에서 아래, 왼쪽에서 오른쪽 순."""
    import pymupdf
    out = []
    with pymupdf.open(pdf_path) as doc:
        for pno, pg in enumerate(doc):
            if max_pages is not None and pno >= max_pages:
                break
            seen = set()
            frames = []
            for d in pg.get_drawings():
                r = d['rect']
                if FRAME_W[0] <= r.width <= FRAME_W[1] and FRAME_H[0] <= r.height <= FRAME_H[1]:
                    key = (round(r.x0 / 3), round(r.y0 / 3))
                    if key in seen:
                        continue
                    seen.add(key)
                    frames.append((r.x0, r.y0, r.x1, r.y1))
            frames.sort(key=lambda f: (round(f[1] / 40), f[0]))
            out.extend((pno, f) for f in frames)
    return out


MIN_FRAMES_TO_CLASSIFY = 2          # 우연히 같은 크기 사각형 하나가 있는 일반 도면을 횡단면도로 잘못 보지 않도록
MAX_SCAN_PAGES = 120                # 도형을 읽는 쪽 수 상한(큰 PDF 로 시간·메모리를 쓰지 않게)


def looks_like_cross_section(pdf_path):
    """횡단면도로 보이는지(첫 3쪽에 수량 표 틀이 2개 이상). 실패하면 False."""
    try:
        return len(find_frames(pdf_path, max_pages=3)) >= MIN_FRAMES_TO_CLASSIFY
    except Exception:
        return False


def render_crop(pdf_path, page_index, rect, dpi, rotation):
    import pymupdf
    from drawing_tables import _RENDER_LOCK, release_render_cache                  # 도면 쪽 그리기와 같은 잠금(동시에 그리지 않는다)
    with _RENDER_LOCK:
        try:
            with pymupdf.open(pdf_path) as doc:
                pg = doc[page_index]
                x0, y0, x1, y1 = rect
                clip = pymupdf.Rect(x0 - PAD, y0 - PAD, x1 + PAD, y1 + PAD) & pg.rect
                m = pymupdf.Matrix(dpi / 72.0, dpi / 72.0).prerotate(rotation)
                return pg.get_pixmap(matrix=m, clip=clip).tobytes('png')
        finally:
            release_render_cache()                                                  # 문서를 닫은 뒤에 비워야 쓰던 항목이 남지 않는다


# ------------------------------------------------------------------ AI 읽기
def _generate_default(png, prompt, level):
    import gemini_client as gc
    from google.genai import types
    r = gc.generate([types.Part.from_bytes(data=png, mime_type='image/png'), prompt], model=gc.main_model(), json_mode=True,
                    temperature=0, label='횡단면 표 판독', thinking_level=level)
    return r.text


def read_one(png, level, generate=None):
    gen = generate or _generate_default
    raw = gen(png, PROMPT, level)
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise XSectionError('AI 가 표를 JSON 으로 돌려주지 않았습니다.')
    if not isinstance(data, dict):
        raise XSectionError('AI 응답 형식이 올바르지 않습니다.')
    return data


def read_frame(pdf_path, page_index, rect, generate=None, generate_b=None):
    """표 한 개를 세워서 두 번 읽는다 -> (1차, 2차 또는 None, 2차 실패 이유). 세로 방향은 AI 가 'upright=false'라고 하면 다른 각도로 다시."""
    a = None
    rot_used = None
    for rot in ROTATIONS:
        data = read_one(render_crop(pdf_path, page_index, rect, READ_A[0], rot), READ_A[1], generate)
        if data.get('upright', True) is not False and data.get('station'):
            a, rot_used = data, rot
            break
        a = a or data
    if rot_used is None:
        return a, None, None
    try:
        b = read_one(render_crop(pdf_path, page_index, rect, READ_B[0], rot_used), READ_B[1], generate_b or generate)
        return a, b, None
    except Exception as e:
        if getattr(e, 'kind', None) in ('credits', 'key'):
            raise
        return a, None, (getattr(e, 'user_message', None) or type(e).__name__)


# ------------------------------------------------------------------ 두 번 읽기 합의
def parse_value(s):
    """도면 칸의 글자 -> (상태, 값). 빈 칸은 ('blank', 0.0), 숫자는 ('num', 값), 그 밖은 ('bad', None)."""
    t = ('' if s is None else str(s)).replace(',', '').replace(' ', '').strip()
    if t == '' or t in ('-', '—'):
        return 'blank', 0.0
    if re.match(r'^-?\d+(?:\.\d+)?$', t):
        return 'num', float(t)
    return 'bad', None


def norm_station(s):
    """'0+1.50', '3+10.98(전)', '3+10.98[후]' -> ('3+10.98', '전'|'후'|''). 읽을 수 없으면 None.
    (전)/(후)는 같은 측점에서 단면이 계단처럼 바뀌는 두 줄(앞 줄·뒤 줄)을 가리킨다."""
    t = re.sub(r'\s+', '', str(s or '')).lstrip('.')
    m = re.match(r'^(\d+\+\d+(?:\.\d+)?)\s*(?:[(\[]?([전후])[)\]]?)?$', t)
    if not m or not haul_check.station_key(m.group(1)):
        return None
    return (m.group(1), m.group(2) or '')


def show_station(st):
    return st[0] + (f'({st[1]})' if st[1] else '')


def confirm(a, b):
    """두 번 읽은 결과 -> {'station', 'values': {키: 값 또는 None}, 'unsure': [키...]}. 측점이 다르거나 2차가 없으면 확정하지 않는다."""
    sa = norm_station(a.get('station'))
    if b is None:
        return {'station': sa, 'values': {}, 'unsure': list(KEYS), 'why': '두 번째 읽기가 없어 확정하지 못함'}
    sb = norm_station(b.get('station'))
    if not sa or sa != sb:
        return {'station': sa or sb, 'values': {}, 'unsure': list(KEYS), 'why': f'측점을 두 번 다르게 읽음({a.get("station")!r} / {b.get("station")!r})'}
    va, vb = a.get('values') or {}, b.get('values') or {}
    values, unsure = {}, []
    for k in KEYS:
        sta, x = parse_value(va.get(k))
        stb, y = parse_value(vb.get(k))
        if sta == 'bad' or stb == 'bad' or abs(x - y) > 1e-9:
            unsure.append(k)
        else:
            values[k] = x
    return {'station': sa, 'values': values, 'unsure': unsure, 'why': ''}


# ------------------------------------------------------------------ 계산서와 대조
def earthwork_index(sections):
    """토공량계산서 구간들 -> {(측점 키, 항목 경로): [값...]} (값 = 그 열 쌍의 첫째 값). 같은 측점이 둘 이상이면 모두 담는다."""
    idx = {}
    for s in sections:
        for k, p in enumerate(s['pairs']):
            kind = p['kind'][0]
            for r in s['rows']:
                sk = haul_check.station_key(r['station'])
                if sk is None:
                    continue
                idx.setdefault((sk, p['key'], kind), []).append(r['vals'][2 * k])
    return idx


FOREIGN_RATIO = 0.5                 # 0이 아닌 칸의 이 비율 이상이 계산서와 다르면 파일 전체가 안 맞는 것으로 본다
FOREIGN_MIN_CELLS = 4


def compare(confirmed_tables, idx):
    """확정된 표 -> (다른 칸 목록, 계산서에 없는 측점 표, 같은 칸 수, 파일별 통계).
    같은 측점이 계산서에 두 줄이면(계단) '전'은 앞 줄, '후'는 뒤 줄과, 표기가 없으면 둘 중 하나와 같으면 같다고 본다."""
    rows, missing, n_same = [], [], 0
    stations_in_sheet = {key[0] for key in idx}
    per_file = {}
    for t in confirmed_tables:
        base, tag = t['station']
        sk = haul_check.station_key(base)
        pf = per_file.setdefault(t['file'], {'tables': 0, 'found': 0, 'cells': 0, 'nonzero': 0, 'diff': 0, 'diff_rows': []})
        pf['tables'] += 1
        if sk not in stations_in_sheet:
            missing.append(t)
            continue
        pf['found'] += 1
        for key, path, kind in FIELDS:
            if key not in t['values']:
                continue
            cand = idx.get((sk, path, kind))
            if cand is None:
                continue
            v = t['values'][key]
            use = cand[:1] if tag == '전' and len(cand) > 1 else cand[-1:] if tag == '후' and len(cand) > 1 else cand
            same = any(abs(v - c) <= TOL for c in use)
            pf['cells'] += 1
            if abs(v) > 1e-9 or any(abs(c) > 1e-9 for c in use):
                pf['nonzero'] += 1
            if same:
                n_same += 1
            else:
                pf['diff'] += 1
                pf['diff_rows'].append({'file': t['file'], 'page': t['page'], 'station': show_station(t['station']), 'item': key, 'drawing': v, 'sheet': use, 'kind': kind})
    for name, pf in per_file.items():
        pf['foreign'] = pf['nonzero'] >= FOREIGN_MIN_CELLS and pf['diff'] / pf['nonzero'] >= FOREIGN_RATIO
        if not pf['foreign']:
            rows.extend(pf['diff_rows'])
    return rows, missing, n_same, per_file


# ------------------------------------------------------------------ 전체
def analyze(inputs, earthwork_results, progress=None, generate=None, generate_b=None, workers=WORKERS):
    """inputs: [{'path','name'}] 횡단면도 PDF, earthwork_results: earthwork_check 결과 중 토공량계산서(kind='earth')들."""
    notes = []
    works = [r for r in earthwork_results if r.get('kind') == 'earth' and r.get('_sections')]
    if not works:
        return _skipped('횡단면도 표가 있는 도면이 올라왔지만, 대조할 토공량계산서(글자 PDF)를 물량산출서 칸에 같이 올리지 않아 읽지 않았습니다(AI 호출 절약).')
    if len(works) > 1:
        return _skipped('토공량계산서가 여러 개라 어느 것과 대조할지 정할 수 없어 횡단면도 대조를 하지 않았습니다.')
    idx = earthwork_index(works[0]['_sections'])
    tasks = []
    for it in inputs:
        try:
            fr = find_frames(it['path'], max_pages=MAX_SCAN_PAGES)
            import pymupdf
            with pymupdf.open(it['path']) as _d:
                if _d.page_count > MAX_SCAN_PAGES:
                    notes.append(f'횡단면도 "{it["name"]}": {_d.page_count}쪽 중 앞의 {MAX_SCAN_PAGES}쪽까지만 봤습니다.')
        except Exception as e:
            notes.append(f'횡단면도 "{it["name"]}": PDF 를 열지 못해 건너뛰었습니다({type(e).__name__}).')
            continue
        tasks.extend((it['name'], it['path'], p, rect) for p, rect in fr)
    if len(tasks) > MAX_TABLES:
        notes.append(f'표 {len(tasks)}개 중 앞의 {MAX_TABLES}개만 읽습니다.')
        tasks = tasks[:MAX_TABLES]
    abort = {}
    results, done = [], [0]

    def work(task):
        name, path, p, rect = task
        if abort:
            return task, None, None
        try:
            return task, read_frame(path, p, rect, generate, generate_b), None
        except Exception as e:
            if getattr(e, 'kind', None) in ('credits', 'key'):
                abort.setdefault('why', getattr(e, 'user_message', None) or str(e))
            return task, None, e

    unread, not_table = [], [0]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for task, got, err in ex.map(work, tasks):
            done[0] += 1
            if progress:
                progress(f'횡단면도 표 {done[0]}/{len(tasks)}개를 읽는 중입니다 (표마다 두 번 읽어 확인)')
            name, path, p, rect = task
            if err is not None or got is None:
                if err is not None and not abort:
                    unread.append((name, f'{getattr(err, "user_message", None) or type(err).__name__}'))
                continue
            a, b, why = got
            if b is None and why is None:                              # 어느 각도로 세워도 측점을 못 읽음 -> 표가 아닌 도형으로 보고 센다
                not_table[0] += 1
                continue
            try:
                c = confirm(a, b)
            except Exception as e:
                unread.append((name, f'읽은 내용을 해석하지 못함({type(e).__name__})'))
                continue
            c['file'], c['page'] = name, p + 1
            if why:
                c['why'] = f'두 번째 읽기 실패({why})'
            results.append(c)
    if not_table[0]:
        notes.append(f'표 모양의 틀 {not_table[0]}개는 측점을 읽을 수 없어 표가 아닌 것으로 보고 건너뛰었습니다.')
    if not tasks:
        notes.append('횡단면도 수량 표의 틀(가로 약 117pt × 세로 약 191pt)을 찾지 못했습니다. 서식이 다른 도면은 읽지 못합니다.')
    if abort:
        notes.append('AI 사용이 막혀(크레딧·인증) 횡단면도 표 읽기를 중단했습니다: ' + abort['why'] + ' 일부 표만 대조했습니다(전체 도면에 대한 검토가 아닙니다).')
    confirmed = [c for c in results if c['values']]
    rows, missing, n_same, per_file = compare(confirmed, idx)
    unsure_items = [(c, k) for c in results for k in c['unsure'] if c['values'] or c['unsure']]
    unconfirmed_tables = [c for c in results if not c['values']]
    out = {'recognized': True, 'skipped': False, 'notes': notes, 'differences': rows, 'missing': missing, 'unconfirmed_tables': unconfirmed_tables,
           'unread': unread, 'per_file': per_file, 'stats': {'frames': len(tasks), 'read': len(results), 'confirmed': len(confirmed), 'same': n_same, 'diff': len(rows)},
           'unsure_cells': sum(len(c['unsure']) for c in confirmed)}
    out['markdown'] = markdown(out)
    return out


def _f(v):
    return f'{v:,.2f}'


def markdown(r):
    st = r['stats']
    out = ['## 📐 횡단면도 수량 표 ↔ 토공량계산서 단면적 대조',
           '횡단면도 표의 숫자는 AI가 그림에서 **옮겨 적기만** 했고(표마다 두 번, 두 번 모두 같은 값만 확정), 비교는 프로그램이 했습니다. 두 번 읽어 같다고 해서 맞다는 증거는 아니므로 차이가 나온 곳은 원본 도면에서 확인해 주세요. 도면 표의 빈 칸은 0으로 봤습니다. 도면은 소수 둘째 자리, 계산서는 첫째 자리까지 적혀 오차 0.06 이내는 같다고 봤습니다.']
    out.append(f'\n- 표 {st["frames"]}개 중 읽은 것 {st["read"]}개, 두 번 읽어 확정된 표 {st["confirmed"]}개. 확정된 칸 중 계산서와 같은 곳 {st["same"]}개, 다른 곳 {st["diff"]}개.')
    if r['unsure_cells']:
        out.append(f'- 두 번 읽은 값이 달라 대조에서 뺀 칸이 {r["unsure_cells"]}개 있습니다(확인하지 못함).')
    if r['unconfirmed_tables']:
        out.append(f'- 확정하지 못한 표 {len(r["unconfirmed_tables"])}개(대조 안 함): ' + ', '.join(f'{c["file"]} {show_station(c["station"]) if c["station"] else "?"}({c["why"]})' for c in r['unconfirmed_tables'][:8]) + (' …' if len(r['unconfirmed_tables']) > 8 else ''))
    foreign = {n: pf for n, pf in r['per_file'].items() if pf['foreign']}
    if foreign:
        out.append('\n**파일 전체가 계산서와 맞지 않는 도면**(칸별 나열은 생략, 같은 측점 번호가 있어도 다른 노선이거나 다른 판의 도면·계산서일 수 있어 원인은 확인하지 못했습니다)\n')
        out.append('| 도면 | 확정된 표 | 계산서에 있는 측점 | 대조한 0이 아닌 칸 중 다른 칸 |')
        out.append('|---|---|---|---|')
        for n, pf in foreign.items():
            out.append(f'| {n} | {pf["tables"]} | {pf["found"]} | {pf["diff"]} / {pf["nonzero"]} |')
    if r['differences']:
        out.append(f'\n**계산서와 다른 곳 {len(r["differences"])}건**\n')
        out.append('| 측점 | 항목 | 도면 표 | 토공량계산서 | 차이 | 도면 |')
        out.append('|---|---|---|---|---|---|')
        for d in r['differences'][:60]:
            sheet = ' / '.join(_f(c) for c in d['sheet'][:2])
            out.append(f'| {d["station"]} | {d["item"]}({d["kind"]}) | {_f(d["drawing"])} | {sheet} | {_f(d["drawing"] - d["sheet"][0])} | {d["file"]} |')
        if len(r['differences']) > 60:
            out.append(f'| … | 앞 60건만 표시 | | | | |')
    elif st['confirmed'] and not foreign:
        out.append('\n- ⚠️ 계산서와 견준 칸이 하나도 없습니다. **맞다는 뜻이 아니니** 측점과 항목 이름을 직접 확인해 주세요.' if not st['same'] and not st['diff'] else '\n- ✅ 읽어서 확정한 칸에서는 계산서와 다른 곳을 찾지 못했습니다(읽지 못한 표·칸은 위 안내 참고).')
    blank = [n for n, pf in r['per_file'].items() if pf['found'] and not pf['cells']]
    if blank and (st['same'] or st['diff'] or foreign):                          # 다른 도면은 견줬어도 이 도면은 한 칸도 못 견줬다
        out.append('- ⚠️ 측점은 있지만 항목이 맞지 않아 **한 칸도 견주지 못한 도면**: ' + ', '.join(blank[:10]) + (' …' if len(blank) > 10 else ''))
    if r['missing']:
        out.append(f'- 계산서에 없는 측점의 표 {len(r["missing"])}개(대조 안 함): ' + ', '.join(f'{show_station(t["station"])}({t["file"]})' for t in r['missing'][:10]) + (' …' if len(r['missing']) > 10 else ''))
    for f, why in r['unread'][:5]:
        out.append(f'- ℹ️ "{f}" 일부 표를 읽지 못했습니다({why}).')
    for n in r['notes']:
        out.append(f'- ℹ️ {n}')
    return '\n'.join(out)
