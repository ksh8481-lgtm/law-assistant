"""
법제처(MOLEG) 법령/판례 검색 컨텍스트를 만드는 모듈.

예전에는 moleg_mcp.py의 검색 도구 3개(search_law, search_precedents_by_keyword,
search_precedent_by_case_number)를 LangGraph ReAct 에이전트에게 맡겨서
"어떤 도구를 언제 호출할지"와 "검색 결과를 어떻게 요약할지"까지 전부 LLM이
판단하게 했다(+ 그 전에는 그 에이전트를 별도 서브프로세스+SSE로 띄우기까지 했음).

그런데:
  1) 도구가 3개뿐인 단순 REST API 래퍼라, 에이전트를 돌릴 만큼 복잡한 판단이
     필요하지 않다 (매 요청마다 추가 LLM 호출 + 도구선택 루프 = 느려짐).
  2) 에이전트의 "요약" 단계 자체가 원문에 없는 오류를 만들어내는 사고가
     실제로 발생했다 (예: "재해영향평가"를 "환경영향평가법"으로 착각한 뒤
     그 착각한 요약문이 메인 분석 프롬프트로 그대로 들어감).

그래서 LLM의 역할은 "검색에 쓸 키워드/사건번호 추출"로 최소화하고, 법제처
검색 결과 원문은 요약하지 않고 그대로 메인 분석 프롬프트에 넘긴다. 최종
판단(및 반할루시네이션 가드)은 이미 강하게 걸려 있는 메인 분석 프롬프트
한 곳에서만 하도록 한다.
"""
import os
import re
import gemini_client

from concurrent.futures import ThreadPoolExecutor

from moleg_mcp import (search_law, search_precedents_by_keyword, search_precedent_by_case_number,
                       search_ordinance, search_laws_with_text, search_admrul_with_text, search_interpretations)
from korea_regions import find_jurisdiction_in_text, BASIC_REGIONS, METROPOLITAN_REGIONS

_VALID_REGIONS = set(BASIC_REGIONS) | set(METROPOLITAN_REGIONS)


def _reraise_if_fatal(e):
    """AI 크레딧 소진·인증 오류는 보조 단계(키워드·법령명 추출 등)에서 삼키지 않고 바로 올린다. 삼키면 뒤 단계도 전부 같은 이유로 실패해서
    사용자는 영문 모를 오류를 한참 기다린 뒤에야 보게 된다(실사용 중 발견: 크레딧이 바닥난 날 3단계를 지나서야 실패)."""
    if isinstance(e, gemini_client.GeminiError) and e.kind in gemini_client.FAIL_FAST_KINDS:
        raise e

# 대법원 판례 사건번호 패턴 (예: 2010두11641, 2018다12345)
_CASE_NO_PATTERN = re.compile(r'\d{2,4}[가-힣]\d{3,7}')


# 법령명에 쓰이는 가운뎃점은 공식 표기가 'ㆍ'(U+318D)인데, LLM은 '·'(U+00B7) 등 비슷한 다른
# 문자로 쓰는 일이 잦다. 같은 법이 서로 다른 이름으로 중복 선정되거나(실사용 중 확인:
# '체육시설의 설치·이용에 관한 법률'과 '...설치ㆍ이용에 관한 법률'이 둘 다 나옴) 검색이
# 어긋나지 않도록 공식 표기로 통일한다.
_MIDDLE_DOT_VARIANTS = '·・･•∙⋅'


def _clean_law_name(name: str) -> str:
    """LLM이 뽑은 법령명 조각을 정리한다. '남해군: 지방자치법'처럼 라벨이 붙은 경우 라벨을
    버리고, 따옴표/괄호를 벗기고, 가운뎃점 표기를 통일한다. 법령명처럼 안 보이면 빈 문자열."""
    name = (name or '').strip().strip("'\"「」『』[]() ")
    if ':' in name or '：' in name:
        name = re.split(r'[:：]', name)[-1].strip().strip("'\"「」『』[]() ")
    for ch in _MIDDLE_DOT_VARIANTS:
        name = name.replace(ch, 'ㆍ')
    # 법률명만 원한다(시행령/시행규칙/설명문 제외). 너무 짧거나 '법'/'법률'로 안 끝나면 버린다.
    if len(name) < 3 or not (name.endswith('법') or name.endswith('법률')):
        return ''
    return name


def _merge_unique(first: list, second: list) -> list:
    """순서를 유지하며 중복(공백 차이 무시)을 제거해 두 목록을 합친다."""
    seen, merged = set(), []
    for name in list(first) + list(second):
        name = _clean_law_name(name)
        key = re.sub(r'\s+', '', name)
        if key and key not in seen:
            seen.add(key)
            merged.append(name)
    return merged


_TRAILING_PARTICLES = '은는이가을를에의로와과도만'
_SHORT_TRAILING_PARTICLES = '은는이가을를'
# 말투·시간 표현으로 끝나는 덩어리는 법령 용어가 아니다(실측: "그이후", "관련법이생기기전", "지정을"이 조문 고르는 키워드에 섞여 들어갔다).
_COLLOQUIAL_ENDINGS = ('기전', '이후', '이전', '했어', '있어', '돼', '건가', '어요', '니다', '해줘', '인데', '하고', '해서', '는데', '겼어', '었어', '았어', '였어')
_QUERY_STOPWORDS = {'검토', '판단', '여부', '가능', '가능여부', '해줘', '알려줘', '어떻게', '관련', '대한', '대해', '경우', '그리고', '그래서', '그러면', '그런데'}

# 합성어 키워드("면적변경")는 조문에 그대로 나오지 않는다(제6조의2는 "부지면적이 ... 증가", "토지이용 면적이 ... 변경"). 동작어 앞뒤를 나눠 함께 쓴다.
_ACTION_WORDS = ('변경', '증가', '감소', '신청', '승인', '협의', '허가', '지정', '해제', '취소', '심의', '등록', '신고')


def _split_compound(keyword: str) -> list:
    """'면적변경' -> ['면적', '변경']. 띄어쓰기가 있거나 동작어가 없으면 빈 목록."""
    k = (keyword or '').strip()
    if ' ' in k or len(k) < 4:
        return []
    for w in _ACTION_WORDS:
        if k.endswith(w) and len(k) - len(w) >= 2:
            return [k[:-len(w)], w]
        if k.startswith(w) and len(k) - len(w) >= 2:
            return [w, k[len(w):]]
    return []


# 질의 속 낱말 -> (항상 포함할 법률, 조문을 고르는 데 더할 키워드, 해석례 검색 주제어).
# 법령명 추출은 AI가 매번 다르게 뽑는다(같은 질문 5번 중 1번은 자연재해대책법이 빠졌고, temperature 0이어도 마찬가지). 그래서 주제어가 분명한 것은
# 소관 법률을 결정적으로 넣는다. 법령명은 법제처 정식 명칭과 한 글자도 다르지 않아야 하며, test_law_budget.py가 실제 검색으로 확인한다.
# 낱말이 너무 흔하면 관련 없는 질문에도 법이 붙으므로 해당 제도에서만 쓰는 낱말만 고른다. 앞쪽 항목이 우선한다(질문당 최대 _MAX_HINTED_LAWS개).
_LAW_HINTS = [
    (('재해영향',), '자연재해대책법', ['재협의', '협의 대상', '부지면적', '경미한 변경'], '재해영향평가'),
    (('환경영향평가',), '환경영향평가법', [], '환경영향평가'),
    (('교통영향평가', '교통영향분석'), '도시교통정비 촉진법', [], '교통영향평가'),
    (('관광단지', '관광지조성계획', '관광특구'), '관광진흥법', ['조성계획', '면적의 변경'], '관광단지'),
    (('개발행위허가',), '국토의 계획 및 이용에 관한 법률', [], '개발행위허가'),
    (('산지전용', '산지일시사용'), '산지관리법', [], '산지전용'),
    (('농지전용', '농지보전부담금'), '농지법', [], '농지전용'),
    (('하천점용',), '하천법', [], '하천점용'),
    (('공유수면',), '공유수면 관리 및 매립에 관한 법률', [], '공유수면'),
    (('매장문화재', '매장유산', '문화재지표조사'), '매장유산 보호 및 조사에 관한 법률', [], '매장유산'),
    (('중대재해',), '중대재해 처벌 등에 관한 법률', ['안전보건관리체계', '도급'], '중대재해'),
    (('급경사지',), '급경사지 재해예방에 관한 법률', [], '급경사지'),
    (('소하천',), '소하천정비법', [], '소하천'),
    (('지하안전평가', '지하안전영향평가', '지하안전조사'), '지하안전관리에 관한 특별법', [], '지하안전'),
    (('도로점용',), '도로법', [], '도로점용'),
    (('하도급대금', '불공정하도급'), '하도급거래 공정화에 관한 법률', [], '하도급대금'),
    (('투자심사',), '지방재정법', [], '투자심사'),
    (('보조금',), '보조금 관리에 관한 법률', [], '보조금'),
    (('사방사업', '사방댐'), '사방사업법', [], '사방사업'),
    (('농업생산기반',), '농어촌정비법', [], '농업생산기반시설'),
]
_MAX_HINTED_LAWS = 2


def _hinted_laws(query: str) -> list:
    """[(법률명, 추가 키워드, 해석례 주제어)] - 질의에 주제어가 있는 순서대로 최대 _MAX_HINTED_LAWS개."""
    flat = re.sub(r'\s+', '', query or '')
    out = []
    for triggers, law, extra, topic in _LAW_HINTS:
        if any(t in flat for t in triggers):
            out.append((law, extra, topic))
        if len(out) >= _MAX_HINTED_LAWS:
            break
    return out


def _query_terms(query: str, limit: int = 6) -> list:
    """질문에 직접 쓰인 핵심 단어(3글자 이상 한글, 끝의 조사 한 글자 제거)를 뽑는다."""
    terms = []
    for tok in re.findall(r'[가-힣]{3,}', query[:600]):
        if len(tok) >= 4 and tok[-1] in _TRAILING_PARTICLES:
            tok = tok[:-1]
        elif len(tok) == 3 and tok[-1] in _SHORT_TRAILING_PARTICLES:
            tok = tok[:-1]                       # "지정을" -> "지정"(2글자라 아래에서 버려진다). '하수도'의 '도'처럼 명사의 일부일 수 있는 글자는 제외했다.
        if len(tok) < 3 or tok.endswith(_COLLOQUIAL_ENDINGS) or tok in _QUERY_STOPWORDS or tok in terms:
            continue
        terms.append(tok)
        if len(terms) >= limit:
            break
    return terms


def _merge_keywords(first: list, second: list) -> list:
    return list(dict.fromkeys([k for k in list(first) + list(second) if k]))


def _term_evidence(law_text: str, terms: list) -> str:
    """질문에 쓰인 용어가 가져온 법령 원문(발췌)의 어느 법령/조문에 실제로 있는지 기계적으로 확인해
    증거 블록으로 만든다.

    법령 원문이 컨텍스트에 분명히 들어 있는데도, AI가 학습 당시의 옛 용어를 우선해서 "그런 업종은
    현행법에 없다"고 단정하는 일이 있다(실사용 중 발견: 관광진흥법 제3조 제1항 제6호가 현행
    "테마파크업"이고 컨텍스트에 그 조문이 있었는데도 "테마파크업은 명시적인 업종이 아니며 유원시설업으로
    분류될 수 있다"고 답함 - 유원시설업은 개명 전 용어). '이 용어는 이 법령 이 조문에 있다'는 사실을
    LLM이 찾아내길 기대하지 않고, 문자열 검색으로 확인한 결과를 명시적으로 앞에 붙여 놓는다."""
    sections = []
    for sec in re.split(r'(?=\[법령 원문 발췌: )', law_text or ''):
        m = re.match(r'\[법령 원문 발췌: ([^\]]+)\]', sec)
        if m:
            sections.append((m.group(1), sec))
    if not sections:
        return ""
    lines = []
    for term in terms:
        found, absent = [], []
        for name, sec in sections:
            cnt = sec.count(term)
            if not cnt:
                absent.append(name)
                continue
            header, example = '', ''
            for ln in sec.split('\n'):
                hm = re.match(r'^(제\d+조(?:의\d+)?\([^)]*\))', ln)
                if hm:
                    header = hm.group(1)
                if term in ln and not example:
                    example = f"{header} … {ln.strip()[:90]}"
            found.append(f"{name} {cnt}회 (예: {example})")
        if found:
            msg = f"- '{term}': " + "; ".join(found)
            if absent:
                msg += f" / 이 용어가 나오지 않는 법령: {', '.join(absent)}"
            lines.append(msg)
        elif term.endswith('업'):
            lines.append(f"- '{term}': 제공된 법령 원문 발췌 어디에도 나오지 않음")
    if not lines:
        return ""
    return ("[용어 소재 확인 - 질문에 쓰인 용어가 제공된 법령 원문에 실제로 있는지 기계적으로 검색한 결과입니다. "
            "이 결과가 당신의 기억(옛 용어 등)과 다르면 반드시 이 결과를 따르십시오]\n" + "\n".join(lines))


def _rename_notice(law_text: str) -> str:
    """가져온 법령 원문에 새 용어가 실제로 있는 개명(예: 관광진흥법 유원시설업 -> 테마파크업)을 AI에게 미리
    알린다. 원문이 컨텍스트에 있어도 AI가 학습 당시의 옛 용어를 우선하는 일이 반복돼서(같은 질문을 3번 돌려
    2번이 옛 용어로 답함) 원천적으로 옛 용어를 쓰지 못하게 안내한다. 사후 교정은 citation_check가 한다."""
    try:
        from citation_check import RENAMED_TERMS
    except Exception:
        return ""
    by_law = {}
    for old, new, law_name in RENAMED_TERMS:
        if f"[법령 원문 발췌: {law_name}" in (law_text or '') and new in law_text:
            by_law.setdefault(law_name, []).append(f"'{old}' → '{new}'")
    if not by_law:
        return ""
    lines = [f"- {law}: " + ", ".join(pairs) for law, pairs in by_law.items()]
    return ("[용어 변경 안내 - 법 개정으로 바뀐 용어] 아래 왼쪽의 옛 용어는 현행 법령에 더 이상 없습니다. 답변에서 옛 용어를 "
            "절대 쓰지 말고 오른쪽의 현행 용어를 쓰십시오.\n" + "\n".join(lines))


def _extract_subject_laws(query: str) -> list:
    """질문에 등장하는 업종/시설/제도 용어 각각을 정의·규율하는 법률의 정식 명칭을 뽑는다.
    (사용자가 언급한 법률과 무관하게, 용어의 소관 법률을 묻는다.) 실패하면 빈 목록."""
    try:
        prompt = (
            "다음 질문에 나오는 핵심 업종·시설·제도·용어 각각을 '정의하거나 규율하는' 대한민국 법률의 "
            "정식 명칭을 쉼표로 구분해 최대 4개만 한 줄로 답해. 다른 설명은 절대 하지 마.\n"
            "중요: 질문에서 사용자가 이미 언급한 법률이 그 용어를 규율하는 법률이라고 가정하지 말고, "
            "용어마다 실제 소관 법률이 무엇인지 각각 판단해라(예: '테마파크업'은 체육시설법이 아니라 "
            "관광진흥법 소관일 수 있다). 사용자가 언급한 법률도 실제로 관련 있으면 포함해도 된다. "
            "시행령/시행규칙은 쓰지 말고 법률명만, 확실히 존재하는 정식 명칭만 쓰고 확신이 없으면 비워둬.\n"
            "질문: " + query[:2000]
        )
        resp = gemini_client.generate(prompt, model=gemini_client.light_model(), temperature=0, thinking_level="medium", label="소관법률 추출")
        line = resp.text.strip().splitlines()[0].strip()
        return [x.strip().strip("'\"") for x in line.split(',') if x.strip()][:4]
    except Exception as e:
        _reraise_if_fatal(e)
        print(f"[mcp_agent_sync] subject-law extraction failed: {e}")
        return []


# 고시·훈령·예규·지침(행정규칙)은 법률명 목록(law_names)에 담기지 않는다(그쪽은 '법'/'법률'로 끝나는 이름만 받는다).
# 그런데 실무 기준(인원 산정 비율, 배치기준 등)은 이런 고시의 조문과 별표에 있는 경우가 많다.
# 그래서 (1) 질의에 이런 낱말이 있으면 항상 가져올 고시를 결정적으로 지정하고, (2) 그 밖의 고시는 LLM이
# 정식 명칭을 뽑게 한다. 법제처에서 이름이 정확히 일치하는 현행본을 못 찾으면 조용히 건너뛴다(지어내지 않음).
# 새로 자주 쓰이는 고시가 생기면 여기에 (질의 속 낱말들, 고시명들)을 추가한다.
# 낱말 힌트는 법제처의 정식 이름과 한 글자도 다르지 않게 적는다(앞의 "(계약예규)" 같은 접두어도 정식 이름의 일부다).
# 이름이 바뀌거나 폐지되면 test_admrul.py의 힌트 이름 확인 테스트가 실패해서 알려 준다.
# 낱말이 너무 흔하면 관련 없는 질문에도 고시가 붙으므로, 해당 업무에서만 쓰는 낱말만 고른다.
# 한 질문에 붙는 힌트 고시는 최대 _MAX_HINTED개이고, 이 목록의 앞쪽 항목이 우선한다.
_ADMRUL_HINTS = [
    # 건설사업관리 인원 산정·대가 (운영 확인으로 만든 첫 힌트)
    (('건설사업관리', '감독권한대행', '기술지원기술인', '상주기술인', '건설사업관리기술인'),
     ['건설엔지니어링 대가 등에 관한 기준', '건설공사 사업관리방식 검토기준 및 업무수행지침']),
    # 시공 감독 업무
    (('공사감독자', '검측', '시공계획서', '준공검사'),
     ['건설공사 사업관리방식 검토기준 및 업무수행지침']),
    (('안전관리계획', '안전점검', '가설구조물', '건설사고', '안전관리업무'),
     ['건설공사 안전관리 업무수행 지침']),
    (('품질관리계획', '품질시험', '품질관리', '품질검사'),
     ['건설공사 품질관리 업무지침']),
    (('산업안전보건관리비', '안전보건관리비', '안전관리비'),
     ['건설업 산업안전보건관리비 계상 및 사용기준']),
    # 공사 계약
    (('지체상금', '물가변동', '계약금액조정', '설계변경', '계약상대자', '하자담보'),
     ['(계약예규) 공사계약일반조건']),
    (('입찰', '낙찰', '수의계약', '적격심사', '입찰참가', '예정가격'),
     ['지방자치단체 입찰 및 계약 집행기준']),
    (('국가계약', '조달청', '중앙행정기관'),
     ['(계약예규)정부 입찰ㆍ계약 집행기준']),
    # 건설엔지니어링(용역) 발주
    (('용역계약', '용역입찰', '과업지시서', '용역발주'),
     ['(계약예규) 용역계약일반조건']),
    (('협상에의한', '건설엔지니어링적격심사'),
     ['건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준']),
    (('사업수행능력', 'PQ', '세부평가기준'),
     ['건설엔지니어링사업자 사업수행능력 세부평가기준']),
    # 설계·방재·도로·안전 (2026-12-28). 이름은 법제처에서 확인했다
    (('소하천설계', '소하천의설계', '소하천정비'), ['소하천설계기준']),
    (('급경사지',), ['급경사지 재해위험도 평가기준', '급경사지 실태조사 관리 지침']),
    (('재해위험개선지구', '자연재해위험지구', '풍수해위험'), ['자연재해위험개선지구 관리지침']),
    (('자연재해저감', '저감종합계획', '풍수해저감'), ['자연재해저감 종합계획 세부수립기준']),
    (('소규모공공시설',), ['소규모 공공시설 유지관리기준', '소규모 공공시설 위험도 평가기준', '소규모 공공시설의 범위']),
    (('하천점용',), ['하천점용허가 세부기준']),
    (('공사기간산정', '공기산정', '공사기간의산정', '적정공기'), ['공공 건설공사의 공사기간 산정기준']),
    (('설계VE', '설계의경제성', '설계공모', '기본설계등'), ['설계공모, 기본설계 등의 시행 및 설계의 경제성 등 검토에 관한 지침']),
    (('엔지니어링사업대가', '설계용역비', '설계비산정', '공사비요율'), ['엔지니어링사업대가의 기준', '건설엔지니어링 대가 등에 관한 기준']),
    (('방호울타리', '가드레일', '시선유도', '과속방지턱', '도로안전시설', '도로반사경'), ['도로안전시설 설치 및 관리지침']),
    (('보도설치', '보도정비', '보도폭', '보도의폭', '보도유효폭', '점자블록'), ['보도 설치 및 관리 지침']),
    (('표준안전작업', '강관비계', '시스템비계', '작업발판'), ['가설공사 표준안전 작업지침']),
    (('굴착공사', '굴착작업', '흙막이'), ['굴착공사 표준안전 작업지침']),
    (('추락방지', '추락재해', '안전난간', '추락방호망'), ['추락재해방지표준안전작업지침']),
    (('예산편성', '예산과목', '통계목', '시설부대비'), ['지방자치단체 예산편성 운영기준']),
    (('회계관리', '세출예산집행', '일상경비', '업무추진비', '지출원인행위'), ['지방자치단체 회계관리에 관한 훈령']),
    (('방재시설',), ['방재시설의 유지·관리 평가항목·기준 및 평가방법 등에 관한 고시']),
    (('농업생산기반시설',), ['농업생산기반시설 관리규정']),
]
_MAX_HINTED = 3
_ADMRUL_SUFFIXES = ('기준', '지침', '고시', '규정', '예규', '훈령', '요령', '조건')


def _clean_admrul_name(name: str) -> str:
    # 따옴표·꺾쇠는 벗기되 괄호는 건드리지 않는다: "(계약예규) 공사계약일반조건"처럼 괄호가 정식 이름의 일부다.
    name = (name or '').strip().strip("'\"「」『』[] ")
    for ch in _MIDDLE_DOT_VARIANTS:
        name = name.replace(ch, 'ㆍ')
    if len(name) < 6 or not name.endswith(_ADMRUL_SUFFIXES):
        return ''
    return name


def _law_byeolpyo_enabled() -> bool:
    """법률·시행령·시행규칙의 별표(질문과 관련된 것 최대 2개)를 첫 답변 근거에 넣을지. 환경변수 LAW_BYEOLPYO_IN_ANSWER=0이면 끈다."""
    return os.environ.get("LAW_BYEOLPYO_IN_ANSWER", "1") != "0"


def _hinted_admruls(query: str) -> list:
    """질의 속 낱말로 고른 고시 이름(목록 앞쪽 항목 우선, 중복 제거, 최대 _MAX_HINTED개)."""
    flat = re.sub(r'\s+', '', query or '')
    out, seen = [], set()
    for triggers, names in _ADMRUL_HINTS:
        if any(t in flat for t in triggers):
            for n in names:
                key = re.sub(r'\s+', '', n)
                if key not in seen:
                    seen.add(key)
                    out.append(n)
    return out[:_MAX_HINTED]


def _extract_admrul_names(query: str) -> list:
    """질문을 검토하는 데 필요한 고시·훈령·예규·지침의 정식 명칭을 최대 3개 뽑는다(+ 결정적 힌트). 실패하면 힌트만."""
    names = _hinted_admruls(query)
    try:
        prompt = (
            "다음 질문을 검토하려면 조문이나 별표를 봐야 하는 대한민국 '고시·훈령·예규·지침·기준'(행정규칙)의 "
            "정식 명칭을 쉼표로 구분해 최대 3개만 한 줄로 답해. 법률·시행령·시행규칙은 쓰지 마. 다른 설명은 절대 하지 마. "
            "법제처(law.go.kr)에 실제로 있는 정식 명칭만 쓰고, 확신이 없으면 비워둬.\n"
            "질문: " + query[:2000]
        )
        resp = gemini_client.generate(prompt, model=gemini_client.light_model(), temperature=0, thinking_level="medium", label="고시명 추출")
        line = (resp.text or '').strip().splitlines()[0].strip()
        names.extend(x for x in line.split(',') if x.strip())
    except Exception as e:
        _reraise_if_fatal(e)
        print(f"[mcp_agent_sync] admrul name extraction failed: {e}")
    seen, out = set(), []
    for n in names:
        n = _clean_admrul_name(n)
        key = re.sub(r'\s+', '', n)
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out[:4]


def _extract_keyword_and_jurisdiction(query: str) -> tuple:
    """(keyword, jurisdiction, ordinance_keyword, law_names, topic_keywords)를 돌려준다.

    법제처 검색에 쓸 핵심 키워드 1개, 지자체(예: 남해군) 이름, 그리고 자치법규
    (조례) 검색에 쓸 별도 키워드를 뽑는다. 실패하면 전부 빈 문자열.

    (예전에는 키워드만 뽑았는데, 그러면 "남해군이 ~조례에 따라~"처럼 지자체 조례가
    실제로 관련된 질문에서도 조례를 전혀 검색하지 않고 "확인이 필요합니다"라고만
    안내하는 문제가 있었음 - 실사용 중 발견.)

    조례검색용 키워드를 법령/판례 검색 키워드와 분리한 이유: "현장조치 행동매뉴얼
    작성 용역을 재난관리기금으로 집행해도 되는지" 같은 질의는 사업명("현장조치
    행동매뉴얼")과 그 재원이 되는 제도명("재난관리기금")이 서로 다른데, 조례는
    거의 항상 제도/기금/위원회 이름으로 지어진다("OO군 재난관리기금 운용 조례"
    같은 식이지 "OO군 현장조치 행동매뉴얼 조례"라는 조례는 존재하지 않는다).
    하나의 키워드만 뽑아 양쪽에 다 쓰면, 사업명 쪽으로 쏠려서 실제로 존재하는
    조례를 검색어 자체가 틀려서 못 찾는 사고로 이어졌다(실사용 중 발견: "남해군
    재난관리기금 운용ㆍ관리 조례"가 실제 존재하는데도, 조례 검색에 "현장조치
    행동매뉴얼"을 써서 결과가 안 나옴).
    """
    try:
        prompt = (
            "다음 텍스트에서 다섯 가지를 뽑아서 정확히 '키워드|지자체명|조례검색키워드|법령명들|조문키워드들' "
            "형식의 한 줄로만 답해. 다른 설명은 절대 하지 마. 구분자 파이프(|)는 정확히 "
            "4개만 써야 한다.\n"
            "- 키워드: 대한민국 법제처(law.go.kr) 법령/판례 검색에 가장 적합한 핵심 명사 1개 "
            "(예: 영업손실보상, 재해영향평가, 하도급)\n"
            "- 지자체명: 텍스트에 특정 시/군/구 등 기초/광역 지방자치단체 이름이 명시되어 "
            "있으면 그 이름만 정확히(예: 남해군, 수원시, 강남구). 다른 단어와 절대 함께 "
            "쓰지 말 것. 없으면 비워둬.\n"
            "- 조례검색키워드: 지방자치단체 조례/규칙 검색에 쓸 명사 1개. 사업명이나 문서명이 "
            "아니라, 그 사업의 재원이 되는 기금명, 관련 제도명, 위원회명, 인허가 대상 등 "
            "'조례 제목에 실제로 들어갈 법한' 단어를 골라라(예: 사업명이 '현장조치 행동매뉴얼 "
            "작성 용역'이고 재원이 '재난관리기금'이면, 조례검색키워드는 '재난관리기금'). "
            "특정할 게 없으면 위 '키워드'와 동일하게 써도 됨.\n"
            "- 법령명들: 이 질의를 검토하려면 조문을 봐야 하는 핵심 법률의 '정식 법령명'을 "
            "쉼표로 구분해 최대 4개(시행령/시행규칙은 쓰지 말고 법률명만; 예: 공익사업을 위한 "
            "토지 등의 취득 및 보상에 관한 법률, 재난 및 안전관리 기본법). 질의가 서로 다른 "
            "여러 종류의 서류/의무를 한 번에 묻고 있고 그 근거 법률이 각각 다르면(예: 안전관리 "
            "계획서-건설기술진흥법, 유해위험방지계획서-산업안전보건법, 퇴직공제-건설산업기본법처럼 "
            "서로 다른 법이 여러 개 걸려 있으면) 최대한 그 법률들을 빠짐없이 나열해라. 확실히 "
            "존재하는 정식 명칭만 쓰고 확신이 없으면 비워둬.\n"
            "- 조문키워드들: 그 법령 안에서 관련 조문을 찾아내는 데 쓸 핵심어를 쉼표로 6~10개. 질의에 쓰인 말뿐 아니라 "
            "법 조문이 실제로 쓰는 표현(동의어·상하위어·절차어)도 포함해라(예: 질의가 '면적 변경'이면 '변경,증가,재협의,경미한 변경'도; "
            "'지정'이면 '지정,지정 해제,지정 변경'도). 띄어 써야 조문에 나오는 말은 띄어 써라(예: '면적변경'이 아니라 '면적 변경') "
            "(예: 영업손실,영업의 폐지,휴업,사업인정고시일,무허가건축물,폐업,보상 대상).\n"
            "예시: '하도급|남해군|하도급|건설산업기본법|하도급,직접시공' 또는 "
            "'영업손실보상||영업손실|공익사업을 위한 토지 등의 취득 및 보상에 관한 법률|영업손실,휴업,폐업'\n"
            "텍스트: " + query[:8000]
        )
        # temperature=0: 같은 질의를 여러 번 돌려도 뽑히는 법령이 달라지는 걸 최소화한다
        # (실사용 중 발견: 같은 질문을 3번 돌렸더니 관광진흥법이 1번만 뽑혔고, 안 뽑힌 호출에서는
        # 그 법 원문이 컨텍스트에 아예 없어서 답변이 소관 법률 하나만 보고 결론을 확정함).
        # 소관 법률 추출은 이 호출과 서로 독립이라 동시에 시작한다(순차 실행이면 두 호출 시간이 더해져 20~30초가 걸렸다).
        # 사고(thinking)는 일부러 끄지 않는다 - 끄면 3초로 빨라지지만 선정되는 법령이 좁아져 필요한 법(예: 관광진흥법,
        # 건설산업기본법)이 빠지는 일이 측정됐고(4개 질문 중 3개), 이 프로젝트는 법령이 빠지면 결론이 틀어진 전례가 있다.
        subject_pool = ThreadPoolExecutor(max_workers=1)
        subject_future = subject_pool.submit(_extract_subject_laws, query)
        try:
            resp = gemini_client.generate(prompt, model=gemini_client.light_model(), temperature=0, thinking_level="medium", label="키워드·법령명 추출")
        except Exception:
            subject_pool.shutdown(wait=False)                          # 주 호출이 실패해 예외가 올라가도 소관 법률 추출용 스레드 풀을 정리한다
            raise
        line = resp.text.strip().splitlines()[0].strip()
        parts = line.split('|')
        keyword = parts[0].strip().replace("'", "").replace('"', "")[:15]
        law_names = [x.strip() for x in (parts[3] if len(parts) > 3 else "").split(',') if x.strip()][:4]
        # 위 프롬프트는 "이 질의를 검토하려면 조문을 봐야 하는 법률"을 묻는데, 사용자가 이미 법률명을
        # 언급했으면 그 법률 하나로 답을 끝내버리는 경향이 있다. 질문에 나온 업종/시설/제도 용어는
        # 사용자가 언급한 법률과 다른 법률 소관일 수 있으므로(예: "체육시설법에 따른 수영장업만
        # 명시되어 있는데 테마파크업 등록 가능여부" -> 테마파크업은 관광진흥법 소관), "용어별 소관
        # 법률"만 따로 물어 합친다.
        try:
            subject_laws = subject_future.result(timeout=90)
        except Exception as e:
            _reraise_if_fatal(e)
            print(f"[mcp_agent_sync] subject-law extraction failed: {e}")
            subject_laws = []
        finally:
            subject_pool.shutdown(wait=False)
        law_names = _merge_unique(law_names, subject_laws)[:5]
        topic_keywords = [x.strip() for x in (parts[4] if len(parts) > 4 else "").split(',') if x.strip()][:10]
        jurisdiction_raw = parts[1].strip().replace("'", "").replace('"', "")[:10] if len(parts) > 1 else ""
        ordinance_keyword = parts[2].strip().replace("'", "").replace('"', "")[:15] if len(parts) > 2 else keyword

        # 지자체명은 LLM이 가끔 다른 단어와 뒤섞어 반환하는 사고가 있었으므로
        # (예: "남해군, 재난관리기"), 실제 존재하는 지자체명 화이트리스트와
        # 정확히 일치할 때만 신뢰한다. 안 맞으면 아래 get_mcp_context_sync의
        # find_jurisdiction_in_text 결정적 보완 로직에 맡긴다.
        jurisdiction = jurisdiction_raw if jurisdiction_raw in _VALID_REGIONS else ""

        return keyword, jurisdiction, ordinance_keyword, law_names, topic_keywords
    except Exception as e:
        _reraise_if_fatal(e)
        print(f"[mcp_agent_sync] keyword/jurisdiction extraction failed: {e}")
        return "", "", "", [], []


def _interpretation_queries(keyword: str, topic_keywords: list, hinted: list, query: str) -> tuple:
    """법령해석례 검색어(짧은 것 여러 개)와 결과를 고를 관련어를 만든다. 해석례 검색은 제목에 모든 단어가 있어야 걸리므로
    (실측: "재해영향평가 면적" 5건, "관광단지 재해영향평가" 0건) '주제어 단독'과 '주제어 + 다른 낱말 하나'로 짧게 여러 번 찾는다."""
    primaries = [p for p in dict.fromkeys([h[2] for h in hinted] + ([keyword] if keyword else [])) if p][:2]
    pool = []
    for k in (topic_keywords or []):
        pool += _split_compound(k) or [k]            # '면적변경'은 조합 그대로보다 '면적', '변경'으로 쪼개야 제목에 걸린다
    pool += _query_terms(query)
    others = []
    for t in pool:
        t = (t or '').strip()
        if 2 <= len(t) <= 8 and t not in others and not any(t in p or p in t for p in primaries):
            others.append(t)
    queries = []
    for p in primaries:
        queries.append(p)
        queries += [f"{p} {o}" for o in others[:3]]
    return queries, primaries + others[:8]


def get_mcp_context_sync(query: str, uploaded_file=None) -> str:
    if uploaded_file:
        query = f"{query}\n(첨부 파일명: {uploaded_file})"

    # 고시명 추출은 법령명 추출과 서로 독립이라 동시에 돌려서 지연을 늘리지 않는다.
    adm_pool = ThreadPoolExecutor(max_workers=1)
    adm_future = adm_pool.submit(_extract_admrul_names, query)
    try:
        keyword, jurisdiction, ordinance_keyword, law_names, topic_keywords = _extract_keyword_and_jurisdiction(query)
    except Exception:
        adm_pool.shutdown(wait=False)                                  # 크레딧 소진 등으로 중단될 때 고시명 추출용 스레드 풀도 정리한다
        raise
    if not keyword:
        # 키워드 추출 자체가 실패해도 빈 컨텍스트보다는 질의 앞부분이라도 검색어로 쓰는 게 낫다.
        keyword = query.strip()[:15]

    if not jurisdiction:
        # LLM 추출은 비용/속도 때문에 텍스트 앞부분(8,000자)만 보므로, 그보다 뒤에
        # 지자체명이 나오는 긴 첨부문서에서는 놓칠 수 있다. 이 경우 전체 텍스트를
        # 결정적으로(LLM 없이) 훑어서 실제 존재하는 지자체명을 찾아내는 것으로
        # 보완한다 (실사용 중 발견: "조례를 왜 못 읽어오지" 문의 - 지자체명이
        # 8,000자 자르기 지점 이후에 있어 통째로 놓쳤던 사례).
        jurisdiction = find_jurisdiction_in_text(query)

    sections = []

    # 질의/문서에 사건번호가 직접 인용돼 있으면 키워드 검색보다 우선해서 정확히 조회
    case_numbers = list(dict.fromkeys(_CASE_NO_PATTERN.findall(query)))[:3]
    for case_no in case_numbers:
        try:
            sections.append(f"[사건번호 '{case_no}' 조회 결과]\n{search_precedent_by_case_number(case_no)}")
        except Exception as e:
            sections.append(f"[사건번호 '{case_no}' 조회 실패: {e}]")

    # 주제어가 분명한 제도는 AI가 법령명을 빠뜨려도 소관 법률이 들어가게 한다(_LAW_HINTS 설명 참고).
    hinted = _hinted_laws(query)
    law_names = _merge_unique([h[0] for h in hinted], law_names)[:5]

    # 정식 법령명으로 조문 원문을 가져온다(일반 키워드 검색은 결과가 0건인 경우가 많고
    # 이름/링크만 줘서 AI가 조문 내용을 검토하지 못했음).
    if law_names:
        try:
            # LLM이 뽑은 조문키워드는 옛 용어를 쓰는 일이 있다(실사용 중 발견: "테마파크업"을
            # 물었는데 현행 관광진흥법에서 개명 전 용어인 "유원시설업"을 키워드로 뽑아, 정작
            # "테마파크업"이 나오는 조문이 발췌에서 빠짐). 사용자가 질문에 직접 쓴 단어는 가장 믿을
            # 만한 키워드이므로 같이 합친다. 법령에 없는 단어는 IDF가 0이라 점수에 영향이 없다.
            base_kws = topic_keywords or [keyword]
            law_keywords = _merge_keywords(
                _merge_keywords(base_kws, [k for h in hinted for k in h[1]]),
                _merge_keywords([p for k in base_kws for p in _split_compound(k)], _query_terms(query)))
            bp = _law_byeolpyo_enabled()
            # 별표를 켜면 시행규칙까지(법·시행령·시행규칙 3단계) 가져온다. 2개까지만 가져오면 고용노동부령·국토교통부령에 있는 시간·기준이 통째로 빠진다.
            # 본 법률은 분량 상한과 무관하게 모두 싣고(moleg_mcp 참고), 시행령·시행규칙은 질의와 관련 높은 법령부터 상한까지 채운다.
            # 상한을 20,000자에서 34,000자로 늘린 이유: 법령이 3개 걸리는 질의에서 본 법률 3개와 핵심 법령의 시행령(별표 포함)만으로 이미 30,000자 가까이 돼
            # 관광진흥법 시행령이 빠지고 AI가 "시행령은 직접 확인하라"고 답했다(관광단지 면적 변경 + 재해영향평가 질의에서 측정).
            law_text = search_laws_with_text(law_names, law_keywords, per_name_max=3 if bp else 2, include_byeolpyo=bp, max_total_len=34000)
            if law_text:
                evidence = _term_evidence(law_text, _query_terms(query))
                if evidence:
                    sections.append(evidence)
                rename_notice = _rename_notice(law_text)
                if rename_notice:
                    sections.append(rename_notice)
                sections.append(law_text)
        except Exception as e:
            sections.append(f"[법령 원문 조회 실패: {e}]")

    # 법령해석례: 조문이 직접 답하지 않는 쟁점(예: 처음 협의가 없던 계획의 변경에 재협의 기준을 적용하는지)에 법제처가 공식 회신한 해석이 있는 경우가 많다.
    try:
        queries, rel_terms = _interpretation_queries(keyword, topic_keywords, hinted, query)
        interp = search_interpretations(queries, rel_terms)
        if interp:
            sections.append(interp)
    except Exception as e:
        print(f"[mcp_agent_sync] 법령해석례 조회 실패(무시): {type(e).__name__}: {e}")

    # 고시·지침(행정규칙)의 조문과 별표 원문. 법령 조회(target=law)와 달리 별표까지 읽는다.
    try:
        admrul_names = adm_future.result(timeout=60)
    except Exception as e:
        _reraise_if_fatal(e)
        print(f"[mcp_agent_sync] admrul names unavailable: {e}")
        admrul_names = _hinted_admruls(query)
    finally:
        adm_pool.shutdown(wait=False)
    if admrul_names:
        try:
            adm_text = search_admrul_with_text(
                admrul_names, _merge_keywords(topic_keywords or [keyword], _query_terms(query)))
            if adm_text:
                sections.append(adm_text)
        except Exception as e:
            sections.append(f"[행정규칙(고시) 원문 조회 실패: {e}]")

    if keyword:
        try:
            sections.append(f"[법령 검색 결과: '{keyword}']\n{search_law(keyword)}")
        except Exception as e:
            sections.append(f"[법령 검색 실패: {e}]")

        try:
            sections.append(f"[판례 검색 결과: '{keyword}']\n{search_precedents_by_keyword(keyword)}")
        except Exception as e:
            sections.append(f"[판례 검색 실패: {e}]")

    # 지자체명이 특정됐을 때만 자치법규(조례/규칙)를 검색한다. 지자체 없이 키워드만으로
    # 검색하면 전국 수백 개 지자체의 동명 조례가 뒤섞여 나와 오히려 혼란을 줌.
    # 검색어는 일반 법령/판례 검색용 keyword가 아니라 ordinance_keyword를 쓴다
    # (위 _extract_keyword_and_jurisdiction 설명 참고 - 조례는 사업명이 아니라
    # 기금/제도명으로 검색해야 실제로 찾아진다).
    search_kw = ordinance_keyword or keyword
    if jurisdiction and search_kw:
        try:
            ord_result = search_ordinance(f'{jurisdiction} {search_kw}')
            # ordinance_keyword로도 못 찾으면(예: "개발행위"는 조례 제목엔 안 쓰이고
            # "도시계획 조례" 안의 세부 내용일 뿐인 경우), 일반 법령검색용 keyword로도
            # 한 번 더 시도해본다 - LLM이 두 후보 중 하나는 실제 조례 제목과 더 가깝게
            # 뽑을 때가 있다(실사용 중 발견: "강남구 도시계획위원회 심의 대상 개발행위"
            # 질의에서 ordinance_keyword="개발행위"는 실패했지만 일반 keyword 쪽이
            # 조례 제목에 더 가까운 경우가 있음).
            if ord_result.startswith("No ordinances found") and keyword and keyword != search_kw:
                retry = search_ordinance(f'{jurisdiction} {keyword}')
                if not retry.startswith("No ordinances found"):
                    ord_result = retry
                    search_kw = keyword
            sections.append(f"[자치법규(조례) 검색 결과: '{jurisdiction} {search_kw}']\n{ord_result}")
        except Exception as e:
            sections.append(f"[자치법규 검색 실패: {e}]")

    return "\n\n".join(sections)
