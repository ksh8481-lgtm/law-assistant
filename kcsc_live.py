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

import port_standards

BASE = 'https://kcsc.re.kr/OpenApi'
MAX_DOCS = 8
COMMON = ('콘크리트', '철근', '거푸집', '터파기', '되메우기')     # 어느 공사에나 많이 나오는 말. 그대로 세면 공사의 주된 공종이 밀려난다
DOC_CHARS = 2200                # 기준 하나에서 AI 에 주는 글자 수
CLAUSE_CHARS = 500
PORT_DOC_CHARS = 3000           # 항만 기준은 조각 하나가 커서 조금 더 준다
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
    (('보도블록', '보도포장', '투수블록', '시각장애인'), ('KCS447005', 'KDS445015')),
    (('차도블록', '차도용블록', '블록포장'), ('KCS445025', 'KDS445025')),
    (('덧씌우기', '절삭', '포장보수', '소파보수'), ('KCS449905', 'KDS445020')),
    (('투수포장', '배수성포장', '미끄럼방지포장', '교면포장'), ('KDS445015', 'KCS445010')),
    (('횡단구성', '종단선형', '평면선형', '도로확포장', '선형개량'), ('KDS442010', 'KDS442005')),
    (('교차로',), ('KDS442015',)),
    (('가드레일', '방호울타리', '안전표지', '차선도색'), ('KCS446005', 'KDS446005')),
    (('호안',), ('KCS516010', 'KDS515010')),
    (('제방',), ('KCS516005', 'KDS515005')),
    (('하수관', '오수관', '우수관'), ('KCS612030', 'KDS614000', 'KCS612040')),
    (('관로검사', 'cctv조사', 'cctv촬영', '수밀시험', '연막시험'), ('KCS612040',)),
    (('오수받이', '우수받이', '연결관'), ('KDS614000', 'KCS612035')),
    (('강관추진', '추진공법', '추진관'), ('KCS617005', 'KCS577020')),
    (('비굴착', '전체보수', '부분보수', '관로보수'), ('KCS618010', 'KCS618015')),
    (('펌프장', '중계펌프'), ('KDS614500', 'KCS617010')),
    (('하수처리', '오수처리'), ('KDS615000',)),
    (('맨홀',), ('KCS614010',)),
    (('상수도', '상수관', '송수관', '배수관로'), ('KCS573015', 'KDS576500', 'KCS573035')),
    (('배수지', '가압장'), ('KDS576500', 'KDS576000')),
    (('수압시험', '통수시험'), ('KCS573035',)),
    (('제수밸브', '공기밸브', '이토밸브', '이토변', '제수변', '소화전'), ('KCS573030',)),
    (('도복장', '관접합', 'kp접합', '메커니컬'), ('KCS573020', 'KCS573025')),
    (('급수관', '급수공사', '수도계량기'), ('KCS575010', 'KDS577000')),
    (('관세척', '관갱생', '갱생공사'), ('KCS576015', 'KCS576010')),
    (('취수시설', '취수탑', '취수정', '집수매거'), ('KDS574500',)),
    (('도수관',), ('KDS575000',)),
    (('정수장', '정수시설', '침전지', '여과지'), ('KDS575500', 'KCS574010')),
    (('용배수로', '용수로', '배수로정비'), ('KDS672020', 'KCS672020')),
    (('흙수로',), ('KCS672010',)),
    (('농업용관수로', '관수로'), ('KDS672520', 'KCS672510')),
    (('농업용저수지', '저수지제체', '필댐', '저수지보수', '물넘이', '여수로'), ('KDS671020', 'KCS671010')),
    (('취입보', '가동보'), ('KDS671530', 'KDS671535', 'KCS671530')),
    (('양수장', '양배수장', '배수펌프장'), ('KDS673025', 'KDS673020', 'KCS673000')),
    (('농로', '농도포장', '경작로'), ('KDS673520', 'KCS673530')),
    (('경지정리', '객토', '환지계획'), ('KDS675010', 'KCS675020')),
    (('암거배수', '흡수거'), ('KCS675050',)),
    (('농지배수', '배수개선'), ('KDS674530',)),
    (('방조제', '배수갑문'), ('KDS676520', 'KCS676510')),
    (('말뚝',), ('KCS115015', 'KDS115015')),
    (('연약지반',), ('KCS113005', 'KDS113005')),
]
# 항만·어항 공사일 때만 쓴다. 이 기준(64번대)은 KCSC API 에 없어 앱에 넣어 둔 원문을 쓴다(port_standards.py).
PORT_SIGNS = ('방파제', '이안제', '소파블록', '소파블럭', 't.t.p', '테트라포드', '피복석', '물양장', '계류시설', '안벽', '어항', '항만', '선착장', '케이슨')
PORT_TOPICS = [
    (('방파제',), ('KDS644520', 'KDS641010', 'KCS643560')),
    (('소파블록', '소파블럭', 't.t.p', '테트라포드'), ('KDS641020', 'KCS643520', 'KDS641010')),
    (('기초사석', '제체사석', '피복석', '사석'), ('KCS643010', 'KDS641010')),
    (('고르기',), ('KCS643020',)),
    (('이안제', '잠제', '수중방파제', '양빈', '돌제'), ('KDS645000',)),
    (('호안',), ('KDS644540',)),
    (('상치콘크리트',), ('KCS643560', 'KDS641020')),
    (('케이슨',), ('KCS643530', 'KDS644520')),
    (('물양장', '안벽', '선착장', '계류시설'), ('KDS645510', 'KDS645520')),
    (('부잔교', '함선', '폰툰'), ('KDS645530', 'KCS644560')),
    (('준설',), ('KCS642510', 'KDS644020')),
    (('오탁방지막',), ('KCS644540',)),
    (('등부표',), ('KCS646040',)),
    (('방충재',), ('KCS644510',)),
    (('필터매트',), ('KCS644550',)),
    (('액상화',), ('KDS641700',)),
]
PORT_FOCUS = {                                                # 자주 문제가 되는 조항. 이 말이 든 조각은 먼저 넣는다
    'KDS641010': ('마찰증대용매트와사석', '구조물이가장불안정하게되는조위', '배후지의중요도를고려한허용월파량['),
    'KDS641020': ('철근이배근된소파블록', '특수환경에노출된콘크리트의최소피복두께'),
    'KDS644520': ('활동에대한안전율은설계파압', '전도에대한안전율은파압', '구조물이가장불안정하게되는조위'),
}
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


def known_names():
    """국가건설기준 목록 + 앱에 넣어 둔 항만 기준. 목록을 받지 못하면 None."""
    try:
        if not _key():
            return None
        return {**{c: tuple(v) for c, v in port_standards.index().items()}, **catalog()}
    except KcscError:
        return None


def _plain(s):
    s = re.sub(r'(?i)</t[dh]>', ' | ', str(s or ''))
    s = re.sub(r'(?i)</(p|tr|div|caption)>|<br\s*/?>', ' ', s)
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', s))).strip()


def _document(code):
    """기준 하나 -> {'name','version','clauses': [(제목, 내용)]}"""
    if code in port_standards.index():
        return port_standards.document(code)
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
    n = len(code) - 6                                         # KPCS 는 글자가 넷
    return f'{code[:n]} {code[n:n + 2]} {code[n + 2:n + 4]} {code[n + 4:]}'


def edition(v):
    y, _, m = str(v).partition('-')
    return f'{y}년 {int(m)}월 판' if m.isdigit() else f'{y}년 판'


def is_port(text, project_name=''):
    flat, title = (re.sub(r'\s+', '', t or '').lower() for t in (text, project_name))
    return any(w in title for w in PORT_SIGNS) or sum(flat.count(w) for w in PORT_SIGNS) >= 3 and sum(w in flat for w in PORT_SIGNS) >= 2


def choose(text, project_name=''):
    """문서에 나온 공종 낱말로 기준을 고른다. 많이 나온 공종부터 하나씩 번갈아 넣어 한 공종이 자리를 다 차지하지 않게 한다."""
    flat, title = (re.sub(r'\s+', '', t or '').lower().replace('맹암거', '유공관') for t in (text, project_name))      # 맹암거는 암거가 아니다
    hits = []
    port = is_port(text, project_name)
    for words, codes in ([t for t in TOPICS if t[0][0] not in ('호안', '제방')] + PORT_TOPICS if port else TOPICS):       # 항만 공사의 호안은 하천 기준을 쓰지 않는다('방파제 방파제'를 붙이면 '제방'이 생긴다)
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
                elif len(out) < MAX_DOCS + (2 if port else 0):
                    out[codes[rank]] = set(words)
    return out


def _pick(clauses, words, focus=(), limit=DOC_CHARS):
    """관련 낱말과 수치가 있는 조항을 고르고 원문 순서대로 돌려준다."""
    scored = []
    for i, (title, body) in enumerate(clauses):
        flat = re.sub(r'\s+', '', title + body).lower()
        s = sum(2 for w in words if w in flat) + sum(1 for w in _CLAUSE_WORDS if w in flat)
        s += sum(30 for w in focus if w in flat)
        if s and re.search(r'\d\s*(mm|cm|m|%|MPa|kN|배|일|℃|°)', body):
            s += 2
        if s:
            scored.append((-s, i))
    used, keep = 0, []
    for _, i in sorted(scored):
        size = len(clauses[i][0]) + len(clauses[i][1]) + 6
        if used + size <= limit:
            keep.append(i)
            used += size
    return [clauses[i] for i in sorted(keep)]


def build(text, project_name=''):
    """-> {'context': AI 에 줄 글, 'used': [(코드, 이름, 판)], 'names': 목록 또는 None, 'note': 사용자에게 알릴 사유}"""
    res = {'context': '', 'used': [], 'names': None, 'note': ''}
    parts = []
    port, names, whys = {c: tuple(v) for c, v in port_standards.index().items() if not c.startswith('KPCS')}, None, []
    try:
        if not _key():
            raise KcscError('국가건설기준센터 인증키(KCSC_API_KEY)가 설정되어 있지 않아 기준 원문을 받지 못했습니다')
        names = catalog()
        res['names'] = {**port, **names} if port else names
    except KcscError as e:                                    # 접속이 안 돼도 앱에 넣어 둔 항만 기준은 쓴다
        whys.append(str(e))
    wanted = choose(text, project_name)
    chosen = [(c, w) for c, w in wanted.items() if c in port or names and c in names]
    if not wanted:
        whys.append('문서에서 관련 공종을 찾지 못해 기준 원문을 넣지 않았습니다')

    def load(item):
        try:
            return item, _document(item[0]), ''
        except KcscError as e:
            return item, None, str(e)
    with ThreadPoolExecutor(3) as ex:
        loaded = list(ex.map(load, chosen))
    for (code, words), doc, why in loaded:
        if not doc:
            whys.append(why)
            continue
        res['used'].append((code, doc['name'], doc['version']))
        parts.append(f"[{label(code)} {doc['name']} ({edition(doc['version'])})]\n" + '\n'.join(f'- <{t}> {b}' for t, b in _pick(doc['clauses'], words, PORT_FOCUS.get(code, ()), PORT_DOC_CHARS if code in port else DOC_CHARS)))
    if whys:
        res['note'] = ' / '.join(dict.fromkeys(whys))
    head = '=== [국가건설기준(KDS/KCS) 원문 발췌] ===\n'
    rule = ('위 발췌에 있는 기준만 번호를 적어 인용하고, 발췌에 없는 기준의 번호나 내용·수치는 기억으로 쓰지 마십시오. '
            '필요하면 "관련 국가건설기준 확인 필요"라고만 쓰십시오. '
            '"통상 ○○당 1회", "일반적으로 ○○mm"처럼 근거를 댈 수 없는 시험 빈도·횟수·간격·치수도 쓰지 말고, 발췌에 빈도가 비어 있으면 "시험 빈도는 원문·공사시방서 확인 필요"라고 쓰십시오. 발췌는 일부 조항이므로, 발췌에 없다는 이유로 기준에 규정이 없다고 쓰지 말고, "(이하 줄임)"으로 끝난 조항은 뒤에 단서가 더 있을 수 있다고 보십시오.')
    res['parts'] = parts
    res['context'] = head + ('\n\n'.join(parts) if parts else '(이번에는 받은 원문이 없습니다)') + '\n\n' + rule
    return res


UNVERIFIED = ' (⚠️ 원문에서 확인 안 됨)'
_UNIT = r'(?:mm|cm|km|m2|m3|m²|m³|㎡|㎥|㎜|㎝|m|MPa|kN|kg|ton|톤|%|％|℃|°C|배|회|일|시간|개소|개|본|공|경간)'
_NUM = r'(?<![\w.%,\-/])\d+(?:,\d{3})*(?:\.\d+)?'
_FREQ = re.compile(_NUM + r'\s*' + _UNIT + r'\s*(?:당|마다)(?:\s*\d+\s*(?:회|개소|개|본|공|번))?')      # '50공당 1회'
_VALUE = re.compile(_NUM + r'\s*' + _UNIT + r'(?![A-Za-z0-9²³])')
_USUAL = re.compile(r'통상|일반적으로|보통은|관례|경험상')
_LINK = re.compile(r'(\]\([^)]*\))')


def _flat(s):
    s = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', re.sub(r'\s+', '', str(s or '')))
    for a, b in (('㎡', 'm2'), ('m²', 'm2'), ('㎥', 'm3'), ('m³', 'm3'), ('㎜', 'mm'), ('㎝', 'cm'), ('°C', '℃'), ('％', '%'), ('톤', 'ton')):
        s = s.replace(a, b)
    return s


def mark_numbers(text, context, documents=''):
    """AI 답변의 수치 중 받은 기준 원문에도 올린 문서에도 없는 것에 표시를 붙인다(맞고 틀림은 판정하지 않는다).
    보는 곳: '50공당 1회' 같은 빈도, '통상·일반적으로'가 있는 문장의 수치, 기준 번호를 인용한 줄의 수치."""
    std, docs = _flat(context), _flat(documents)

    def has(hay, token):
        return re.search(r'(?<![\d.])' + re.escape(token) + (r'(?!m)' if token.endswith('m') else r'(?!\.?\d)'), hay) is not None

    def check(m, loose):
        token = _flat(m.group(0))
        if has(std, token) or has(docs, token):
            return m.group(0)
        num = re.match(r'[\d.]+', token).group(0)
        if loose and has(docs, num):                                    # 표에서는 수량과 단위가 다른 칸이라 문서 쪽은 숫자만 맞아도 넘어간다
            return m.group(0)
        return m.group(0) + UNVERIFIED

    def freq(m):
        if re.match(r'1\s*\D', m.group(0)) and not re.search(r'회|번|마다', m.group(0)):      # '1개소당', '1m당'은 단위수량 표현이다
            return m.group(0)
        return check(m, False)

    def part(seg, cited):
        out, last = [], 0
        for m in _FREQ.finditer(seg):
            out += [(seg[last:m.start()], True), (freq(m), False)]
            last = m.end()
        out.append((seg[last:], True))
        usual = _USUAL.search(seg)
        if not (usual or cited):
            return ''.join(s for s, _ in out)
        return ''.join(_VALUE.sub(lambda m: check(m, not usual), s) if open_ else s for s, open_ in out)

    lines = []
    for line in text.split('\n'):
        cited = bool(_CITE.search(line))
        sentences = re.split(r'(?<=[.!?])(?=\s)', line)
        lines.append(''.join(s if _LINK.fullmatch(s) else part(s, cited) for x in sentences for s in _LINK.split(x)))
    return '\n'.join(lines)


def annotate(text, res, documents=''):
    """AI 답변에서 원문을 주지 않은 기준 번호 뒤에 표시를 붙이고, 맨 뒤에 이번에 쓴 기준 목록을 단다."""
    used = {c for c, _, _ in res['used']}
    names = res['names']

    def mark(m):
        code = m.group(1).upper() + m.group(2) + m.group(3) + (m.group(4) or '')
        if code in used:
            return m.group(0)
        return m.group(0) + (' (⚠️ 국가건설기준 목록에 없는 번호)' if names and len(code) == 9 and code not in names else ' (⚠️ 원문 미확인)')
    out = _CITE.sub(mark, mark_numbers(text, '\n'.join(res.get('parts') or []), documents))
    L = ['### 📚 이번 검토에 쓴 국가건설기준 원문']
    if res['used']:
        L += ['', '| 기준 | 이름 | 판 |', '|---|---|---|'] + [f"| {label(c)} | {n.replace('|', '/')} | {edition(v)} |" for c, n, v in res['used']]
        if any(c[3:5] == '64' for c, _, _ in res['used']):
            L += ['', '항만·어항 기준(KDS 64, KCS 64)은 해양수산부 항만기술기준 정보시스템(kpcs.portcals.go.kr)의 파일을 앱에 넣어 둔 것입니다. **그 뒤에 개정되었는지는 그 사이트에서 확인**하십시오. 그림과 일부 수식은 빠져 있습니다.']
        L += ['', '국가건설기준센터(kcsc.re.kr) 등의 원문에서 **일부 조항**을 AI에 주었습니다. AI가 옮긴 내용과 수치는 공문에 쓰기 전에 원문과 대조하십시오.']
    if res['note']:
        L += ['', f"- ⚠️ {res['note']}."]
    if '⚠️ 원문 미확인' in out or '목록에 없는 번호' in out:
        L += ['', '**"원문 미확인"** 은 AI가 원문 없이 적은 기준이라는 뜻입니다. 번호와 내용을 직접 확인하기 전에는 근거로 쓰지 마십시오.']
    if UNVERIFIED.strip() in out:
        L += ['', '**"원문에서 확인 안 됨"** 은 그 수치가 이번에 받은 기준 원문(일부 조항)과 올린 문서의 글자에 없다는 뜻입니다. AI가 기억으로 쓴 숫자일 수 있으니 원문을 확인하기 전에는 쓰지 마십시오.']
    return out.rstrip() + '\n\n' + '\n'.join(L)
