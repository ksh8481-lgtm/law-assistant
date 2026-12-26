"""국가건설기준(KDS 설계기준·KCS 표준시방서) 원문을 국가건설기준센터(KCSC) API 에서 받아 설계도서 검토에 쓴다.

[방식] 문서에 나온 공종 낱말로 관련 기준을 고르고(TOPICS), 그 기준만 받아 관련 조항을 골라 AI 에 준다.
       원문은 저장소에 넣지 않는다(재배포 허용 조건을 확인하지 못했고, 받아 쓰면 개정도 바로 반영된다).
[보내는 것] KCSC 에는 기준 번호와 인증키만 보낸다. 사용자의 문서 내용·공사명은 보내지 않는다.
[표시] AI 답변에 나온 기준 번호 중 이번에 원문을 주지 않은 것에는 '원문 미확인'을 붙인다(annotate).
       원문을 준 기준이라도 AI 가 옳게 옮겼다는 뜻은 아니므로, 보고서에 그렇게 적는다.
"""
import html
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import requests

BASE = 'https://kcsc.re.kr/OpenApi'
MAX_DOCS = 8
COMMON = ('콘크리트', '철근', '거푸집', '터파기', '되메우기')     # 어느 공사에나 많이 나오는 말. 그대로 세면 공사의 주된 공종이 밀려난다
DOC_CHARS = 2200                # 기준 하나에서 AI 에 주는 글자 수
CLAUSE_CHARS = 500
CACHE_DOCS = 16
CACHE_SEC = 24 * 3600
TIMEOUT = (5, 12)

_lock = threading.Lock()
_catalog = {'at': 0.0, 'data': None}
_docs = OrderedDict()

# (문서에서 찾는 낱말, 기준). 번호·이름은 2026-12-26 KCSC 목록에서 확인했다.
# '비계'만으로 찾으면 내역서의 '재료비 계'·'경비 계'가 걸리므로 긴 낱말만 쓴다.
TOPICS = [
    (('록볼트', '락볼트', 'rockbolt'), ('KCS117010', 'KDS117015')),
    (('네일', 'soilnail'), ('KCS117005', 'KDS117015')),
    (('그라운드앵커', '영구앵커', '앵커공'), ('KCS116000', 'KDS116000')),
    (('낙석방지망', '낙석방지책', '낙석방지울타리'), ('KCS117510', 'KCS117505', 'KDS117020')),
    (('녹생토', '비탈면녹화', '씨앗뿌리기', '식생'), ('KCS117315', 'KDS117010')),
    (('비탈면', '사면', '법면'), ('KDS117005', 'KCS112010')),
    (('도수로', '산마루측구', '소단측구', '비탈면배수'), ('KCS114030', 'KDS117025')),
    (('숏크리트', '콘크리트뿜어붙이기'), ('KCS117310',)),
    (('콘크리트', '레미콘'), ('KCS142010',)),
    (('철근',), ('KCS142011', 'KDS142050')),
    (('거푸집', '동바리'), ('KCS142012', 'KDS215000')),
    (('흙막이', '가시설'), ('KCS213000', 'KDS213000')),
    (('가설방음벽', '세륜'), ('KCS212015',)),
    (('강관비계', '시스템비계', '비계설치', '비계다리', '비계매기'), ('KCS216010', 'KDS216000')),
    (('터파기',), ('KCS112015',)),
    (('되메우기', '뒤채움'), ('KCS112025',)),
    (('흙쌓기', '성토', '노체', '노상'), ('KCS112020', 'KDS443000')),
    (('흙깎기', '절토', '리핑', '발파'), ('KCS112010',)),
    (('사토', '잔토'), ('KCS112030',)),
    (('콘크리트옹벽', '역t형옹벽', 'l형옹벽'), ('KCS118005', 'KDS118005')),
    (('보강토',), ('KCS118010', 'KDS118010')),
    (('돌망태', '개비온'), ('KCS118015', 'KDS118015')),
    (('돌쌓기', '석축', '블록쌓기'), ('KCS118025', 'KDS118025')),
    (('배수관', '흄관', '횡단배수관'), ('KCS444010', 'KDS444015')),
    (('측구', '집수정', '빗물받이', 'u형측구', '수로관'), ('KCS444005', 'KDS444005')),
    (('맹암거', '유공관'), ('KCS444015', 'KDS444010')),
    (('암거',), ('KCS114005', 'KDS449000')),
    (('아스콘', '아스팔트'), ('KCS445010', 'KDS445005')),
    (('보조기층', '동상방지층', '기층'), ('KCS445005',)),
    (('콘크리트포장',), ('KCS445015', 'KDS445010')),
    (('보도블록', '차도블록', '블록포장'), ('KCS445025',)),
    (('가드레일', '방호울타리', '안전표지', '차선도색'), ('KCS446005', 'KDS446005')),
    (('호안',), ('KCS516010', 'KDS515010')),
    (('제방',), ('KCS516005', 'KDS515005')),
    (('하수관', '오수관', '우수관'), ('KCS612030', 'KDS614000')),
    (('맨홀',), ('KCS614010',)),
    (('상수도', '상수관', '배수지', '송수관'), ('KCS573015', 'KDS576500')),
    (('말뚝',), ('KCS115015', 'KDS115015')),
    (('연약지반',), ('KCS113005', 'KDS113005')),
]
_CLAUSE_WORDS = ('천공', '그라우트', '주입', '피복', '이음', '정착', '간격', '두께', '강도', '다짐', '양생', '배수', '기울기', '경사', '소단', '구멍',
                 '시험', '인발', '긴장', '덮개', '여유', '슬럼프', '공기량', '배합', '철근', '깊이', '지름')
_CITE = re.compile(r'(?<![A-Za-z])(KDS|KCS)[\s\-*_`]*(\d{2})[\s\-.*_`]{0,3}(\d{2})(?:[\s\-.*_`]{0,3}(\d{2}))?(?!\d)', re.I)


class KcscError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 이유(키·주소는 넣지 않는다)."""


def _key():
    if not os.environ.get('KCSC_API_KEY'):
        try:
            from dotenv import load_dotenv
            load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))      # 이미 있는 환경변수는 바꾸지 않는다
        except ImportError:
            pass
    return (os.environ.get('KCSC_API_KEY') or '').strip()


def _get(path):
    try:
        r = requests.get(f'{BASE}/{path}', params={'key': _key()}, timeout=TIMEOUT)
    except requests.RequestException as e:                 # 예외 글에는 키가 든 주소가 있어 이름만 쓴다
        raise KcscError(f'국가건설기준센터에 접속하지 못했습니다({type(e).__name__})') from None
    if r.status_code != 200:
        raise KcscError(f'국가건설기준센터가 오류로 답했습니다(HTTP {r.status_code}). 인증키의 유효기간을 확인해 주세요')
    try:
        return r.json()
    except ValueError:
        raise KcscError('국가건설기준센터의 답을 읽지 못했습니다') from None


def catalog():
    """{'KDS117015': (이름, 판)} — 하루 동안 기억한다."""
    with _lock:
        if _catalog['data'] and time.time() - _catalog['at'] < CACHE_SEC:
            return _catalog['data']
    rows = _get('CodeList')
    data = {x['codeType'] + str(x['code']): (str(x.get('name') or '').strip(), str(x.get('version') or ''))
            for x in (rows if isinstance(rows, list) else [])
            if isinstance(x, dict) and x.get('codeType') in ('KDS', 'KCS') and x.get('code')}
    if not data:
        raise KcscError('국가건설기준 목록이 비어 있습니다. 인증키를 확인해 주세요')
    with _lock:
        _catalog.update(at=time.time(), data=data)
    return data


def _plain(s):
    s = re.sub(r'(?i)</t[dh]>', ' | ', str(s or ''))
    s = re.sub(r'(?i)</(p|tr|div|caption)>|<br\s*/?>', ' ', s)
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', s))).strip()


def _document(code):
    """기준 하나 -> {'name','version','clauses': [(제목, 내용)]}"""
    with _lock:
        hit = _docs.get(code)
        if hit and time.time() - hit['at'] < CACHE_SEC:
            _docs.move_to_end(code)
            return hit
    d = _get(f'CodeViewer/{code[:3]}/{code[3:]}')
    d = d[0] if isinstance(d, list) and d else d
    if not isinstance(d, dict) or str(d.get('code') or '') != code[3:]:
        raise KcscError(f'{label(code)} 원문을 받지 못했습니다')
    clauses = []
    for x in d.get('list') or []:
        title, body = _plain(x.get('title')), _plain(x.get('contents'))
        if body and body != title and body != '내용 없음' and not re.match(r'1\.[23]', title):     # 1.2 참고 기준, 1.3 용어는 뺀다
            clauses.append((title, body[:CLAUSE_CHARS] + ('…(이하 줄임)' if len(body) > CLAUSE_CHARS else '')))
    doc = {'at': time.time(), 'name': str(d.get('name') or '').strip(), 'version': str(d.get('version') or ''), 'clauses': clauses}
    if not clauses:
        raise KcscError(f'{label(code)}은(는) 본문이 비어 있습니다')
    with _lock:
        _docs[code] = doc
        while len(_docs) > CACHE_DOCS:
            _docs.popitem(last=False)
    return doc


def label(code):
    return f'{code[:3]} {code[3:5]} {code[5:7]} {code[7:9]}'


def choose(text, project_name=''):
    """문서에 나온 공종 낱말로 기준을 고른다. 많이 나온 공종부터 하나씩 번갈아 넣어 한 공종이 자리를 다 차지하지 않게 한다."""
    flat, title = (re.sub(r'\s+', '', t or '').lower().replace('맹암거', '유공관') for t in (text, project_name))      # 맹암거는 암거가 아니다
    hits = []
    for words, codes in TOPICS:
        n = sum(flat.count(w) for w in words) + 20 * sum(w in title for w in words)
        if n:
            hits.append((n / 5 if words[0] in COMMON else n, words, codes, n))
    hits.sort(key=lambda h: -h[0])
    hits = [h for h in hits if h[3] >= 0.02 * max(x[3] for x in hits)]               # 큰 문서에 어쩌다 한두 번 나온 공종은 뺀다(짧은 문서는 한 번만 나와도 본다)
    out = OrderedDict()
    for rank in range(3):
        for _, words, codes, _ in hits:
            if rank < len(codes):
                if codes[rank] in out:
                    out[codes[rank]] |= set(words)
                elif len(out) < MAX_DOCS:
                    out[codes[rank]] = set(words)
    return out


def _pick(clauses, words):
    """관련 낱말과 수치가 있는 조항을 고르고 원문 순서대로 돌려준다."""
    scored = []
    for i, (title, body) in enumerate(clauses):
        flat = re.sub(r'\s+', '', title + body).lower()
        s = sum(2 for w in words if w in flat) + sum(1 for w in _CLAUSE_WORDS if w in flat)
        if s and re.search(r'\d\s*(mm|cm|m|%|MPa|kN|배|일|℃|°)', body):
            s += 2
        if s:
            scored.append((-s, i))
    used, keep = 0, []
    for _, i in sorted(scored):
        size = len(clauses[i][0]) + len(clauses[i][1]) + 6
        if used + size <= DOC_CHARS:
            keep.append(i)
            used += size
    return [clauses[i] for i in sorted(keep)]


def build(text, project_name=''):
    """-> {'context': AI 에 줄 글, 'used': [(코드, 이름, 판)], 'names': 목록 또는 None, 'note': 사용자에게 알릴 사유}"""
    res = {'context': '', 'used': [], 'names': None, 'note': ''}
    parts = []
    if not _key():
        res['note'] = '국가건설기준센터 인증키(KCSC_API_KEY)가 설정되어 있지 않아 기준 원문을 받지 못했습니다'
    else:
        try:
            res['names'] = names = catalog()
            chosen = [(c, w) for c, w in choose(text, project_name).items() if c in names]
            if not chosen:
                res['note'] = '문서에서 관련 공종을 찾지 못해 기준 원문을 넣지 않았습니다'

            def load(item):
                try:
                    return item, _document(item[0]), ''
                except KcscError as e:
                    return item, None, str(e)
            with ThreadPoolExecutor(3) as ex:
                loaded = list(ex.map(load, chosen))
            whys = []
            for (code, words), doc, why in loaded:
                if not doc:
                    whys.append(why)
                    continue
                res['used'].append((code, doc['name'], doc['version']))
                parts.append(f"[{label(code)} {doc['name']} ({doc['version']}년 판)]\n" + '\n'.join(f'- <{t}> {b}' for t, b in _pick(doc['clauses'], words)))
            if whys:
                res['note'] = ' / '.join(dict.fromkeys(whys))
        except KcscError as e:
            res['note'] = str(e)
    head = '=== [국가건설기준(KDS/KCS) 원문 발췌 - 국가건설기준센터에서 받음] ===\n'
    rule = ('위 발췌에 있는 기준만 번호를 적어 인용하고, 발췌에 없는 기준의 번호나 내용·수치는 기억으로 쓰지 마십시오. '
            '필요하면 "관련 국가건설기준 확인 필요"라고만 쓰십시오. 발췌는 일부 조항이므로, 발췌에 없다는 이유로 기준에 규정이 없다고 쓰지 말고, "(이하 줄임)"으로 끝난 조항은 뒤에 단서가 더 있을 수 있다고 보십시오.')
    res['context'] = head + ('\n\n'.join(parts) if parts else '(이번에는 받은 원문이 없습니다)') + '\n\n' + rule
    return res


def annotate(text, res):
    """AI 답변에서 원문을 주지 않은 기준 번호 뒤에 표시를 붙이고, 맨 뒤에 이번에 쓴 기준 목록을 단다."""
    used = {c for c, _, _ in res['used']}
    names = res['names']

    def mark(m):
        code = m.group(1).upper() + m.group(2) + m.group(3) + (m.group(4) or '')
        if code in used:
            return m.group(0)
        return m.group(0) + (' (⚠️ 국가건설기준 목록에 없는 번호)' if names and len(code) == 9 and code not in names else ' (⚠️ 원문 미확인)')
    out = _CITE.sub(mark, text)
    L = ['### 📚 이번 검토에 쓴 국가건설기준 원문']
    if res['used']:
        L += ['', '| 기준 | 이름 | 판 |', '|---|---|---|'] + [f"| {label(c)} | {n.replace('|', '/')} | {v} |" for c, n, v in res['used']]
        L += ['', '국가건설기준센터(kcsc.re.kr)에서 받은 원문의 **일부 조항**을 AI에 주었습니다. AI가 옮긴 내용과 수치는 공문에 쓰기 전에 원문과 대조하십시오.']
    if res['note']:
        L += ['', f"- ⚠️ {res['note']}."]
    if '⚠️ 원문 미확인' in out or '목록에 없는 번호' in out:
        L += ['', '**"원문 미확인"** 은 AI가 원문 없이 적은 기준이라는 뜻입니다. 번호와 내용을 직접 확인하기 전에는 근거로 쓰지 마십시오.']
    return out.rstrip() + '\n\n' + '\n'.join(L)
