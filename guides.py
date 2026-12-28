"""부처 지침에서 이번 검토와 관련된 부분만 골라 AI에 준다.

- 부처가 PDF·한글 파일로만 내는 지침: data/guides.zip (tools/build_guides.py 가 만든다)
- 법제처에 있는 설계·안전 고시: data/laws/*.md (crawler.py 가 매일 새로 받는다)
지침 하나가 수백 쪽이라 통째로 줄 수 없다. 공종 낱말로 지침을 고르고, 그 안에서 문서의 낱말이 많이 든 조각만 준다.
"""
import json
import math
import os
import re
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from functools import lru_cache

ROOT = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(ROOT, 'data', 'guides.zip')
LAWS = os.path.join(ROOT, 'data', 'laws')
MAX_DOCS = 4                              # 한 번에 주는 지침 수
DOC_CHARS = 3600                          # 지침 하나에서 주는 글자 수
PART = 900
# (고르는 낱말, 지침). 낱말은 그 일에서만 쓰는 것으로 둔다. 빈칸 없이 소문자로 견준다.
TOPICS = [
    (('설계도서작성', '과업지시서', '설계보고서', '시공상세도', '성과품'), 'design_docs'),
    (('종단경사', '평면선형', '종단선형', '설계속도', '차로폭', '길어깨', '횡단구성', '정지시거', '도로확포장', '도로의구조', '평면교차로'), 'road_rule'),
    (('교통관리', '교통처리', '신호수', '차로차단', '공사안내표지', '점용공사', '우회도로'), 'road_work'),
    (('노면배수', '측구', '집수정', '횡단배수', '도로배수', '산마루측구', '빗물받이', '암거', '배수관'), 'road_drain'),
    (('회전교차로',), 'roundabout'),
    (('노면표시', '차선도색', '차선도색공', '유리알', '횡단보도', '정지선', '융착식'), 'road_marking'),
    (('표준시장단가', '시장단가'), 'unit_price'),
    (('홍수량', '확률강우량', '유출계수', '도달시간', '계획홍수위', '빈도해석'), 'flood'),
    (('소하천정비종합계획', '소하천종합계획', '소하천정비'), 'stream_plan'),
    (('소규모공공시설', '세천', '소교량', '낙차공'), 'small_facility'),
    (('비상대처계획',), 'dam_eap'),
    (('하수도정비기본계획', '하수처리구역', '하수도계획'), 'sewer_plan'),
    (('공공하수도', '공공하수처리', '하수처리시설'), 'sewer_ops'),
    (('수도정비기본계획', '수도정비계획', '급수구역', '수도사업계획'), 'water_plan'),
    (('시특법', '시설물안전법', '정밀안전진단', '정밀안전점검', '정기안전점검', '안전등급', '성능평가'), 'safety_common'),
]
# 시설물 세부지침은 점검·진단·유지관리 이야기가 있을 때만 쓴다(새로 짓는 교량 설계에 점검 지침이 붙지 않게).
SAFETY_SIGNS = ('안전점검', '안전진단', '정밀점검', '유지관리', '시설물안전', '시특법', '안전등급', '성능평가', '보수보강', '상태평가')
SAFETY = [(('교량',), 'bridge'), (('터널',), 'tunnel'), (('방파제', '이안제', '파제제'), 'breakwater'), (('안벽', '물양장', '잔교'), 'port'), (('필댐', '저수지', '물넘이'), 'dam'),
          (('건축물',), 'building'), (('하구둑',), 'estuary'), (('수문', '배수갑문'), 'gate'), (('제방', '호안'), 'levee'), (('배수펌프장', '펌프장'), 'pump'), (('상수도', '정수장', '배수지'), 'water'),
          (('하수처리장',), 'sewage'), (('옹벽', '보강토'), 'wall'), (('절토사면', '비탈면', '급경사지'), 'slope'), (('공동구',), 'utility'), (('방음벽', '방음터널'), 'noise')]
# 법제처 고시. 설계도서 검토에서만 쓴다(법규 질문은 법제처에서 바로 받아 온다. mcp_agent_sync 참고).
LAW_TOPICS = [
    (('소하천',), '소하천설계기준'),
    (('방호울타리', '가드레일', '시선유도', '델리네이터', '과속방지턱', '미끄럼방지', '도로반사경', '낙석방지', '충격흡수'), '도로안전시설 설치 및 관리지침'),
    (('보도설치', '보도포장', '보도블록', '점자블록', '경계석', '보행로'), '보도 설치 및 관리 지침'),
    (('농어촌도로', '농로', '리도', '면도'), '농어촌도로의 구조ㆍ시설기준에 관한 규칙'),
    (('안전보건관리비', '안전관리비'), '건설업 산업안전보건관리비 계상 및 사용기준'),
    (('급경사지',), '급경사지 재해위험도 평가기준'),
    (('자연재해위험', '재해위험개선', '재해위험지구', '풍수해'), '자연재해위험개선지구 관리지침'),
    (('자연재해저감', '저감종합계획'), '자연재해저감 종합계획 세부수립기준'),
    (('공사기간산정', '공기산정', '비작업일수'), '공공 건설공사의 공사기간 산정기준'),
    (('설계의경제성', '설계ve', '설계공모'), '설계공모, 기본설계 등의 시행 및 설계의 경제성 등 검토에 관한 지침'),
    (('하천점용',), '하천점용허가 세부기준'),
    (('비계설치', '강관비계', '시스템비계', '비계매기', '작업발판', '가설통로'), '가설공사 표준안전 작업지침'),
    (('굴착', '흙막이', '터파기'), '굴착공사 표준안전 작업지침'),
    (('안전난간', '추락방지', '안전방망'), '추락재해방지표준안전작업지침'),
    (('엔지니어링사업대가', '설계용역비', '공사비요율'), '엔지니어링사업대가의 기준'),
]
# 지침의 근거가 되는 법령. 지침이 나온 뒤 바뀐 조문을 찾는 데 쓴다(법·시행령·시행규칙을 함께 본다)
BASE_LAWS = {
    'design_docs': ['건설기술 진흥법'], 'road_rule': ['도로의 구조ㆍ시설 기준에 관한 규칙', '도로법'], 'roundabout': ['도로의 구조ㆍ시설 기준에 관한 규칙', '도로법'],
    'road_work': ['도로법'], 'road_drain': ['도로법', '도로의 구조ㆍ시설 기준에 관한 규칙'], 'flood': ['하천법'], 'stream_plan': ['소하천정비법'],
    'small_facility': ['소규모 공공시설 안전관리 등에 관한 법률'], 'dam_eap': ['저수지ㆍ댐의 안전관리 및 재해예방에 관한 법률', '농어촌정비법', '하천법'],
    'sewer_plan': ['하수도법'], 'sewer_ops': ['하수도법'], 'water_plan': ['수도법'], 'safety_': ['시설물의 안전 및 유지관리에 관한 특별법'],
}
RENAMED = {'수도정비기본계획': '수도정비계획'}     # 법에서 이름이 바뀐 말(지침에는 옛 이름)
WRITTEN = {'small_facility': (2020, 6)}   # 게시한 달보다 먼저 만든 문서
ADDENDA_WAIT, ADDENDA_MAX = 20, 4           # 부칙을 기다리는 시간(초), 한 번에 주는 부칙 조문 수
CHANGED_MAX, CHANGED_CHARS = 4, 900       # 지침 하나에 붙이는 바뀐 조문 수, 조문 하나의 글자 수
COMMON = ('암거', '배수관', '측구', '집수정', '굴착', '터파기', '성과품')     # 어느 공사에나 나오는 말
_STOP = set('공사 시설 기준 사업 계획 설치 관리 경우 다음 사항 관한 따른 대한 의한 있는 하는 한다 또는 이상 이하 및의 위하여 따라 대하여 수량 단위 규격 합계 금액 비고 단가 재료비 노무비 경비 소계'.split())
_TAIL = re.compile(r'(?:으로써|으로서|에서는|으로|에서|에게|까지|부터|이나|하는|하여|되는|인지|은|는|이|가|을|를|의|에|와|과|로|도|만)$')


def _flat(s):
    return re.sub(r'\s+', '', s or '').lower()


@lru_cache(1)
def index():
    """{'road_rule': {'name','edition','issuer','url','ocr'}}. 자료가 없거나 깨졌으면 빈 사전(다른 검토는 계속한다)."""
    try:
        with zipfile.ZipFile(PATH) as z:
            return json.loads(z.read('index.json'))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        print(f'[guides] 자료를 읽지 못함: {type(e).__name__}')
        return {}


def _law_path(name):
    return os.path.join(LAWS, name.replace(' ', '_') + '.md')


def _law_parts(text):
    """법제처 고시를 조문·별표 제목마다 나눈다. -> [(제목, 글)]"""
    out, title, buf = [], '', ''

    def flush():
        nonlocal buf
        if len(buf) >= 40 and not buf.startswith('# '):             # 맨 앞의 이름·시행일은 뺀다
            out.append((title, buf))
        buf = ''
    for raw in text.split('\n'):
        line = re.sub(r'\s+', ' ', raw).strip()
        if not line or line.startswith('```'):
            continue
        m = re.match(r'(제\d+조(?:의\d+)?\([^)]{1,60}\))', line) or re.match(r'#{2,3} (.{2,80})', line)
        if m or len(buf) + len(line) > PART:
            flush()
        if m:
            title = '' if re.search(r'\.(?:hwpx?|pdf)$', m.group(1)) else m.group(1)      # 첨부파일 이름은 위치를 알려 주지 못한다
        while len(line) > PART:
            out.append((title, line[:PART]))
            line = line[PART:]
        buf += ('\n' if buf else '') + line
    flush()
    return out


@lru_cache(4)                             # 무료 서버의 메모리가 512MB 라 조금만 둔다
def document(key):
    """-> {'name','edition','issuer','url','parts': [(어디, 글)]} 또는 None"""
    try:
        if key.startswith('law:'):
            name = key[4:]
            with open(_law_path(name), encoding='utf-8') as f:
                text = f.read()
            day = re.search(r'^시행일: (\S+)', text, re.M)
            kind = '법령' if name.endswith('규칙') else '행정규칙'
            return {'name': name, 'edition': f'시행 {day.group(1)}' if day else '', 'issuer': '법제처', 'url': f"https://www.law.go.kr/{kind}/{name.replace(' ', '')}", 'parts': _law_parts(text)}
        with zipfile.ZipFile(PATH) as z:
            return {**index()[key], 'parts': [tuple(x) for x in json.loads(z.read(key + '.json'))]}
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        print(f'[guides] {key} 를 읽지 못함: {type(e).__name__}')
        return None


def _count(word, flat):
    # '하수도정비기본계획' 안의 '수도정비기본계획'은 세지 않는다
    return len(re.findall('(?<!하)' + re.escape(word), flat)) if word.startswith('수도정비') else flat.count(word)


def _terms(text):
    """문서에 쓰인 낱말과 그 횟수(조사를 뗀 것)."""
    c = Counter()
    for w in re.findall(r'[가-힣]{2,}|[A-Za-z]{3,}', text or ''):
        w = w.lower()
        s = _TAIL.sub('', w) if len(w) >= 3 else w
        s = s if len(s) >= 2 else w
        if s not in _STOP:
            c[s] += 1
    return c


def choose(text, title='', laws=True):
    """-> [(지침, 걸린 낱말들)] 관련이 큰 것부터 MAX_DOCS 개."""
    flat, head = _flat(text), _flat(title)
    topics = list(TOPICS)
    if any(w in head or w in flat for w in SAFETY_SIGNS):
        topics += [(w, 'safety_' + k) for w, k in SAFETY]
    if laws:
        topics += [(w, 'law:' + n) for w, n in LAW_TOPICS]
    hits = []
    for words, key in topics:
        found = {w: _count(w, flat) + 20 * _count(w, head) for w in words}
        n = sum(v / (5 if w in COMMON else 1) for w, v in found.items())
        if key.startswith('safety_') and key != 'safety_common':
            n /= 3                                            # 구조물 이름만으로 고르는 것이라 뒤로 미룬다
        if n and (key.startswith('law:') and os.path.exists(_law_path(key[4:])) or key in index()):
            hits.append((n, key, [w for w, v in found.items() if v]))
    hits.sort(key=lambda h: -h[0])
    return [(k, w) for n, k, w in hits if n >= 0.03 * hits[0][0]][:MAX_DOCS]      # 큰 문서에 어쩌다 한 번 나온 것은 뺀다


def pick(parts, words, terms, limit=DOC_CHARS):
    """고른 낱말과 문서의 낱말이 많이 든 조각을 원문 차례대로. 어느 조각에나 있는 낱말은 적게 친다."""
    flats = [_flat(where + x) for where, x in parts]
    total = len(parts)
    weight = {}
    for w, n in list(terms.most_common(80)) + [(w, 0) for w in words]:
        df = sum(w in f for f in flats)
        if df:
            weight[w] = math.log(1 + total / df) * (1 + math.log(1 + n)) * (2 if w in words else 1)
    scored = sorted(((-sum(v for w, v in weight.items() if w in f), i) for i, f in enumerate(flats)))
    used, keep = 0, []
    for s, i in scored:
        size = len(parts[i][0]) + len(parts[i][1]) + 6
        if s == 0:
            break
        if len(parts[i][1]) < 120 and total > 20:            # 표지·장 제목은 낱말만 있고 내용이 없다
            continue
        if used + size <= limit:
            keep.append(i)
            used += size
    return [parts[i] for i in sorted(keep)]


def _written(key, edition):
    """지침이 나온 (해, 달). 달을 모르면 그해 1월로 보아 바뀐 조문을 놓치지 않게 한다."""
    m = re.match(r'(20\d\d)년(?: (\d{1,2})월)?', edition)
    return WRITTEN.get(key) or (m and (int(m.group(1)), int(m.group(2) or 1)))


def _articles(text):
    """법령 파일 -> [(조 제목, 글)]. 별표는 뺀다."""
    body = text.split('\n## 별표')[0]
    return [(m.group(1), m.group(0).strip()) for m in re.finditer(r'(?ms)^(제\d+조(?:의\d+)?\([^)\n]{1,80}\)).*?(?=^제\d+조(?:의\d+)?\(|\Z)', body)]


def _new_parts(article, since):
    """조문에서 since(해, 달) 무렵이나 그 뒤에 바뀐 항만 -> (글, 가장 늦은 날짜) 또는 None"""
    keep, last = [], None
    for i, part in enumerate(re.split(r'\n(?=\s*[①-⑳])', article)):
        days = [tuple(int(x) for x in d) for mark in re.findall(r'[<\[](?:[가-힣]*(?:개정|신설))[^>\]]*[>\]]', part) for d in re.findall(r'(20\d\d)\.\s?(\d{1,2})\.\s?(\d{1,2})', mark)]
        new = [d for d in days if d[:2] >= since]
        if new:
            last = max([last] + new) if last else max(new)
        if new or i == 0:
            keep.append(part.strip() if new or len(part) < 200 else part.strip().split('\n')[0][:200])
    return ('\n'.join(keep), last) if last else None


def changed_articles(key, edition, words, terms):
    """지침이 나온 뒤 바뀐 근거 법령의 조문 가운데 질문과 관계있는 것 -> [{'law','article','day','text'}]"""
    since = _written(key, edition)
    names = BASE_LAWS.get('safety_' if key.startswith('safety_') else key, [])
    if not since:
        return []
    words = list(words) + [RENAMED[w] for w in words if w in RENAMED]
    asked = [w for w, _ in terms.most_common(40) if len(w) >= 3]
    found = []
    for base in names:
        for name in [base] if base.endswith('규칙') else [base, base + ' 시행령', base + ' 시행규칙']:
            try:
                with open(_law_path(name), encoding='utf-8') as f:
                    text = f.read()
            except OSError:
                continue
            for title, article in _articles(text):
                got = _new_parts(article, since)
                if not got:
                    continue
                head, flat = _flat(title), _flat(got[0])
                topic = sum((3 if _count(w, head) else 1) for w in words if _count(w, head + flat))
                if topic:                                      # 지침의 주제 낱말이 있는 조문만
                    found.append((-topic - sum(w in head + flat for w in asked) / 10, len(found), {'law': name, 'article': title, 'since': since, 'day': '%d-%02d-%02d' % got[1], 'text': got[0][:CHANGED_CHARS] + ('…(뒤 줄임)' if len(got[0]) > CHANGED_CHARS else '')}))
    return [x for _, _, x in sorted(found, key=lambda f: f[:2])[:CHANGED_MAX]]


def addenda_for(blocks, article, since):
    """부칙들 [(공포일 'YYYYMMDD', 글)]에서 since(해, 달) 뒤에 나왔고 이 조문을 가리키는 것(경과조치·적용례·따로 정한 시행일)
    -> [(부칙 이름, 글)]. 다른 법령을 고치면서 붙은 부칙은 조문 번호가 다른 법의 것일 수 있어 뺀다."""
    label = re.match(r'제\d+조(?:의\d+)?', article).group(0)
    own = re.compile(r'(」|같은 (?:법|영|규칙|조례)|[가-힣]+법(?:률)?(?:\s*시행(?:령|규칙))?|[가-힣]+(?:시행령|규칙))?\s*' + label + r'(?!의\s?\d)')      # 앞에 다른 법 이름이 있으면 그 법의 조문
    out = []
    for day, text in blocks:
        if (int(day[:4]), int(day[4:6])) < since:
            continue
        head, _, body = text.partition('>')
        if not re.match(r'부칙\s*<', head):
            continue
        number = re.search(r'제\d+호', head)
        for part in re.split(r'(?m)^(?=\s*제\d+조(?:의\d+)?\s*\()', body):
            part = re.sub(r'\s+', ' ', part).strip()
            m = re.match(r'(제\d+조(?:의\d+)?)\s*\([^)]*\)', part)
            if m and re.search(r'다른 (?:법률|법령|대통령령|총리령|부령)[^)]*개정', m.group(0)):
                continue
            if any(not x.group(1) for x in own.finditer(part[m.end():] if m else part)):
                name = f"부칙({number.group(0) + ', ' if number else ''}{day[:4]}-{day[4:6]}-{day[6:]})" + (' ' + m.group(1) if m else '')
                out.append((name, part[:CHANGED_CHARS] + ('…(뒤 줄임)' if len(part) > CHANGED_CHARS else '')))
    return out


def _addenda(changed):
    """바뀐 조문들에 딸린 부칙을 법제처에서 받는다. data/laws 에는 부칙이 없다. 받지 못하면 그 법령은 뺀다.
    -> ([{'law','article','name','text'}], 받지 못한 법령 이름들)"""
    from citation_check import _load_law                  # 뒤에서 인용을 대조할 때 같은 자료를 다시 쓴다(한 번만 받음)
    names = list(dict.fromkeys(c['law'] for c in changed))
    if not names:
        return [], []
    pool = ThreadPoolExecutor(max_workers=4)
    jobs = {n: pool.submit(_load_law, n.replace(' ', '')) for n in names}
    wait(jobs.values(), timeout=ADDENDA_WAIT)
    pool.shutdown(wait=False, cancel_futures=True)
    got = {n: j.result() for n, j in jobs.items() if j.done() and not j.cancelled() and not j.exception()}
    out = {}
    for c in changed:
        for name, text in addenda_for((got.get(c['law']) or {}).get('buchik', []), c['article'], c['since']):
            out.setdefault((c['law'], name), {'law': c['law'], 'article': c['article'], 'name': name, 'text': text})
    return list(out.values())[:ADDENDA_MAX], [n for n in names if not got.get(n)]


def build(text, title='', laws=True, live=False):
    """-> {'context': AI 에 줄 글(없으면 ''), 'used': [{'name','edition','issuer','url','where','ocr'}]}
    live: 바뀐 조문의 부칙(경과조치)을 법제처에서 받아 함께 준다(인터넷을 쓴다)."""
    terms, blocks, used, all_changed = _terms(title * 5 + ' ' + (text or '')), [], [], []
    for key, words in choose(text, title, laws):
        doc = document(key)
        got = pick(doc['parts'], words, terms) if doc else []
        if not got:
            continue
        block = f"[{doc['name']} ({doc['issuer']}, {doc['edition']})]\n" + '\n'.join(f'- <{w or "발췌"}> {x}' for w, x in got)
        changed = [] if key.startswith('law:') else changed_articles(key, doc['edition'], words, terms)
        if changed:
            block += '\n\n🚨 [위 지침이 나온 뒤 바뀐 현행 법령 원문. 위 지침과 다르면 이것이 맞습니다]\n' + '\n'.join(f"- <{c['law']} (이 조문 개정 {c['day']})> {c['text']}" for c in changed)
        blocks.append(block)
        all_changed += changed
        used.append({**{k: doc.get(k) for k in ('name', 'edition', 'issuer', 'url', 'ocr')}, 'where': list(dict.fromkeys(w for w, _ in got if w)), 'changed': [{k: c[k] for k in ('law', 'article', 'day')} for c in changed]})
    if not blocks:
        return {'context': '', 'used': []}
    extra, missed = _addenda(all_changed) if live else ([], [])
    if extra:
        blocks.append('🚨 [위 바뀐 조문에 딸린 부칙 원문. 언제까지·누구에게 적용하는지는 이것을 따르며, 대상이나 수치를 답할 때 이 기한도 함께 적으십시오]\n'
                      + '\n'.join(f"- <{a['law']} {a['name']}> {a['text']}" for a in extra))
    used[0].update(addenda=extra, missed=missed)
    rule = ('지침보다 현행 법령(법·시행령·시행규칙)이 앞섭니다. 대상·수치·절차를 쓰기 전에 지침의 내용을 함께 제공된 법령 원문과 견주고, 다르면 결론은 법령대로 쓰고 차이를 밝히십시오. 이때 지침 내용과 법령 내용은 한 문장에 섞지 말고 문장을 나누어 쓰십시오(예: "지침(판)에는 …로 적혀 있습니다. 현행 ○○법 시행령 제○조는 …입니다."). '
            '지침이 법령 조문을 근거로 적어 놓았더라도 그 조문의 지금 내용은 법령 원문으로 확인하고, 관리 주체·시설 종류별로 기준이 다르면 나누어 쓰십시오. 법령 원문이 함께 제공되어 있으면 "원문이 제공되지 않았다"고 쓰지 마십시오. '
            '위 글은 지침의 일부만 뽑은 것입니다. 인용할 때는 지침 이름과 < > 안의 위치(조문 또는 PDF 쪽)를 적으십시오. 발췌에 없는 내용이나 수치는 기억으로 쓰지 말고 "지침 원문 확인 필요"라고 쓰십시오. '
            '발췌에 없다는 이유로 "지침에 규정이 없다"고 쓰지 마십시오. 이 지침들에는 법제처 링크를 만들어 붙이지 마십시오. 질문이나 서류와 관계없는 발췌는 무시하십시오.')
    return {'context': '=== [부처 지침 원문 발췌] ===\n' + '\n\n'.join(blocks) + '\n\n' + rule, 'used': used}


def listing():
    """화면의 지침 문서함에 보일 목록."""
    return [{'id': k, 'label': v['name'], 'filename': v['issuer'], 'uploaded_at': v['edition'], 'char_count': v.get('chars', 0)} for k, v in index().items()]


def footer(used):
    """보고서 끝에 붙이는 '이번에 AI에 준 지침' 표."""
    if not used:
        return ''
    L = ['### 📘 이번 검토에서 AI에 준 부처 지침', '', '| 지침 | 판 | 찾아본 곳 |', '|---|---|---|']
    for u in used:
        where = ', '.join(x.replace('|', '/')[:50] for x in u['where'][:8]) + (f" 외 {len(u['where']) - 8}곳" if len(u['where']) > 8 else '')
        L.append(f"| [{u['name']}]({u['url']}) | {u['issuer']}, {u['edition']} | {where or '쪽 표시 없음'} |")
    L += ['', '지침의 **일부분**만 AI에 주었습니다. 법제처 고시가 아닌 것은 표에 적힌 판을 앱에 넣어 둔 것이라 그 뒤에 개정되었을 수 있습니다. 공문에 쓰기 전에 원문과 대조하십시오.']
    changed = {(c['law'], c['article']): c['day'] for u in used for c in u.get('changed', [])}
    if changed:
        L += ['', '⚠️ **위 지침이 나온 무렵이나 그 뒤에 바뀐 법령 조문**이 있습니다. 지침의 숫자와 다르면 아래 현행 조문이 맞습니다.', '']
        L += [f'- {law} {article}: {day} 개정' for (law, article), day in changed.items()]
    extra = [a for u in used for a in u.get('addenda', [])]
    if extra:
        L += ['', '📅 **위 조문에 딸린 부칙**(경과조치·적용 시기, 법제처 원문)', '']
        L += [f"- {a['law']} {a['name']}: {a['text']}" for a in extra]
    missed = [n for u in used for n in u.get('missed', [])]
    if missed:
        L += ['', f"부칙(경과조치)은 법제처에서 받지 못해 확인하지 못했습니다: {', '.join(missed)}. 적용 시기는 원문에서 확인하십시오."]
    if any(u.get('ocr') for u in used):
        L += ['', '⚠️ 수도정비기본계획 수립지침은 스캔본을 AI가 글자로 옮긴 것입니다. 숫자는 반드시 원문에서 확인하십시오.']
    return '\n'.join(L)
