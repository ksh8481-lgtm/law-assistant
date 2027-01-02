"""제비율(간접공사비 비율) 대조: 검토할 때마다 조달청 게시판에서 최신 제비율표를 확인해 내역서의 비율과 맞춰 본다. AI 를 쓰지 않는다.

[출처] 조달청 > 시설공사 게시판의 '간접공사비(제비율) 적용기준' 엑셀(토목/건축). 목록은 매번 새로 보고, 새 글일 때만 엑셀을 다시 받는다.
[판정] 조달청 표는 조달청 발주공사 기준이라 다른 기관은 참고자료다. 다르면 '확인 필요'까지만 쓴다.
       안전보건관리비는 고용노동부 고시가 근거라, 표에 적힌 고시 번호가 법제처의 현행 고시와 같은지도 본다.
[보내는 것] 조달청·법제처에는 게시판·고시 이름만 묻는다. 사용자의 내역서 내용은 보내지 않는다.
"""
import html
import os
import re
import tempfile
import threading
from datetime import date

import requests

BASE = 'https://www.pps.go.kr'
BOARD = '00038'
TIMEOUT = (5, 12)
MAX_BYTES = 5 * 1024 * 1024
_MIN_ITEMS = 8                                          # 표에서 이만큼도 못 읽으면 모양이 바뀐 것으로 본다
SAFETY_NOTICE = '건설업 산업안전보건관리비 계상 및 사용기준'
_lock = threading.Lock()
_cache = {}                                             # {'토목': 표, '건축': 표}

# (보여 줄 이름, 내역서 줄 이름에서 찾는 말, 표의 [제목], 모양)
ITEMS = [
    ('간접노무비', '간접노무비', '간접노무비', 'grid'),
    ('산재보험료', '산재보험료|산업재해보상보험료', '산재보험료', 'one'),
    ('고용보험료', '고용보험료', '고용보험료', 'list'),
    ('건강보험료', '(?:국민)?건강보험료', '건강보험료', 'one'),
    ('노인장기요양보험료', '노인장기요양보험료?', '노인장기요양보험료', 'one'),
    ('연금보험료', '(?:국민)?연금보험료', '연금보험료', 'one'),
    ('퇴직공제부금비', '(?:건설근로자)?퇴직공제부금', '퇴직공제부금비', 'one'),
    ('산업안전보건관리비', '산업안전보건관리비', '산업안전보건관리비', 'safety'),
    ('환경보전비', '환경보전비', '환경보전비', 'list'),
    ('기타경비', '기타경비', '기타경비', 'grid'),
    ('하도급대금 지급보증 수수료', '(?:건설)?하도급대금지급보증', '건설하도급대금지급보증서발급수수료', 'list'),
    ('건설기계대여대금 지급보증', '건설기계대여(?:대금|금)지급보증', '건설기계대여대금지급보증액발급금액', 'list'),
    ('석면분담금', '석면(?:피해구제)?[분부]담금', '석면분담금', 'one'),
    ('임금채권부담금', '임금채권(?:보장)?부담금', '임금채권부담금', 'one'),
    ('일반관리비', '일반관리비', '일반관리비', 'grid'),
    ('이윤', '이윤', '이윤', 'grid'),
]


class RateError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 이유."""


def _get(path, **params):
    try:
        r = requests.get(BASE + path, params=params, timeout=TIMEOUT, headers={'User-Agent': 'Mozilla/5.0'}, stream=True)
        if r.status_code != 200:
            raise RateError(f'조달청 사이트가 오류로 답했습니다(HTTP {r.status_code})')
        body = b''
        for part in r.iter_content(65536):
            body += part
            if len(body) > MAX_BYTES:
                raise RateError('조달청에서 받은 파일이 너무 큽니다')
        return body
    except requests.RequestException as e:
        raise RateError(f'조달청 사이트에 접속하지 못했습니다({type(e).__name__})') from None


def _text(s):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', s))).strip()


def latest_post():
    """게시판에서 가장 최근의 제비율 글 -> (글 번호, 제목, 게시일)"""
    page = _get('/kor/bbs/list.do', key=BOARD, sc='', sw='제비율', pageIndex=1).decode('utf-8', 'replace')
    posts = []
    for row in re.findall(r'<tr.*?</tr>', page, re.S):
        m, d = re.search(r"goView\('(\d+)'", row), re.search(r'\b(20\d\d-\d\d-\d\d)\b', _text(row))
        a = re.search(r'goView\([^>]*>(.*?)</a>', row, re.S)
        if m and d and a and '간접공사비' in _text(a.group(1)):
            posts.append((d.group(1), m.group(1), _text(a.group(1))))
    if not posts:
        raise RateError('조달청 게시판에서 제비율표를 찾지 못했습니다(사이트 모양이 바뀌었을 수 있습니다)')
    d, no, title = max(posts)
    return no, title, d


# ------------------------------------------------------------------ 표 읽기
def _num(v):
    try:
        return float(v) if not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def _flat(v):
    return re.sub(r'\s+', '', str(v or ''))


def parse(path):
    """제비율 엑셀 -> {'applies','notice','items': {제목: [{'rate','cond','base'}]}}. 칸 번호가 아니라 [제목] 칸의 위치로 찾는다."""
    import estimate_check as ec
    cells = {}
    for _sheet, rows, _cut in ec.iter_grid(path):
        cells = {(rn, c): v for rn, row in rows for c, v in row.items() if v not in (None, '')}
        break                                                       # 첫 시트가 표, 둘째는 관련 규정 링크
    heads = {}
    for (r, c), v in cells.items():
        m = re.fullmatch(r'\[([^\]\d]+)\]', _flat(v))
        if m:
            heads.setdefault(m.group(1), (r, c))
    alltext = ' '.join(str(v) for v in cells.values() if isinstance(v, str))
    m = re.search(r'적용시기\s*[:：]\s*([^\'"※]{6,40}?(?:부터|적용))', alltext)
    n = re.search(r'산업안전보건관리비 계상 및 사용기준\s*\([^)]*?제?\s*(\d{4}-\d+)', alltext)
    out = {'applies': re.sub(r'\s+', ' ', m.group(1)).strip() if m else '', 'notice': n.group(1) if n else '', 'items': {}}
    for _name, _rx, head, shape in ITEMS:
        if head in heads:
            f = {'one': _one, 'grid': _grid, 'list': _list, 'safety': _safety}[shape]
            got = f(cells, heads, *heads[head])
            if got:
                out['items'][head] = got
    return out


def _one(cells, heads, r0, c0):
    for r in range(r0 + 1, r0 + 9):
        m = re.search(r'\)\s*[xX×]\s*(\d+(?:\.\d+)?)\s*%?$', str(cells.get((r, c0), '')).strip())
        if m:
            return [{'rate': float(m.group(1)), 'cond': '', 'base': 0.0}]
    return []


def _spans(cells, rate_cols, ctx_cols, r0, r1, kind=None):
    """비율 칸마다 왼쪽 조건 칸의 글을 붙인다. 합친 칸(다음 비율이 나올 때까지)은 '처음 ~ 끝'으로 쓴다."""
    out = []
    for c in rate_cols:
        rows = [r for r in range(r0, r1) if _num(cells.get((r, c))) is not None]
        for i, r in enumerate(rows):
            end, cond = rows[i + 1] if i + 1 < len(rows) else r1, []
            for cc in ctx_cols:
                above = [x for x in range(r0, r + 1) if isinstance(cells.get((x, cc)), str)]
                labels = [str(cells[(above[-1], cc)])] if above else []
                labels += [str(cells[(x, cc)]) for x in range(r + 1, end) if isinstance(cells.get((x, cc)), str) and re.search(r'\d+억', str(cells[(x, cc)]))]
                labels = [_text(x) for x in labels if not x.strip().startswith(('*', '※'))]
                if labels:
                    cond.append(labels[0] if len(labels) == 1 else f'{labels[0]} ~ {labels[-1]}')
            if kind and kind.get(c):
                cond.append(kind[c])
            out.append({'rate': _num(cells[(r, c)]), 'cond': ' · '.join(cond), 'base': 0.0})
    return out


def _next_head_row(cells, r0, cols):
    rows = [r for (r, c), v in cells.items() if r > r0 and c in cols and str(v).strip().startswith('[') and re.fullmatch(r'\[[^\]\d]+\]', _flat(v))]
    return min(rows) if rows else r0 + 60


def _grid(cells, heads, r0, c0):
    """공사규모(·공사기간) x 비율. 간접노무비·기타경비·일반관리비·이윤."""
    size = [(r, c) for (r, c), v in cells.items() if _flat(v) == '공사규모' and c < c0 and r0 < r < r0 + 8]
    if not size:
        return []
    sr, sc = max(size, key=lambda x: x[1])
    period = [c for (r, c), v in cells.items() if _flat(v) == '공사기간' and sc < c < c0 and r == sr]
    right = [c for h, (r, c) in heads.items() if r == r0 and c > c0]
    other = [c for (r, c), v in cells.items() if _flat(v) == '공사규모' and c > c0 and r == sr]
    limit = min(right + other + [c0 + 40])
    r1 = _next_head_row(cells, r0, {sc} | set(period))
    cols = sorted({c for (r, c), v in cells.items() if c0 <= c < limit and sr < r < r1 and _num(v) is not None})
    kind = {}
    for c in cols:
        k = [cells[(r, c)] for r in range(sr + 1, sr + 5) if isinstance(cells.get((r, c)), str) and _num(cells[(r, c)]) is None]
        kind[c] = _text(k[0]) if k else ''
    return _spans(cells, cols, [sc] + period, sr + 3, r1, kind)


def _list(cells, heads, r0, c0):
    """조건 | 비율 목록. 고용보험료·환경보전비·보증 수수료."""
    r1 = _next_head_row(cells, r0, {c0})
    rate = [(r, c) for (r, c), v in cells.items() if _flat(v) in ('요율', '수수료') and c > c0 and r0 < r < r0 + 14]
    if not rate:
        return []
    top = min(r for r, _ in rate)
    cols = sorted(c for r, c in rate if r == top)
    stop = min([c for h, (r, c) in heads.items() if r == r0 and c > c0] + [10 ** 6])
    out, left = [], c0
    for c in (x for x in cols if x < stop):
        ctx = sorted({cc for (r, cc), v in cells.items() if left <= cc < c and top < r < r1 and isinstance(v, str)})
        for r in range(top + 1, r1):
            v = _num(cells.get((r, c))) if _num(cells.get((r, c))) is not None else _num(str(cells.get((r, c), '')).strip('() '))
            if v is None:
                continue
            words = [_text(str(cells[(r, cc)])) for cc in ctx if isinstance(cells.get((r, cc)), str)]
            if not words:                                              # 조건 글이 한두 줄 위에 있는 표
                words = [_text(str(cells[(x, cc)])) for cc in ctx for x in range(r - 1, max(top, r - 3), -1) if isinstance(cells.get((x, cc)), str)][:1]
            out.append({'rate': v, 'cond': ' '.join(words), 'base': 0.0})
        left = c + 1
    return out


def _safety(cells, heads, r0, c0):
    hd = {_flat(v): (r, c) for (r, c), v in cells.items() if r0 < r < r0 + 16 and c > c0 and _flat(v) in ('구분', '요율') or r0 < r < r0 + 16 and c > c0 and _flat(v).startswith('기초액(')}
    base = next((p for k, p in hd.items() if k.startswith('기초액(')), None)
    if '구분' not in hd or '요율' not in hd or not base:
        return []
    top, unit = hd['요율'][0], 1000.0 if '천원' in _flat(cells[base]) else 1.0
    r1, out, size = _next_head_row(cells, r0, {c0}), [], ''
    for r in range(top + 1, min(r1, top + 60)):
        s = cells.get((r, c0))
        if isinstance(s, str) and re.search(r'\d억', s):
            size = _text(s)
        extra = [_text(str(v)) for (rr, c), v in cells.items() if rr == r and c0 < c < hd['구분'][1] and isinstance(v, str)]
        if size and extra and '이상 건설공사' in extra[0]:
            size = size.split(' · ')[0] + ' · 보건관리자 선임 대상'
        rate, kind = _num(cells.get((r, hd['요율'][1]))), cells.get((r, hd['구분'][1]))
        if rate is not None and isinstance(kind, str):
            out.append({'rate': rate, 'cond': f'{size} · {_text(kind)}', 'base': (_num(cells.get((r, base[1]))) or 0.0) * unit})
    return out


def table(kind):
    """kind: '토목' | '건축'. -> (표, 알림). 목록은 매번 확인하고, 새 글이 있을 때만 엑셀을 받는다."""
    with _lock:
        old = _cache.get(kind)
    try:
        no, title, posted = latest_post()
        if old and old['no'] == no:
            return old, ''
        page = _get('/kor/bbs/view.do', bbsSn=no, key=BOARD).decode('utf-8', 'replace')
        link = next((html.unescape(h) for h, x in re.findall(r'<a[^>]+href="(/common/fileDown\.do[^"]*)"[^>]*>(.*?)</a>', page, re.S) if _flat(_text(x)).startswith(kind)), None)
        q = dict(re.findall(r'[?&](key|sn)=(\d+)', link or ''))
        if set(q) != {'key', 'sn'}:
            raise RateError(f'최신 글에서 {kind}공사 엑셀을 찾지 못했습니다')
        fd, tmp = tempfile.mkstemp(suffix='.xlsx')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(_get('/common/fileDown.do', **q))
            t = parse(tmp)
        except RateError:
            raise
        except Exception as e:
            raise RateError(f'조달청 제비율 엑셀을 읽지 못했습니다({type(e).__name__})') from None
        finally:
            os.remove(tmp)
        if len(t['items']) < _MIN_ITEMS:
            raise RateError('조달청 제비율표의 모양이 바뀌어 읽지 못했습니다')
        t.update(no=no, title=title, posted=posted, kind=kind)
        with _lock:
            _cache[kind] = t
        return t, ''
    except RateError as e:
        if old:
            return old, f'{e}. 이번에는 전에 받아 둔 표({old["posted"]} 게시)를 썼으니 최신인지 확인해 주세요'
        raise


def current_notice(key=''):
    """법제처의 현행 안전보건관리비 고시 번호. 확인하지 못하면 ''."""
    key = (key or os.environ.get('LAW_API_KEY') or '').strip()
    if not key:
        return ''
    try:
        t = requests.get('https://www.law.go.kr/DRF/lawSearch.do', params={'OC': key, 'target': 'admrul', 'type': 'XML', 'query': SAFETY_NOTICE}, timeout=TIMEOUT).text
    except requests.RequestException:
        return ''
    for x in re.findall(r'<admrul .*?</admrul>', t, re.S):
        if SAFETY_NOTICE in x and '현행' in x:
            m = re.search(r'<발령번호>(?:<!\[CDATA\[)?\s*([\d\-]+)', x)
            return m.group(1) if m else ''
    return ''


# ------------------------------------------------------------------ 내역서와 대조
def scan(estimate_inputs):
    """내역서의 원가계산 줄 -> ({항목: [{'rate','amount','where','direct': 그 시트의 직접공사비}]}, 알림)"""
    import estimate_check as ec
    found, notes = {}, []
    for p in estimate_inputs:
        fname = p.get('name') or os.path.basename(p['path'])
        if not fname.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            for sheet, rows, _cut in ec.iter_grid(p['path']):
                here, here_direct = {}, None
                for rn, row in rows:
                    vals = [row[c] for c in sorted(row) if row[c] not in (None, '')]
                    name = next((_flat(v) for v in vals if isinstance(v, str)), '')
                    name = re.sub(r'^(?:[\dⅠ-Ⅹ가-하a-zA-Z]{1,3}[.)]|[(①-⑳][\d가-하]*\)?|[■▣○\-·*])+', '', name)
                    nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
                    if here_direct is None and name.startswith('직접공사비') and nums and max(nums) > 1000:
                        here_direct = max(nums)
                    # '무 | 간 접 노 무 비'처럼 세로로 병합한 묶음 이름이 앞 칸에 있으면 그다음 칸의 비목 이름을 본다
                    names = [name] + ([_flat(v) for v in [x for x in vals if isinstance(x, str)][1:3]] if len(name) <= 1 else [])
                    item = next((n for nm in names for n, rx, _h, _s in ITEMS if re.match(rx, nm)), None)
                    if not item:
                        continue
                    rate = next((float(m.group(1)) for v in vals if isinstance(v, str) and not re.match(r'\.?EQ', v.strip(), re.I)
                                 for m in [re.search(r'(\d+(?:\.\d+)?)\s*%', v)] if m), None)
                    amount = max(nums) if nums else 0.0
                    if rate is None and amount <= 1000:
                        continue
                    hits = here.setdefault(item, [])
                    if len(hits) < 20 and not any((h['rate'], h['amount']) == (rate, amount) for h in hits):
                        hits.append({'rate': rate, 'amount': amount, 'where': f'{sheet.strip()} {rn}행', 'direct': None})
                if len(here) < 4:                                      # 원가계산서가 아니다(일위대가의 '기타경비 5%' 같은 줄)
                    continue
                p.setdefault('used', {}).setdefault(sheet, '제비율 대조')
                for item, hits in here.items():
                    for h in hits:
                        h['direct'] = here_direct
                        if len(found.setdefault(item, [])) < 20:
                            found[item].append(h)
        except Exception as e:
            notes.append(f'내역서 "{fname}"에서 제비율을 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    for item, hits in found.items():                                  # 원가계산서에 비율이 있으면, 같은 금액만 옮겨 적은 총괄표 줄은 뺀다
        known = {h['amount'] for h in hits if h['rate'] is not None}
        found[item] = [h for h in hits if h['rate'] is not None or h['amount'] not in known]
    return found, notes


def _range(cond):
    """'10억 - 50억 미만' -> (10억, 50억). 읽지 못하면 None."""
    s = _flat(cond.split(' · ')[0])
    n = [float(x) * 1e8 for x in re.findall(r'(\d+(?:\.\d+)?)억', s)]
    if not n:
        return None
    if len(n) == 1:
        return (0.0, n[0]) if '미만' in s else (n[0], float('inf'))
    return (0.0 if re.match(r'\d+(?:\.\d+)?억미만', s) else n[0], n[-1] if '이상' not in s.split('~')[-1].split('-')[-1] else float('inf'))


def _same(a, b):
    return abs(a - b) < 1e-9


def judge(item, hit, rows, kind='토목'):
    """-> (판정, 설명)"""
    direct = hit.get('direct')
    if hit['rate'] is None:
        return '비율이 적혀 있지 않음', '금액만 있어 비율을 맞춰 보지 못함'
    same = [x for x in rows if _same(x['rate'], hit['rate'])]
    if not same:
        if item == '산업안전보건관리비':
            mine = [x for x in rows if x['cond'].endswith(f'· {kind}공사')]
            if mine:
                return '표에 없는 비율(확인 필요)', f'{kind}공사: ' + ', '.join(f'{x["cond"].rsplit(" · ", 1)[0]} {x["rate"]:g}%' + (f' + {x["base"]:,.0f}원' if x['base'] else '') for x in mine)
        few = sorted({x['rate'] for x in rows})
        return '표에 없는 비율(확인 필요)', '표의 비율: ' + (', '.join(f'{x:g}%' for x in few[:6]) if len(few) <= 6 else f'{few[0]:g}% ~ {few[-1]:g}%')
    if item == '산업안전보건관리비' and hit['amount'] > 1000 and hit['rate']:
        for x in same:
            target, rg = (hit['amount'] - x['base']) / hit['rate'] * 100, _range(x['cond'])
            if rg and rg[0] <= target < rg[1]:
                if x['cond'].endswith({'토목': '· 건축공사', '건축': '· 토목공사'}[kind]):
                    return '공사 종류가 다름(확인 필요)', f'{x["cond"]}의 비율인데 {kind}공사로 검토함'
                return '같음', f'{x["cond"]} (금액으로 거꾸로 계산한 대상액 약 {target / 1e8:.2f}억 원)'
        return '대상액 구간이 다름(확인 필요)', f'{same[0]["cond"]}의 비율인데, 금액으로 거꾸로 계산하면 대상액이 구간 밖임. 기초액과 1.2배 한도도 확인'
    if item in ('간접노무비', '기타경비') and direct:
        fit = [x for x in same if (_range(x['cond']) or (0, 0))[0] <= direct < (_range(x['cond']) or (0, 0))[1]]
        if not fit:
            return '공사규모 구간이 다름(확인 필요)', f'{same[0]["cond"]}의 비율인데 직접공사비는 약 {direct / 1e8:.2f}억 원'
        same = fit
    conds = list(dict.fromkeys(x['cond'] for x in same if x['cond']))
    if not conds:
        return '같음', ''
    return '표에 있음', '조건: ' + ' / '.join(conds[:3]) + (f' 외 {len(conds) - 3}개' if len(conds) > 3 else '')


def analyze(estimate_inputs, domain='', law_key='', finds=None):
    """-> {'markdown': 보고서에 붙일 글, 'ai': AI 에 줄 글}"""
    kind = '건축' if domain == 'building' else '토목'
    found, notes = scan(estimate_inputs)
    head = '**제비율 대조** (조달청 최신 제비율표와 내역서의 비율을 프로그램이 맞춰 봄)'
    try:
        t, note = table(kind)
    except RateError as e:
        md = f'{head}\n- ⚠️ {e}. 제비율은 맞춰 보지 못했으니 조달청 누리집에서 직접 확인해 주세요.'
        return {'markdown': md, 'ai': md + '\n제비율·법정 경비 요율을 기억으로 쓰거나 판정하지 마십시오.'}
    if note:
        notes.append(note)
    now = current_notice(law_key)
    if now and t['notice'] and now != t['notice']:
        notes.append(f'안전보건관리비 고시가 제{now}호로 바뀌었는데 조달청 표는 제{t["notice"]}호 기준입니다. 안전보건관리비는 새 고시로 확인해 주세요')
    m = re.search(r'(20\d\d)\D+(\d{1,2})\D+(\d{1,2})', t['applies'])
    try:
        if m and date(*map(int, m.groups())) > date.today():
            notes.append('이 표는 아직 적용 시기가 되지 않았습니다. 지금 적용할 표인지 확인해 주세요')
    except ValueError:
        pass
    L = [head, f'- 쓴 표: 조달청 {t["kind"]}공사 간접공사비 적용기준, {t["posted"]} 게시, 적용시기 {t["applies"] or "확인 필요"}',
         '- 조달청 발주공사 기준이라 다른 기관에는 참고자료입니다. 다르다고 위반은 아니며, 설계 당시의 표나 시·군 기준을 썼을 수도 있습니다.']
    L += [f'- ⚠️ {n}.' for n in notes]
    if now and now == t['notice']:
        L.append(f'- 안전보건관리비는 법제처의 현행 고시 제{now}호와 같은 기준인 것을 확인했습니다.')
    rows = []
    for name, _rx, h, _s in ITEMS:
        table_rows = t['items'].get(h)
        for hit in found.get(name, []):
            verdict, why = judge(name, hit, table_rows, kind) if table_rows else ('표에서 못 읽음', '')
            row = (name, '-' if hit['rate'] is None else f'{hit["rate"]:g}%', verdict, why, hit['where'])
            if not any(x[:4] == row[:4] for x in rows):                # 원가계산서가 여러 장이어도 결과가 같으면 한 번만
                rows.append(row)
    if rows:
        L += ['', '| 항목 | 내역서 | 판정 | 표의 조건 | 위치 |', '|---|---|---|---|---|']
        L += ['| ' + ' | '.join(str(x).replace('|', '/') for x in r) + ' |' for r in sorted(rows, key=lambda r: '확인 필요' not in r[2])]
        import findings
        for r in rows:
            if '확인 필요' in r[2]:
                findings.add(finds, '💰', '제비율이 조달청 표와 다름', text=f'{r[0]} {r[1]}', where=r[4])
        lost = [n for n, *_ in ITEMS if n not in found and n in ('산재보험료', '고용보험료', '산업안전보건관리비', '환경보전비', '퇴직공제부금비')]
        findings.add(finds, '💰', '내역서에서 찾지 못한 법정 경비', len(lost), ', '.join(lost))
        if lost:
            L += ['', '내역서에서 찾지 못한 항목: ' + ', '.join(lost) + '. 빠진 것인지, 적용 대상이 아닌지 확인해 주세요.']
    else:
        L.append('- 내역서에서 비율이 적힌 원가계산 줄을 찾지 못했습니다.')
    md = '\n'.join(L)
    return {'markdown': md, 'ai': md + '\n위 표의 비율과 판정만 사실로 쓰십시오. 표에 없는 요율이나 고시 번호를 기억으로 쓰지 말고, 다르다는 이유만으로 위반이라고 하지 마십시오.'}
