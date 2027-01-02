"""내역서의 노임단가·표준시장단가를 공표된 값과 견준다(프로그램 계산, AI 를 쓰지 않는다).

- 노임: 대한건설협회 「건설업 임금실태조사 보고서」(시중노임단가). 협회 자료라 저장소에 넣지 않고 게시판의 최신 한글 파일을 그때그때 받는다.
- 엔지니어링기술자 노임: 대한건설협회 거래가격(cmpi.or.kr)의 표를 그때그때 받는다. 내역서에 그런 줄이 있을 때만 접속한다.
- 표준시장단가: 국토교통부 공고(data/guides.zip 의 unit_price). 공종코드가 적힌 줄만 견준다. 조달청 단가는 코드가 달라 견주지 않는다.
"""
import findings
import html
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict

import requests

import guides

BOARD = 'https://www.cak.or.kr/lay1/bbs/S1T41C42/A/14/list.do'
FILE = 'https://www.cak.or.kr/download.do?uuid='
ENGI = 'https://cmpi.or.kr/sub_new/noim.asp?n_type=engi'
_GRADE = r'(기술사|(?:특급|고급|중급|초급)(?:숙련)?기술자)(?:\([^)]*\)?)?(?:\.\.)?'
TIMEOUT = 15
CACHE_SEC = 24 * 3600
MAX_BYTES = 5 * 1024 * 1024
_CODE = r'[A-Z]{2}[0-9A-Z]{3}\.\d{5}'
_lock = threading.Lock()
_fetch_lock = threading.Lock()                                # 여러 검토가 겹쳐도 보고서는 한 번만 받는다
_cache = {}


class PriceError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 이유."""


def _get(url):
    try:
        with requests.get(url, timeout=TIMEOUT, headers={'User-Agent': 'Mozilla/5.0'}, stream=True) as r:
            if r.status_code != 200:
                raise PriceError(f'단가 공표 사이트가 오류로 답했습니다(HTTP {r.status_code})')
            body = b''
            for part in r.iter_content(65536):
                body += part
                if len(body) > MAX_BYTES:
                    raise PriceError('단가 공표 사이트에서 받은 파일이 너무 큽니다')
            return body
    except requests.RequestException as e:
        raise PriceError(f'단가 공표 사이트에 접속하지 못했습니다({type(e).__name__})') from None


def _latest(page):
    """게시판에서 가장 최근 보고서의 한글 파일 -> (제목, 파일 이름)"""
    found = []
    for m in re.finditer(r"'([0-9a-f-]{36}\.hwp)'\)[^>]*>([^<]*?(20\d\d)년\s*(상|하)반기[^<]*임금실태조사[^<]*)<", page):
        found.append((int(m.group(3)), m.group(4) == '하', f'{m.group(3)}년 {m.group(4)}반기', m.group(1)))
    if not found:
        raise PriceError('대한건설협회 게시판에서 임금실태조사 보고서를 찾지 못했습니다(사이트 모양이 바뀌었을 수 있습니다)')
    return max(found)[2:]


def parse_wages(text):
    """보고서 글 -> (['2026.9.1', …], {'보통인부': [172698, …]}). 단가가 '-'이면 None."""
    lines = [re.sub(r'\s+', ' ', x).strip() for x in text.split('\n')]
    lines = [x for x in lines if x]
    for i, x in enumerate(lines):
        dates = []
        while re.sub(r'\s', '', x).endswith('직종명') and i + 1 + len(dates) < len(lines) and re.fullmatch(r'20\d\d\.\s?\d{1,2}\.\s?\d{1,2}', lines[i + 1 + len(dates)]):
            dates.append(lines[i + 1 + len(dates)].replace(' ', ''))
        if len(dates) < 2:
            continue
        rows, j = {}, i + 1 + len(dates)
        while j < len(lines) and not lines[j].startswith('주)'):         # 표가 여러 쪽이라 쪽마다 머리글이 되풀이된다
            if not re.fullmatch(r'\*{0,2}\s?\d{4}', lines[j]):
                j += 1
                continue
            values = lines[j + 2:j + 2 + len(dates)]
            if len(values) < len(dates) or not all(re.fullmatch(r'[\d,]{5,9}|[-–]', v) for v in values):
                raise PriceError('임금실태조사 보고서의 표 모양이 바뀌어 읽지 못했습니다')
            rows[re.sub(r'\s+', '', lines[j + 1])] = [int(v.replace(',', '')) if v[0].isdigit() else None for v in values]
            j += 2 + len(dates)
        if len(rows) >= 100:
            return dates, rows
    raise PriceError('임금실태조사 보고서에서 개별 직종 노임단가 표를 찾지 못했습니다')


def wages():
    """-> {'title','dates','rows'}. 하루에 한 번만 새로 받는다."""
    with _fetch_lock:
        return _wages()


def _wages():
    with _lock:
        hit = _cache.get('wages')
    if hit and time.time() - hit['at'] < CACHE_SEC:
        return hit
    from doc_extract import hwp_text
    title, name = _latest(_get(BOARD).decode('utf-8', 'replace'))
    fd, path = tempfile.mkstemp(suffix='.hwp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(_get(FILE + name))
        try:
            text = hwp_text(path)
        except Exception as e:                                # 협회가 다른 형식으로 올렸거나 파일이 깨졌다
            raise PriceError(f'임금실태조사 보고서 파일을 열지 못했습니다({type(e).__name__})') from None
    finally:
        os.remove(path)
    dates, rows = parse_wages(text)
    got = {'at': time.time(), 'title': title, 'dates': dates, 'rows': rows}
    with _lock:
        _cache['wages'] = got
    return got


def parse_engineers(page):
    """엔지니어링기술자 표 한 쪽 -> (적용일자, [(등급, 단가, 전단가)])"""
    rows = []
    for tr in re.findall(r'(?s)<tr[^>]*>(?:(?!<tr).)*?</tr>', page):
        cells = [re.sub(r'\s+', '', html.unescape(re.sub(r'<[^>]+>', '', td))) for td in re.findall(r'(?s)<td[^>]*>(.*?)</td>', tr)]
        m = re.fullmatch(_GRADE, cells[1]) if len(cells) >= 4 and cells[0].isdigit() else None
        if m and all(re.fullmatch(r'\d{1,3}(?:,\d{3})+', c) for c in cells[2:4]):
            rows.append((m.group(1), int(cells[2].replace(',', '')), int(cells[3].replace(',', ''))))
    d = re.search(r'적용일자\s*:?\s*(20\d\d-\d\d-\d\d)', re.sub(r'<[^>]+>|&nbsp;', ' ', page))
    return (d.group(1) if d else ''), rows


def engineers():
    """-> {'date', 'rows': {등급: [(단가, 전단가), …분야마다]}}. 하루에 한 번만 새로 받는다."""
    with _fetch_lock:
        hit = _cache.get('engineers')
        if hit and time.time() - hit['at'] < CACHE_SEC:
            return hit
        first = _get(ENGI).decode('cp949', 'replace')
        date, rows = parse_engineers(first)
        year = re.search(r'bpage=2&(?:amp;)?ser=&(?:amp;)?n_date=(\d+)', first)
        for n in range(2, 1 + min(5, max([1] + [int(x) for x in re.findall(r'\?bpage=(\d+)', first)]))):
            rows += parse_engineers(_get(f'{ENGI}&bpage={n}&n_date={year.group(1) if year else ""}').decode('cp949', 'replace'))[1]
        got = {}
        for grade, now, old in rows:
            got.setdefault(grade, []).append((now, old))
        if not date or len(got) < 5:
            raise PriceError('엔지니어링기술자 노임 표를 읽지 못했습니다(사이트 모양이 바뀌었을 수 있습니다)')
        _cache['engineers'] = hit = {'at': time.time(), 'date': date, 'rows': got}
        return hit


def _engineer_report(found, finds=None):
    """[(등급, 숫자들, 곳)] -> 보고서 줄. 분야(건설·환경…)를 알 수 없어, 그 등급의 어느 분야 단가와 같으면 맞는 것으로 본다."""
    book = engineers()
    now, old, odd = set(), OrderedDict(), OrderedDict()
    for grade, nums, where in found:
        pairs = book['rows'].get(grade, [])
        price = next((a for a, _ in pairs if any(abs(n - a) <= 1 for n in nums)), None)
        if price:
            now.add((grade, price))
            continue
        price = next((b for _, b in pairs if any(abs(n - b) <= 1 for n in nums)), None)
        if price:
            old.setdefault((grade, price), []).append(where)
        elif pairs:
            near = {n for n in nums if 0.6 * min(a for a, _ in pairs) <= n <= 1.9 * max(a for a, _ in pairs)}
            if len(near) == 1:
                odd.setdefault((grade, near.pop()), []).append(where)
    if not (now or old or odd):
        return []
    for kind, xs in (('엔지니어링 노임이 옛 단가', old), ('엔지니어링 노임이 공표 값과 다름', odd)):
        for (g, p), w in xs.items():
            findings.add(finds, '👷', kind, text=f'{g} {p:,.0f}원', where=w[0])
    L = [f"**엔지니어링기술자 노임** (대한건설협회 거래가격, {book['date']} 적용)", '', f'- 단가 {len(now) + len(old) + len(odd)}개를 견주어 {len(now)}개가 지금 단가와 같습니다(분야는 가리지 않고 견줌).']
    if old or odd:
        L += ['', '| 등급 | 내역서 단가 | 살펴볼 점 | 위치 |', '|---|--:|---|---|']
        L += [f"| {g} | {p:,.0f} | 🟡 바로 전 공표 단가 | {_places(w).replace('|', '/')} |" for (g, p), w in old.items()]
        L += [f"| {g} | {p:,.0f} | 🟡 엔지니어링기술자 단가와 다름(측량 등 다른 단가표를 쓴 것인지 확인) | {_places(w).replace('|', '/')} |" for (g, p), w in list(odd.items())[:30]]
    return L


def parse_market(text):
    """표준시장단가 글 -> {'AA310.02010': [('시스템비계 10m이하', 'm2', 16581), …]}. 토목과 건축의 단가가 다른 코드가 있어 여럿일 수 있다."""
    out = {}
    for block in re.split(rf'(?m)^(?={_CODE}(?:\s|$))', text)[1:]:
        lines = [x.strip() for x in block.split('\n') if x.strip()]
        lines[:1] = lines[0].split(None, 1)                     # 이름이 코드와 같은 줄에 붙은 표도 있다
        end = next((i for i, x in enumerate(lines[:12]) if re.fullmatch(r'\d{1,3}(?:\.\d+)?\s*%', x)), None)
        if end is None or end < 4 or not re.fullmatch(r'\d{1,3}(?:,\d{3})*|\d+', lines[end - 1]):
            continue
        out.setdefault(lines[0], []).append((' '.join(lines[1:end - 2]), lines[end - 2], int(lines[end - 1].replace(',', ''))))
    return out


def market():
    with _lock:
        hit = _cache.get('market')
    if hit is None:
        doc = guides.document('unit_price')
        hit = (parse_market('\n'.join(x for _, x in doc['parts'])), f"{doc['edition']}({doc['issuer']} 공고)") if doc else ({}, '')
        with _lock:
            _cache['market'] = hit
    return hit


def _unit_numbers(nums):
    """한 줄의 숫자에서 금액 칸(다른 두 칸의 곱)을 뺀다. 금액이 우연히 공표 단가와 같으면 단가가 맞는 것으로 잘못 보기 때문이다."""
    out = []
    for i, n in enumerate(nums):
        rest = [x for k, x in enumerate(nums) if k != i and x > 0 and abs(x - n) > 1 and x != 1]
        if not any(abs(a * b - n) <= 1 for j, a in enumerate(rest) for b in rest[j + 1:] if max(a, b) > 1000):
            out.append(n)
    return out


def scan(estimate_inputs, wage_rows, codes):
    """-> ({(직종, 단가): [곳]}, {(코드, 단가 또는 None): [곳]}, [(기술자 등급, 숫자들, 곳)], 알림)"""
    import estimate_check as ec
    jobs, prices, techs, notes = OrderedDict(), OrderedDict(), [], []
    for p in estimate_inputs:
        name = p.get('name') or os.path.basename(p['path'])
        if not name.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            for sheet, rows, _cut in ec.iter_grid(p['path']):
                before = sum(map(len, jobs.values())) + sum(map(len, prices.values())) + len(techs)
                rows = list(rows)
                for rn, row in rows:
                    cells = [row[c] for c in sorted(row) if row[c] not in (None, '')]
                    texts = [re.sub(r'\s+', '', v) for v in cells if isinstance(v, str)]
                    nums = [float(v) for v in cells if isinstance(v, (int, float)) and not isinstance(v, bool)][:20]
                    nums = _unit_numbers(nums)
                    where = f'{sheet.strip()} {rn}행'
                    job = next((t for t in texts[:4] if t in wage_rows), None)
                    if job and nums and ('인' in texts or '노임' in sheet):
                        known = [v for v in wage_rows[job] if v]      # 조사되지 않아 '-'인 때가 있다
                        hit = next((v for v in known if any(abs(n - v) <= 1 for n in nums)), None)      # 1원 차이는 끝수 처리
                        if hit is None and known:              # 공표 값이 없으면 단가로 보이는 수(공표 값의 0.6~1.9배) 하나만 있을 때만 적는다
                            near = {n for n in nums if 0.6 * known[0] <= n <= 1.9 * known[0]}
                            hit = near.pop() if len(near) == 1 else None
                        if hit is not None:
                            jobs.setdefault((job, hit), []).append(where)
                    grade = next((m.group(1) for t in texts[:4] for m in [re.fullmatch(_GRADE, t)] if m), None)
                    if grade and nums and len(techs) < 500 and any(100000 <= n <= 1500000 for n in nums):
                        techs.append((grade, nums, where))
                    code = next((t for t in texts if t in codes), None)
                    if code and nums:
                        price = next((x[2] for x in codes[code] if any(abs(n - x[2]) <= 1 for n in nums)), None)
                        prices.setdefault((code, price), []).append(where)
                if (sum(map(len, jobs.values())) + sum(map(len, prices.values())) + len(techs) - before) * 3 >= len(rows) > 0:      # 몇 줄만 걸린 시트를 '읽었다'고 하지 않는다
                    p.setdefault('used', {}).setdefault(sheet, '노임·시장단가 대조')
        except Exception as e:
            notes.append(f'내역서 "{name}"에서 단가를 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__})')
    return jobs, prices, techs, notes


def _outdated(edition, now=None):
    """앱에 넣어 둔 표준시장단가의 적용 기간이 지났으면 알릴 글."""
    m = re.match(r'(20\d\d)년 (상|하)반기', edition)
    now = now or time.localtime()
    if m and (now.tm_year, now.tm_mon > 6) > (int(m.group(1)), m.group(2) == '하'):
        return f'앱에 넣어 둔 표준시장단가는 {m.group(1)}년 {m.group(2)}반기 것입니다. 그 뒤의 공고가 있는지 건설기술정보시스템(codil.or.kr)에서 확인하십시오'
    return ''


def _places(x):
    return ', '.join(x[:3]) + (f' 외 {len(x) - 3}곳' if len(x) > 3 else '')


def analyze(estimate_inputs, finds=None):
    """-> {'markdown': 보고서에 붙일 글, 'ai': AI 에 줄 글}. 견줄 것이 없으면 둘 다 ''."""
    notes, book = [], {'dates': [], 'rows': {}, 'title': ''}
    if not any((p.get('name') or p['path']).lower().endswith(('.xlsx', '.xlsm')) for p in estimate_inputs):
        return {'markdown': '', 'ai': ''}
    try:
        book = wages()
    except PriceError as e:
        notes.append(f'노임단가는 견주지 못했습니다: {e}')
    codes, edition = market()
    late = _outdated(edition)
    jobs, prices, techs, more = scan(estimate_inputs, book['rows'], codes)
    notes += more
    L = []
    if jobs:
        now, old, odd = [], [], []
        for (job, price), where in jobs.items():
            row = book['rows'][job]
            k = next((i for i, v in enumerate(row) if v == price), None)
            (now if k == 0 else odd if k is None else old).append((job, price, row[0], k, where))
        for kind, xs in (('노임단가가 옛 공표 값', old), ('노임단가가 공표 값과 다름', odd)):
            for j, p, _n, _k, w in xs:
                findings.add(finds, '👷', kind, text=f'{j} {p:,.0f}원', where=w[0])
        L += [f"**노임단가** (대한건설협회 {book['title']} 적용 건설업 임금실태조사 보고서, {book['dates'][0]} 공표)", '',
              f'- 직종 {len({j for j, _ in jobs})}개를 견주어 {len(now)}개가 지금 단가와 같습니다.']
        if old or odd:
            L += ['', '| 직종 | 내역서 단가 | 지금 공표 단가 | 살펴볼 점 | 위치 |', '|---|--:|--:|---|---|']
            L += [f"| {j} | {p:,.0f} | {f'{n:,}' if n else '공표 없음'} | 🟡 {book['dates'][k]} 공표 단가 | {_places(w).replace('|', '/')} |" for j, p, n, k, w in old]
            L += [f"| {j} | {p:,.0f} | {f'{n:,}' if n else '공표 없음'} | 🟡 {'공표 단가와 다름(할증을 더했는지 확인)' if n else '이번에 조사되지 않은 직종(보고서의 참고사항대로 정한 값인지 확인)'} | {_places(w).replace('|', '/')} |" for j, p, n, _k, w in odd[:30]]
            L += ['', '옛 단가라고 모두 잘못은 아닙니다. 설계한 날에 적용되던 단가인지, 발주 전에 새 단가로 바꿔야 하는지 확인하십시오.']
    if techs:
        try:
            got = _engineer_report(techs, finds)
            L += ([''] if L and got else []) + got
        except PriceError as e:
            notes.append(f'엔지니어링기술자 노임은 견주지 못했습니다: {e}')
    if prices:
        bad = [(c, w) for (c, p), w in prices.items() if p is None]
        for c, w in bad:
            findings.add(finds, '👷', '표준시장단가와 다름', text=codes[c][0][0], where=w[0])
        L += ([''] if L else []) + [f'**표준시장단가** ({edition})', '', f'- 공종코드 {len({c for c, _ in prices})}개를 견주어 {len({c for c, p in prices if p is not None})}개가 공고 단가와 같습니다.']
        if bad:
            L += ['', '| 공종코드 | 공종 | 공고 단가 | 살펴볼 점 | 위치 |', '|---|---|--:|---|---|']
            L += [f"| {c} | {codes[c][0][0].replace('|', '/')} ({codes[c][0][1]}) | {' 또는 '.join(dict.fromkeys(f'{x[2]:,}' for x in codes[c]))} | 🟡 이 줄에 공고 단가가 없음(판·할증 확인) | {_places(w).replace('|', '/')} |" for c, w in bad[:30]]
    if prices and late:
        notes.append(late)
    if not L and not notes:
        return {'markdown': '', 'ai': ''}
    L += ([''] if L and notes else []) + [f'- ⚠️ {n}' for n in notes]
    md = '\n'.join(L)
    return {'markdown': md, 'ai': md + '\n위 표의 단가만 사실로 쓰고, 다른 직종이나 공종의 단가를 기억으로 쓰지 마십시오.'}
