import os
import json
import requests
import xml.etree.ElementTree as ET
import urllib.parse
from flask import Flask, request, jsonify, render_template, redirect
from flask_cors import CORS
import random
# dotenv removed

import threading
import uuid
from rule_engine import evaluate_knowledge_base, get_all_variables
from job_store import JobStore
import gemini_client
import kcsc_live
import cost_sheet
import overhead_rates
import guides
import price_check
import findings
import read_scope
import report_date
import review_actions
import review_input
import unit_cost_check
import volume_check
import qa_grounding
import duty_text
import law_key as law_key_store
from law_linkify import (linkify_law_citations, extract_law_names_from_context,
                         extract_admrul_info_from_context, admrul_footer)
from citation_check import annotate_unverified_citations
import pq_engine
import pq_extract
import award_engine
import award_reverse
from doc_extract import extract_text_from_file
import estimate_check
import evidence
import doc_consistency
import standard_check
import drawing_pipeline
import dxf_tables

app = Flask(__name__)
CORS(app)

# 파일(SQLite) 기반 저장소. 예전엔 순수 dict라 프로세스 재시작/멀티 워커 사이에서
# 작업 상태가 유실됐는데(운영에서 "존재하지 않는 작업입니다" 404로 재현됨),
# JobStore는 dict와 동일한 인터페이스를 제공하면서 jobs.db 파일에 저장한다.
JOBS = JobStore()
JOBS.cleanup_stale()


# API keys from environment variables
GEMINI_KEY = os.environ.get('GEMINI_API_KEY', '')

# 브이월드 키는 코드·저장소에 두지 않는다(2026-12-02: 코드에 박힌 개발키가 만료돼 필지 조회가 12일간 막혔고,
# 키가 깃허브 기록에 남아 있었다). 환경변수 VWORLD_API_KEY(Cloudtype·로컬 .env)에서만 읽는다.
def _clean_env_key(value: str) -> str:
    """환경변수에 키를 붙여넣을 때 흔한 실수(앞뒤 공백·줄바꿈, 따옴표로 감싼 값)를 걷어 낸다.
    (2026-12-02: 로컬 .env 의 키 앞에 공백이 한 칸 붙어 있었다. 값 안쪽은 건드리지 않는다.)"""
    v = (value or '').strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'':
        v = v[1:-1].strip()
    return v


VWORLD_KEY = _clean_env_key(os.environ.get('VWORLD_API_KEY', ''))
# VWorld API 키는 발급 시 등록한 도메인으로만 호출이 허용된다. 예전 코드는 모든 VWorld
# 호출에 domain=http://127.0.0.1 을 하드코딩했는데, 실제 등록된 도메인은 배포 주소라서
# ned/data(토지특성정보·지역지구)와 req/data(시군구/읍면동/리 목록) 호출이 전부
# INCORRECT_KEY로 실패하고 있었다(실사용 중 발견: 지역지구가 항상 "API 에러"로만 나와
# AI 분석이 실제 지역지구 없이 진행됨). req/search(주소 검색)만 도메인 검증이 느슨해
# 우연히 통과했었다. 실제 VWorld에 등록된 도메인으로 직접 호출해 확인 후 수정.
#
# 이 값을 배포 주소 하나로만 하드코딩해두면, 나중에 다른 호스트(로컬 개발 서버,
# 새 Cloudtype 서브도메인으로의 재배포 등)에서 이 코드를 실행할 때 VWORLD_DOMAIN
# 환경변수를 깜빡하면 지금 고친 바로 그 버그가 그대로 재발한다. 그래서 라우트
# 핸들러 안에서 부르는 _vworld_domain()은 매 요청마다 실제로 들어온 Host(요청이
# 도달한 실제 주소)를 우선 쓰고, 환경변수로 명시했다면 그걸 최우선으로, 요청 컨텍스트
# 밖이라 request.host를 못 쓰는 경우에만 이 하드코딩된 값을 마지막 수단으로 쓴다.
_VWORLD_DOMAIN_FALLBACK = 'port-0-law-assistant-mpgbhts4cec2050f.sel3.cloudtype.app'


def _vworld_domain() -> str:
    env = os.environ.get('VWORLD_DOMAIN')
    if env:
        return env
    try:
        if request and request.host:
            return request.host
    except RuntimeError:
        pass  # 요청 컨텍스트 밖(예: 백그라운드 스레드)에서 호출된 경우
    return _VWORLD_DOMAIN_FALLBACK

LAW_KEY = law_key_store.get()
if not LAW_KEY:
    print(f"⚠️ {law_key_store.MISSING} Cloudtype 환경변수에 LAW_API_KEY 를 넣고 다시 배포하세요.", flush=True)


def upload_file_for_gemini(path, display_name=None, timeout_seconds=90, poll_interval=2):
    """
    파일을 Gemini에 업로드한다. 반환된 객체는 .name/.uri/.mime_type을 갖고 있어서,
    - 호출에 바로 넣으려면: gemini_file_part(gfile) 로 dict로 변환해서 사용
    - 나중에(다른 요청에서) 다시 불러오려면: gemini_client.get_file(gfile.name)

    업로드는 gemini_client와 같은 신버전 `google-genai` SDK로 한다.
    (이력: 예전에 쓰던 구버전 SDK의 업로드 경로는 이 프로젝트의 GEMINI_API_KEY 형식과 호환이 안 돼 "API key not valid"로
    조용히 실패했다. 텍스트 분석은 되는데 "파일 첨부"만 매번 실패하는 증상이 한동안 발견되지 않았고, 스캔본 PDF처럼
    로컬 텍스트 추출도 안 되는 파일은 대체 수단이 없어 "파일을 통째로 못 읽는다"로 드러났다. 구버전 SDK는 이제 완전히 제거했다.)
    """
    import time
    from google import genai as google_genai_client

    if str(path).lower().endswith(('.hwp', '.hwpx', '.xlsm')):          # 올려지더라도 답을 만들 때 400 오류로 호출 전체가 거절된다 -> 부르는 쪽이 글로 대신하게 한다
        raise ValueError("Gemini가 첨부로 받지 않는 형식입니다(글로 뽑아 전달)")
    client = google_genai_client.Client(api_key=GEMINI_KEY)
    config = {'display_name': display_name, 'mime_type': review_input.mime_type(path, display_name)}
    gfile = client.files.upload(file=path, config={k: v for k, v in config.items() if v} or None)

    elapsed = 0
    while gfile.state.name == "PROCESSING" and elapsed < timeout_seconds:
        time.sleep(poll_interval)
        elapsed += poll_interval
        gfile = client.files.get(name=gfile.name)

    if gfile.state.name == "FAILED":
        raise Exception(f"Gemini 파일 처리 실패(FAILED): {display_name or path}")
    if gfile.state.name == "PROCESSING":
        print(f"[upload_file_for_gemini] {display_name or path} 파일이 {timeout_seconds}초 후에도 여전히 처리 중입니다. 그대로 진행합니다.")

    return gfile


def gemini_file_part(gfile):
    """upload_file_for_gemini()가 반환한 파일 객체를 generate_content() payload용 조각으로 변환."""
    return {"file_data": {"mime_type": gfile.mime_type, "file_uri": gfile.uri}}


# 법령 검토 답변의 본 생성 온도. 기본값(1.0 근처)에서는 같은 질문·같은 컨텍스트로도 샘플마다 결과가 크게 흔들려,
# 어떤 때는 제공된 법령 원문(예: 관광진흥법 제3조 제1항 제6호 "테마파크업")대로 답하고 어떤 때는
# 학습 당시의 옛 용어("유원시설업")로 답하는 일이 실제로 발생했다(실사용 중 확인). 낮은 온도로 컨텍스트에 더 충실하게 한다.
LEGAL_GEN_CONFIG = {"temperature": 0.2}


def generate_with_search_grounding(prompt, model_name, temperature=0.2):
    """
    구글 실시간 검색(Google Search Grounding)을 붙여 Gemini를 호출한다(gemini_client.generate에 위임).
    반환값은 .text를 가진 응답 객체다.

    (이력: 예전에는 구버전 SDK의 tools='google_search_retrieval'로 붙였는데 그 도구 이름이 서버에서 폐기돼 호출마다
    400 에러가 났다. 호출부의 try/except가 이를 삼켜서 검색 그라운딩이 한 번도 실제로 쓰인 적이 없었다.
    지금은 신버전 SDK의 google_search 도구를 쓴다.)
    """
    # 인용 검증은 검색 결과를 대조해 고치는 작업이라 사고가 필요 없다(flash는 끌 수 있다, pro는 항상 사고하므로 무시됨).
    return gemini_client.generate(prompt, model=model_name, temperature=temperature, search=True,
                                  thinking_budget=0, label="구글검색 그라운딩")


def _citation_verification_output_ok(original: str, verified: str) -> bool:
    """verify_law_citations_via_search()가 받은 2차 응답을 실제로 채택해도 되는지 판단한다.

    길이가 원문의 절반을 넘는지만 보는 건 너무 약한 방어선이다 - 검증 모델이 "법조항만
    고치고 나머지는 그대로 두라"는 지시를 완벽히 안 지키고 물량 대조 표나 등급 판정
    부분을 요약/재구성해버려도, 결과가 여전히 원문의 50%보다 길기만 하면 그 손상된
    버전이 그대로 채택돼버린다. 그래서 길이 체크에 더해 "물량 대조 결과" 같은 핵심
    섹션 제목이 원문에 있었다면 검증본에도 남아있는지, 등급 판정 이모지(🔴🟡🟢💡)
    개수가 크게 줄지 않았는지도 함께 확인한다."""
    if not verified or len(verified.strip()) <= len(original) * 0.5:
        return False
    for heading in ("물량 대조 결과", "종합 검토 의견", "종합 의견"):
        if heading in original and heading not in verified:
            return False
    markers = "🔴🟡🟢💡"
    orig_count = sum(original.count(m) for m in markers)
    verified_count = sum(verified.count(m) for m in markers)
    if orig_count > 0 and verified_count < orig_count * 0.7:
        return False
    return True


SOURCE_CONTEXT_FOR_VERIFY_MAX = 30000


def _build_citation_verify_prompt(ai_result: str, source_context: str = "") -> str:
    """법조항 검증 패스의 프롬프트. source_context(서버가 법제처 API에서 직접 가져온 조문·별표 원문)가 있으면
    '원문 우선 원칙'과 함께 근거로 싣는다.

    이게 없으면 검증 모델은 구글 검색으로만 확인하므로, 원문으로 이미 확인된 고시 조문·별표 인용도 검색에서 못
    찾으면 지우고 "(정확한 근거 조항 확인 필요)"로 바꿔 버린다(운영 확인: 별표 2 바목의 10/15/20% 문구는 원문 그대로
    인용됐는데 그 앞의 근거 표기가 지워짐). source_context가 없으면 예전과 똑같은 프롬프트다."""
    source_block = ""
    if source_context:
        source_block = f"""
[법제처 원문 - 서버가 법제처 API에서 직접 가져온 조문·별표 원문]
{source_context[:SOURCE_CONTEXT_FOR_VERIFY_MAX]}

[원문 우선 원칙]
위 원문에 있는 법령·고시(행정규칙)의 조문·별표·목 번호와 수치는 이미 법제처 원문으로 확인된 것입니다. 구글 검색으로
다시 찾지 못했다는 이유로 그런 인용을 고치거나 지우거나 "(정확한 근거 조항 확인 필요)"로 바꾸지 마십시오. 위 원문과
모순되는 인용만 원문에 맞게 고치고, 위 원문에도 없고 검색으로도 확인되지 않는 번호만 지우십시오.
"""
    return f"""
당신은 건설행정 법제 검증 전문가입니다. 아래는 검토 보고서 초안입니다.

[검증 원칙]
1. 보고서 안에서 "OO법 제N조" 또는 "KDS/KCS 코드"처럼 구체적인 조항 번호나 기준 코드를
   인용한 부분만 골라, 구글 검색으로 그 법령의 그 조항이 실제로 보고서에 쓰인 내용과
   일치하는지 하나씩 확인하십시오.
2. 조항 번호나 내용이 틀렸다면 실제 올바른 조항 번호로 고치고, 올바른 조항을 찾을 수
   없다면 그 조항 번호를 지우고 "(정확한 근거 조항 확인 필요)"로 대체하십시오.
   절대 확인 안 된 조항 번호를 새로 지어내지 마십시오.
3. 표, 수치, 등급 판정(🔴🟡🟢💡), 문단 구성 등 법조항 인용이 아닌 나머지 내용은 절대
   요약하거나 바꾸지 말고 원문 그대로 유지하십시오.
4. 확인 결과 전체가 맞다면 원문을 그대로(수정 없이) 돌려주십시오.
5. 검증 과정에 대한 설명 없이, 최종 보고서 본문만 그대로 출력하십시오.
{source_block}
[검토 보고서 초안]
{ai_result}
"""


def verify_law_citations_via_search(ai_result: str, model_name: str = None,
                                    source_context: str = "") -> str:
    """법조항 인용을 구글 검색으로 검증/교정하는 공용 2차 패스.

    1차 생성(파일 첨부 포함)은 구글 검색 없이 답하므로, 법조항 번호를 AI가 학습 당시
    기억에만 의존해 답할 수 있다(실사용 중 발견: 설계도서 검토에서 "건설기술진흥법 시행령
    제75조(설계도서의 작성)"라고 인용했는데 실제 제75조는 "설계의 경제성등 검토"로
    완전히 다른 조항이었음). 1차 결과(표·수치 등)는 그대로 두고, 텍스트만 다루는 이
    2차 패스에서 구글 검색 그라운딩(generate_with_search_grounding)으로 실제 조문을
    검색해 검증/수정한다.

    법조항을 인용하는 다른 호출자(예: run_other_review)도 똑같은 기억 의존 위험이
    있으므로 이 함수를 공용 헬퍼로 두고 여러 곳에서 재사용한다. 단 질의응답 경로는
    서버가 법제처 원문으로 직접 대조하므로 기본값이 off다(gemini_client.citation_verify_model 참고)."""
    if not ai_result:
        return ai_result
    model_name = model_name or gemini_client.main_model()
    verify_prompt = _build_citation_verify_prompt(ai_result, source_context)
    try:
        verify_resp = generate_with_search_grounding(verify_prompt, model_name, temperature=0)
    except Exception as e:
        print(f"[법조항 검증] 패스 실패(원본 유지): {e}")
        return ai_result

    if verify_resp and verify_resp.text and _citation_verification_output_ok(ai_result, verify_resp.text):
        return verify_resp.text
    print("[법조항 검증] 응답이 비정상적이거나 핵심 내용이 손상돼 원본 유지")
    return ai_result


SIDO_DATA = [
    {"code": "11", "name": "서울특별시"}, {"code": "26", "name": "부산광역시"},
    {"code": "27", "name": "대구광역시"}, {"code": "28", "name": "인천광역시"},
    {"code": "29", "name": "광주광역시"}, {"code": "30", "name": "대전광역시"},
    {"code": "31", "name": "울산광역시"}, {"code": "36", "name": "세종특별자치시"},
    {"code": "41", "name": "경기도"}, {"code": "43", "name": "충청북도"},
    {"code": "44", "name": "충청남도"}, {"code": "45", "name": "전북특별자치도"},
    {"code": "46", "name": "전라남도"}, {"code": "47", "name": "경상북도"},
    {"code": "48", "name": "경상남도"}, {"code": "50", "name": "제주특별자치도"},
    {"code": "51", "name": "강원특별자치도"}
]

@app.route('/api/regions/sido', methods=['GET'])
def get_sido():
    return jsonify({"success": True, "data": SIDO_DATA})

@app.route('/api/client_config', methods=['GET'])
def client_config():
    """브라우저가 브이월드(지도 타일·주소 검색·토지정보)를 직접 부를 때 쓰는 키를 서버 환경변수에서 내려준다.
    예전에는 이 키가 script.js·parcel_map.js 에 박혀 있어 저장소에 남았다. 브라우저가 쓰는 키라 방문자에게는 보이지만
    (브이월드가 그렇게 설계돼 있다) 발급 때 등록한 도메인에서만 동작하므로, 보호는 브이월드의 도메인 제한이 맡는다."""
    resp = jsonify({"vworldKey": VWORLD_KEY, "vworldConfigured": bool(VWORLD_KEY)})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/regions/<layer>', methods=['GET'])
def get_regions(layer):
    vworld_key = VWORLD_KEY                      # 클라이언트가 넘긴 키는 쓰지 않는다(서버 키만)
    parent_code = request.args.get('parentCode')
    
    layer_map = {
        'sigungu': ('LT_C_ADSIGG_INFO', 'sig_cd', 'sig_kor_nm'),
        'emd': ('LT_C_ADEMD_INFO', 'emd_cd', 'emd_kor_nm'),
        'ri': ('LT_C_ADRI_INFO', 'li_cd', 'li_kor_nm')
    }
    
    if layer not in layer_map:
        return jsonify({"success": False, "message": "Invalid layer"})
        
    v_layer, code_field, name_field = layer_map[layer]
    url = f"https://api.vworld.kr/req/data?service=data&request=GetFeature&data={v_layer}&key={vworld_key}&domain={_vworld_domain()}&size=1000&geometry=false"
    
    if parent_code:
        url += f"&attrFilter={code_field}:like:{parent_code}"
        
    try:
        res = requests.get(url, timeout=10).json()
        if res.get('response', {}).get('status') == 'OK':
            features = res['response']['result']['featureCollection']['features']
            
            data_list = []
            for f in features:
                props = f['properties']
                data_list.append({
                    "code": props[code_field],
                    "name": props.get(name_field, props[code_field])
                })
            
            data_list.sort(key=lambda x: x['name'])
            return jsonify({"success": True, "data": data_list})
            
        return jsonify({"success": True, "data": []})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/law_review')
def law_review():
    return render_template('law_review.html')



@app.route('/api/supervisor/checklist', methods=['GET', 'POST'])
def get_supervisor_checklist():
    try:
        file_path = os.path.join(os.path.dirname(__file__), 'supervisor_db.json')
        with open(file_path, 'r', encoding='utf-8') as f:
            db_data = json.load(f)
            
        if request.method == 'POST' and request.json:
            project_data = request.json
            if project_data.get('description') or project_data.get('budget'):
                if GEMINI_KEY:
                    prompt = f"""
당신은 현장 공사감독관을 위한 맞춤형 체크리스트 필터링 AI입니다.
아래 [사업 개요]를 꼼꼼히 읽고, 이어지는 [전체 체크리스트 DB]의 항목(task) 중에서 이 공사에 **해당하지 않거나 불필요한 항목의 task_id**를 추출하세요.

[사업 개요]
- 사업명: {project_data.get('projectName', '')}
- 예산: {project_data.get('budget', 0)}억 원
- 면적: {project_data.get('totalArea', 0)}㎡
- 주요 사업 내용: {project_data.get('description', '')}

[판단 기준 예시]
1. 건설사업관리(감리) 항목: "직접 감독" 공사이거나 소규모 공사인 경우 감리가 없을 수 있습니다. 단, 사업 내용에 명확히 없다고 하지 않으면 일단 둡니다.
2. 지하안전평가: 지하 10m 이상 굴착이나 흙막이가 명시되지 않은 단순 지상/포장 공사면 제외.
3. 건축허가/건축물 사용승인: 건축물이 포함되지 않은 순수 토목(도로, 공원, 하천 정비 등)이면 제외.
4. 특정 공사 규모에 미달: 100억 이상일 때만 하는 VE(설계경제성검토) 등. 예산이 기준 미달이면 제외.
(그 외에도 공사 내용과 전혀 무관한 항목은 과감히 제외하여 실무자의 피로도를 낮추세요.)

[전체 체크리스트 DB]
{json.dumps(db_data, ensure_ascii=False)}

응답은 오직 제외할 항목의 task_id들만 순수한 JSON 배열 포맷(예: ["TSK_STG_PRE_001", "TSK_STG_CON_005"])으로 반환하세요. 마크다운(` ``` `) 없이 배열만 반환하세요.
제외할 항목이 없으면 빈 배열 []을 반환하세요.
"""
                    try:
                        response, _ = gemini_client.generate_with_fallback(
                            prompt, models=[gemini_client.fast_model(), gemini_client.main_model()], label="체크리스트 필터")
                        resp_text = response.text.strip()
                        if resp_text.startswith("```json"): resp_text = resp_text[7:]
                        if resp_text.startswith("```"): resp_text = resp_text[3:]
                        if resp_text.endswith("```"): resp_text = resp_text[:-3]
                        
                        excluded_tasks = json.loads(resp_text.strip())
                        if isinstance(excluded_tasks, list):
                            for stage in db_data.get("project_stages", []):
                                original_checklists = stage.get("checklists", [])
                                stage["checklists"] = [task for task in original_checklists if task.get("task_id") not in excluded_tasks]
                    except Exception as e:
                        print("AI filtering error:", e)
                        pass

        return jsonify({"success": True, "data": db_data})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500

@app.route('/report')
def report():
    return render_template('report.html')

@app.route('/other_review')
def other_review():
    return render_template('other_review.html')

@app.route('/other_review_result')
def other_review_result():
    # 검토 완료 시 결과를 새 탭으로 띄우기 위한 전용 페이지 (요청: "AI검토 완료되면
    # 새로운 페이지에 뜨는걸로 바꿔줘"). 첨부파일을 다시 참조하는 전용 채팅
    # (/api/chat/other_review)을 그대로 쓰려고 report.html 공용 페이지 대신 분리함.
    return render_template('other_review_result.html')

@app.route('/duty_list')
def duty_list():
    return render_template('duty_list.html')

@app.route('/bid_predictor')
def bid_predictor():
    return render_template('bid_predictor.html')

@app.route('/design_review')
def design_review():
    return render_template('design_review.html')

@app.route('/commencement_review')
def commencement_review():
    return render_template('commencement_review.html')

@app.route('/tomok_3d')
def tomok_3d():
    # 공사 카드 3D(포장·수로관·집수정 모형과 수량). three.js는 static/vendor/three에 포함(행정망 대비).
    return render_template('tomok_3d.html')

@app.route('/api/extract_parcel_from_drawing', methods=['POST'])
def extract_parcel_from_drawing():
    try:
        if 'file' not in request.files:
            return jsonify({"success": False, "message": "파일이 없습니다."}), 400
            
        file = request.files['file']
        if not file.filename:
            return jsonify({"success": False, "message": "선택된 파일이 없습니다."}), 400
            
        if not GEMINI_KEY:
            return jsonify({"success": False, "message": "Gemini API 키가 설정되지 않았습니다."}), 500

        import uuid
        temp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'temp')
        os.makedirs(temp_dir, exist_ok=True)
        ext = os.path.splitext(file.filename)[1]
        temp_path = os.path.join(temp_dir, f"drawing_{uuid.uuid4().hex}{ext}")
        file.save(temp_path)
        
        try:
            uploaded_file = upload_file_for_gemini(temp_path)

            prompt = """
            당신은 도면, 지적도, 사업계획서에서 편입 부지 목록을 정확하게 추출하는 AI입니다.
            첨부된 이미지 또는 PDF에서 프로젝트에 편입되는 대상 부지의 '주소(지번)'와 '면적(㎡)' 데이터를 모두 찾아내어 아래 JSON 배열 형식으로 반환해주세요.
            순수 JSON 데이터만 반환해야 하며, 마크다운 코드블럭(```json)이나 다른 설명은 절대 추가하지 마세요.
            만약 면적이 적혀있지 않다면 "" (빈 문자열)로 두세요. 주소는 식별 가능한 최대한(시군구 포함) 적어주세요.
            
            반환 형식 예시:
            [
              {"address": "서울시 강남구 역삼동 123-4", "area": "500"},
              {"address": "경남 남해군 상주면 양아리 산 12", "area": ""}
            ]
            """
            
            response, _ = gemini_client.generate_with_fallback(
                [prompt, gemini_file_part(uploaded_file)], models=[gemini_client.fast_model(), gemini_client.main_model()], label="도면 지번 추출")

            resp_text = response.text.strip()
            if resp_text.startswith("```json"): resp_text = resp_text[7:]
            if resp_text.startswith("```"): resp_text = resp_text[3:]
            if resp_text.endswith("```"): resp_text = resp_text[:-3]
            resp_text = resp_text.strip()
            
            try:
                parsed_data = json.loads(resp_text)
                if not isinstance(parsed_data, list):
                    parsed_data = []
            except:
                parsed_data = []
                
        finally:
            try:
                os.remove(temp_path)
            except:
                pass
                
        return jsonify({"success": True, "data": parsed_data})
        
    except Exception as e:
        print(f"Extract Drawing Error: {e}")
        return jsonify({"success": False, "message": f"서버 오류: {str(e)}"}), 500

@app.route('/api/search_law_list', methods=['POST'])
def search_law_list():
    try:
        data = request.get_json(silent=True) or {}
        keyword = data.get('keyword', '')
        if isinstance(keyword, str):
            keyword = keyword.strip()
            
        if not keyword:
            return jsonify({"success": False, "message": "검색어를 입력해주세요."})
        if not LAW_KEY:
            return jsonify({"success": False, "message": law_key_store.MISSING + " 관리자에게 알려 주세요."})
        
        search_res = requests.get(f"https://www.law.go.kr/DRF/lawSearch.do?OC={LAW_KEY}&target=law&type=XML&query={urllib.parse.quote(keyword)}", timeout=5)
        root = ET.fromstring(search_res.text)
        laws = []
        for law in root.findall('law'):
            laws.append({
                'lsi_seq': law.findtext('법령일련번호'),
                'law_name': law.findtext('법령명한글')
            })
        return jsonify({"success": True, "data": laws})
    except Exception as e:
        print("Law List Search Error:", law_key_store.mask(e))
        return jsonify({"success": False, "message": f"법령 목록 검색 오류: {law_key_store.mask(e)}"})


@app.route('/api/search_duties_chunk', methods=['POST'])
def search_duties_chunk():
    """법령 한 조각(조문 경계로 묶음)에서 의무사항을 뽑는다. 프론트가 조각 번호를 바꿔 가며 여러 번 부른다.
    조 번호는 서버가 그 조각의 실제 조문과 대조해 article_verified로 표시한다(duty_text.verify_duties)."""
    try:
        data = request.get_json(silent=True) or {}
        lsi_seq = data.get('lsi_seq', '')
        exact_law_name = data.get('law_name', '')
        try:
            chunk_index = int(data.get('chunk_index', 0))
        except (TypeError, ValueError):
            chunk_index = 0

        if isinstance(lsi_seq, str): lsi_seq = lsi_seq.strip()
        if isinstance(exact_law_name, str): exact_law_name = exact_law_name.strip()

        if not lsi_seq or not exact_law_name:
            return jsonify({"success": False, "message": "법령일련번호 또는 법률명이 누락되었습니다."})

        law = duty_text.fetch_law(lsi_seq, LAW_KEY)
        chunks = law["chunks"]
        law_meta = {"enforce_date": law["enforce_date"]}
        if chunk_index < 0 or chunk_index >= len(chunks):
            return jsonify({"success": True, "data": {"duties": [], "has_more": False, "total_chunks": len(chunks), **law_meta}})

        if not GEMINI_KEY:
            return jsonify({"success": False, "message": "Gemini API 키가 설정되지 않았습니다."})

        chunk = chunks[chunk_index]

        def make_prompt(body_text, labels):
            # 조문이 "별표 4에 따른다"처럼 인용한 별표는 내용을 덧붙인다(시간·횟수·기한 수치가 표에 있는 경우가 많다).
            refs = duty_text.referenced_byeolpyo(body_text, law.get('byeolpyo'))
            refs_block = ("\n\n[이 파트의 조문이 인용한 별표 - 의무의 시간·횟수·기한 같은 수치는 여기서 찾아 의무 설명에 반영하세요. "
                          "단 \"article\"에는 의무가 적힌 조 번호를 쓰고 별표 번호를 쓰지 마세요]\n" + refs) if refs else ""
            return f"""
다음은 '{exact_law_name}' 법령의 일부 조문입니다 (파트 {chunk_index + 1}/{len(chunks)}). 이 파트에 들어 있는 조: {', '.join(labels)}
{body_text}{refs_block}

이 법령 내용 중에서 '이 법령이 지키도록 정한 의무'(예: 정기 안전점검, 교육 실시, 계획 수립, 결과 통보, 교육 이수 등)를 모두 추출하세요.
의무를 지는 주체는 행정기관·발주청·지자체·사업주·사업자·건설기술인 등 법령이 의무를 지우는 모든 대상이며, "target"에 그 주체를 쓰세요.
(발견되는 모든 의무사항을 남김없이 전부 추출하되, 각 의무의 내용을 충분히 구체적이고 상세하게 설명하세요.)

🚨 [조문번호 관련 필수 규칙]: "article" 값은 위 조문 텍스트에 실제로 적힌 조 번호(예: "제3조", "제5조제3항")를 그대로 옮기십시오.
이 파트에 들어 있는 조 목록은 위에 적은 것뿐이며, 의무가 다른 조를 인용하고 있더라도 그 의무가 적힌 조의 번호를 쓰십시오.
아래 JSON 형식 예시의 "제O조"는 형식을 보여주기 위한 자리표시자일 뿐, 실제 조문 번호가 아닙니다.
텍스트에서 해당 의무가 몇 조에 있는지 정확히 찾을 수 없으면 "제O조"라고 쓰지 말고 "조 번호 확인 필요"라고 쓰십시오.
'〔제N조 계속〕'은 앞 파트에서 이어지는 같은 조라는 표시입니다.
벌칙·과태료 조문이 "제N조를 위반한 자"처럼 다른 조를 인용만 하는 경우, 인용된 조의 의무를 새 항목으로 만들지 마세요(그 의무는 해당 조가 있는 파트에서 따로 뽑습니다).
그 조문 자체가 정한 내용(부과 대상 구분, 금액, 부과·징수 절차 등)만 그 조의 번호로 뽑으세요.

결과는 오직 아래의 순수 JSON 배열 포맷으로만 반환하세요(마크다운 없이). 의무사항이 없으면 빈 배열 []을 반환하세요.
[
  {{
    "article": "(실제 조 번호, 예: 제3조)",
    "duty_title": "핵심 의무 제목",
    "description": "구체적인 의무 내용을 상세하게 서술 (이행해야 할 대상, 조건, 방법 등을 포함)",
    "frequency": "수시 / 연 1회 등 기한",
    "target": "의무 이행 주체"
  }}
]
"""

        prompt = make_prompt(chunk['text'], chunk['labels'])

        def ask(p, label):
            """프롬프트를 보내 JSON 배열을 받는다. 깨져 오면 한 번 더 시도하고(조용히 빈 결과로 넘기지 않는다), 끝내 실패하면 None."""
            for attempt in range(2):
                response = gemini_client.generate(p, model=gemini_client.fast_model(), json_mode=True, label=label)
                resp_text = (response.text or "").strip()
                if resp_text.startswith("```json"): resp_text = resp_text[7:]
                if resp_text.startswith("```"): resp_text = resp_text[3:]
                if resp_text.endswith("```"): resp_text = resp_text[:-3]
                try:
                    return json.loads(resp_text.strip())
                except json.JSONDecodeError:
                    print(f"[의무 추출] JSON 해석 실패(시도 {attempt + 1}/2). 응답 앞부분: {resp_text[:200]!r}")
            return None

        duties = ask(prompt, "의무 추출(조각)")
        parse_failed = duties is None
        if parse_failed:
            duties = []
        else:
            # 모델이 이 파트의 어떤 조를 통째로 건너뛰는 일이 있어, 의무 표현이 있는데 결과가 0건인 조만 한 번 더 묻는다.
            missing = duty_text.uncovered_labels(chunk, duties if isinstance(duties, list) else [])
            if missing:
                print(f"[의무 추출] 파트 {chunk_index + 1}: 결과가 없는 조 {missing} 재검토")
                # 건너뛴 조의 본문만 보낸다(파트 전체를 다시 보내면 같은 곳을 또 건너뛰는 일이 있다).
                only = "\n\n".join(b["text"] for b in chunk.get("blocks", []) if b["label"] in missing) or chunk['text']
                extra = ask(make_prompt(only, missing) + (
                    "\n\n[재검토] 이 조들은 '하여야 한다' 같은 의무 표현이 있습니다. 조문 안의 각 항·호·목과 인용된 별표를 하나씩 읽고 "
                    "의무를 빠짐없이 뽑으세요. 정말 의무가 하나도 없을 때만 []을 반환하세요."),
                    "의무 추출(재검토)")
                if isinstance(extra, list) and isinstance(duties, list):
                    duties = duties + extra

        result_data = {
            "law_name": exact_law_name,
            "duties": duty_text.verify_duties(duties, chunk["labels"]),
            "has_more": chunk_index < len(chunks) - 1,
            "total_chunks": len(chunks),
            "parse_failed": parse_failed,
            **law_meta,
        }
        return jsonify({"success": True, "data": result_data})

    except Exception as e:
        print("Chunked Duty Search Error:", law_key_store.mask(e))
        return jsonify({"success": False, "message": f"서버 오류: {law_key_store.mask(e)}"})


def _build_bid_histogram(rates, bin_width=0.2):
    """낙찰률 목록을 bin_width(%p) 단위 구간으로 나눠 차트용 히스토그램 데이터를 만든다."""
    if not rates:
        return []
    lo = (min(rates) // bin_width) * bin_width
    hi = max(rates)
    buckets = {}
    n_bins = int((hi - lo) / bin_width) + 2
    for r in rates:
        idx = int((r - lo) / bin_width)
        buckets[idx] = buckets.get(idx, 0) + 1
    result = []
    for idx in range(n_bins):
        start = round(lo + idx * bin_width, 2)
        result.append({"range": start, "count": buckets.get(idx, 0)})
    return result


@app.route('/api/bid_agency_search', methods=['GET'])
def api_bid_agency_search():
    """발주기관명 입력창 자동완성. 나라장터 최근 낙찰 데이터에 실제 등장한 기관명
    중에서 검색어를 포함하는 것들을 찾아 후보로 준다(전용 기관명 검색 API가 없어서
    실 데이터로 목록을 직접 구축 - pps_bid.search_agency_names 참고)."""
    try:
        from pps_bid import search_agency_names
        query = request.args.get('q', '')
        return jsonify({"success": True, "data": search_agency_names(query)})
    except Exception as e:
        return jsonify({"success": False, "message": str(e), "data": []})


@app.route('/api/open_bids', methods=['GET'])
def api_open_bids():
    """'진행 중인 입찰공고 목록' - 아직 입찰마감이 지나지 않은 공고를 검색해서 보여준다.
    여기서 공고를 하나 고르면(기초금액/발주기관을 그대로 가져다) 바로 낙찰가 예측으로
    이어갈 수 있게 하기 위함(요청: "입찰해야 하는 정보도 보여주고 싶은거지... 기초금액
    보고 어디 발주처인지 보고 낙찰가를 예견하는거지")."""
    try:
        from pps_bid import fetch_open_bids

        dminstt_nm = (request.args.get('dminsttNm') or '').strip() or None
        keyword = (request.args.get('keyword') or '').strip() or None
        region = (request.args.get('region') or '').strip() or None

        items, err = fetch_open_bids(days=30, dminstt_nm=dminstt_nm, keyword=keyword, region=region)
        if err:
            return jsonify({"success": False, "message": err, "data": []})

        # 목록 카드 렌더링에 필요한 필드만 추려서 반환
        data = [{
            "bidNtceNo": it.get("bidNtceNo"),
            "bidNtceOrd": it.get("bidNtceOrd"),
            "bidNtceNm": it.get("bidNtceNm"),
            "dminsttNm": it.get("dminsttNm"),
            "ntceInsttNm": it.get("ntceInsttNm"),
            "bidClseDt": it.get("bidClseDt"),
            "opengDt": it.get("opengDt"),
            "presmptPrce": it.get("presmptPrce"),
            "bdgtAmt": it.get("bdgtAmt"),
            "cnstrtsiteRgnNm": it.get("cnstrtsiteRgnNm"),
            "sucsfbidMthdNm": it.get("sucsfbidMthdNm"),
            "mainCnsttyNm": it.get("mainCnsttyNm"),
            "bidNtceDtlUrl": it.get("bidNtceDtlUrl"),
        } for it in items]

        return jsonify({"success": True, "data": data, "count": len(data)})
    except Exception as e:
        return jsonify({"success": False, "message": str(e), "data": []})


@app.route('/api/open_bids/base_amount', methods=['GET'])
def api_open_bids_base_amount():
    """특정 공고의 정확한 기초금액(bssamt)을 조회한다. 일부 공고(용역성/소액 등)는
    기초금액 자료가 아직 없을 수 있어 그 경우 실패를 명시적으로 알린다(프론트에서는
    이미 목록에 있는 추정가격/예산금액으로 대체 표시)."""
    try:
        from pps_bid import fetch_bid_base_amount

        bid_ntce_no = request.args.get('bidNtceNo', '')
        bid_ntce_ord = request.args.get('bidNtceOrd', '000')

        match, err = fetch_bid_base_amount(bid_ntce_no, bid_ntce_ord)
        if err:
            return jsonify({"success": False, "message": err})

        import bid_rules
        return jsonify({
            "success": True,
            "bssamt": match.get("bssamt"),
            # 적격심사 낙찰하한을 좌우하는 A값(보험료·안전관리비·품질관리비 합산액). 낙찰가 예측 화면이 이 값을 그대로 채워 쓴다.
            "aAmount": round(bid_rules.a_amount(match)),
            "rsrvtnPrceRngBgnRate": match.get("rsrvtnPrceRngBgnRate"),
            "rsrvtnPrceRngEndRate": match.get("rsrvtnPrceRngEndRate"),
        })
    except Exception as e:
        return jsonify({"success": False, "message": str(e)})


def _bid_predict_run(data, progress=None, budget_s=25):
    """'낙찰가 예측' - 조달청 나라장터 과거 공사 낙찰 이력을 통계 내어, 이번 입찰에서
    경쟁력 있는 낙찰률(%) 구간을 확률적으로 가늠할 수 있게 돕는다.

    🚨 주의: 적격심사 방식은 낙찰 전에 예정가격 자체가 복수예비가격 추첨으로 정해지므로,
    특정 금액을 "이거다"라고 확정 예측하는 것은 원리상 불가능하다. 이 기능은 "비슷한
    발주기관/공종/규모의 과거 낙찰들이 실제로 어느 낙찰률에 몰려 있었는지"를 실제
    공공데이터로 통계 낼 뿐, AI가 숫자를 만들어내지 않는다(전부 파이썬 통계 계산).
    """
    try:
        from pps_bid import fetch_bid_history, compute_rate_stats, percentile_of_value

        dminstt_nm = (data.get('dminsttNm') or '').strip() or None
        keyword = (data.get('keyword') or '').strip() or None
        region = (data.get('region') or '').strip() or None

        try:
            months = int(data.get('months', 12))
        except (TypeError, ValueError):
            months = 12
        months = max(1, min(months, 24))

        price_min = price_max = None
        presumed_price = data.get('presumedPrice')
        if presumed_price:
            try:
                p = float(presumed_price)
                if p > 0:
                    price_min, price_max = p * 0.5, p * 2.0
            except (TypeError, ValueError):
                pass

        if not dminstt_nm and not keyword and not region:
            return ({"success": False, "message": "발주기관명, 공고 키워드, 참가제한지역 중 최소 하나는 입력해 주세요. (전체 조회는 데이터가 너무 많아 지원하지 않습니다.)"}), 400

        items, errors = fetch_bid_history(
            months=months, dminstt_nm=dminstt_nm, keyword=keyword, region=region,
            presumed_price_min=price_min, presumed_price_max=price_max,
        )

        stats = compute_rate_stats(items)
        if not stats:
            return ({
                "success": False,
                "message": "조건에 맞는 낙찰 이력을 찾을 수 없습니다. 조회 기간을 늘리거나 검색 조건(발주기관/키워드/지역)을 넓혀서 다시 시도해 주세요.",
                "errors": errors,
            })

        rates = stats.pop('raw_rates')

        target_percentile = None
        target_rate = data.get('targetRate')
        if target_rate not in (None, ''):
            try:
                target_percentile = percentile_of_value(rates, float(target_rate))
            except (TypeError, ValueError):
                pass

        # 기초금액을 입력하면 각 백분위(%)를 실제 목표 입찰가(원)로 환산해서 보여준다
        # (요청: "저걸 어떻게 사용하면 낙찰가를 확률적으로 근접할 수 있을까" ->
        # %만으로는 실전에서 바로 못 쓰니 원 단위 금액까지 계산해달라는 후속 요청).
        # 🚨 주의: sucsfbidRate(낙찰률)는 "예정가격 대비" 비율인데, 예정가격은 복수예비
        # 가격 추첨으로 기초금액에서 통상 ±2~3% 정도 벗어날 수 있어 정확히 알 수 없다.
        # 그래서 "기초금액 x 낙찰률"은 근사 추정치일 뿐이며, 이 오차 범위(±3%)를 함께
        # 보여줘서 단일 숫자를 과신하지 않도록 한다.
        won_estimates = None
        base_amount = data.get('baseAmount')
        if base_amount not in (None, ''):
            try:
                base = float(base_amount)
                if base > 0:
                    PRICE_VOLATILITY = 0.03  # 예정가격이 기초금액 대비 벌어질 수 있는 대략적 범위
                    pct_keys = ['min', 'p10', 'p25', 'p40', 'p50', 'p60', 'p75', 'p90', 'max']
                    won_estimates = {
                        "base_amount": base,
                        "volatility": PRICE_VOLATILITY,
                        "by_percentile": {
                            key: {
                                "rate": stats[key],
                                "amount": round(base * stats[key] / 100),
                                "amount_low": round(base * (1 - PRICE_VOLATILITY) * stats[key] / 100),
                                "amount_high": round(base * (1 + PRICE_VOLATILITY) * stats[key] / 100),
                            }
                            for key in pct_keys
                        },
                    }
            except (TypeError, ValueError):
                pass

        # 기초금액을 입력했으면 과거 사례의 기초금액까지 조회해 "기초금액 대비 낙찰금액" 분포로 투찰 확률을 계산한다(bid_model.py).
        # 위의 won_estimates(낙찰률 x 기초금액 +-3%)는 예정가격을 모르는 상태의 거친 근사라, 이 모델이 계산되면 화면은 이쪽을 우선 보여 준다.
        model, model_error = None, None
        if base_amount not in (None, ''):
            try:
                import bid_service
                model, model_error = bid_service.analyze(
                    items, base_amount, a_amount=data.get('aAmount'), presumed_price=data.get('presumedPrice'),
                    others=data.get('othersScore'), participants=(data.get('participants') or None),
                    progress=progress, budget_s=budget_s)
            except Exception as me:
                print("Bid model error:", type(me).__name__, me)
                model_error = f"투찰 확률 계산 중 오류: {me}"

        return ({
            "success": True,
            "stats": stats,
            "histogram": _build_bid_histogram(rates),
            "sample_size": len(items),
            "used_filters": {"dminsttNm": dminstt_nm, "keyword": keyword, "region": region, "months": months},
            "target_rate": target_rate,
            "target_percentile": target_percentile,
            "won_estimates": won_estimates,
            "model": model,
            "model_error": model_error,
            "errors": errors,
        })
    except Exception as e:
        print("Bid Predict Error:", e)
        return ({"success": False, "message": f"서버 오류: {str(e)}"}), 500


def _bid_backtest_run(data, progress=None, budget_s=25):
    """'전략 백테스트' - 조회 기간을 학습 구간(예전)/검증 구간(최근)으로 나눠서,
    학습 구간에서 뽑은 추천 낙찰률(백분위)을 검증 구간의 실제 낙찰 결과에 그대로
    대입했다면 몇 %나 이겼을지 사후 검증한다. "낙찰가 예측" 화면의 추천이 순환논리에
    그치지 않고 시간이 지나도 실제로 통하는지 확인하기 위한 기능(요청: "백테스트 할 수
    있는 기능도 만들자")."""
    try:
        from pps_bid import backtest_bid_strategy

        dminstt_nm = (data.get('dminsttNm') or '').strip() or None
        keyword = (data.get('keyword') or '').strip() or None
        region = (data.get('region') or '').strip() or None

        try:
            months = int(data.get('months', 12))
        except (TypeError, ValueError):
            months = 12
        months = max(2, min(months, 24))

        try:
            test_months = int(data.get('testMonths', 3))
        except (TypeError, ValueError):
            test_months = 3
        test_months = max(1, min(test_months, months - 1))

        price_min = price_max = None
        presumed_price = data.get('presumedPrice')
        if presumed_price:
            try:
                p = float(presumed_price)
                if p > 0:
                    price_min, price_max = p * 0.5, p * 2.0
            except (TypeError, ValueError):
                pass

        if not dminstt_nm and not keyword and not region:
            return ({"success": False, "message": "발주기관명, 공고 키워드, 참가제한지역 중 최소 하나는 입력해 주세요."}), 400

        # 예전 backtest_bid_strategy는 "추천 낙찰률이 실제 낙찰률보다 낮거나 같으면 이긴다"고만 봐서 낮게 쓸수록 승률이 높게 나왔다
        # (낙찰하한 아래는 탈락인데 반영하지 않음). 새 방식은 기초금액 기준 + 낙찰하한을 반영한다(bid_model.backtest).
        import bid_service
        from pps_bid import _month_ranges, _fetch_rate_group
        if test_months >= months:
            return ({"success": False, "message": "검증 기간은 전체 조회 기간보다 짧아야 합니다."})
        ranges = _month_ranges(months)
        test_items, e1 = _fetch_rate_group(ranges[:test_months], dminstt_nm, keyword, region, price_min, price_max)
        train_items, e2 = _fetch_rate_group(ranges[test_months:], dminstt_nm, keyword, region, price_min, price_max)
        result, err = bid_service.backtest(
            train_items, test_items, presumed_price=data.get('presumedPrice'), participants=(data.get('participants') or None),
            progress=progress, budget_s=budget_s)
        if err:
            return ({"success": False, "message": err})
        result.update(train_months=len(ranges) - test_months, test_months=test_months, errors=e1 + e2)
        return ({"success": True, **result})
    except Exception as e:
        print("Bid Backtest Error:", e)
        return ({"success": False, "message": f"서버 오류: {str(e)}"}), 500


def _run_result(out):
    """_bid_*_run이 돌려준 dict 또는 (dict, 상태코드)를 (dict, 상태코드)로 맞춘다."""
    return out if isinstance(out, tuple) else (out, 200)


@app.route('/api/analyze/bid_predict', methods=['POST'])
def api_bid_predict():
    """낙찰가 예측(동기). 기초금액 조회 시간을 25초로 제한해 게이트웨이 60초 안에 끝내는 판이라 일부 사례가 빠질 수 있다.
    화면은 누락 없이 끝까지 조회하는 /api/analyze/bid_predict/start(백그라운드 작업)를 쓴다."""
    payload, code = _run_result(_bid_predict_run(request.json or {}))
    return jsonify(payload), code


@app.route('/api/analyze/bid_backtest', methods=['POST'])
def api_bid_backtest():
    """전략 백테스트(동기). 위와 같은 이유로 화면은 /api/analyze/bid_backtest/start를 쓴다."""
    payload, code = _run_result(_bid_backtest_run(request.json or {}))
    return jsonify(payload), code


# 낙찰가 예측·백테스트는 과거 공고마다 기초금액을 조회해야 해서 한 번에 100건 넘게 나라장터를 호출한다(운영 서버에서는 건당 수 초).
# 한 요청 안에서 끝내면 게이트웨이 60초 제한 때문에 일부 사례를 빼야 하므로, 백그라운드 작업으로 돌리고 화면은 진행률을 조회한다.
BID_JOB_BUDGET_S = 200


def _bid_job(job_id, runner, data):
    import time as _t
    last = [0.0]

    def progress(done, total):
        now = _t.time()
        if done < total and now - last[0] < 1.0:         # 작업 저장소(SQLite)에는 초당 한 번만 쓴다
            return
        last[0] = now
        JOBS[job_id] = {"status": "processing", "progress": {"done": done, "total": total}}

    try:
        payload, code = _run_result(runner(data, progress=progress, budget_s=BID_JOB_BUDGET_S))
        if payload.get("success"):
            JOBS[job_id] = {"status": "completed", "result": payload}
        else:
            JOBS[job_id] = {"status": "error", "message": payload.get("message") or "분석에 실패했습니다."}
    except Exception as e:
        print("Bid job error:", type(e).__name__, e)
        JOBS[job_id] = {"status": "error", "message": f"서버 오류: {e}"}


def _start_bid_job(runner):
    data = request.json or {}
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"status": "processing"}
    thread = threading.Thread(target=_bid_job, args=(job_id, runner, data))
    thread.daemon = True
    thread.start()
    return jsonify({"success": True, "jobId": job_id})


@app.route('/api/analyze/bid_predict/start', methods=['POST'])
def api_bid_predict_start():
    return _start_bid_job(_bid_predict_run)


@app.route('/api/analyze/bid_backtest/start', methods=['POST'])
def api_bid_backtest_start():
    return _start_bid_job(_bid_backtest_run)


@app.route('/api/analyze/bid_job/<job_id>', methods=['GET'])
def api_bid_job_status(job_id):
    if job_id not in JOBS:
        return jsonify({"status": "error", "message": "존재하지 않는 작업입니다(서버가 재시작됐을 수 있습니다). 다시 실행해 주세요."}), 404
    info = JOBS[job_id]
    if info.get("status") == "completed":
        del JOBS[job_id]
        return jsonify({"status": "completed", "result": info.get("result")})
    if info.get("status") == "error":
        del JOBS[job_id]
        return jsonify({"status": "error", "message": info.get("message", "알 수 없는 오류")})
    return jsonify({"status": "processing", "progress": info.get("progress")})


def fetch_law_data(law_key, search_query="국토의 계획 및 이용에 관한 법률"):
    if not law_key:
        return "법제처 API 키가 제공되지 않아 AI 자체 지식을 기반으로 분석합니다."
    try:
        url = f"https://www.law.go.kr/DRF/lawSearch.do?OC={law_key}&target=law&type=XML&query={search_query}"
        response = requests.get(url, timeout=5)
        response.raise_for_status()
        import xml.etree.ElementTree as ET
        root = ET.fromstring(response.content)
        laws = []
        for law in root.findall('.//law'):
            law_name = law.find('법령명한글').text if law.find('법령명한글') is not None else ""
            laws.append(law_name)
        if laws:
            return f"법제처 API에서 조회된 연관 법령 목록: {', '.join(laws[:5])} 등."
        else:
            return "연관 법령을 찾지 못했습니다."
    except Exception as e:
        return "법제처 API 통신 중 오류가 발생하여 자체 지식을 활용합니다."

def download_law_to_db(law_name, law_key, md_path):
    import os
    import xml.etree.ElementTree as ET
    import urllib.parse
    import requests
    try:
        url = f'https://www.law.go.kr/DRF/lawSearch.do?OC={law_key}&target=law&type=XML&query={urllib.parse.quote(law_name)}'
        res = requests.get(url, timeout=5)
        root = ET.fromstring(res.text)
        law = root.find('.//law')
        if law is None:
            return False
        lsi_seq = law.find('법령일련번호').text
        
        doc_url = f'https://www.law.go.kr/DRF/lawService.do?OC={law_key}&target=law&type=XML&MST={lsi_seq}'
        doc_res = requests.get(doc_url, timeout=10)
        doc_root = ET.fromstring(doc_res.text)
        
        with open(md_path, 'w', encoding='utf-8') as f:
            f.write(f'# {law_name}\n\n')
            for art in doc_root.findall('.//조문단위'):
                num = art.findtext('조문번호')
                title = art.findtext('조문제목')
                body = art.findtext('조문내용')
                title_str = f'({title})' if title else ''
                f.write(f'### 제{num}조 {title_str}\n{body}\n\n')
                
                for hang in art.findall('.//항'):
                    hang_body = hang.findtext('항내용')
                    if hang_body: f.write(f'{hang_body}\n')
                    for ho in hang.findall('.//호'):
                        ho_body = ho.findtext('호내용')
                        if ho_body: f.write(f'  {ho_body}\n')
                    for mok in hang.findall('.//목'):
                        mok_body = mok.findtext('목내용')
                        if mok_body: f.write(f'    {mok_body}\n')
                f.write('\n')
        return True
    except Exception as e:
        print(f"Auto-download failed for {law_name}: {law_key_store.mask(e)}")
        return False

def extract_keyword_via_llm(text):
    try:
        kw_prompt = f"다음 텍스트에서 대한민국 법제처 판례/법령 검색에 가장 적합한 핵심 명사 키워드 딱 1개(예: 영업손실보상, 하도급, 직불)만 추출해. 다른 말은 절대 하지마.\n텍스트: {text[:3000]}"
        kw_res, _ = gemini_client.generate_with_fallback(
            kw_prompt, models=[gemini_client.fast_model(), gemini_client.main_model()], label="키워드 추출")
        keyword = kw_res.text.strip().replace("'", "").replace('"', "")
        if len(keyword) > 10: keyword = keyword[:10]
        if keyword: return keyword
    except Exception as e:
        pass
    return ""


def extract_cases_via_llm(text, uploaded_file=None):
    try:
        kw_prompt = "다음 텍스트나 첨부된 문서에서 인용된 '대법원 판례 사건번호(예: 2010두11641)'를 모두 찾아내어 쉼표로 구분해 줘. 판례가 없으면 '없음'이라고 해.\n텍스트: " + text[:3000]

        contents_payload = [kw_prompt]
        if uploaded_file:
            contents_payload.append(uploaded_file)

        res, _ = gemini_client.generate_with_fallback(
            contents_payload, models=[gemini_client.fast_model(), gemini_client.main_model()], label="사건번호 추출")
        result_text = res.text.strip().replace(" ", "").replace("'", "").replace('"', "")
        if '없음' not in result_text and len(result_text) > 4:
            return result_text
        return ""
    except Exception as e:
        pass
    return ""


# 한국어는 조사(은/는/이/가/을/를/으로/에서 등)가 명사에 바로 붙어서(띄어쓰기 없이)
# 문장이 만들어지는 교착어라, 사용자가 자연스럽게 "재난관리기금으로", "행동매뉴얼을"
# 처럼 쓴 문장에서 뽑은 토큰은 법령 원문에 그 정확한 형태(다른 조사가 붙은 채)로는
# 거의 등장하지 않는다 - 실사용 중 발견: "재난관리기금으로"라는 토큰으로는
# _extract_relevant_excerpt의 등장 횟수 집계에서 0회로 잡혀, 정작 로컬 원문에 실제로
# 있는 "재난관리기금" 관련 조문(제67조~제75조)을 완전히 놓치고 AI가 조문 내용을
# 통째로 지어내는 사고로 이어졌다. 흔한 조사를 뒤에서부터 제거해 "명사 원형"에
# 가깝게 만들어주는 가벼운 보정을 추가한다(완벽한 형태소분석기는 아니지만, 뒤에서
# 최장 일치하는 조사 하나만 떼어내는 것만으로도 매칭률이 크게 개선됨).
_KOREAN_PARTICLES = sorted([
    '으로는', '에서는', '에게서', '로부터', '에게는', '이라도', '이라는',
    '에서', '으로', '이나', '부터', '까지', '이랑', '하고', '에게', '한테',
    '처럼', '만큼', '밖에', '마다', '조차', '마저', '이라', '라는', '와는', '과는',
    '은', '는', '이', '가', '을', '를', '의', '에', '로', '와', '과', '도', '만', '나', '랑', '상',
], key=len, reverse=True)


def _strip_korean_particle(word: str) -> str:
    """단어 끝에 붙은 흔한 조사를 최장 일치로 하나만 제거한다. 2자 미만이 되면
    (오탐 위험이 커서) 제거하지 않고 원래 단어를 그대로 반환한다."""
    for particle in _KOREAN_PARTICLES:
        if word.endswith(particle) and len(word) - len(particle) >= 2:
            return word[:-len(particle)]
    return word


def fetch_local_law_data(query, moleg_context):
    import glob
    import os
    import re
    local_data = ""
    # Check data/laws directory
    laws_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'laws')
    if not os.path.exists(laws_dir):
        return ""

    # 질의(+MCP 컨텍스트)에서 의미 있는 키워드(3자 이상)를 뽑아, 그 키워드가
    # 파일명에 포함되는지로 매칭한다.
    # (예전에는 반대로 "파일명 전체가 질의 문장 안에 통째로 들어있는지"를 확인했는데,
    #  사용자는 "재해영향평가"처럼 짧게 묻고 파일명은 "재해영향평가등의_협의_실무지침"처럼
    #  훨씬 길어서 거의 매칭되지 않았다. 그 결과 관련 로컬 법령이 전혀 검색되지 않고
    #  AI가 사전지식만으로 답하다가 완전히 다른 법(환경영향평가법)을 재해영향평가로
    #  착각해 답하는 사고로 이어짐.)
    # 따옴표/괄호류(「」『』""''〈〉《》 등, 공식 법령명을 인용할 때 흔히 씀)가 단어
    # 끝에 붙어 매칭을 방해하지 않도록 분리 대상 문자에 포함시킨다.
    combined_text = f"{query} {moleg_context}"
    keywords = set(w for w in re.split(r'[\s,./()·\[\]「」『』""\'\'“”‘’〈〉《》]+', combined_text) if len(w) >= 3)
    # 파일명 매칭은 "kw가 파일명 안에 부분 포함되는지"(kw in law_name_key)로 보는데,
    # "건설산업기본법상"처럼 조사가 붙은 원형은 파일명 "건설산업기본법"보다 길어서
    # 아예 포함될 수가 없다(긴 문자열이 짧은 문자열 "안에" 들어갈 수 없음) - 그
    # 결과 정식 법령명을 조사와 함께 그대로 언급했을 뿐인데도 파일이 단 하나도
    # 안 걸리는 사고로 이어졌다(실사용 중 발견: "건설산업기본법상"이 유일한 매칭
    # 후보였는데 조사 때문에 통째로 무효화됨). 조사를 뗀 형태도 함께 넣어준다
    # (원형은 그대로 두고 "추가"하는 것 - 파일명 매칭은 겹쳐도 사고가 안 나므로,
    # _extract_relevant_excerpt의 locate_keywords와 달리 원형을 없앨 필요는 없음).
    keywords |= set(_strip_korean_particle(w) for w in keywords)

    # 위 키워드 매칭은 "질의 단어가 파일명에 연속해서 그대로 들어있는지"만 보기 때문에,
    # 정식 법령명이 길어서 실무에서 줄임말(약칭)로 더 자주 불리는 법은 여전히 못 찾는다.
    # 예: "토지보상법"은 정식명 "공익사업을_위한_토지_등의_취득_및_보상에_관한_법률" 안에
    # "토지"와 "보상"이 붙어있지 않아 통짜 키워드로는 매칭되지 않고, 로컬 DB에 원문이
    # 있는데도 "원문 없음"으로 잘못 안내되는 사고로 이어짐(실사용 중 발견).
    # 같은 패턴의 법들에 대해 약칭 -> 정식명 키워드 별칭을 추가해준다.
    LAW_ABBREVIATIONS = {
        '토지보상법': '공익사업을위한토지등의취득및보상에관한법률',
        '국토계획법': '국토의계획및이용에관한법률',
        '지방계약법': '지방자치단체를당사자로하는계약에관한법률',
        '건진법': '건설기술진흥법',
        '건산법': '건설산업기본법',
        '시설물안전법': '시설물의안전및유지관리에관한특별법',
        '지하안전법': '지하안전관리에관한특별법',
        '재난안전법': '재난및안전관리기본법',
        '건설폐기물법': '건설폐기물의재활용촉진에관한법률',
        '중대재해처벌법': '중대재해처벌등에관한법률',
        '산안법': '산업안전보건법',
        '하도급법': '하도급거래공정화에관한법률',
        '저수지댐법': '저수지ㆍ댐의안전관리및재해예방에관한법률',
        '급경사지법': '급경사지재해예방에관한법률',
        '도시침수방지법': '도시하천유역침수피해방지대책법',
        '건설근로자법': '건설근로자의고용개선등에관한법률',
    }
    # 실제 질의에서는 "토지보상법에", "국토계획법상" 처럼 조사가 붙어 나오는 경우가
    # 대부분이라 완전 일치(kw == 약칭)로는 걸리지 않는다. 약칭이 키워드 안에
    # 부분 포함되는지로 확인한다.
    for kw in list(keywords):
        for abbr, full_name in LAW_ABBREVIATIONS.items():
            if abbr in kw:
                keywords.add(full_name)

    # 파일명 매칭용 keywords는 오탐 방지를 위해 3자 이상만 쓰지만, "인도"/"철거"처럼
    # 정작 조문 안에서는 2자 단어가 핵심인 경우가 많다. 파일 "안"에서 관련 부분을
    # 찾을 때는 원 질의(모호한 MCP 검색결과 산문은 제외)에서 2자 이상까지 넓게 뽑는다.
    raw_locate_words = set(w for w in re.split(r'[\s,./()·\[\]「」『』""\'\'“”‘’〈〉《》]+', query) if len(w) >= 2)
    # 조사가 붙은 원형("재난관리기금으로")은 쓰지 않고, 조사를 뗀 형태("재난관리기금")만
    # 쓴다. 원형이 실제로 원문에 등장하는 자리는 항상 그 조사 뗀 형태가 등장하는
    # 자리와 같거나 그 부분집합이라(원형 = 뗀형태+조사), 원형을 keyword로 같이
    # 넣어봤자 얻는 정보가 없고, 오히려 사고를 냈다: "재난관리기금을"(원형)이
    # "재난관리기금"보다 길다는 이유로 먼저 처리되면서, 하필 재난관리기금이 몰려
    # 있는(=진짜 관련된) 그 자리 한가운데를 미리 차지해버려 "재난관리기금" 자신이
    # 정작 그 자리를 못 쓰고 무관한 위치로 밀려나는 사고로 이어졌음(실사용 중 발견).
    locate_keywords = set(_strip_korean_particle(w) for w in (keywords | raw_locate_words))

    # 파일 하나가 통째로(최대 1.8MB짜리도 있음) 프롬프트를 잡아먹지 않도록 파일당/전체 상한을 둔다.
    # (moleg_context는 실시간 검색 결과 산문이라 법령명을 여러 개 언급하기 쉬워서,
    #  키워드 매칭 정확도를 올리자마자 거대 파일이 여러 개 한꺼번에 걸려 프롬프트가
    #  비정상적으로 커지고 응답이 몇 분씩 걸리는 사고로 실제 이어졌음.)
    MAX_PER_FILE = 8000
    MAX_TOTAL = 24000

    # "기본법"처럼 짧은 키워드는 여러 무관한 법(건설산업기본법, 지방자치단체 기금관리
    # 기본법 등)의 파일명에도 전부 걸린다. 예전에는 glob이 반환하는 순서(사실상 임의)대로
    # 처리하다가 MAX_TOTAL에 먼저 도달해버려서, 정작 가장 관련 있는 법(재난 및 안전관리
    # 기본법)이 예산을 다 못 받고 시작부분만 잘려 들어가는 사고로 이어졌다(실사용 중
    # 발견: "조례를 왜 못 읽어오지" 문의를 계기로 재난관리기금 조문이 통째로 빠진
    # 것을 확인). 그래서 매칭 강도를 점수로 매겨, 관련성 높은 파일부터 먼저 처리한다.
    combined_nospace = re.sub(r'\s+', '', combined_text)
    scored_files = []
    for md_file in glob.glob(os.path.join(laws_dir, '*.md')):
        law_name_key = os.path.basename(md_file).replace('.md', '').replace('_', '')
        matched = [kw for kw in keywords if kw in law_name_key]
        if not matched:
            continue
        score = sum(len(kw) for kw in matched)
        # 법령 정식명칭(띄어쓰기 포함)이 질의에 통째로 그대로 언급된 경우는 훨씬
        # 강한 신호이므로 가중치를 크게 준다.
        if law_name_key in combined_nospace:
            score += len(law_name_key) * 2
        scored_files.append((score, md_file))

    scored_files.sort(key=lambda x: x[0], reverse=True)

    for _score, md_file in scored_files:
        if len(local_data) >= MAX_TOTAL:
            break
        try:
            with open(md_file, "r", encoding="utf-8") as f:
                content = f.read()
            remaining = MAX_TOTAL - len(local_data)
            local_data += _extract_relevant_excerpt(content, locate_keywords, min(MAX_PER_FILE, remaining)) + "\n\n"
        except:
            pass
    return local_data


def _extract_relevant_excerpt(content, keywords, max_len):
    """content가 max_len보다 길면 앞부분만 자르지 않고, 키워드가 실제로 등장하는
    지점 주변을 발췌한다.

    (예전에는 그냥 content[:max_len]으로 앞부분만 잘랐는데, 토지보상법처럼
    조문이 많은(5만자 이상) 법은 정작 물어본 조항(예: 제43조 토지 인도)이
    파일 뒷부분에 있어서 통째로 잘려나가고, 로컬 DB에 원문이 있는데도
    "원문 없음"이라고 잘못 안내하는 사고로 이어졌음 - 실사용 중 발견.)
    """
    import re
    if len(content) <= max_len:
        return content

    head = content[:400]
    budget = max_len - len(head)
    covered = [(0, len(head))]

    def overlaps(s, e):
        return any(s < ce and e > cs for cs, ce in covered)

    picks = []  # (start, piece)

    # 0단계: 조문 "제목"(예: "제29조(건설공사의 하도급 제한)")부터 먼저 스캔한다.
    # 아래 1단계("흔한 단어는 건너뛰고 희귀한 키워드부터")는, 질의의 핵심 주제가
    # 하필 그 법의 가장 중심 주제와 같을 때(예: 하도급 규정이 잔뜩 있는 건설산업
    # 기본법에 "하도급"을 물어보는 경우) 무너진다 - "하도급"이 문서에 180번 넘게
    # 나온다는 이유로 통째로 걸러지고, 정작 "것으"/"서류"처럼 우연히 20번 이하로
    # 나온 의미 없는 단어들만 뽑혀서 진짜 필요한 조문(제29조)이 빠지는 사고로
    # 이어졌다(실사용 중 발견). 조문 제목은 그 조문 하나의 핵심을 압축해서
    # 보여주므로, 본문에서는 아무리 흔한 단어라도 "그 단어가 제목에 들어간 조문"
    # 자체는 문서 전체에서 몇 개 안 되어 훨씬 정확한 신호가 된다.
    #
    # 점수는 "매칭된 키워드 개수"가 아니라 "매칭된 키워드 길이의 합"으로 매긴다.
    # "재난"(2자)처럼 아주 흔한 단어 하나 걸린 제목과 "재난관리기금"(6자)처럼
    # 구체적인 단어가 걸린 제목이 개수로는 똑같이 "1점"이 되면, 문서 안에 "재난"
    # 정도만 우연히 걸리는 무관한 조문 제목이 수십 개라 그것들이 먼저 처리되며
    # 예산을 다 가져가고 정작 "재난관리기금"이 제목에 있는 진짜 조문(제74조)이
    # 밀려나는 사고로 이어졌다(실사용 중 발견). 길이 합으로 매기면 구체적인
    # 키워드가 걸린 제목이 확실히 더 높은 점수를 받는다.
    heading_scores = []  # (score, start, end)
    for m in re.finditer(r'제\d+조(?:의\d+)?\([^)\n]{2,80}\)', content):
        title = m.group(0)
        score = sum(len(kw) for kw in keywords if len(kw) >= 2 and kw in title)
        if score > 0:
            heading_scores.append((score, m.start(), m.end()))
    heading_scores.sort(key=lambda x: x[0], reverse=True)

    for _score, start, end in heading_scores:
        if budget <= 0:
            break
        win_start = max(0, start - 50)
        win_end = min(len(content), end + 1400)  # 제목 뒤로 조문 본문까지 담을 여유
        if overlaps(win_start, win_end):
            continue
        piece = content[win_start:win_end][:budget]
        picks.append((win_start, piece))
        covered.append((win_start, win_start + len(piece)))
        budget -= len(piece)

    # 1단계: 위 제목 매칭으로 못 찾은(=조문 제목엔 없고 본문에만 나오는) 나머지는
    # 기존 방식대로, 키워드별로 문서 안에서 몇 번이나 등장하는지 세어 발췌한다.
    # "공익사업"/"보상금"처럼 법 전체에 수십 번 나오는 흔한 단어는 조문 위치를
    # 특정하는 데 도움이 안 되고, 오히려 그 흔한 단어들이 문서 앞부분에 몰려있어서
    # 예산을 다 잡아먹고 정작 필요한 뒷부분 조항(드물게/한 번만 나오는 단어 근처)을
    # 놓치는 사고로 이어졌다(실사용 중 발견: "인도"는 8번뿐이라 걸러졌어야 했는데
    # 3글자 미만이라 애초에 키워드에서 빠졌던 문제와 겹쳐서 발생). 그래서 흔한
    # 단어는 아예 건너뛰고, 희귀한(구체적인) 키워드부터 우선 발췌한다.
    counts = {}
    for kw in keywords:
        if len(kw) < 2:
            continue
        c = content.count(kw)
        if 0 < c <= 20:
            counts[kw] = c
    if not counts and not picks:
        return content[:max_len]

    # 키워드 하나당 "가장 먼저 등장하는 위치"만 대표로 뽑던 예전 방식은, 그 키워드가
    # 정작 우리가 찾는 조문(예: 제74조 "재난관리기금의 용도")보다 훨씬 앞쪽의 전혀
    # 무관한 조문(예: 제70조 "특별재난지역 선포시 예비비 집행")에서 딱 한 번 먼저
    # 등장해버리면, 정작 그 키워드가 몰려있는(=진짜 관련 있는) 뒷부분 조문 덩어리를
    # 통째로 놓치는 사고로 이어졌다(실사용 중 발견: "재난관리기금"이 문서 앞쪽에
    # 1번, 제74~75조 부근에 8번 몰려있었는데 앞쪽 1번만 뽑혀서 정작 필요한 "용도"
    # 조문이 통째로 빠짐 -> AI가 그 조문 내용을 지어내는 사고로 이어짐). 그래서
    # 같은 키워드의 여러 등장 위치를 "인접한(1200자 이내) 것끼리" 클러스터로
    # 묶고, 가장 원소가 많은(=가장 밀집된) 클러스터를 고른 뒤, 그 클러스터의 "첫
    # 위치"부터 창을 연다(첫 위치 기준으로 열어야 조문 제목처럼 클러스터 맨 앞에
    # 있는 내용을 놓치지 않는다). 예: "재난관리기금"이 문서 앞쪽에 1번(무관한
    # 조문), 제74~75조 부근에 8번 몰려있었다면 -> 8개짜리 클러스터를 고르고 그
    # 클러스터의 시작 위치(제74조 제목 직후)부터 창을 열어 조문 전체를 담는다.
    #
    # 처리 순서도 "등장 횟수가 적은 것부터"만으로는 부족하다는 게 실사용 중 추가로
    # 드러났다: "근거"/"가능"/"여부"처럼 사용자의 일반 서술어투에서 나온 2~3자
    # 짧은 단어가, 하필 법 원문에는 어쩌다 1~5번밖에 안 나와서 "희귀한 키워드"로
    # 착각되어 "재난관리기금"(6자, 9번)보다 먼저 처리되고 예산을 다 가져가 버렸다.
    # 짧은 일반 서술어는 특정 조문을 가리키는 신호로서 가치가 낮고, 오히려 길고
    # 구체적인(=복합명사인) 키워드일수록 특정 조문과 직결될 가능성이 높다. 그래서
    # "등장 횟수"보다 "키워드 길이"를 1순위 정렬 기준으로 삼는다.
    for kw, _cnt in sorted(counts.items(), key=lambda x: (-len(x[0]), x[1])):  # 길고 구체적인 키워드부터
        if budget <= 0:
            break
        positions = sorted(m.start() for m in re.finditer(re.escape(kw), content))

        clusters = [[positions[0]]]
        for p in positions[1:]:
            if p - clusters[-1][-1] <= 1200:
                clusters[-1].append(p)
            else:
                clusters.append([p])
        # 밀집도(원소 수) 높은 클러스터부터 시도하다가, 이미 다른 키워드가 차지한
        # 구간과 겹치지 않는 첫 후보를 채택한다.
        for cluster in sorted(clusters, key=len, reverse=True):
            start = max(0, cluster[0] - 150)
            end = min(len(content), cluster[-1] + 800)
            if overlaps(start, end):
                continue
            piece = content[start:end][:budget]
            picks.append((start, piece))
            covered.append((start, start + len(piece)))
            budget -= len(piece)
            break  # 키워드 하나당 대표 클러스터 1곳만

    picks.sort(key=lambda x: x[0])  # 읽기 자연스럽도록 원문 등장 순서로 재정렬
    return head + "\n...(중략)...\n" + "\n...(중략)...\n".join(p for _, p in picks)


_LAW_TEXT_FOR_VERIFY_CACHE = {}


def _verify_citation(item):
    """AI 법규 검토(law_review)가 인용한 법령 조항(law_name + article)이 로컬 법령
    원문(data/laws/*.md)에 실제로 존재하는지 대조한다.

    law_review는 구글 검색 그라운딩에 의존하는데, 보고서 하나에 조항 인용이
    10~20개씩 나오다 보니 AI가 매 항목을 실제로 검색해 검증하지 않고 자체 지식
    (사전학습 기억)만으로 채우는 경우가 있다. 그 결과 아래 두 가지 사고가
    실사용 중 발견됨:
      1) 존재하지 않거나 이미 폐지된 조항을 현행처럼 인용
         (예: "국토의 계획 및 이용에 관한 법률 제71조" - 실제로는 2006년에 삭제됨)
      2) 조항 번호 자체는 실존하지만 완전히 다른 내용의 조항을 잘못 인용
         (예: "건설산업기본법 제35조"를 "건설기술인 배치"에 인용했는데, 실제 제35조는
         "하도급대금의 직접 지급"이라 전혀 무관함)

    1)번은 기계적으로 확실히 걸러낼 수 있어 "확인필요"로 명확히 표시한다.
    2)번은 AI 재판단(의미 비교) 없이는 "틀렸다"고 자동 단정하기 어렵고, 섣불리
    단정하면 실제로는 맞는 인용까지 "확인필요"로 잘못 표시하는 역효과가 크다.
    대신 로컬 원문에서 그 조항의 실제 제목을 찾아 인용 옆에 그대로 보여줘서,
    "건설산업기본법 제35조(하도급대금의 직접 지급)"처럼 실제 제목과 이 항목의
    설명이 안 맞으면 사람이 한눈에 알아챌 수 있게 한다.
    (로컬에 원문이 없는 법은 대조 자체가 불가능해 그대로 둔다.)
    """
    import re
    law_name = re.sub(r'[·‧･・]', 'ㆍ', (item.get('law_name') or '').strip())      # 파일 이름의 가운뎃점은 ㆍ 하나로 맞춰 둔다
    article_field = (item.get('article') or '').strip()
    if not law_name or not article_field:
        return

    if law_name in _LAW_TEXT_FOR_VERIFY_CACHE:
        text = _LAW_TEXT_FOR_VERIFY_CACHE[law_name]
    else:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'laws', law_name.replace(' ', '_') + '.md')
        try:
            with open(path, 'r', encoding='utf-8') as f:
                text = f.read()
        except (FileNotFoundError, OSError):
            text = None
        _LAW_TEXT_FOR_VERIFY_CACHE[law_name] = text

    if text is None:
        return  # 로컬 DB에 없는 법 - 검증 불가

    tokens = re.findall(r'제\d+조(?:의\d+)?', article_field)
    if not tokens:
        return

    reason_key = 'reason' if 'reason' in item else 'desc'
    titles = []
    for article_no in tokens:
        if re.search(r'^' + re.escape(article_no) + r'\s*삭제', text, re.MULTILINE):
            item['article'] = f"{article_field} (확인필요)"
            item[reason_key] = (
                f"⚠️ [자동 검증] {article_no}는 이미 삭제된 조항으로 확인되어 인용 근거가 부정확할 수 있습니다. 법제처 원문을 직접 확인하십시오. "
                + (item.get(reason_key) or '')
            )
            return
        m = re.search(r'^' + re.escape(article_no) + r'\(([^)]*)\)', text, re.MULTILINE)
        if not m:
            item['article'] = f"{article_field} (확인필요)"
            item[reason_key] = (
                f"⚠️ [자동 검증] {article_no}가 로컬 법령 원문에서 확인되지 않았습니다. 법제처 원문을 직접 확인하십시오. "
                + (item.get(reason_key) or '')
            )
            return
        titles.append((article_no, m.group(1)))

    # 전부 실존하는 조항 - 실제 제목을 옆에 붙여서 사람이 주제 일치 여부를 스스로 판단할 수 있게 함
    if len(titles) == 1:
        item['article'] = f"{article_field}({titles[0][1]})"
    else:
        item['article'] = article_field + " (" + ", ".join(f"{no}: {t}" for no, t in titles) + ")"


@app.route('/api/verify_parcel', methods=['POST'])
def verify_parcel():
    data = request.json
    
    full_address = data.get('address')
    pnu = ""
    san = "1"
    
    import re
    
    if full_address and VWORLD_KEY:
        try:
            params = {
                "service": "search", "request": "search", "version": "2.0",
                "size": "10", "page": "1", "query": full_address,
                "type": "address", "category": "parcel", "format": "json",
                "errorformat": "json", "key": VWORLD_KEY.strip(), "domain": _vworld_domain()
            }
            res_search = requests.get("https://api.vworld.kr/req/search", params=params, timeout=5).json()
            items = res_search.get('response', {}).get('result', {}).get('items', [])
            
            if not items:
                return jsonify({"success": False, "message": f"검색 API 결과 없음: {res_search}"}), 400
                
            # 정확한 주소 매칭 (읍/면/리/지번 검증)
            input_parts = re.split(r'\s+', full_address.strip())
            for item in items:
                api_addr = item.get('address', {}).get('parcel', '')
                if not api_addr:
                    continue
                # 마지막 부분(지번)이 일치해야 함
                if input_parts[-1] != api_addr.split()[-1]:
                    continue
                
                # 다른 부분들도 모두 포함되는지 확인 (경북/경상북도 등 예외 처리)
                is_match = True
                for p in input_parts[:-1]:
                    if p not in api_addr:
                        if p == '경북' and '경상북도' in api_addr: continue
                        if p == '경남' and '경상남도' in api_addr: continue
                        if p == '전북' and '전라북도' in api_addr: continue
                        if p == '전남' and '전라남도' in api_addr: continue
                        if p == '충북' and '충청북도' in api_addr: continue
                        if p == '충남' and '충청남도' in api_addr: continue
                        is_match = False
                        break
                
                if is_match:
                    pnu = item.get('id', '')
                    break
            
            if not pnu:
                return jsonify({"success": False, "message": f"주소 불일치 (입력: {full_address}, 첫결과: {items[0].get('address', {}).get('parcel', '')})"}), 400
                
        except Exception as e:
            print(f"VWorld 주소 검색 오류: {e}")
            return jsonify({"success": False, "message": f"서버 내부 오류: {str(e)}"}), 500
            
        if not pnu:
            return jsonify({"success": False, "message": "주소에서 고유번호(PNU)를 찾을 수 없습니다."}), 400
    else:
        bcode = data.get('bcode')
        san = data.get('san')
        bonbeon = data.get('bonbeon')
        bubeon = data.get('bubeon')
        
        if not bcode or not bonbeon:
            return jsonify({"success": False, "message": "bcode와 bonbeon은 필수입니다."}), 400
        pnu = f"{bcode}{san}{bonbeon.zfill(4)}{bubeon.zfill(4)}"

    try:
        user_area = float(data.get('area', 0))
    except (ValueError, TypeError):
        user_area = 0.0
    
    actual_area = str(user_area) if user_area > 0 else ""
    jimok = "대" if san == '1' else "임"
    zoning_list = []
    
    # 1. VWorld API 실제 연동
    if not VWORLD_KEY:
        return jsonify({"success": False, "message": "서버에 VWorld API Key가 설정되지 않았습니다."}), 500

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7"
    }

    # (1) 토지특성정보 조회
    try:
        url_char = f"http://api.vworld.kr/ned/data/getLandCharacteristics?key={VWORLD_KEY.strip()}&domain={_vworld_domain()}&pnu={pnu}&format=json&numOfRows=50&pageNo=1"
        res_char = requests.get(url_char, timeout=10).json()
        if 'landCharacteristicss' in res_char and 'field' in res_char['landCharacteristicss']:
            fields = res_char['landCharacteristicss']['field']
            if fields:
                latest = sorted(fields, key=lambda x: x.get('stdrYear', '0'))[-1]
                jimok = latest.get('lndcgrCodeNm', jimok)
                real_area = latest.get('lndpclAr', '')
                if real_area and user_area <= 0:
                    actual_area = str(real_area)
    except Exception as e:
        print(f"VWorld 토지특성정보 통신 오류: {e}")

    # (2) 토지이용계획(지역지구) 실데이터 조회
    try:
        url_zoning = f"http://api.vworld.kr/ned/data/getLandUseAttr?key={VWORLD_KEY.strip()}&domain={_vworld_domain()}&pnu={pnu}&format=json&numOfRows=50&pageNo=1"
        res_zoning = requests.get(url_zoning, timeout=10).json()
            
        if 'landUses' in res_zoning:
            if 'field' in res_zoning['landUses']:
                fields = res_zoning['landUses']['field']
                for f in fields:
                    z_name = f.get('prposAreaDstrcCodeNm')
                    if z_name and z_name not in zoning_list:
                        zoning_list.append(z_name)
            else:
                err_msg = res_zoning['landUses'].get('resultMsg', '알 수 없는 VWorld 오류')
                zoning_list.append(f"API 에러: {err_msg}")
    except Exception as e:
        zoning_list.append(f"통신 에러: {str(e)}")
        print(f"VWorld 토지이용계획 통신 오류: {e}")
            
    # 2. 결과 조합 (API가 실패했거나 결과가 없을 경우 대비 Fallback)
    if not zoning_list:
        zoning_list.append("지역지구 데이터 없음")
            
    return jsonify({
        "success": True,
        "pnu": pnu,
        "actualArea": actual_area,
        "jimok": jimok,
        "zoning": zoning_list
    })

def parse_law_review_json(text):
    """AI 응답에서 JSON 객체를 꺼낸다. 코드 블록 표시나 앞뒤 설명 글이 있어도 첫 '{'부터 마지막 '}'까지를 해석하고, 실패하면 None."""
    t = (text or '').strip()
    for fence in ('```json', '```'):
        if t.startswith(fence):
            t = t[len(fence):]
    if t.endswith('```'):
        t = t[:-3]
    for cand in (t.strip(), t[t.find('{'):t.rfind('}') + 1] if '{' in t and '}' in t else ''):
        if not cand:
            continue
        try:
            obj = json.loads(cand)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


AI_SECTION_NOTICE = ("> ⚠️ **이 아래는 AI가 쓴 의견입니다.** 위쪽 \"프로그램\" 제목이 붙은 결과만 프로그램이 계산·대조한 값입니다. "
                     "아래 표·문장의 수량 중 위 결과에 없는 것(예: \"도면 수량\", \"일치\" 판정)은 AI가 첨부 파일을 읽고 적은 것이라 프로그램이 확인하지 않았습니다. 원본 도면·엑셀로 확인하세요.")


def _dr_stage(job_id, text):
    """진행 중인 설계도서 검토 작업의 현재 단계를 화면에 알린다(작업 저장소가 실패해도 검토는 계속한다)."""
    try:
        JOBS[job_id] = {"status": "processing", "stage": text}
    except Exception as e:
        print("설계도서 검토 단계 기록 실패:", type(e).__name__, e)


def _lr_stage(job_id, text):
    """진행 중인 법규 검토 작업의 현재 단계를 화면에 알린다(작업 저장소가 실패해도 분석은 계속한다)."""
    try:
        JOBS[job_id] = {"status": "processing", "stage": text}
    except Exception as e:
        print("단계 기록 실패:", type(e).__name__, e)


LR_ZONING_ERROR_HINTS = ('API 에러', '통신 에러', 'API 도메인 인증 오류', 'VWorld API', '지역지구 데이터 없음')
LR_FARM_JIMOK = ('전', '답', '과수원')
LR_FARM_ZONES = ('농업진흥구역', '농업보호구역', '절대농지')
LR_MOUNTAIN_ZONES = ('보전산지', '준보전산지', '공익용산지', '임업용산지')


def run_analysis(job_id, data):
    try:
        # 모델은 gemini_client에 고정된 이름을 쓴다(예전에는 list_models() 결과를 정렬해 골랐고, 그 호출이 구버전 SDK에서
        # 응답 필드 파싱 오류로 죽는 일이 있었다).
        flash_model_name = gemini_client.fast_model()
        pro_model_name = gemini_client.main_model()
        
        project_name = data.get('projectName', '이름 없음')
        project_type = data.get('projectType', '복합공사')
        budget = data.get('budget', 0)
        budget_nat = data.get('budgetNational', 0)
        budget_prov = data.get('budgetProvincial', 0)
        budget_mun = data.get('budgetMunicipal', 0)
        total_area = data.get('totalArea', 0)
        public_water_area = data.get('publicWaterArea', 0)
        description = data.get('description', '설명 없음')
        parcels = data.get('parcels', [])

        if not parcels and public_water_area <= 0:
            raise Exception("검증된 편입 필지 또는 공유수면 면적이 없습니다.")

        _lr_stage(job_id, "입력한 사업·필지 정리 중")
        parcel_str_list = []
        all_zonings = set()
        lr_warnings = []                                    # 결과 보고서 상단에 보여 줄 입력 단계 경고
        for p in parcels:
            clean = []
            for z in (p.get('zoning') or '').split(', '):
                z = z.strip()
                if not z:
                    continue
                if any(h in z for h in LR_ZONING_ERROR_HINTS):
                    lr_warnings.append(f"필지 {p.get('address')}: 지역지구를 조회하지 못해('{z[:40]}') 지역지구 없이 분석했습니다. 해당 필지를 다시 검증해 보세요.")
                    continue
                clean.append(z)
                all_zonings.add(z)
            p['zoning'] = ', '.join(clean) if clean else '지역지구 정보 없음'
            parcel_str_list.append(f"- {p['address']} (면적: {p['area']}㎡) | 지역지구: {p['zoning']}")
                
        parcel_str = "\n".join(parcel_str_list)
        if not parcel_str:
            parcel_str = "지번이 부여된 육상 필지 편입 없음"
            
        zoning_context = ", ".join(list(all_zonings))
        
        public_water_instruction = ""
        if public_water_area > 0:
            public_water_instruction = f"""
        [특수 조건: 해상 및 공유수면 공사]
        본 사업 구역에는 지번이 존재하지 않는 바다/하천 등 **공유수면 면적 {public_water_area}㎡**가 포함되어 있습니다.
        따라서 토지이음 규제 내역에 나타나지 않더라도, 해상 공사 및 공유수면 점용과 관련된 다음 법률 및 절차를 반드시 최우선으로 검토하고 각 단계(Phase)에 포함하십시오:
        - 「공유수면 관리 및 매립에 관한 법률」 (점용·사용 허가, 실시계획 승인)
        - 「해양환경관리법」 (해역이용협의 등)
        - 「해양조사와 해양정보 활용에 관한 법률」 등 해상 인허가 관련 필수 법령
"""
        # 모든 DB 변수 추출
        all_rule_vars = get_all_variables()
        vars_instruction = ", ".join(all_rule_vars)
        
        _lr_stage(job_id, "사업 조건 추출 중(AI)")
        # --- 에이전트 1: 파라미터 추출기 (Extractor Agent) ---
        extractor_prompt = f"""
        당신은 건설공사 내역 분석 에이전트입니다.
        아래 [사업 개요] 및 [편입필지 지역지구] 정보를 바탕으로 JSON 데이터를 추출하세요.
        응답은 순수 JSON 형식만 반환하세요 (마크다운 백틱 제외).
        
        [사업 개요] 사업명: {project_name}, 공종: {project_type}, 총 사업비: {budget}억, 면적: {total_area}㎡, 주요 내용: {description}
        [지역지구] {zoning_context}
        
        당신은 다음 변수 목록 중에서 사업 개요에 명확히 해당되는(True 또는 숫자값이 존재하는) 변수들만 골라내어 JSON 키-값 쌍으로 만들어야 합니다:
        [변수 목록]: {vars_instruction}
        
        (주의: 정보가 부족하거나 해당되지 않는 변수는 아예 JSON 키를 생성하지 마세요. 불확실한 경우에도 제외하세요. "budget", "total_area", "floors", "excavation_depth"와 같은 숫자 변수는 숫자로 추출하세요. "has_", "is_" 로 시작하는 것은 true/false로 출력하세요.)
        """
        extractor_resp = gemini_client.generate(extractor_prompt, model=flash_model_name, label="변수 추출")
        ext_text = extractor_resp.text.strip().replace('```json', '').replace('```', '').strip()
        
        try:
            extracted_params = json.loads(ext_text)
        except:
            extracted_params = {}
            
        # 파라미터 합성
        kb_params = extracted_params.copy()
        kb_params.update({
            'budget': budget,
            'budget_nat': budget_nat,
            'total_area': total_area,
            'is_public': True
        })
        
        # 예전에는 '전'·'답'이 지역지구 글자에 들어 있는지만 봐서 "준보전산지"·"전용" 같은 말에도 농지로 판단했다. 지목(전·답·과수원/임야)과 정확한 지역지구 이름으로 판단한다.
        if any((p.get('jimok') or '').strip() == '임야' for p in parcels) or any(t in zoning_context for t in LR_MOUNTAIN_ZONES):
            kb_params['has_mountain'] = True
        if any((p.get('jimok') or '').strip() in LR_FARM_JIMOK for p in parcels) or any(t in zoning_context for t in LR_FARM_ZONES):
            kb_params['has_farmland'] = True
        kb_params['has_parcels'] = len(parcels) > 0
        # 사업비·면적·필지 주소·도로굴착 여부처럼 입력에서 확정되는 값은 AI 추출값 위에 덮어쓴다(같은 뜻의 변수를 규칙마다 다른 이름으로 쓰므로).
        import lr_flags
        kb_params.update(lr_flags.derive_flags(project_name, project_type, budget, total_area, description, parcels))

        # --- Rule Engine (Knowledge Base 결정론적 매칭) ---
        matched_laws = evaluate_knowledge_base(kb_params)
        scale_permits_str = ""
        if matched_laws:
            law_lines = [f"        - {law['name']} (Phase: {law['phase']}) : {law['desc']} (근거: {law['law_link']})" for law in matched_laws]
            scale_permits_str = "\n".join(law_lines)
            scale_permits_str = f"\n        **[지식 기반(Knowledge Base) 강제 적용 목록]**\n        서버의 룰 엔진이 매칭한 절대 누락되어서는 안 될 필수 목록입니다. 이 항목들은 반드시 최종 보고서 JSON의 적절한 phase 배열에 포함시키세요:\n{scale_permits_str}\n"

        _lr_stage(job_id, "법제처에서 관련 법령 원문 조회 중")
        # 국토계획법 등 기본 정보 패치 -> MCP 에이전트 자율 검색으로 업그레이드
        from mcp_agent_sync import get_mcp_context_sync
        mcp_query = f"'{project_type}' 사업에 적용되는 '{zoning_context}' 관련 법령과 필수 인허가 절차를 최대한 상세히 찾아줘."
        if public_water_area > 0:
            mcp_query += " 해상 및 공유수면 공사가 포함되어 있으니 이와 관련된 해양 인허가 법령을 반드시 찾아줘."
            
        mcp_rag_context = get_mcp_context_sync(mcp_query)
        law_context = f"[법제처 API 기반 MCP 에이전트 실시간 검색 결과]\n{mcp_rag_context}"

        prompt = f"""
        당신은 대한민국 시설직 공무원을 돕는 최고 수준의 법규 검토 AI 전문가입니다.
        
        🚨 [절대 누락 금지: 무결점 감사 대비 모드] 🚨
        사용자는 공무원이며, 단 하나의 법적 절차, 인허가, 현장 감독 사항이라도 누락될 경우 심각한 징계나 감사 지적을 받게 됩니다.
        따라서 사업 규모나 내용에 비추어 볼 때 단 1%의 가능성이라도 있는 법정 의무사항이나 인허가는 **절대로 생략하지 말고 모두 빠짐없이 도출**하십시오. 당신은 공무원의 완벽한 업무 처리를 보장하는 최후의 안전망입니다.
        
        아래 [사업 개요]와 토지대장에서 실시간으로 조회한 [편입필지 지역지구] 정보를 바탕으로 분석하세요.

        [사업 개요]
        - 사업명: {project_name}
        - 주요 사업 분류 (공종): {project_type}
        - 총 사업비: {budget}억 원
        - 검증된 총 사업 면적: {total_area}㎡
        - 주요 사업 내용: {description}
        
        [편입 필지 및 지역지구 현황] (매우 중요)
        {parcel_str}
        {public_water_instruction}
        
        ※ 핵심 검토 요건: 이 사업은 [{zoning_context}] 구역을 포함하고 있습니다. 이 용도지역에 따른 행위 제한 및 필수 인허가를 반드시 찾아내어 적으세요.
        {scale_permits_str}
        [법제처 제공 현행법 컨텍스트]
        {law_context}

        **[법령 조항 번호 명시 (매우 중요)]**
        1. 당신이 도출한 필수 법적 절차에 대해, **정확한 조항 번호(예: 제8조, 제10조 제1항 등)를 반드시 기재**하십시오.
        2. 제공된 텍스트(컨텍스트)에 있는 [법제처 API 기반 MCP 에이전트 실시간 검색 결과]의 법률 원문을 최우선으로 적극 참고하십시오. 만약 조문이 충분하지 않다면, **구글 검색 도구(Google Search Retrieval)를 함께 활용**하여 최신 현행 법령을 찾아내십시오.
        3. 🚨 **[현행법령 확인 의무]**: 검색 시 반드시 연혁법령이나 폐지된 법률이 아닌 **"현행법령(현재 시행 중인 법률)"**인지 확인해야 합니다. 만약 옛날 블로그 글이나 구법(폐지된 법)의 조항이라면 절대 사용하지 말고, 현행 법제처 기준으로 재확인하십시오.
        4. 조항 번호를 기재할 때는 절대 "컨텍스트에 없어서~"와 같은 변명이나 사과문, 해명글을 적지 마십시오. 전문적인 보고서 문체만을 유지하세요.

        **[전문가 수준의 심층 연관 분석 프레임워크 (Deep Reasoning Framework)]**
        당신은 단순 정보 검색기가 아니라 최상급 건설 행정 전문가입니다. 아래 3단계 사고 프레임워크를 반드시 거쳐 결과를 도출하십시오.
        
        [1단계: 사업 본질 분해 (Project Deconstruction)]
        제시된 사업 개요(예산, 면적, 공사내용)를 분석하여 해당 사업이 어떤 특성(예: 하천 공사, 산지 전용, 시특법상 1·2·3종 시설물 등)을 갖는지 스스로 규정하십시오.
        
        [2단계: 법적 트리거 탐색 (Legal Trigger Search)]
        분해된 사업 특성을 바탕으로, 당신의 내부 지식(Pre-trained Knowledge)을 총동원하여 '이 조건일 때 발동하는(Trigger) 법적 의무'가 무엇인지 샅샅이 탐색하십시오. 
        특히 「건설기술 진흥법」, 「산업안전보건법」, 「환경영향평가법」 등 대한민국 건설공사 핵심 법령에 따른 안전/환경/품질 관리 의무를 절대 누락하지 마십시오.
        
        [3단계: 생애주기별 역산 (Lifecycle Reverse-Engineering)]
        시공 단계의 의무만 찾지 마십시오. 도출된 의무를 이행하기 위해 기획이나 설계 단계에서 미리 준비해야 하는 행정 절차(예: 설계단계 건설사업관리, 타당성조사, 각종 영향평가, 심의 등)를 역산하여 도출하고 적절한 phase에 배치하십시오.

        **[추가 지시사항: 공종에 따른 엄격한 필터링 및 추측 금지]**
        이 사업은 '{project_type}'입니다.
        - [절대 금지 사항] '토목공사이더라도 건축물이 포함될 경우를 대비하여'와 같은 추측성 판단을 절대 하지 마십시오.
        - 입력된 공종이 '토목공사'라면 사업 현장에 100% 토목 시설물만 존재한다고 확정 지으십시오. 건축법, 건축서비스산업진흥법 등 건축 관련 법령은 단 1%도 도출해서는 안 됩니다.
        - 조경공사 역시 건축 관련 규제는 철저히 배제하고 산지/공원 위주로 도출하십시오.
        - 복합공사라면 모든 가능성을 열어두고 종합적으로 검토하세요.

        [요청 사항]
        보고서에 쓸 수 있도록 전문적인 용어로 답변하되, 응답은 반드시 아래 JSON 형식(마크다운 백틱 없이 순수 JSON만)으로 반환하세요.
        URL 링크 엉킴을 방지하기 위해, 관련 법령은 절대로 HTML 태그를 쓰지 말고 "law_name"(정확한 법령명 띄어쓰기 준수)과 "article"(조항 번호)로 정확히 분리하여 작성해 주세요.
        - 타당성 조사, 기본계획, 투자심사 등 구상/기획 단계에 해당하는 항목은 'planning' 배열에 작성하세요.
        - 건축허가, 도로점용허가 등 인허가 항목은 'permits' 배열에 별도로 분리하여 작성하세요.
        - 대금 지급(선금, 기성금, 준공금 등)과 관련된 절차가 여러 단계에 걸쳐 중복될 경우, 하나로 통합하여 '공사 대금 청구 및 지급' 등의 단일 항목으로 병합하세요.
        {{
            "permits": [
                {{
                    "name": "건축허가",
                    "law_name": "건축법",
                    "article": "제11조",
                    "reason": "해당 사업은 계획관리지역 내 새로운 건축물을 축조하는 사업이므로 건축허가가 필요함."
                }}
            ],
            "phases": {{
                "planning": [
                    {{"task": "타당성 조사 및 투자심사", "law_name": "지방재정법", "article": "제37조", "desc": "신규 투자사업에 대한 예산 편성 전 타당성 조사 및 투자심사 의뢰"}}
                ],
                "design": [
                    {{"task": "설계안전성검토 의뢰", "law_name": "건설기술 진흥법", "article": "제62조", "desc": "가설구조물 및 굴착 공사에 따른 설계안전성 사전 검토 (대상 여부 확인 필요)"}}
                ],
                "construction": [
                    {{"task": "안전관리계획서 제출", "law_name": "건설기술 진흥법", "article": "제62조", "desc": "착공 전 인허가 기관에 안전관리계획서 제출 및 승인"}}
                ],
                "completion": [
                    {{"task": "준공검사 신청", "law_name": "건설기술 진흥법", "article": "제39조", "desc": "공사 완료 후 발주청에 준공검사원 제출"}}
                ],
                "maintenance": [
                    {{"task": "하자보수 점검", "law_name": "건설산업기본법", "article": "제28조", "desc": "하자담보책임기간 내 정기 점검 실시"}}
                ]
            }}
        }}
        """
        
        # 운영에서 두 번 중 한 번 "AI가 반환한 데이터를 파싱할 수 없습니다"로 끝난 적이 있다. JSON 앞뒤의 설명 글을 걷어 내고, 그래도 안 되면 한 번 더 생성한다.
        result = None
        for attempt in (1, 2):
            _lr_stage(job_id, "인허가·의무 항목 분석 중(AI, 가장 오래 걸리는 단계)" if attempt == 1 else "AI 응답 형식을 바로잡아 다시 분석 중")
            try:
                response = generate_with_search_grounding(prompt, pro_model_name)
            except Exception as e:
                print(f"Search grounding failed, falling back to standard: {e}")
                response = gemini_client.generate(prompt, model=pro_model_name, label="법령 검토(검색 없이)")
            result = parse_law_review_json(response.text)
            if result is not None:
                break
            print(f"[법규 검토] AI 응답을 JSON으로 해석하지 못했습니다(시도 {attempt}/2). 앞부분: {(response.text or '')[:120]!r}")
        if result is None:
            raise json.JSONDecodeError("AI 응답을 JSON으로 해석하지 못했습니다", "", 0)

        _lr_stage(job_id, "법령 링크 연결 중")
        # 100% Guaranteed Link Injection
        base_dir = os.path.dirname(os.path.abspath(__file__))
        law_urls_path = os.path.join(base_dir, 'data', 'law_urls.json')
        law_urls_dict = {}
        if os.path.exists(law_urls_path):
            with open(law_urls_path, 'r', encoding='utf-8') as f:
                law_urls_dict = json.load(f)
                
        import urllib.parse
        import requests
        import xml.etree.ElementTree as ET
        import concurrent.futures

        def resolve_url(item):
            if 'law_name' not in item or not item['law_name']:
                return
            law_name = item['law_name'].strip()
            
            if law_name in law_urls_dict:
                item['law_url'] = law_urls_dict[law_name]
                return
                
            try:
                res_law = requests.get(f"https://www.law.go.kr/DRF/lawSearch.do?OC={LAW_KEY}&target=law&type=XML&query={urllib.parse.quote(law_name)}", timeout=3)
                root_law = ET.fromstring(res_law.text)
                if int(root_law.findtext('totalCnt', '0')) > 0:
                    item['law_url'] = f"https://www.law.go.kr/법령/{urllib.parse.quote(law_name)}"
                    return
            except: pass
            
            try:
                res_adm = requests.get(f"https://www.law.go.kr/DRF/lawSearch.do?OC={LAW_KEY}&target=admrul&type=XML&query={urllib.parse.quote(law_name)}", timeout=3)
                root_adm = ET.fromstring(res_adm.text)
                if int(root_adm.findtext('totalCnt', '0')) > 0:
                    item['law_url'] = f"https://www.law.go.kr/행정규칙/{urllib.parse.quote(law_name)}"
                    return
            except: pass
            
            is_admrul = law_name.endswith('지침') or law_name.endswith('기준') or law_name.endswith('고시') or law_name.endswith('규정')
            base = 'https://www.law.go.kr/LSW/admRulSc.do?query=' if is_admrul else 'https://www.law.go.kr/LSW/lsSc.do?query='
            item['law_url'] = base + urllib.parse.quote(law_name)
            
        items_to_resolve = []
        if 'permits' in result:
            items_to_resolve.extend(result['permits'])
        if 'phases' in result:
            for phase_items in result['phases'].values():
                items_to_resolve.extend(phase_items)
                
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            executor.map(resolve_url, items_to_resolve)

        # AI가 구글 검색 그라운딩 없이 자체 지식만으로 답한 항목에서, 존재하지 않거나
        # 이미 폐지된 조항을 현행처럼 인용하는 사고가 실사용 중 발견됨(예: 국토계획법
        # 제71조 - 2006년 삭제 - 를 현행 조항처럼 인용). 로컬에 원문이 있는 법(62개)에
        # 한해서만이라도 조항 실존 여부를 기계적으로 대조해 걸러낸다.
        for item in items_to_resolve:
            _verify_citation(item)

        # AI 결과 점검: 공종 불일치 제외, 룰 엔진 필수 항목 보완, 조문 존재·내용 대조(law_review_verify.py). 실패해도 원래 결과는 유지한다.
        _lr_stage(job_id, "법령 원문과 항목별 대조 중(마무리)")
        try:
            import law_review_verify
            law_review_verify.postprocess(result, project_type, matched_laws, warnings=lr_warnings)
        except Exception as ve:
            print("법규 검토 후처리 오류:", type(ve).__name__, ve)

        JOBS[job_id] = {"status": "completed", "result": result}
        
    except json.JSONDecodeError as e:
        JOBS[job_id] = {"status": "error", "message": "AI가 반환한 데이터를 파싱할 수 없습니다."}
    except Exception as e:
        JOBS[job_id] = {"status": "error", "message": str(e)}

@app.route('/api/analyze/start', methods=['POST'])
def analyze_start():
    if not GEMINI_KEY:
        return jsonify({"error": "Google Gemini API 키가 설정되지 않았거나 만료되었습니다. 클라우드타입(Cloudtype) 설정 -> 환경변수에서 'GEMINI_API_KEY'를 추가한 후 재배포해주세요."}), 400

    data = request.json
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"status": "processing"}
    
    thread = threading.Thread(target=run_analysis, args=(job_id, data))
    thread.start()
    
    return jsonify({"success": True, "job_id": job_id})

@app.route('/api/analyze/status/<job_id>', methods=['GET'])
def analyze_status(job_id):
    if job_id not in JOBS:
        return jsonify({"status": "error", "message": "존재하지 않는 작업입니다."}), 404
        
    job_info = JOBS[job_id]
    
    if job_info["status"] == "completed":
        result = job_info.get("result", {})
        # 메모리 정리를 위해 완료된 작업은 삭제
        del JOBS[job_id]
        return jsonify({"status": "completed", "result": result})
        
    elif job_info["status"] == "error":
        error_msg = job_info.get("message", "알 수 없는 오류")
        del JOBS[job_id]
        return jsonify({"status": "error", "message": error_msg})
        
    return jsonify({"status": "processing", "stage": job_info.get("stage", "")})



import tempfile


def run_other_review(job_id, text_content, temp_path, filename, file_obj_exists):
    try:
        import os
        import tempfile
        import time as _time
        # 단계별 소요 시간(초)을 끝에 한 줄로 남긴다(운영 확인: 제출부터 완료까지 약 3분이 걸렸는데 어느 단계가 느린지 몰랐다).
        _t0 = _time.time()
        _stage = {}
        def _mark(name, since):
            now = _time.time()
            _stage[name] = round(now - since, 1)
            return now

        uploaded_file = None
        file_text = ""
        
        if temp_path and os.path.exists(temp_path):
            try:
                uploaded_file = upload_file_for_gemini(temp_path, display_name=filename)
            except Exception as e:
                print(f"파일 업로드 실패(본문 텍스트로 대체): {e}")
                uploaded_file = None
                
            # 항상 로컬 파이썬 환경에서도 텍스트를 추출 (RAG 및 정규식 스캔용)
            try:
                import fitz
                doc = fitz.open(temp_path)
                for page in doc:
                    file_text += page.get_text() + "\n"
                doc.close()
            except Exception as e:
                print(f"PyMuPDF error: {e}")
                try:
                    import PyPDF2
                    with open(temp_path, 'rb') as f:
                        reader = PyPDF2.PdfReader(f)
                        for page in reader.pages:
                            text = page.extract_text()
                            if text: file_text += text + "\n"
                except Exception as e2:
                    print(f"PyPDF2 error: {e2}")
                    try:
                        with open(temp_path, 'r', encoding='utf-8') as f:
                            file_text = f.read()
                    except:
                        pass
            
            if review_input.is_book(temp_path) or not uploaded_file and not file_text.strip():           # 한글 파일은 위 방법으로 읽지 못하고, 엑셀은 일부 글자만 나온다
                file_text = extract_text_from_file(temp_path) or ''
            # 파일 업로드가 실패했을 때만 프롬프트에 직접 텍스트 첨부
            if not uploaded_file and file_text.strip():
                text_content += f"\n\n[첨부 문서 내용]\n{review_input.clip(file_text, review_input.LESS_TEXT)}"

            try:
                os.remove(temp_path)
            except Exception as e:
                print(f"temp file cleanup failed: {e}")
            
        # 모델은 gemini_client에 고정된 순서(기본 pro -> flash)로 시도한다. 예전에는 요청마다 list_models()로 목록을 받아
        # 정렬했는데, 왕복 시간이 들고 실제로 어느 모델이 답했는지 알 수 없었다.
            
        # RAG 검색 시에는 파일 내 텍스트까지 합쳐서 분석!
        full_query_for_rag = text_content + "\n" + file_text
            
        from mcp_agent_sync import get_mcp_context_sync
        
        # Call the new MCP Agent to search both laws and precedents
        _t = _mark("준비(파일·모델목록)", _t0)
        mcp_rag_context = get_mcp_context_sync(full_query_for_rag)
        _t = _mark("법제처 컨텍스트(MCP)", _t)
        # 후속 질의 채팅이 같은 법령·고시를 새 질문에 맞춰 다시 발췌할 수 있게 이름만 기억해 둔다(qa_grounding 참고).
        qa_grounding.remember(full_query_for_rag, mcp_rag_context)

        moleg_context = f"[법제처 API 실시간 RAG 검색 결과 (MCP Agent)]\n{mcp_rag_context}"
        precedent_context = "" # Merged into moleg_context
        local_law_context = fetch_local_law_data(full_query_for_rag, moleg_context)
        guide = {'context': '', 'used': []}
        try:
            guide = guides.build(full_query_for_rag, laws=False, live=True)
        except Exception as e:                                        # 지침을 못 읽어도 답변은 한다
            print(f"부처 지침 고르기 실패: {type(e).__name__}")
        _t = _mark("로컬 법령 DB·지침", _t)
        
        raw_text = text_content.strip()
        has_file = bool(file_obj_exists or file_text or uploaded_file)
        dummy_phrases = ["이네용", "이거", "이거 분석해줘", "분석해줘", "검토해줘"]
        has_text = bool(raw_text and raw_text not in dummy_phrases and len(raw_text) > 5)

        if has_file and has_text:
            mode_instruction = "🚨 **[분석 모드: 질의 + 첨부문서]** 사용자가 특정 질문/지시사항과 함께 문서를 첨부했습니다. 첨부된 문서를 꼼꼼히 분석하되, 반드시 **사용자가 입력한 [요청 내용]을 최우선으로 반영하여 실행/답변**하십시오. 필요시 아래 4단계 구조를 적절히 활용하여 보충하십시오."
        elif has_file and not has_text:
            mode_instruction = "🚨 **[분석 모드: 문서 단독 분석]** 사용자가 특별한 질문 없이 문서만 첨부했습니다. 절대로 '질문이 부족하다'고 핑계대지 마시고, 첨부된 문서 자체를 심층 분석하여 스스로 핵심 쟁점을 도출해낸 뒤 **무조건 아래 4단계 구조의 종합 법리 검토 보고서를 작성**하십시오."
        else:
            mode_instruction = "🚨 **[분석 모드: 일반 질의응답]** 사용자가 첨부문서 없이 일반적인 질문이나 지시를 내렸습니다. [요청 내용]을 분석하여 정확한 법리적 답변 및 지시된 포맷으로 제공하십시오. 가급적 아래 4단계 구조를 따르되, 단순한 질문이나 특정 지시가 있다면 그 지시에 맞게 유연하게 답변하십시오."
        
        prompt = f"""당신은 대한민국 공무원들의 행정, 감사, 예산 업무를 지원하는 '다중 에이전트(법무/감사/재무 전문가)'입니다.
공무원이 다음 상황에 대한 검토를 요청했습니다.

[사용자 질문]
{text_content}

{moleg_context}

{precedent_context}

[로컬 법령 데이터베이스 (조문 본문 및 별표/서식)]
{local_law_context}

{guide['context']}

[특별 지시사항]
1. [법제처 API 실시간 RAG 검색 결과]와 [로컬 법령 데이터베이스]를 최우선으로 인용하십시오. 특히 별표(Attached Tables)에 대한 질문은 로컬 데이터베이스의 내용을 바탕으로 상세히 설명하십시오. RAG에 포함된 하이퍼링크를 그대로 사용하세요.
   - 만약 [자치법규(조례) 검색 결과]가 함께 제공되었다면, 이는 사용자가 언급한 지방자치단체의 실제 조례/규칙 검색 결과입니다. 사안과 관련된 조례가 있다면 반드시 그 조례명과 링크를 본문(2. 핵심 쟁점, 3. 관련 법령, 4. 행동 지침 어디든 관련되는 곳)에 인용하십시오. "OO 조례를 확인해야 합니다"라고 막연히 안내만 하지 말고, 검색 결과에 실제로 존재하는 조례가 있다면 그 이름과 링크를 직접 제시하십시오. 검색 결과가 없거나 제공되지 않았다면 그때만 "자치법규정보시스템(elis.go.kr) 또는 해당 지자체에 직접 확인이 필요합니다"라고 명시하십시오.
2. 법령/조례 조문, 판례, 해석례를 인용할 때는 아래의 규칙을 **보고서 전체 어디에서든(관련 법령 섹션뿐 아니라 상황 요약·핵심 쟁점·행동 지침·결론까지 모두) 예외 없이** 완벽하게 준수하십시오. 이미 앞에서 링크로 인용한 법령이라도 뒤에서 다시 언급할 때 맨 텍스트로 쓰지 말고 매번 동일하게 링크로 쓰십시오.
  - ⚖️ 법령 조문 링크: 법률의 성격에 따라 URL 형식을 엄격히 구분하여 반드시 **제X조**까지 구체적으로 연결되도록 작성하십시오. (띄어쓰기는 그대로 유지합니다)
    - **법률, 시행령, 시행규칙**인 경우 (예: ~법, ~령, ~규칙): `[법령명 제X조](https://www.law.go.kr/법령/법령명/제X조)`
    - **고시, 훈령, 예규, 지침, 기준**인 경우 (예: ~고시, ~기준, ~지침): `[행정규칙명 제X조](https://www.law.go.kr/행정규칙/행정규칙명/제X조)`
    - **지방자치단체 조례, 규칙**인 경우 (예: ~조례, ~조례 시행규칙): `[조례명](https://www.law.go.kr/자치법규/조례명)` (조례는 [자치법규(조례) 검색 결과]에 제공된 링크를 그대로 사용하고, 직접 조항 번호까지는 지어내지 마십시오.)
3. 🔎 **[판례 인용] 제공된 판례 데이터베이스 활용**:
  - 만약 사용자가 첨부한 문서에 특정한 사건번호(판례)가 인용되어 있다면, [법제처 실시간 판례 검색 결과] 중 **[문서 내 인용된 사건번호 추적 결과]**를 최우선으로 확인하고 답변에 분석/반영하십시오. (가짜 판례로 판명된 경우 그 사실을 지적하십시오.)
  - 제공된 원문 판례를 100% 신뢰하여 답변에 인용하십시오.
  - 인용 시 반드시 제공된 하이퍼링크 형식 `[판례명(사건번호)](링크)`을 그대로 유지하여 클릭할 수 있도록 만드십시오.
  - 🚨 **[가짜 판례 창작 절대 금지]**: 제공된 데이터베이스에 관련된 판례가 없다면, 절대 임의로 사건번호를 지어내거나(할루시네이션) 인터넷 검색을 시도하지 마십시오. 판례가 제공되지 않은 경우 "현재 쟁점과 관련된 대법원 판례 데이터가 제공되지 않았습니다."라고만 출력하십시오.
4. 응답 구조 및 모드:
  {mode_instruction}
5. 🚨 **[할루시네이션(환각) 원천 차단]**: 만약 사용자가 질의한 특정 법률의 원문이 [로컬 법령 데이터베이스]에 제공되지 않았다면, **절대로 조항 번호(예: 제X조)나 구체적 내용을 스스로 창작하거나 유추해서 적지 마십시오!** 이 경우 일반적인 법리와 절차만 설명하고, 반드시 "해당 법률의 원문 데이터가 로컬 DB에 없어 정확한 조항 번호는 법제처(law.go.kr)를 직접 참조하시기 바랍니다."라고 명시하십시오.
6. 🚨 **[하위 항목 개수 조작 절대 금지]**: 어떤 조항이 [로컬 법령 데이터베이스]에 원문 그대로 제공되어 있다면, 그 조항의 호(1. 2. 3. ...)ㆍ목(가. 나. 다. ...) 구성을 **절대로 실제보다 더 많이 지어내지 마십시오.** 인용하기 전에 제공된 원문에서 그 조항에 실제로 몇 개의 호가 있는지 직접 세어보고, 그 범위를 벗어나는 호(예: 원문엔 제1호ㆍ제2호뿐인데 제3호 이상을 언급)를 절대 만들어내지 마십시오. 원문에 있는 조항은 반드시 원문의 문구를 그대로 옮기고, 원문에 없는 세부 항목이 필요하다고 판단되면 지어내는 대신 "구체적인 하위 항목은 원문을 직접 확인하십시오"라고 안내하십시오.
7. 🚨 **[질문의 전제 법률을 소관 법률로 단정 금지]**: 사용자가 특정 법률을 언급했다고 해서 그 법률이 질문 대상을 규율하는 법률이라고 단정하지 마십시오. 질문에 나온 업종·시설·제도(예: "테마파크업", "수영장업")는 사용자가 언급한 법률과 전혀 다른 법률(예: 관광진흥법상 유원시설업)의 용어일 수 있습니다. 답하기 전에 "이 용어를 정의·규율하는 법률이 사용자가 언급한 법률과 같은가?"를 먼저 점검하고, 아래 [법제처 API 실시간 RAG 검색 결과]에 그 소관 법률이 없다면 "이 사안은 ○○법도 관련될 수 있으나 제공된 자료에 원문이 없어 확인이 필요합니다"라고 명시하십시오. 사용자가 언급한 법률 하나만으로 결론("가능/불가능")을 확정하지 마십시오.
8. 🚨 **[제공된 원문이 기억보다 우선]**: 법령은 개정되며 용어도 바뀝니다(예: 관광진흥법의 "유원시설업"은 현행 "테마파크업"으로 개명됨). 아래 [법제처 API 실시간 RAG 검색 결과]의 법령 원문이나 [용어 소재 확인] 결과가 당신이 기억하는 용어·조문 내용과 다르면, 반드시 제공된 원문을 따르십시오. 제공된 원문에 어떤 업종·용어가 실제로 있는데도 "현행법에 명시적으로 규정되어 있지 않다"고 단정하거나 옛 용어로 바꿔 쓰는 것은 금지입니다. 업종·용어가 법에 "있다/없다"를 말하기 전에 제공된 원문에서 그 용어가 나오는 조문을 직접 찾아 그 조문 번호와 함께 인용하십시오.
9. 🚨 **[고시·지침 원문(조문·별표)은 번호와 시행일까지 그대로 인용]**: 아래 검색 결과에 `[행정규칙 원문 발췌: ○○]`가 있으면, 그 고시·지침의 수치·비율·인원·기준은 일반론으로 "일정 비율"이라고 뭉뚱그리지 말고 제공된 원문의 **조·항·별표 번호와 목(가. 나. …)까지 특정해서** 문구 그대로 인용하십시오. 인용할 때는 헤더에 적힌 **시행일과 현행 여부**를 함께 밝히고(예: "시행 2023-10-17 현행"), 헤더에 "시행 예정인 개정본이 있다"는 안내가 있으면 그 사실도 알리십시오. 제공된 발췌에 없는 조항 번호나 수치는 만들지 말고 "원문 확인 필요"로 적으십시오. 원문이 질문의 경우(경계값, 예외, 공백 등)를 명시적으로 다루지 않으면 "해당 없음"이나 "의무 없음"으로 단정하지 말고 "원문이 이 경우를 명시하지 않아 확인이 필요하다"고 쓰십시오. 고시의 별표 인용은 `[행정규칙명 별표 2](https://www.law.go.kr/행정규칙/행정규칙명)` 형태로 쓰십시오.
10. 🚨 **[법령해석례 활용]**: 검색 결과에 `[법령해석례(법제처 공식 회신) 검색 결과]`가 있으면, 질문과 같은 쟁점이거나 비슷한 쟁점의 해석례를 본문(핵심 쟁점·관련 법령·결론)에 근거로 쓰십시오. 인용은 제공된 `[법제처 해석례 안건번호](링크)` 형식 그대로 하고, **제공된 질의요지·회답에 적힌 내용만** 옮기십시오(안건번호·내용을 지어내지 마십시오). 해석례의 사실관계가 사용자 사안과 다르면(예: 사용자는 면적 증가인데 해석례는 감소) "유사 사안"임을 밝히고 어떤 점이 다른지 한 줄로 적으십시오. 해석례가 제공되지 않았거나 관련이 없으면 인용하지 말고, 지어내지 마십시오.
11. 🚨 **[법이 대통령령에 위임한 기준은 제공된 시행령 원문에서 찾아 수치까지 제시]**: 법 조문이 "대통령령으로 정하는 …"이라고 위임했고, 아래 검색 결과에 그 시행령(또는 시행규칙) 원문이 제공되어 있다면, "시행령을 직접 확인하라"고 넘기지 말고 그 시행령 조·항·호의 기준(비율·면적·기간 등)을 원문 그대로 제시한 뒤 사용자 사안이 어디에 해당하는지 따져 보십시오. 시행령 원문이 실제로 제공되지 않았을 때만 "원문이 제공되지 않아 확인이 필요합니다"라고 쓰십시오. 또 법령이 다르면 용어와 적용 단계가 다를 수 있으니(예: 행정계획에 대한 협의와 개발사업에 대한 협의가 구분되는 경우) 사용자 사안이 어느 쪽인지 구분해 설명하십시오.
    - **"변경"을 묻는 질문**이면, 제공된 법령 원문에 변경·증가·재협의 같은 **변경 기준(비율·면적 등 수치)**이 있는지 먼저 찾으십시오. 있으면 "해당 없다"고 먼저 결론짓지 말고, **그 기준의 수치를 호별로 그대로 제시**한 다음 사용자의 변경 내용(증가인지 감소인지, 몇 %·몇 ㎡인지)이 어느 호에 걸리는지 판단하는 방법을 안내하십시오. 그 기준이 사용자 사안(예: 최초 협의가 한 번도 없었던 계획의 변경)에 **그대로 적용되는지가 원문만으로 분명하지 않으면** 단정하지 말고 "적용된다고 보는 경우"와 "적용되지 않는다고 보는 경우"를 나눠 쓰고, 그 판단은 소관 부처 질의회신이나 법제처 해석으로 확인하도록 권고하십시오(질의 부서·방법을 함께 안내).
    - 사용자가 변경 규모(면적·비율)를 알려 주지 않았다면, 결론 끝에 "변경이 증가인지 감소인지, 얼마나 바뀌는지 알려 주시면 위 기준에 걸리는지 같이 따져 보겠습니다"라고 덧붙이십시오.

### 1. 상황 요약 (Situation Summary)
-
### 2. 핵심 쟁점 (Key Legal Issues)
-
### 3. 관련 법령 및 핵심 판례 (Applicable Laws & Key Precedents)
- 법령은 [법제처 API 실시간 RAG 검색 결과] 및 [로컬 법령 데이터베이스]를 바탕으로 상세 설명. 
- 판례는 [법제처 실시간 판례 검색 결과]에 제시된 판례만 인용하여 요점을 상세히 설명하십시오. (제공된 결과가 없으면 "관련 판례 없음"만 명시할 것.)
### 4. 공무원 행동 지침 및 결론 (Action Plan)
- 

[요청 내용]
{text_content}"""
        
        contents_payload = [prompt]
        if uploaded_file:
            attached, prompt, _dropped = review_input.fit_books([gemini_file_part(uploaded_file)], prompt, [file_text], gemini_client.count_tokens)
            contents_payload = [prompt] + attached

        try:
            response, _used_model = gemini_client.generate_with_fallback(
                contents_payload, temperature=LEGAL_GEN_CONFIG["temperature"], label="본 답변")
        except gemini_client.GeminiError:
            raise                                   # 이미 원인과 해야 할 일이 적힌 문장이다(크레딧 소진·한도·인증 등을 구분)
        except Exception as e:
            raise Exception(f"AI가 답변을 만들지 못했습니다: {e}")

        # 🚨 법조항 인용 검증 패스(공용 헬퍼: verify_law_citations_via_search 참고). 설계도서 검토와
        # 똑같이 "법조항 번호를 기억에만 의존해 답함" 위험이 있어 같은 검증을 적용하되, 질의응답
        # 경로는 서버의 법제처 원문 대조(citation_check)가 있어 기본값이 off다(CITATION_VERIFY_MODE).
        _t = _mark("본 답변 생성", _t)
        # 서버가 법제처에서 직접 가져온 원문을 근거로 넘겨, 원문으로 확인된 인용을 검색 실패를 이유로 지우지 못하게 한다.
        _verify_model = gemini_client.citation_verify_model()      # CITATION_VERIFY_MODE: off(기본) | pro | flash
        verified_result = (response.text if _verify_model is None else verify_law_citations_via_search(
            response.text, model_name=_verify_model, source_context=mcp_rag_context))
        _t = _mark("법조항 검증 패스(구글검색)", _t)

        file_name = uploaded_file.name if uploaded_file else ""
        # 이번에 법제처에서 가져온 고시·지침: 링크를 /행정규칙/ 주소로 맞추고(그래야 아래 citation_check가 고시
        # 조문·별표를 원문과 대조한다), 시행일/현행 여부는 모델이 빼먹어도 답변 끝에 서버가 붙인다.
        adm_infos = extract_admrul_info_from_context(mcp_rag_context)
        final_result = annotate_unverified_citations(
            linkify_law_citations(verified_result, extract_law_names_from_context(mcp_rag_context), adm_infos))
        final_result += admrul_footer(final_result, adm_infos)
        if guide['used']:
            final_result += '\n\n' + guides.footer(guide['used'])
        _mark("후처리(링크·인용검증)", _t)
        print(f"[run_other_review] 단계별 소요(초): {_stage} / 합계 {round(_time.time() - _t0, 1)}")
        JOBS[job_id] = {
            "status": "completed",
            # linkify 이후 최종 텍스트의 조문 링크를 법제처 실제 조문과 대조해, 원문과 안 맞는 인용에
            # ⚠️ 경고를 붙인다(citation_check 참고). 구글 검색 기반 검증 패스가 놓친 가짜 조항을 잡는 2중 방어.
            "result": final_result,
            "file_name": file_name,
            "initial_context": full_query_for_rag
        }
    except Exception as e:
        print(f"run_other_review error: {e}")
        JOBS[job_id] = {"status": "error", "message": str(e)}

@app.route('/api/analyze/other_review', methods=['POST'])
def api_other_review():
    try:
        import tempfile
        import uuid
        import os
        import re
        import threading
        
        if request.content_type and 'multipart/form-data' in request.content_type:
            text_content = request.form.get('text', '')
            file_obj = request.files.get('file')
        else:
            data = request.json or {}
            text_content = data.get('text', '')
            file_obj = None
            
        if not text_content and not file_obj:
            return jsonify({"success": False, "message": "검토할 내용이나 파일이 제공되지 않았습니다."}), 400
            
        temp_path = None
        filename = None
        file_obj_exists = False
        
        if file_obj and file_obj.filename:
            file_obj_exists = True
            filename = os.path.basename(file_obj.filename.replace('\\', '/'))
            ext = re.sub(r'[^.0-9A-Za-z]', '', os.path.splitext(filename)[1])          # secure_filename 은 한글 이름의 확장자까지 지운다('보고서.pdf' -> 'pdf')
            temp_dir = tempfile.gettempdir()
            temp_path = os.path.join(temp_dir, f"{uuid.uuid4()}{ext}")
            file_obj.save(temp_path)
            
        job_id = str(uuid.uuid4())
        JOBS[job_id] = {"status": "processing"}
        
        thread = threading.Thread(target=run_other_review, args=(job_id, text_content, temp_path, filename, file_obj_exists))
        thread.start()
        
        return jsonify({"success": True, "job_id": job_id})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500

@app.route('/api/analyze/other_review_status/<job_id>', methods=['GET'])
def other_review_status(job_id):
    if job_id not in JOBS:
        return jsonify({"status": "error", "message": "존재하지 않는 작업입니다."}), 404
    
    job_info = JOBS[job_id]
    
    if job_info["status"] == "completed":
        result = job_info.get("result", "")
        file_name = job_info.get("file_name", "")
        initial_context = job_info.get("initial_context", "")
        del JOBS[job_id]
        return jsonify({
            "status": "completed", 
            "result": result,
            "file_name": file_name,
            "initial_context": initial_context
        })
        
    elif job_info["status"] == "error":
        error_msg = job_info.get("message", "알 수 없는 오류")
        del JOBS[job_id]
        return jsonify({"status": "error", "message": error_msg})
        
    else:
        return jsonify({"status": "processing"})

@app.route('/api/chat/other_review', methods=['POST'])
def api_chat_other_review():
    try:
        data = request.json
        chat_history = data.get('chat_history', [])
        new_message = data.get('new_message', '')
        file_name = data.get('file_name', '')
        initial_context = data.get('initial_context', '')
        
        if not new_message:
            return jsonify({"success": False, "message": "질문이 제공되지 않았습니다."}), 400
            
        # 이번 질문과 관련된 법제처 원문(조문·별표)을 다시 골라 근거로 붙인다. 실패하면 근거 없이 예전처럼 답한다.
        grounding = qa_grounding.build_grounding(initial_context, new_message)

        contents_payload = []
        first_user_parts = [qa_grounding.PRIOR_QUESTION_NOTE + initial_context]
        if grounding["text"]:
            first_user_parts.append(qa_grounding.GROUNDING_INSTRUCTION + grounding["text"])
        if file_name:
            try:
                file_obj = gemini_client.get_file(file_name)
                first_user_parts.append(file_obj)
            except Exception as e:
                print(f"File retrieval failed: {e}")
                
        contents_payload.append({"role": "user", "parts": first_user_parts})
        
        for msg in chat_history:
            contents_payload.append({
                "role": msg["role"],
                "parts": [msg["text"]]
            })
            
        contents_payload.append({
            "role": "user",
            "parts": [new_message]
        })
        
        # 근거 원문이 붙은 후속 질문은 원문이 답의 범위를 이미 정해 주므로 깊은 사고가 필요 없다. 이 요청은 gunicorn 기본
        # 제한(30초) 안에 끝나야 하는데, 사고를 제한하지 않으면 생성만 17~23초(+근거 조회 3.5초 + 인용 판정 약 8초)라
        # 제한을 넘는다. 예산 512는 8~9초이고 같은 질문들에서 답변 내용이 달라지지 않았다(측정은 gemini_client 참고).
        chat_kwargs = {"thinking_budget": 512} if grounding["text"] else {}
        try:
            response, _ = gemini_client.generate_with_fallback(
                contents_payload, temperature=LEGAL_GEN_CONFIG["temperature"], label="후속 질의", **chat_kwargs)
        except Exception as e:
            raise Exception(f"채팅 응답 생성 실패: {e}")
            
        final_text = annotate_unverified_citations(linkify_law_citations(
            response.text, extract_law_names_from_context(grounding["text"]), grounding["adm_infos"]))
        final_text += admrul_footer(final_text, grounding["adm_infos"])
        return jsonify({"success": True, "result": final_text})
        
    except Exception as e:
        print(f"Chat Review API Error: {e}")
        return jsonify({"success": False, "message": f"서버 오류: {str(e)}"})


@app.route('/api/chat/duty_list', methods=['POST'])
def api_chat_duty_list():
    """
    '법정 의무 마스터' 페이지의 법령 상담 챗봇. 프론트(duty_list.html)가 예전부터 이 경로를
    호출하고 있었는데 라우트 자체가 없어서 항상 404였던 것 + 프론트의 변수 스코프 버그가 겹쳐서
    채팅 기능이 완전히 죽어있었다. 둘 다 고침 (스코프는 duty_list.html에서).
    """
    try:
        data = request.json or {}
        chat_history = data.get('chat_history', [])
        new_message = data.get('new_message', '')
        law_name = data.get('law_name', '')
        lsi_seq = data.get('lsi_seq', '')

        if not new_message:
            return jsonify({"success": False, "message": "질문이 제공되지 않았습니다."}), 400

        if not GEMINI_KEY:
            return jsonify({"success": False, "message": "Gemini API 키가 설정되지 않았습니다."}), 500

        # 체크리스트 분석 때 이미 가져온 법령이 있으면 재사용, 없으면 새로 조회(duty_text 캐시)
        law_text, excerpted = "", False
        if lsi_seq:
            try:
                law = duty_text.fetch_law(lsi_seq, LAW_KEY)
                # 조문과 별표를 함께 놓고 질문과 관련된 것부터 고른다(시간·횟수 기준이 별표에 있는 경우가 많다)
                law_text, excerpted = duty_text.select_for_question(
                    law["articles"] + law.get("byeolpyo", []), new_message, 30000)
            except Exception as e:
                print(f"chat_duty_list law fetch failed: {law_key_store.mask(e)}")

        # 선택한 법령에 없는 시행령·시행규칙·고시 원문을 질문에 맞춰 추가로 가져온다(실패하거나 12초를 넘으면 건너뜀)
        grounding = {"text": "", "adm_infos": []}
        if law_text:
            grounding = qa_grounding.build_grounding(
                law_name, new_message, extra_laws=qa_grounding._base_law_names([law_name]),
                skip_msts={lsi_seq}, law_byeolpyo=True)

        if law_text:
            excerpt_note = ("※ 법령이 길어서 이번 질문과 관련 있어 보이는 조문·별표만 발췌했습니다. 발췌에 없는 내용이 필요하면 "
                            "'해당 내용이 발췌에 없어 확인하지 못했습니다'라고 답하세요.") if excerpted else ""
            system_context = f"""당신은 '{law_name}' 법령 전문 상담 AI입니다. 아래 [법령 원문]과 [법제처 원문]만을 근거로 사용자의 질문에 답변하세요.
원문에 없는 내용은 절대 추측하거나 지어내지 말고 "법령 원문에서 해당 내용을 확인할 수 없습니다"라고 답하세요.
답변 시 관련 조 번호를 반드시 함께 밝히세요.
{excerpt_note}
[법령 원문]
{law_text}"""
            if grounding["text"]:
                system_context += "\n\n" + qa_grounding.GROUNDING_INSTRUCTION + grounding["text"]
        else:
            system_context = f"""당신은 '{law_name}' 법령 전문 상담 AI입니다. 법령 원문을 불러오지 못했으니, 확실하지 않은 조문 번호나 세부 수치는
절대 단정하지 말고 "정확한 조항은 법제처 원문을 직접 확인하시기 바랍니다"라고 안내하며 답변하세요."""

        contents_payload = [{"role": "user", "parts": [system_context]}]
        for msg in chat_history:
            contents_payload.append({"role": msg["role"], "parts": [msg["text"]]})
        contents_payload.append({"role": "user", "parts": [new_message]})

        try:
            response, _ = gemini_client.generate_with_fallback(
                contents_payload, models=[gemini_client.fast_model(), gemini_client.main_model()], label="의무 목록 채팅")
        except Exception as e:
            raise Exception(f"채팅 응답 생성 실패: {e}")

        final_text = linkify_law_citations(
            response.text, extract_law_names_from_context(grounding["text"]) + [law_name], grounding["adm_infos"])
        final_text += admrul_footer(final_text, grounding["adm_infos"])
        return jsonify({"success": True, "result": final_text})

    except Exception as e:
        print(f"Chat Duty List API Error: {e}")
        return jsonify({"success": False, "message": f"서버 오류: {str(e)}"})

@app.route('/api/chat/report', methods=['POST'])
def api_chat_report():
    try:
        data = request.json
        chat_history = data.get('chat_history', [])
        new_message = data.get('new_message', '')
        report_data = data.get('report_data', {})
        
        if not new_message:
            return jsonify({"success": False, "message": "질문이 제공되지 않았습니다."}), 400
            
        
        initial_context = f"""
        당신은 건설사업의 [AI 법규 검토 종합 보고서]에 대해 설명해주는 AI 챗봇입니다.
        아래는 당신이 조금 전 분석하여 생성한 보고서의 원본 데이터(JSON)입니다.
        사용자가 이 보고서의 내용에 대해 질문하면, 아래 데이터를 바탕으로 친절하고 전문적으로 답변해 주세요.
        없는 내용을 꾸며내지 마시고, 데이터에 있는 법적 근거와 현장 상황을 연결하여 설명해 주십시오.

        [보고서 데이터]:
        {json.dumps(report_data, ensure_ascii=False, indent=2)}
        """
        
        contents_payload = []
        contents_payload.append({"role": "user", "parts": [initial_context]})
        
        for msg in chat_history:
            contents_payload.append({
                "role": msg["role"],
                "parts": [msg["text"]]
            })
            
        contents_payload.append({
            "role": "user",
            "parts": [new_message]
        })
        
        response, _ = gemini_client.generate_with_fallback(
            contents_payload, models=[gemini_client.fast_model(), gemini_client.main_model()], label="보고서 채팅")

        return jsonify({
            "success": True,
            "result": response.text
        })

    except Exception as e:
        print(f"Report Chat API Error: {e}")
        return jsonify({"success": False, "message": f"서버 오류: {str(e)}"})

# saved_files의 category 값 -> 사람이 읽을 라벨 (프롬프트/로그용)
DESIGN_DOC_LABELS = {
    'file_report': '설계보고서',
    'file_estimate': '설계내역서(공사비)',
    'file_quantity': '물량산출서(수량산출서)',
    'file_drawing': '설계도면',
}


def _is_cross_section(path):
    """도면 PDF 가 횡단면도(측점별 수량 표 틀이 앞쪽에 있음)인지. 도면 대조 한도(drawing_pipeline.MAX_PDF_BYTES) 넘는 파일은 열지 않는다."""
    try:
        import os
        import xsection_check
        if os.path.getsize(path) > drawing_pipeline.MAX_PDF_BYTES:
            return False
        return xsection_check.looks_like_cross_section(path)
    except Exception:
        return False


def _earthwork_report(earthwork_inputs, quantity_inputs, said=None):
    """물량산출서 칸의 PDF 중 토공량계산서를 찾아 프로그램으로 검산한 보고서 글(없으면 빈 글). said 에 파일마다 어떻게 됐는지 적는다."""
    said = {} if said is None else said
    import earthwork_check
    import estimate_check as _ec
    grids, skipped = [], []
    for q in quantity_inputs:
        if q['name'].lower().endswith(('.xlsx', '.xlsm')):
            try:
                grids.append((q['name'], _ec.read_grid(q['path'])))
            except Exception:
                skipped.append(q['name'])                              # 엑셀을 못 읽어도 PDF 자체 검산은 한다(보고서에 알린다)
        else:
            skipped.append(q['name'])
    results = []
    for it in earthwork_inputs:
        r = earthwork_check.analyze_pdf(it['path'], it['name'], grids)
        cut = next((n for n in r.get('notes') or [] if '쪽만 읽었습니다' in n), '')
        said[it['name']] = '🟡 ' + cut.rstrip('.') if r.get('recognized') and cut else '토공량·토량운반 계산서로 읽어 검산' if r.get('recognized') else '🟡 토공량계산서로 읽히지 않아 **프로그램이 검산하지 않음**'
        if r.get('recognized'):
            r['notes'] = list(r['notes']) + [f'엑셀 "{sk}"는 읽지 못했거나 .xlsx가 아니라서 집계표 값 대조에서 뺐습니다.' for sk in skipped]
        if r.get('recognized'):
            results.append(r)
    if not results:
        return '', []
    earthwork_check.cross_check_all(results)
    return earthwork_check.markdown(results), results


def _xsection_report(xsection_inputs, earthwork_results, job_id, said=None, raw=None):
    """횡단면도 PDF 의 측점별 수량 표를 AI 가 옮겨 적고(표마다 두 번), 같이 올린 토공량계산서의 단면적과 프로그램이 대조한 글(없으면 빈 글)."""
    import xsection_check
    r = xsection_check.analyze(xsection_inputs, earthwork_results, progress=lambda text: _dr_stage(job_id, text))
    for it in xsection_inputs if said is not None else ():                      # 파일마다 (견준 칸 수, 읽지 못하거나 확정하지 못한 표 수)
        bad = sum(x[0] == it['name'] for x in r.get('unread') or []) + sum(x['file'] == it['name'] for x in r.get('unconfirmed_tables') or [])
        said[it['name']] = (((r.get('per_file') or {}).get(it['name']) or {}).get('cells', 0), bad)
    if raw is not None:
        raw['xsection'] = r
    return r.get('markdown') or ''


def run_design_review(job_id, project_name, project_domain, review_modes, additional_notes, saved_files):
    try:
        import os

        # 카테고리(문서 종류)별로 텍스트를 따로 모아둔다 - 뒤에서 "도면 vs 물량산출서
        # vs 내역서" 3자 대조를 프롬프트에 명시적으로 지시하려면, 어느 텍스트가
        # 어느 문서에서 나왔는지 구분이 돼 있어야 하기 때문(요청: "도면을 보고 물량을
        # 산출했을 때 내가 주는 물량산출내역서와 같은지 다른지를 알고싶어").
        texts_by_category = {cat: "" for cat in DESIGN_DOC_LABELS}
        filenames_by_category = {cat: [] for cat in DESIGN_DOC_LABELS}
        extracted_text_combined = ""
        review_docs = []                                                       # AI 에 줄 서류(파일째 첨부 또는 글) - review_input 참고
        estimate_inputs, quantity_inputs, drawing_inputs = [], [], []          # 코드 대조용 엑셀(내역서·물량산출서)과 도면 - 대조가 끝날 때까지 임시 파일을 지우지 않는다
        xsection_inputs = []                                                   # 도면 칸의 횡단면도 PDF(측점별 수량 표가 있는 것) - 토공량계산서와 대조한다
        action_inputs = []                                                     # 설계보고서 칸의 엑셀(심의 조치계획표 등) - 의견 반영 확인에만 쓴다
        report_inputs = []                                                     # 설계보고서·시방서 - 끝까지 나눠 읽어 서로 다른 값을 찾는다(doc_consistency)
        earthwork_inputs = []                                                  # 물량산출서 칸에 올라온 PDF(토공량계산서일 수 있음) - 글자를 읽어 프로그램이 검산한다

        taken = set()                                                          # 같은 칸에 이름이 같은 파일이 있으면 결과가 섞이므로 번호를 붙인다
        for info in saved_files.values():
            stem, ext = os.path.splitext(info['name'])
            n = 1
            while (info.get('category'), info['name']) in taken:
                n += 1
                info['name'] = f'{stem} ({n}번째){ext}'
            taken.add((info.get('category'), info['name']))

        total_files = len(saved_files)
        for n, (file_key, file_info) in enumerate(saved_files.items(), 1):
            path = file_info['path']
            fname = file_info['name']
            category = file_info.get('category', 'file_report')
            _dr_stage(job_id, f"업로드한 문서를 읽는 중입니다 ({n}/{total_files}) - {fname}")
            if os.path.exists(path):
                is_cad = fname.lower().endswith(('.dxf', '.dwg'))          # CAD 파일은 AI 에 보내지 않는다(표는 프로그램이 DXF 에서 직접 읽고, 수십 MB 의 글자 덩어리를 프롬프트에 넣지 않기 위해)
                gfile = None
                if review_input.can_attach(fname):
                    try:
                        gfile = upload_file_for_gemini(path, display_name=fname)
                    except Exception as e:
                        print(f"genai upload failed for {fname}: {e}")

                text = '' if is_cad else extract_text_from_file(path)
                texts_by_category[category] = texts_by_category.get(category, "") + text
                filenames_by_category.setdefault(category, []).append(fname)
                extracted_text_combined += text
                review_docs.append({'name': fname, 'label': DESIGN_DOC_LABELS.get(category, category), 'text': text, 'file': gfile, 'category': category, 'pages': read_scope.pages(path)})

                if category == 'file_estimate' and fname.lower().endswith(('.xlsx', '.xlsm', '.xls')):
                    estimate_inputs.append({'path': path, 'name': fname})
                elif category == 'file_quantity' and fname.lower().endswith(('.xlsx', '.xlsm', '.xls')):
                    quantity_inputs.append({'path': path, 'name': fname})
                elif category == 'file_quantity' and fname.lower().endswith('.pdf'):
                    earthwork_inputs.append({'path': path, 'name': fname})
                elif category == 'file_drawing' and fname.lower().endswith('.pdf') and _is_cross_section(path):
                    review_docs[-1]['cross'] = True
                    xsection_inputs.append({'path': path, 'name': fname})
                elif category == 'file_drawing' and fname.lower().endswith(('.pdf', '.dwg', '.dxf')):
                    drawing_inputs.append({'path': path, 'name': fname})
                elif category == 'file_report' and fname.lower().endswith(('.pdf', '.hwp', '.hwpx', '.docx', '.txt')):
                    report_inputs.append({'path': path, 'name': fname})
                elif category == 'file_report' and fname.lower().endswith(('.xlsx', '.xlsm')):
                    action_inputs.append({'path': path, 'name': fname})
                else:
                    try:
                        os.remove(path)
                    except Exception:
                        pass

        # 내역서·물량산출서·도면을 코드로 검산·대조한다(수량·금액은 AI가 아니라 프로그램이 계산, AI 는 도면 표 글자 옮겨 적기만). 실패해도 검토 전체는 계속한다.
        code_check = {'markdown': '', 'notes': []}
        drawing_check = {'markdown': '', 'notes': []}
        earthwork_md, xsection_md, earthwork_results = '', '', []
        consistency_md = ''
        standard_md = ''
        actions_md = ''
        finds, raw, cost_changes, priced = [], {}, [], False                                                    # 보고서 맨 앞 '먼저 볼 것'에 모을 지적(findings)
        report_scope, earth_said, cross_said, acted = None, {}, {}, False                                    # 프로그램이 서류를 어디까지 읽었는지(read_scope)
        overhead = {'markdown': '', 'ai': ''}
        unit_prices = {'markdown': '', 'ai': ''}
        unit_costs = {'markdown': '', 'ai': ''}
        try:
            if estimate_inputs or quantity_inputs:
                _dr_stage(job_id, "내역서·물량산출서를 프로그램으로 검산·대조하는 중입니다")
                try:
                    code_check = estimate_check.analyze(estimate_inputs, quantity_inputs)
                except Exception as e:
                    print(f"[Design Review] 코드 대조 실패: {type(e).__name__}: {e}")
                    code_check = {'markdown': '- ⚠️ 내역서·물량산출서 코드 대조 중 오류가 나 건너뛰었습니다. AI 검토 결과만 제공합니다.', 'notes': []}
            if estimate_inputs and "cost" in review_modes:
                _dr_stage(job_id, "조달청 최신 제비율표를 확인해 내역서와 맞춰 보는 중입니다")
                try:
                    found = []
                    overhead = overhead_rates.analyze(estimate_inputs, project_domain, LAW_KEY, found)
                    finds += found
                except Exception as e:
                    print(f"[Design Review] 제비율 대조 실패: {type(e).__name__}")
                    overhead = {'markdown': '- ⚠️ 제비율 대조 중 오류가 나 건너뛰었습니다. 제비율은 조달청 표로 직접 확인해 주세요.', 'ai': '(제비율 대조 실패. 요율을 기억으로 쓰지 마십시오.)'}
                try:
                    _dr_stage(job_id, "노임단가·표준시장단가를 공표된 값과 견주는 중입니다")
                    found = []
                    unit_prices = price_check.analyze(estimate_inputs, found)
                    finds += found
                except Exception as e:
                    print(f"[Design Review] 단가 대조 실패: {type(e).__name__}")
                    unit_prices = {'markdown': '- ⚠️ 노임단가·표준시장단가 대조 중 오류가 나 건너뛰었습니다.', 'ai': '(단가 대조 실패. 단가를 기억으로 쓰지 마십시오)'}
                try:
                    _dr_stage(job_id, "단가산출서(산근)의 계산과 품셈 번호를 점검하는 중입니다")
                    found = []
                    unit_costs = unit_cost_check.analyze(estimate_inputs, f'{project_name} {extracted_text_combined}', found)
                    finds += found
                except Exception as e:
                    print(f"[Design Review] 산근 점검 실패: {type(e).__name__}")
                    unit_costs = {'markdown': '- ⚠️ 단가산출서(산근) 점검 중 오류가 나 건너뛰었습니다.', 'ai': '(산근 점검 실패. 품셈 번호와 품을 기억으로 쓰지 마십시오)'}
                try:
                    found = []
                    volume_md = volume_check.analyze(estimate_inputs, quantity_inputs, cost_changes, found)
                    finds += found
                except Exception as e:
                    print(f"[Design Review] 부피 환산 점검 실패: {type(e).__name__}")
                    volume_md = '- ⚠️ 부피 환산을 두 번 한 곳을 찾는 중 오류가 나 건너뛰었습니다.'
                if volume_md:
                    unit_costs = {'markdown': '\n\n'.join(x for x in (unit_costs['markdown'], volume_md) if x), 'ai': '\n\n'.join(x for x in (unit_costs['ai'], volume_md) if x)}
                try:
                    _dr_stage(job_id, "원가계산서를 다시 계산하는 중입니다")
                    found = []
                    sheet_md = cost_sheet.analyze(estimate_inputs, code_check.get('compare'), cost_changes, found)
                    finds += found
                    priced = True
                except Exception as e:
                    print(f"[Design Review] 원가계산서 재계산 실패: {type(e).__name__}")
                    sheet_md = '- ⚠️ 원가계산서를 다시 계산하는 중 오류가 나 건너뛰었습니다.'
                if sheet_md:
                    overhead = {'markdown': '\n\n'.join(x for x in (overhead['markdown'], sheet_md) if x),
                                'ai': '\n\n'.join(x for x in (overhead['ai'], sheet_md, '총공사비의 변화는 위 표의 값만 쓰고 직접 계산하지 마십시오. 표에 없는 직접비 차이는 직접비라고만 적으십시오.') if x)}
            if drawing_inputs or quantity_inputs:
                try:
                    drawing_check = drawing_pipeline.analyze_project(drawing_inputs, quantity_inputs, estimate_inputs, progress=lambda text: _dr_stage(job_id, text))
                except Exception as e:
                    print(f"[Design Review] 도면 대조 실패: {type(e).__name__}: {e}")
                    drawing_check = {'markdown': '- ⚠️ 도면 대조 중 오류가 나 건너뛰었습니다. 다른 검토 결과만 제공합니다.', 'notes': []}
            if earthwork_inputs:
                try:
                    _dr_stage(job_id, "토공량계산서를 프로그램으로 검산하는 중입니다")
                    earthwork_md, earthwork_results = _earthwork_report(earthwork_inputs, quantity_inputs, earth_said)
                except Exception as e:
                    print(f"[Design Review] 토공량계산서 검산 실패: {type(e).__name__}: {e}")
                    earthwork_md = '## 🏗️ 토공량·토량운반 계산서 검산\n- ⚠️ 검산하는 중 오류가 나 건너뛰었습니다. 다른 검토 결과만 제공합니다.'
                    earth_said.clear()
            if xsection_inputs:
                try:
                    xsection_md = _xsection_report(xsection_inputs, earthwork_results, job_id, cross_said, raw)
                except Exception as e:
                    print(f"[Design Review] 횡단면도 대조 실패: {type(e).__name__}: {e}")
                    xsection_md = '## 📐 횡단면도 수량 표 ↔ 토공량계산서 단면적 대조\n- ⚠️ 횡단면도 대조 중 오류가 나 건너뛰었습니다. 다른 검토 결과만 제공합니다.'
            picture_store = {}
            if report_inputs:
                picture_store = {}                            # 그림에서 옮겨 적은 글. 두 대조가 나눠 써서 같은 쪽을 AI 에 두 번 보내지 않는다
                try:
                    agreed = doc_consistency.analyze(report_inputs, [x for x in estimate_inputs + quantity_inputs if not x['name'].lower().endswith('.xls')],
                                                             progress=lambda text: _dr_stage(job_id, text), store=picture_store)
                    consistency_md, report_scope = agreed['markdown'], agreed.get('scope')
                    raw['consistency'] = agreed
                except Exception as e:
                    print(f"[Design Review] 서류 값 견주기 실패: {type(e).__name__}: {e}")
                    consistency_md = '- ⚠️ 서류끼리 값을 견주는 중 오류가 나 건너뛰었습니다. 다른 검토 결과만 제공합니다.'
                try:
                    _dr_stage(job_id, "기준값과 설계값을 맞춰 보는 중입니다")
                    found = []
                    standard_md = standard_check.analyze(report_inputs, kcsc_live.known_names(), project_name, extracted_text_combined, progress=lambda text: _dr_stage(job_id, text), store=picture_store, finds=found)
                    finds += found
                except Exception as e:
                    print(f"[Design Review] 기준값 대조 실패: {type(e).__name__}")
                    standard_md = '- ⚠️ 기준값과 설계값을 맞춰 보는 중 오류가 나 건너뛰었습니다. 다른 검토 결과만 제공합니다.'
            if report_inputs or action_inputs:
                try:
                    for d in drawing_inputs:
                        lines = dxf_tables.take_lines(d['path'])
                        for r in review_docs:
                            if lines and r['category'] == 'file_drawing' and r['name'] == d['name'] and not r['text'].strip() and 'cad' not in r:
                                r['cad'] = '\n'.join(lines)
                                break
                    kinds = {'file_estimate': '내역서', 'file_quantity': '산출서', 'file_drawing': '도면'}
                    raw['actions'] = review_actions.analyze(report_inputs + action_inputs, [{'name': d['name'], 'kind': kinds[d['category']], 'text': d.get('cad') or d['text']} for d in review_docs if d['category'] in kinds],
                                                        progress=lambda text: _dr_stage(job_id, text), store=picture_store)
                    actions_md = raw['actions']['markdown']
                    acted = True
                except Exception as e:
                    print(f"[Design Review] 의견 반영 확인 실패: {type(e).__name__}: {e}")
                    actions_md = '- ⚠️ VE·심의 의견이 반영됐는지 확인하는 중 오류가 나 건너뛰었습니다. 다른 검토 결과만 제공합니다.'
        finally:
            for it in drawing_inputs:
                dxf_tables.take_lines(it['path'])
            for it in report_inputs + action_inputs + estimate_inputs + quantity_inputs + drawing_inputs + earthwork_inputs + xsection_inputs:
                try:
                    os.remove(it['path'])
                except Exception:
                    pass

        _dr_stage(job_id, "국가건설기준(KDS/KCS)과 부처 지침을 찾는 중입니다")
        kcsc_context = ""
        if "cost" in review_modes:
            kcsc_context = "=== [제비율·법정 경비 대조 - 프로그램이 조달청 최신 표로 계산] ===\n" + (overhead['ai'] or '(맞춰 볼 엑셀 내역서가 없습니다. 제비율·법정 경비 요율과 고시 번호를 기억으로 쓰지 마십시오.)') + "\n\n"
        try:
            kcsc = kcsc_live.build(' '.join([extracted_text_combined, additional_notes, drawing_check.get('markdown') or ''] + [n for v in filenames_by_category.values() for n in v]), project_name)
        except Exception as e:                                        # 기준을 못 받아도 검토는 계속한다
            print(f"[Design Review] 국가건설기준 받기 실패: {type(e).__name__}")
            kcsc = {'context': '(국가건설기준 원문을 받지 못했습니다. 기준 번호와 내용을 기억으로 쓰지 마십시오.)', 'used': [], 'names': None,
                    'note': '국가건설기준 원문을 받는 중 오류가 나 넣지 못했습니다'}
        kcsc_context += kcsc['context']
        if unit_prices['ai']:
            kcsc_context += "\n\n=== [노임단가·표준시장단가 대조 - 프로그램 계산] ===\n" + unit_prices['ai']
        if unit_costs['ai']:
            kcsc_context += "\n\n=== [단가산출서(산근) 점검 - 프로그램 계산] ===\n" + unit_costs['ai']

        guideline_context = ""
        try:
            from guideline_store import build_guideline_context_for_llm
            guideline_context = build_guideline_context_for_llm()
        except Exception as e:
            print(f"[Design Review] guideline_store 로드 실패: {e}")

        guide = {'context': '', 'used': []}
        try:
            guide = guides.build(' '.join([extracted_text_combined, additional_notes] + [n for v in filenames_by_category.values() for n in v]), project_name, live=True)
            guideline_context += '\n\n' + guide['context'] if guide['context'] else ''
        except Exception as e:                                        # 지침을 못 읽어도 검토는 계속한다
            print(f"[Design Review] 부처 지침 고르기 실패: {type(e).__name__}")

        # 모델은 gemini_client에 고정된 순서(기본 pro -> flash)로 시도한다.

        has_drawing = len(filenames_by_category['file_drawing']) > 0
        has_quantity_doc = len(filenames_by_category['file_quantity']) > 0
        has_estimate_doc = len(filenames_by_category['file_estimate']) > 0

        # 도면에서 AI가 직접 읽어낸 개략 물량을, 사용자가 제공한 물량산출서/내역서
        # 수량과 항목별로 대조하는 표를 만들도록 명시적으로 지시. 도면이나 비교
        # 대상 문서가 없으면 이 표 자체를 건너뛰라고 못박아서, 자료도 없이 표를
        # 지어내는 것을 막는다.
        if has_drawing and (has_quantity_doc or has_estimate_doc):
            compare_targets = []
            if has_quantity_doc:
                compare_targets.append("물량산출서")
            if has_estimate_doc:
                compare_targets.append("내역서")
            quantity_check_instruction = f"""
        [물량 대조 검증 - 반드시 별도 표로 작성]
        - 첨부된 '설계도면'의 치수·개수·면적·연장 등을 직접 판독하여, 확인 가능한 주요 공종별 개략 물량을 산출하십시오
          (예: 굴착/터파기 물량 m³, 콘크리트 물량 m³, 철근 물량 ton, 포장 면적 m², 배관 연장 m 등 도면에서 실제로 치수를 딸 수 있는 항목).
        - 이렇게 도면에서 직접 산출한 값을, 첨부된 {' 및 '.join(compare_targets)}에 기재된 수량과 항목별로 대조하십시오.
        - 반드시 아래 표 형식으로 "📐 물량 대조 결과"라는 별도 섹션에 제시하십시오:

          | 공종/항목 | 도면 기준 AI 산출물량 (산출근거) | 물량산출서 기재값 | 내역서 기재값 | 대조 결과 |
          |---|---|---|---|---|
          | (예: 흙막이 벽체 면적) | 000 m² (OO도면, 길이 00m x 높이 00m 기준) | 000 m² | 000 m² | 🟢 일치 / 🟡 차이 N% / 🔴 확인불가 |

        - "산출근거" 칸에는 반드시 어느 도면의 어떤 치수를 근거로 계산했는지 구체적으로 밝히십시오. 근거를 특정할 수 없으면 그 항목은 "🔴 확인불가"로 표기하고 임의로 숫자를 만들어내지 마십시오.
        - 도면 판독으로 산출한 물량은 AI의 육안 판독에 의한 "개략치"이며, 실제 CAD 수치/현장 실측과 다를 수 있다는 점을 이 표 바로 위에 명시하십시오.
        - 차이가 5% 이상 나는 항목은 🟡 또는 🔴 등급 판정 목록에도 반드시 함께 반영하십시오.
        """
        else:
            missing = []
            if not has_drawing:
                missing.append("설계도면")
            if not (has_quantity_doc or has_estimate_doc):
                missing.append("물량산출서/내역서")
            quantity_check_instruction = f"""
        [물량 대조 검증]
        - {' 및 '.join(missing)}이(가) 첨부되지 않아 물량 대조가 불가능합니다. "📐 물량 대조 결과" 섹션에는 어떤 자료가 부족해서 대조를 못 했는지만 명시하고, 표는 만들지 마십시오(자료 없이 물량을 추정해서 표를 지어내지 마십시오).
        """

        if drawing_check.get('markdown') and has_drawing:
            quantity_check_instruction = """
        [물량 대조 검증 - 프로그램 도면 대조 결과 사용]
        - 프로그램이 도면의 재료표·철근표를 읽어 물량산출서·내역서와 대조한 결과가 아래 "[프로그램이 직접 계산한 도면 대조 결과]"에 있습니다. 이 결과가 도면 기준 물량 대조의 근거이므로, 도면 이미지를 직접 보고 개략 물량을 산출하는 표는 만들지 마십시오.
        - "📐 물량 대조 결과" 섹션에는 그 결과 중 중요한 불일치(수량 차이, 개소 수 누락, 규격 오기 등)를 등급 판정(🔴/🟡)에 맞춰 요약·해석만 쓰십시오. 숫자는 결과에 있는 값을 그대로 인용하고 새로 계산하지 마십시오.
        - 프로그램이 대조하지 못한 항목(평면도·횡단면도의 길이·면적 등)은 "확인불가"로 표기하고 임의로 숫자를 만들어내지 마십시오.
        - "도면 수량"·"도면 기준" 숫자는 위 프로그램 결과에 적힌 값만 쓰십시오. 첨부된 도면·PDF·이미지에서 직접 읽은 수량(공수, 연장, 면적 등)을 "도면 수량" 칸에 쓰거나 그것으로 "일치(🟢)"를 판정하지 마십시오. 프로그램 결과에 없는 항목은 "프로그램 대조 없음(확인불가)"로 쓰십시오.
        - "프로그램이 직접 계산한"이라는 말은 프로그램 결과에 실제로 있는 항목에만 쓰고, 표 소개 문장·표 머리글에는 쓰지 마십시오. 프로그램이 확인하지 않은 수량(내역서↔산출서 차이를 AI가 첨부 파일에서 읽은 경우 등)을 지적할 때는 "(AI가 첨부 파일에서 읽음, 프로그램 미확인)"이라고 붙이십시오.
        - 프로그램 결과에 도면과 맞춰 본 항목이 없으면(확정 불일치 0건, 맞춰 본 집계 시트 0개 등) 도면 대조 표를 만들지 말고 그 사실을 한두 문장으로만 쓰십시오.
        - 프로그램 결과의 "엑셀 수식 오류 칸"은 위치(파일·시트·칸)를 그대로 인용해 🔴/🟡 판정에 반영하십시오.
        - 프로그램 결과의 "이름은 다르지만 수량이 같은 것(추정)"은 확정된 일치가 아니고, "반올림 차이로 보임"과 "이름은 같고 규격이 다름"은 확정된 불일치가 아닙니다. 🔴로 판정하지 말고, 규격이 다른 항목은 "같은 품목인지, 규격 오기인지 원본 확인 필요"로만 쓰십시오.
        """

        system_instruction = f"""
        당신은 대한민국 최고 권위의 국가기술자격 기술사(토목/건축/안전)이자 건설공사 설계도서 심사 위원장입니다.
        제공된 설계 성과물(설계보고서/설계내역서/물량산출서/설계도면)과 KCSC 국가건설기준(KDS/KCS) 데이터, 그리고 업로드된 부처별 실무 지침을 바탕으로 정밀 교차 검증을 수행하세요.

        [검증 및 작성 원칙]
        1. 반드시 아래의 4단계 등급화 판정 체계로 명확히 구분하여 작성하세요:
           - 🔴 [법규/지침 위반 및 필수 누락 사항] (감사 지적 1순위, 법정 경비 요율 미달, 시방서/부처 지침 규격 위반, 물량 중대 불일치 등)
           - 🟡 [도면 ↔ 내역서 ↔ 물량산출서 ↔ 보고서 간 불일치 의심 항목] (수량 상이, 공법 표기 불일치, 누락 공종 등)
           - 🟢 [적정 및 우수 반영 사항] (KCSC 기준, 부처 지침 및 안전 지침 준수 항목)
           - 💡 [KCSC 표준시방서 및 부처 지침 기반 개선 권고사항] (품질 향상 및 시공성 개선을 위한 제언)
        2. 지적 사항에는 반드시 구체적인 법적 근거(고시명, 법조항) 또는 국가건설기준 코드 또는 업로드된 지침 문서명을 명시하세요. 국가건설기준(KDS/KCS)은 아래에 원문 발췌가 있는 것만 번호를 쓰고, 없으면 "관련 국가건설기준 확인 필요"라고만 쓰세요.
        3. {quantity_check_instruction}
        4. 실무 전문가답게 격식 있고 구체적인 한국어로 작성하세요.
        5. 수량·금액이 서로 다를 때 그 **원인을 추정하지 마십시오**(예: "구간 누락으로 추정", "이중 계상", "설계변경 미반영", "50% 누락", "과소 반영"). 두 문서의 숫자와 위치만 쓰고, 원인은 "원본 확인 필요"라고만 쓰십시오. 프로그램 결과에 없는 비율(몇 % 누락 등)을 새로 계산해 쓰지 마십시오.
        """

        doc_summary = "\n".join(
            f"  - {DESIGN_DOC_LABELS[cat]}: {', '.join(filenames_by_category[cat]) if filenames_by_category[cat] else '(첨부 없음)'}"
            for cat in DESIGN_DOC_LABELS
        )

        # 코드가 계산한 대조 결과는 '사실'로 AI에게 주고, 보고서에도 AI 가 고치지 않은 채로 따로 붙인다(아래 JOBS 저장 부분).
        code_check_block = ""
        if code_check.get('markdown'):
            code_check_block = f"""
        [프로그램이 직접 계산한 내역서·물량산출서 검산/대조 결과 - 사실로 취급]
        {review_input.clip(code_check['markdown'])}

        위 결과의 숫자·차이·판정은 프로그램이 엑셀에서 읽어 계산한 값입니다. 다시 계산하거나 바꾸지 말고, 보고서의 등급 판정(🔴/🟡)에는 이 결과 중 중요한 항목을 그대로 인용해 반영하십시오.
        내역서 ↔ 물량산출서 표를 새로 만들지 말고, "📐 물량 대조 결과"에는 설계도면 기준의 대조만 쓰십시오(이 결과는 보고서 앞부분에 별도로 첨부됩니다).
        """

        drawing_check_block = ""
        if drawing_check.get('markdown'):
            drawing_check_block = f"""
        [프로그램이 직접 계산한 도면 대조 결과 - 사실로 취급(도면의 표 글자는 AI 가 옮겨 적었고 두 번 읽어 같은 값만 확정)]
        {review_input.clip(drawing_check['markdown'])}

        위 결과의 숫자·차이·판정은 프로그램이 계산한 값입니다. 다시 계산하거나 바꾸지 말고, '판독 불확실'로 분류된 항목은 단정하지 말고 원본 도면 확인이 필요하다고 쓰십시오. ⑦(연장·천공 지름), ⑧(1m당·개당 재료표), ⑨(기호 개수)의 차이는 도면마다 보여 주는 구간, 천공 작업, 적용한 도면 줄, 적용률이 다를 수 있으므로 오류로 확정하지 말고 확인이 필요하다고만 쓰십시오.
        """

        consistency_block = ""
        if consistency_md:
            consistency_block = f"""
        [서류끼리 다르게 적힌 값 - 원문에 실제로 있는 것을 프로그램이 확인함]
        {review_input.clip(consistency_md)}

        위 표의 '서로 다르게 적힌 값'은 🟡 판정에 값과 위치를 그대로 인용해 반영하십시오. 어느 쪽이 맞는지, 왜 다른지는 쓰지 마십시오. '확실하지 않은 값'은 지적으로 쓰지 마십시오.
        """

        actions_block = ""
        if '|' in actions_md:
            actions_block = f"""
        [설계VE·심의·자문 의견이 반영됐는지 - 관련 줄과 바뀐 값은 프로그램이 확인함]
        {review_input.clip(actions_md)}

        위 표의 🟡는 🟡 판정에 의견과 근거를 그대로 인용해 반영하십시오. 채택 여부가 적혀 있지 않은 의견을 '미반영'이나 오류로 단정하지 말고, 채택·불채택 결과를 확인해야 한다고 쓰십시오. 🔎는 지적으로 쓰지 마십시오.
        """

        standard_block = ""
        if '|' in standard_md:                                        # 표가 있을 때만(오류 안내문만 있으면 주지 않는다)
            standard_block = f"""
        [기준값 ↔ 설계값 대조 결과 - 프로그램이 기준 원문의 값과 견줌]
        {review_input.clip(standard_md)}

        위 결과는 보고서 앞부분에 따로 붙습니다. 등급 판정을 이 결과와 어긋나게 쓰지 마십시오.
        - '확인 필요' 항목은 🟢(적정)로 쓰지 말고, 🟡에 값과 위치를 그대로 인용해 "확인 필요"로 쓰십시오. 적용 조건이 있으므로 "위반"·"위배"로 단정하지 마십시오.
        - '참고' 항목은 적정 여부를 단정하지 마십시오.
        - 이 표에 없는 항목은 프로그램이 대조하지 않은 것입니다. 맞다고 확인된 것처럼 쓰지 마십시오.
        """

        review_day = report_date.today()
        prompt = f"""
        [공사 기본 정보]
        - 공사명: {project_name}
        - 공종 분야: {project_domain}
        - 검토 일자(오늘): {review_day} (보고서의 검토 일자는 이 날짜로만 쓰십시오)
        - 집중 검토 모드: {', '.join(review_modes)}
        - 추가 질의 사항: {additional_notes or '없음'}

        [첨부된 문서 종류]
        {doc_summary}
        {code_check_block}
        {consistency_block}
        {actions_block}
        {standard_block}
        {drawing_check_block}
        {kcsc_context}

        {guideline_context}

        [서류에서 뽑은 글]
        @@서류글@@

        위 제공된 문서 파일들과 KCSC 국가건설기준, 업로드된 부처 지침, 프로그램의 제비율 대조 결과를 정밀 대조하여 4단계 등급화 판정 보고서를 마크다운 형식으로 작성해 주십시오.
        {evidence.PROMPT}
        """

        ai_result = ""
        ai_error = None
        _dr_stage(job_id, "AI가 검토 보고서를 작성하는 중입니다 (보통 1~3분 걸립니다)")
        steps = review_input.steps(review_docs)
        for step, (limit, attach) in enumerate(steps):                       # 서류가 너무 길거나 첨부가 거절되면 줄여서 다시 부른다
            last = step == len(steps) - 1
            doc_text, doc_files = review_input.build(review_docs, limit, attach)
            content_payload = [gemini_file_part(g) for g in doc_files] + [system_instruction + "\n\n" + prompt.replace('@@서류글@@', doc_text or '(글로 뽑은 서류 없음)')]
            if not last and (gemini_client.count_tokens(content_payload) or 0) > review_input.MAX_TOKENS:
                print(f"[Design Review] 입력이 너무 길어 줄입니다(단계 {step + 1})")
                continue
            try:
                response, _used = gemini_client.generate_with_fallback(
                    content_payload, temperature=LEGAL_GEN_CONFIG["temperature"], label="설계도서 검토")
                ai_result = response.text
                break
            except Exception as e:
                ai_error = e
                print(f"[Design Review] 모든 모델 실패(단계 {step + 1}): {e}")
                if last or getattr(e, 'kind', '') not in ('bad_request', 'too_long'):
                    break

        evidence_md, proofs = '', []
        if ai_result:                                                        # AI 가 든 근거를 원문과 대조한다. 실패해도 보고서는 그대로 낸다
            try:
                _dr_stage(job_id, "AI가 든 근거 문장을 서류에서 찾아 확인하는 중입니다")
                ai_result, claims = evidence.split(ai_result)
                made = '\n'.join(x or '' for x in (code_check.get('markdown'), overhead['markdown'], unit_prices['markdown'], unit_costs['markdown'], drawing_check.get('markdown'), earthwork_md, xsection_md, consistency_md, standard_md, actions_md))
                sources = [evidence.Source(d['name'], d['text']) for d in review_docs if d['text'].strip()] + [evidence.Source('프로그램 결과', made, True)]
                proofs = None if claims is None else evidence.check(claims, sources)
                evidence_md = '' if proofs is None and not any(c in ai_result for c in '🔴🟡') else evidence.report(proofs, [d['name'] for d in review_docs if d.get('file') and len(d['text'].strip()) < 10])
            except Exception as e:
                print(f"[Design Review] 근거 확인 실패: {type(e).__name__}")
                evidence_md, proofs = '- ⚠️ AI가 든 근거를 확인하는 중 오류가 나 건너뛰었습니다. 지적마다 원본을 확인하십시오.', []

        if not ai_result:
            # 원인을 구분해 알린다(크레딧 소진·키 문제 등은 사용자가 바로 조치할 수 있다)
            reason = ai_error.user_message if isinstance(ai_error, gemini_client.GeminiError) else None
            ai_result = "🔴 [오류]: " + (reason or "첨부파일 및 AI 분석 과정에서 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.")

        else:

            # 🚨 법조항 인용 검증 패스 (공용 헬퍼: verify_law_citations_via_search 참고).
            # 1차 생성은 도면(이미지) 첨부 때문에 구글 검색 그라운딩을 못 붙이는 구버전
            # SDK로 실행되어 법조항 번호를 AI 기억에만 의존해 답하므로, 여기서 실제 조문을
            # 검색해 검증/수정한다.
            _dr_stage(job_id, "보고서의 법 조항 인용을 실제 조문과 대조하는 중입니다")
            ai_result = report_date.fix(verify_law_citations_via_search(ai_result), review_day)

        final_text = annotate_unverified_citations(linkify_law_citations(ai_result))
        if not ai_result.startswith("🔴 [오류]"):
            final_text = kcsc_live.annotate(final_text, kcsc, '\n'.join([extracted_text_combined, additional_notes, drawing_check.get('markdown') or '', code_check.get('markdown') or '', overhead['markdown'] or '', unit_prices['markdown'], unit_costs['markdown'], guide['context'], standard_md]))
            final_text += '\n\n' + guides.footer(guide['used']) if guide['used'] else ''
        if proofs:
            final_text = evidence.mark(final_text, proofs)
        if evidence_md:
            evidence_md = '**AI 지적의 근거 확인** (원문 찾기와 계산은 프로그램)\n\n' + evidence_md + '\n\n---'
        final_text = '\n\n'.join(x for x in (evidence_md, final_text) if x)
        # 프로그램 검산 결과는 AI가 건드리지 않은 채 보고서 맨 앞에 붙인다(AI 호출이 실패해도 이 결과는 남는다).
        front = []
        scope_table, scope_rows = '', []
        try:
            for d in review_docs:
                d['used'] = {k: v for p in {'file_estimate': estimate_inputs, 'file_quantity': quantity_inputs}.get(d['category'], ()) if p['name'] == d['name'] for k, v in (p.get('used') or {}).items()}
            scope_rows = read_scope.collect(review_docs, code_check, drawing_check, earth_said, cross_said, report_scope, acted, not ai_result.startswith("🔴 [오류]"))
            if scope_rows:
                front.append("## 📂 서류를 어디까지 읽었나\n\n" + read_scope.front(scope_rows, ai_result.partition('🔴 [오류]: ')[2] if ai_result.startswith('🔴 [오류]') else ''))
                scope_table = "\n\n---\n\n## 📂 서류마다 읽은 범위\n\n" + read_scope.table(scope_rows)
        except Exception as e:
            print(f"[Design Review] 읽은 범위 정리 실패: {type(e).__name__}: {e}")
            front.append("## 📂 서류를 어디까지 읽었나\n\n- ⚠️ 읽은 범위를 정리하는 중 오류가 나 적지 못했습니다. 빠진 부분이 있을 수 있습니다.")
        try:
            missed = []
            if not priced:                                                     # 원가계산서를 다시 계산하지 않았거나 못 했어도 수량 차이의 직접비는 적는다
                try:
                    found = []
                    cost_sheet.collect(found, [], code_check.get('compare'), cost_changes)
                    finds += found
                except Exception as e:
                    print(f"[Design Review] 수량 차이 모으기 실패: {type(e).__name__}: {e}")
                    missed = ['🧮 수량 차이의 금액']
            broken = missed + findings.gather(finds, {'estimate': code_check, 'drawing': drawing_check, 'earthwork': earthwork_results, **raw})
            broken += findings.skipped({'🧮': code_check.get('markdown'), '💰': overhead['markdown'], '👷': unit_prices['markdown'], '🧾': unit_costs['markdown'], '🏗️': earthwork_md,
                                        '📐': f"{xsection_md}{drawing_check.get('markdown') or ''}", '📖': consistency_md, '📏': standard_md, '🗂️': actions_md})
            failed = ai_result.startswith("🔴 [오류]")
            front.insert(0, "## 📌 먼저 볼 것\n\n" + findings.report(finds, [] if failed else findings.ai_titles(ai_result), sum(bool(x['bad']) for x in scope_rows), list(dict.fromkeys(broken)), not failed))
        except Exception as e:
            print(f"[Design Review] 먼저 볼 것 정리 실패: {type(e).__name__}: {e}")
            front.insert(0, "## 📌 먼저 볼 것\n\n- ⚠️ 지적을 모으는 중 오류가 나 정리하지 못했습니다. 아래 점검 결과를 차례로 봐 주세요.")
        if code_check.get('markdown'):
            front.append("## 🧮 프로그램 검산·대조 결과 (AI 추정이 아닌 계산 결과)\n\n" + code_check['markdown'])
        if overhead['markdown']:
            front.append("## 💰 제비율·법정 경비 대조와 원가계산서 재계산 (프로그램 계산)\n\n" + overhead['markdown'])
        if unit_prices['markdown']:
            front.append("## 👷 노임단가·표준시장단가 대조 (프로그램 계산)\n\n" + unit_prices['markdown'])
        if unit_costs['markdown']:
            front.append("## 🧾 단가산출서(산근) 점검: 계산, 소규모 공사, 품셈 번호, 부피 환산 (프로그램 계산)\n\n" + unit_costs['markdown'])
        if earthwork_md:
            front.append(earthwork_md)
        if xsection_md:
            front.append(xsection_md)
        if drawing_check.get('markdown'):
            front.append("## 📐 도면 ↔ 물량산출서 ↔ 내역서 대조 (대조·계산은 프로그램, PDF 도면의 표만 AI가 옮겨 적음)\n\n" + drawing_check['markdown'])
        if consistency_md:
            front.append("## 📖 서류끼리 다르게 적힌 값 (옮겨 적기는 AI, 원문 확인·비교는 프로그램)\n\n" + consistency_md)
        if standard_md:
            front.append("## 📏 기준값 ↔ 설계값, 옛 기준 찾기 (대조는 프로그램, 그림으로 된 표만 AI가 옮겨 적음)\n\n" + standard_md)
        if actions_md:
            front.append("## 🗂️ VE·심의·자문 의견이 반영됐는지 (의견 옮겨 적기와 줄 고르기는 AI, 바뀐 값 확인은 프로그램)\n\n" + actions_md)
        if front:
            clash = standard_check.conflicts(standard_md, ai_result)
            warning = f"> ⚠️ **앞의 📏 대조표와 다릅니다: {', '.join(clash)}.** 대조표는 \"확인 필요\"인데 아래 AI 의견은 🟢(적정)로 적었습니다. 📏 대조표를 먼저 보고 원본을 확인하세요.\n\n" if clash else ""
            final_text = "\n\n---\n\n".join(front) + "\n\n---\n\n## 🤖 AI 설계도서 검토 의견\n\n" + AI_SECTION_NOTICE + "\n\n" + warning + final_text + scope_table

        JOBS[job_id] = {
            "status": "completed",
            "result": final_text
        }
    except Exception as e:
        print(f"run_design_review error: {type(e).__name__}: {e}")
        JOBS[job_id] = {
            "status": "error",
            "message": e.user_message if isinstance(e, gemini_client.GeminiError) else f"설계도서 검토 중 오류가 났습니다({type(e).__name__}). 잠시 후 다시 시도해 주세요."
        }
    finally:
        # 어떤 경우에도 업로드한 임시 파일은 서버에 남기지 않는다(개인정보·재산 정보가 들어 있을 수 있다)
        for info in saved_files.values():
            try:
                if os.path.exists(info['path']):
                    os.remove(info['path'])
            except Exception:
                pass

@app.route('/api/analyze/design_review', methods=['POST'])
def api_design_review():
    try:
        project_name = request.form.get('projectName', '설계도서 검토 프로젝트')
        project_domain = request.form.get('projectDomain', 'civil')
        review_modes_str = request.form.get('reviewModes', '[]')
        try:
            review_modes = json.loads(review_modes_str)
        except:
            review_modes = []
        additional_notes = request.form.get('additionalNotes', '')
        
        saved_files = {}
        import tempfile

        file_idx = 0
        for key in ['file_report', 'file_estimate', 'file_quantity', 'file_drawing']:
            file_objs = request.files.getlist(key)
            for file_obj in file_objs:
                if file_obj and file_obj.filename:
                    fname = file_obj.filename
                    ext = os.path.splitext(fname)[1]
                    fd, temp_path = tempfile.mkstemp(suffix=ext)
                    os.close(fd)
                    file_obj.save(temp_path)
                    saved_files[f"{key}_{file_idx}"] = {
                        'path': temp_path,
                        'name': fname,
                        'category': key
                    }
                    file_idx += 1

        job_id = str(uuid.uuid4())
        JOBS[job_id] = {"status": "processing"}
        
        thread = threading.Thread(
            target=run_design_review,
            args=(job_id, project_name, project_domain, review_modes, additional_notes, saved_files)
        )
        thread.daemon = True
        thread.start()
        
        return jsonify({"success": True, "jobId": job_id})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


# ----------------------------------------------------------------------------
# 부처별 실무 지침 문서함 (요청: "각부처지침은 api가없으니 따로 업로드해야해")
# KCSC API처럼 자동으로 못 가져오는 각 부처/발주기관 실무 지침·매뉴얼을 상시
# 보관해두는 곳. 설계도서 검토 실행 시 자동으로 반영된다.
#
# ⚠️ 등록/삭제는 사이트에서 하지 않는다(요청: "저기서 입력하는게 아니라 클로드
# 코드 여기서 입력하는거고"). 실제 파일 추가/삭제는 개발자가 Claude Code
# 세션에서 guideline_store.add_guideline()/delete_guideline()을 직접 호출해
# data/guidelines/에 반영한 뒤 git commit/push로 배포한다(Cloudtype은 재배포
# 시 디스크가 초기화되므로 로컬 작업 후 커밋이 필수). 사이트에는 지금 무엇이
# 등록돼 있는지 확인만 할 수 있는 조회 전용 API만 노출한다 - 인증 없는 공개
# 업로드/삭제 엔드포인트를 배포된 사이트에 열어두는 것 자체가 보안상 바람직
# 하지 않기도 해서, 이 결정이 그 문제도 함께 없애준다.
# ----------------------------------------------------------------------------
@app.route('/api/guidelines', methods=['GET'])
def api_list_guidelines():
    try:
        from guideline_store import list_guidelines
        return jsonify({"success": True, "data": list_guidelines() + guides.listing()})
    except Exception as e:
        return jsonify({"success": False, "message": str(e), "data": []})


# 「건설공사 사업관리방식 검토기준 및 업무수행지침」 제127조(착공신고서 검토 및 보고) 원문.
# 이 문서 자체는 682KB짜리라 fetch_local_law_data의 키워드 매칭에 맡기면 제127조가 잘려
# 나가거나 아예 안 걸릴 위험이 있어서, 착공서류 검토 기능에서는 해당 조문을 직접 프롬프트에
# 박아넣는다 (조문 원문은 data/laws/건설공사_사업관리방식_검토기준_및_업무수행지침.md 1856~1866행 확인).
COMMENCEMENT_CHECKLIST_ARTICLE = """
제127조(착공신고서 검토 및 보고) 공사감독자는 건설공사가 착공된 경우에는 시공자로부터 다음 각 호의 서류가 포함된 착공신고서를 제출받아 적정성 여부를 검토하여 7일 이내에 발주청에 보고하여야 한다.
  1. 현장기술인 지정신고서(현장관리조직, 현장대리인, 품질관리자, 안전관리자, 보건관리자)
  2. 건설공사 공정예정표
  3. 품질관리계획서 또는 품질시험계획서(실착공 전에 제출 가능) - 총공사비 규모 및 공종에 따라 작성대상 여부가 갈림(건설기술 진흥법령)
  4. 공사도급 계약서 사본 및 산출내역서
  5. 착공 전 사진
  6. 현장기술인 경력사항 확인서 및 자격증 사본
  7. 안전관리계획서(실착공 전에 제출 가능) - 건설기술 진흥법령상 일정 규모/공종 대상 공사에만 작성 의무
  8. 유해ㆍ위험방지계획서(실착공 전에 제출 가능) - 산업안전보건법령상 일정 규모/공종 대상 공사에만 작성 의무
  9. 노무동원 및 장비투입 계획서
  10. 관급자재 수급계획서
"""

# 실무에서 실제로 쓰이는 착공계 보완요청 체크리스트(발주청 실무 서식 참고, 사용자 제공).
# ⚠️ 주의: 이건 어디까지나 "실무에서 흔히 요구되는 세부 항목 목록"을 파악하기 위한 참고자료일
# 뿐이고, 여기 적힌 금액 기준·대상 여부는 특정 발주청의 내부 서식/판단일 수 있어 전국 공통이라는
# 보장이 없다. AI는 이 목록을 "무엇을 확인해야 하는지"의 힌트로만 쓰고, 실제 대상여부·기준금액
# 판단은 반드시 현행 법령(법/시행령/시행규칙)과 법제처 검색 결과를 최우선 근거로 삼아야 한다.
# (이 목록의 수치와 현행 법령이 다르면 법령이 맞다.)
COMMENCEMENT_PRACTICAL_REFERENCE = """
[참고용 - 실무 착공계 보완요청 세부 항목 예시 (금액·대상기준은 반드시 현행 법령으로 재검증할 것)]
1. 착공신고서 (감독관 경유)
2. 현장대리인(안전관리자) 신고서
3. 현장대리인(안전관리자) 재직증명서
4. 현장대리인 기술수첩 사본, 경력증명서 (예: 토목 초급기술자 3년 이상 등 등급별 경력기준 - 건설기술 진흥법령 확인)
5. 예정공정표
6. 착공내역서(산출내역서)
7. 안전보건관리계획서 (중대재해 처벌 등에 관한 법률 - 건설기술 진흥법상 "안전관리계획서"와는 별개의 문서이므로 혼동하지 말 것)
8. 산업안전보건관리비 사용계획서 (감독관 경유)
9. 환경보전비 사용계획서 (감독관 경유)
10. 품질관리(시험)비 계획서 (참고 기준: 토목 5억원 이상, 전문 2억원 이상 - 반드시 건설기술 진흥법령 원문으로 재확인)
11. 안전관리계획서 (건설기술 진흥법 - 안전관리비 계상 대상 공사인 경우 착공 시 계획서 제출)
12. 직접시공계획서, 예정공정표, 내역서 (전문공사(전기·소방·문화재 등)는 제출대상 아니고 종합공사만 대상인 경우가 있음 - 확인 필요)
13. 인원·장비 동원계획서 (참고 기준: 일정 금액 이상 - 재검증 필요)
14. 퇴직공제가입증명서 (건설근로자 고용개선법 - 참고 기준: 공사예정금액 1억원 이상)
15. 기술지도계약서 (재해예방 전문지도기관 - 산업안전보건법령, 참고 기준: 1억원 이상)
16. 건설기계대여보증서 (건설기계관리법 - 참고 기준: 1억원 이상 또는 5개월 이상 공사, 보증서 발급대상 여부 확인 필요)
17. 고용·산재보험 가입 증명서
18. 노무비 구분관리 및 지급확인제 관련 서류 (건설산업기본법 - 대상/제외 여부에 따라 합의서 또는 적용제외 확인서)
"""

# 위 COMMENCEMENT_CHECKLIST_ARTICLE/COMMENCEMENT_PRACTICAL_REFERENCE의 18개 항목이 실제로
# 근거로 삼는 법령/키워드 목록. run_commencement_review()가 법제처에서 조문 원문(부칙 포함)을
# 가져올 때 이 목록을 그대로 쓴다. 체크리스트 바로 옆에 둬서, 위 두 상수를 고쳐 서류 종류나
# 근거 법령이 바뀌면 이 목록도 같이 봐야 한다는 걸 눈에 띄게 한다(따로 떨어진 곳에 있으면
# 한쪽만 고치고 잊어버리기 쉽다).
COMMENCEMENT_LAW_NAMES = [
    '건설기술 진흥법',
    '중대재해 처벌 등에 관한 법률',
    '산업안전보건법',
    '건설산업기본법',
    '건설근로자의 고용개선 등에 관한 법률',
]
COMMENCEMENT_TOPIC_KEYWORDS = [
    '안전관리계획', '품질관리', '품질시험계획', '유해위험방지계획서', '안전보건관리체계',
    '공사금액', '퇴직공제', '기술지도', '건설기계 대여', '노무비',
]


def run_commencement_review(job_id, project_name, contract_amount, total_cost, additional_notes, saved_files):
    try:
        import os

        extracted_text_combined, book_texts = "", []
        uploaded_genai_files = []

        for file_key, file_info in saved_files.items():
            path = file_info['path']
            fname = file_info['name']
            if os.path.exists(path):
                try:
                    gfile = upload_file_for_gemini(path, display_name=fname)
                    uploaded_genai_files.append(gfile)
                except Exception as e:
                    print(f"genai upload failed for {fname}: {e}")

                try:
                    if path.lower().endswith(('.xlsx', '.xls')):             # 운영 서버에는 openpyxl 이 없다
                        book = f"\n[엑셀: {fname}]\n{extract_text_from_file(path)}\n"
                        extracted_text_combined += book
                        book_texts.append(book)
                    elif path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
                        pass                                                 # 그림은 첨부로만 준다(글로 열면 깨진 글자가 들어간다)
                    elif path.lower().endswith('.pdf'):
                        import fitz
                        doc = fitz.open(path)
                        for page in doc:
                            extracted_text_combined += page.get_text() + "\n"
                        doc.close()
                    else:
                        with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                            extracted_text_combined += f.read() + "\n"
                except Exception as e:
                    print(f"Text extraction failed for {fname}: {e}")

                try:
                    os.remove(path)
                except:
                    pass

        # 3개 조건부 서류(품질관리계획서/안전관리계획서/유해위험방지계획서) 등 대상 여부 판단을 돕기
        # 위해 법제처 실시간 검색 컨텍스트를 확보 (없으면 프롬프트 지시대로 "확인 필요"로 처리됨).
        #
        # get_mcp_context_sync(자유 텍스트 질의)는 LLM이 질의에서 법령명을 최대 4개까지
        # "추측"해서 뽑아오는 범용 경로라 호출마다 결과가 달라질 수 있다(실사용 중 발견:
        # 같은 질의를 반복해도 어떤 때는 중대재해처벌법이 뽑히고 어떤 때는 안 뽑힘 -> 뽑히지
        # 않은 호출에서는 이미 끝난 유예기간을 여전히 적용 중이라고 오판). 착공계 검토는
        # 18개 세부 항목의 근거 법령이 항상 COMMENCEMENT_LAW_NAMES로 고정돼 있으므로, 추측에
        # 맡기지 않고 search_laws_with_text를 직접 고정 목록으로 호출해 매번 빠짐없이 원문
        # (부칙 포함)을 가져온다.
        #
        # 다만 get_mcp_context_sync를 통째로 안 쓰면 그게 같이 하던 판례/자치법규(조례)
        # 검색도 같이 빠진다 - 착공서류 요건에 지자체 조례가 추가 규정을 두는 경우가 있어
        # (실사용 중 다른 기능에서 이미 확인된 패턴) 이건 그대로 유지해야 한다. 그리고 이
        # 다섯 항목(법령 원문/판례/조례) 각각을 개별 try/except로 감싼다 - 하나라도
        # 전체를 감싸는 try 없이 예외를 던지면 착공계 검토 작업 전체가 통째로 실패하는
        # 사고로 이어지기 때문(실사용 중 발견: 예전엔 get_mcp_context_sync 내부에서
        # 이 조회 하나하나를 개별적으로 감쌌었는데, 이 함수를 우회하면서 그 보호가 같이
        # 사라졌었음).
        from moleg_mcp import search_laws_with_text, search_precedents_by_keyword, search_ordinance
        from korea_regions import find_jurisdiction_in_text

        moleg_sections = []
        try:
            law_text = search_laws_with_text(COMMENCEMENT_LAW_NAMES, COMMENCEMENT_TOPIC_KEYWORDS)
            if law_text:
                moleg_sections.append(law_text)
        except Exception as e:
            moleg_sections.append(f"[법령 원문 조회 실패: {e}]")

        try:
            precedent_text = search_precedents_by_keyword("착공신고")
            if precedent_text and not precedent_text.startswith("No precedents found"):
                moleg_sections.append(f"[판례 검색 결과: '착공신고']\n{precedent_text}")
        except Exception as e:
            print(f"[Commencement Review] 판례 검색 실패(계속 진행): {e}")

        try:
            jurisdiction = find_jurisdiction_in_text(f"{project_name} {additional_notes or ''}")
            if jurisdiction:
                ordinance_text = search_ordinance(f"{jurisdiction} 착공")
                if ordinance_text and not ordinance_text.startswith("No ordinances found"):
                    moleg_sections.append(f"[자치법규(조례) 검색 결과: '{jurisdiction} 착공']\n{ordinance_text}")
        except Exception as e:
            print(f"[Commencement Review] 자치법규 검색 실패(계속 진행): {e}")

        moleg_context = "\n\n".join(moleg_sections)

        # 모델은 gemini_client에 고정된 순서(기본 pro -> flash)로 시도한다.

        system_instruction = """
        당신은 대한민국 공공발주 건설공사의 공사감독관(감독자) 업무를 보좌하는 최고 수준의 전문가입니다.
        「건설공사 사업관리방식 검토기준 및 업무수행지침」 제127조에 따라, 시공자가 제출한 착공신고서
        첨부서류를 검토하여 발주청 보고(제출일로부터 7일 이내) 전에 문제를 찾아내는 것이 당신의 임무입니다.

        [자료 우선순위 - 반드시 지킬 것]
        0. 🚨 [최우선] 서류 대상 여부·기준 금액·근거 조항을 판단할 때는 항상 "현행 법령(법률·시행령·
           시행규칙)"이 최우선 근거입니다. [건설공사 사업관리방식 검토기준 및 업무수행지침 - 근거 조문],
           [법제처 실시간 검색 컨텍스트], [로컬 법령 데이터베이스]에 있는 현행 법령 내용을 최우선으로
           삼으십시오. 아래 [실무 참고 체크리스트]는 어떤 서류들을 챙겨야 하는지 "빠짐없이 훑어보기
           위한 참고 목록"일 뿐이며, 그 안의 금액 기준이나 대상 여부 서술은 특정 발주청의 내부 관행일
           수 있어 전국 공통이라는 보장이 없습니다. 참고 체크리스트의 수치가 실제 법령 검색 결과와
           다르면 반드시 법령 쪽을 따르고, 그 사실을 검토의견에 명시하십시오. 법령으로 확인이 안 되면
           참고 체크리스트의 수치를 "실무 관행상 참고치이며 발주청 재확인 필요"라고 표시하여 인용만
           하고 확정 판단에는 쓰지 마십시오.

        [검토 원칙]
        1. 제127조의 10개 대분류와 [실무 참고 체크리스트]의 세부 항목을 함께 참고하여, 아래 [출력 형식]의
           18개 세부 항목 전부를 하나씩 대조하고 첨부된 서류들 중 어느 항목에 해당하는지 판단하세요.
        2. "안전보건관리계획서"(중대재해처벌법 근거)와 "안전관리계획서"(건설기술 진흥법 근거)는 근거
           법령이 다른 별개의 문서이니 절대 혼동하거나 하나로 합쳐 다루지 마십시오.
        3. 품질관리(시험)비계획서, 안전관리계획서, 유해위험방지계획서, 인원·장비 동원계획서,
           퇴직공제가입증명서, 기술지도계약서, 건설기계대여보증서, 노무비구분관리 서류는 공사금액·
           공종·기간 규모에 따라 애초에 작성 의무가 없을 수도 있는 조건부 서류입니다. 제공된
           [공사 정보]와 현행 법령 근거로 대상 여부를 판단하되, 근거가 불충분하면 절대 추측하지
           말고 반드시 "확인 필요"로 표시하고 그 이유(어떤 법령·기준을 직접 확인해야 하는지)를 적으세요.
        4. 서류가 실제로 첨부됐다면 내용의 정합성도 검토하세요 (예: 공사도급 계약서의 금액·공사기간이
           산출내역서 합계·공정예정표와 일치하는지, 현장기술인 자격증 사본과 경력확인서의 인적사항이
           일치하는지, 서명·날인 누락 여부 등).
        5. 판단 근거(법조항, 고시명 등)를 반드시 명시하고, 근거 없이 결론만 내리지 마십시오.
        6. 실무 공문서체로, 감독관이 그대로 발주청 보고서에 옮겨쓸 수 있는 수준으로 작성하세요.
        7. ⚖️ [법령 인용은 항상 링크로 - 예외 없음] 검토의견, 종합 의견, 보완 지시사항, 법령 확인이
           필요한 항목 등 본문 어디에서든 법령명이나 조항 번호를 언급할 때는 절대 맨 텍스트로 쓰지
           말고, 반드시 아래 형식의 마크다운 링크로 작성하여 클릭 가능하게 만드십시오. (표 안의
           "검토의견" 칸에서도 동일하게 적용합니다.)
           - 법률/시행령/시행규칙(예: ~법, ~법 시행령, ~법 시행규칙):
             `[법령명 제X조](https://www.law.go.kr/법령/법령명/제X조)`
           - 고시/훈령/예규/지침/기준(예: 「건설공사 사업관리방식 검토기준 및 업무수행지침」):
             `[행정규칙명 제X조](https://www.law.go.kr/행정규칙/행정규칙명/제X조)`
           (법령명·조문 사이 띄어쓰기는 그대로 유지하고, URL을 직접 인코딩하지 마십시오.)
        8. 🚨 [사업 특성 창작 절대 금지] [법제처 실시간 검색 컨텍스트]에는 법령이 정한 대상 공사의
           "종류 목록"(예: 터널 공사, 폭발물을 사용하는 공사 등)이 예시로 함께 검색될 수 있습니다.
           이건 법령상 일반적인 분류 기준일 뿐, 이번 사업이 그 종류에 해당한다는 뜻이 절대 아닙니다.
           [공사 기본 정보]의 "추가 참고사항"이나 첨부파일에 사용자가 직접 명시하지 않은 공사 특성
           (터널·발파·굴착 깊이 등)을 마치 이 사업의 실제 특성인 것처럼 단정하거나 인용하지 마십시오.
           공종/규모 정보가 부족해서 대상 여부를 판단할 수 없다면, 정직하게 "제공된 정보만으로는
           판단할 수 없으므로 실제 공종·규모를 확인해야 한다"고만 쓰십시오.

        [출력 형식 - 반드시 마크다운 표로 작성. "검토의견" 칸에 법령을 쓸 때도 위 7번 링크 형식을 지키세요]
        ### 착공신고서 검토 결과표
        | 번호 | 서류명 | 대상여부 | 제출여부 | 검토의견 |
        |---|---|---|---|---|
        (아래 18개 세부 항목 전부를 순서대로 다루되, 서류명은 실제 문맥에 맞게 다듬어도 됩니다:
        1.착공신고서(감독관 경유) 2.현장대리인(안전관리자) 신고서 3.현장대리인(안전관리자) 재직증명서
        4.현장대리인 기술수첩 사본·경력증명서 5.예정공정표 6.착공내역서(산출내역서)
        7.안전보건관리계획서(중대재해처벌법) 8.산업안전보건관리비 사용계획서(감독관 경유)
        9.환경보전비 사용계획서(감독관 경유) 10.품질관리(시험)비계획서 11.안전관리계획서(건설기술진흥법)
        12.직접시공계획서 등 13.인원·장비 동원계획서 14.퇴직공제가입증명서 15.기술지도계약서
        16.건설기계대여보증서 17.고용·산재보험 가입증명서 18.노무비구분관리 관련 서류)

        표 다음에 아래 섹션을 이어서 작성하세요:
        ### 종합 의견
        ### 보완 지시가 필요한 사항 (시공자에게 문서로 보완 요청할 항목)
        ### 발주청 보고 시 유의사항
        ### 법령 확인이 필요한 항목 (참고 체크리스트 수치와 법령 검색결과가 다르거나, 법령으로 확정 못한 항목만 모아서 명시)
        """

        prompt = f"""
        [공사 기본 정보]
        - 사업명(공사명): {project_name}
        - 도급액(공사금액): {contract_amount or '미기재'}
        - 총공사비(추정): {total_cost or '미기재'}
        - 추가 참고사항: {additional_notes or '없음'}

        [건설공사 사업관리방식 검토기준 및 업무수행지침 - 근거 조문 (법정 최우선 근거)]
        {COMMENCEMENT_CHECKLIST_ARTICLE}

        {COMMENCEMENT_PRACTICAL_REFERENCE}

        [법제처 실시간 검색 컨텍스트 - 현행 법령 확인용. ⚠️ 다만 법령이 정한 대상 공사의 "종류 목록"
        (예: 터널 공사, 폭발물을 사용하는 공사 등)이 예시로 함께 검색될 수 있는데, 이는 일반적인 분류
        기준일 뿐 이 사업의 실제 특성이 아닙니다. "터널", "발파" 등이 언급되어도 이번 사업이 그렇다는
        뜻은 아닙니다.]
        {moleg_context}

        [첨부파일에서 추출한 텍스트 일부]
        {extracted_text_combined[:25000]}

        위 자료를 바탕으로 착공신고서 검토 결과표와 종합 의견을 작성해 주십시오.
        """

        ask = system_instruction + "\n\n" + prompt
        attached, ask, _dropped = review_input.fit_books([gemini_file_part(g) for g in uploaded_genai_files], ask, book_texts, gemini_client.count_tokens)
        content_payload = attached + [ask]

        ai_result = reason = ""
        try:
            response, _used = gemini_client.generate_with_fallback(
                content_payload, temperature=LEGAL_GEN_CONFIG["temperature"], label="착공계 검토")
            ai_result = response.text
        except Exception as e:
            print(f"[Commencement Review] 모든 모델 실패: {e}")
            reason = e.user_message if isinstance(e, gemini_client.GeminiError) else ""

        if not ai_result:
            ai_result = "🔴 [오류]: " + (reason or "첨부파일 및 AI 분석 과정에서 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.")

        JOBS[job_id] = {
            "status": "completed",
            "result": annotate_unverified_citations(linkify_law_citations(ai_result))
        }
    except Exception as e:
        print(f"run_commencement_review error: {e}")
        JOBS[job_id] = {
            "status": "error",
            "message": str(e)
        }

@app.route('/api/analyze/commencement_review', methods=['POST'])
def api_commencement_review():
    try:
        project_name = request.form.get('projectName', '착공서류 검토')
        contract_amount = request.form.get('contractAmount', '')
        total_cost = request.form.get('totalCost', '')
        additional_notes = request.form.get('additionalNotes', '')

        saved_files = {}
        import tempfile

        file_idx = 0
        for file_obj in request.files.getlist('files'):
            if file_obj and file_obj.filename:
                fname = file_obj.filename
                ext = os.path.splitext(fname)[1]
                fd, temp_path = tempfile.mkstemp(suffix=ext)
                os.close(fd)
                file_obj.save(temp_path)
                saved_files[f"file_{file_idx}"] = {
                    'path': temp_path,
                    'name': fname
                }
                file_idx += 1

        if not saved_files:
            return jsonify({"success": False, "message": "착공계 관련 서류를 하나 이상 첨부해주세요."}), 400

        job_id = str(uuid.uuid4())
        JOBS[job_id] = {"status": "processing"}

        thread = threading.Thread(
            target=run_commencement_review,
            args=(job_id, project_name, contract_amount, total_cost, additional_notes, saved_files)
        )
        thread.daemon = True
        thread.start()

        return jsonify({"success": True, "jobId": job_id})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


# ----------------------------------------------------------------------------
# 사업수행능력평가(PQ) 점수 산정 (요청: "사업수행능력평가 점수 매기는걸 만들고싶어")
# 점수는 pq_engine이 고시 [별표]대로 결정적으로 계산한다. AI(pq_extract)는 서류에서 입력값을
# 뽑아 화면에 채워줄 뿐이고, 사람이 확인·수정한 값만 계산에 들어간다.
# ----------------------------------------------------------------------------
PQ_PLANNED = []


# ---------------------------------------------------------------------------
# 적격심사(지방자치단체 입찰시 낙찰자 결정기준) - PQ 점수를 받아 종합평점을 계산하고 낙찰자를 정한다(award_engine.py).
# PQ 점수와 마찬가지로 AI는 점수를 만들지 않는다. 규정 값은 award_specs/*.json에 조항 번호와 함께 있다.
# ---------------------------------------------------------------------------
@app.route('/award')
def award_page():
    # 적격심사는 사업수행능력평가 점수 산정 화면의 6단계로 합쳐졌다. 예전 주소로 들어오면 그 화면으로 보낸다.
    return redirect('/pq_score#award')


@app.route('/api/award/spec/<spec_id>', methods=['GET'])
def api_award_spec(spec_id):
    try:
        return jsonify({"success": True, "spec": award_engine.load_spec(spec_id)})
    except KeyError:
        return jsonify({"success": False, "message": "존재하지 않는 평가기준입니다."}), 404


@app.route('/api/award/evaluate', methods=['POST'])
def api_award_evaluate():
    try:
        data = request.get_json(silent=True) or {}
        result = award_engine.evaluate(data.get('spec_id', ''), data.get('project') or {}, data.get('bidders') or [])
        return jsonify({"success": True, "result": result})
    except award_engine.AwardInputError as e:
        return jsonify({"success": False, "message": str(e)}), 400
    except KeyError:
        return jsonify({"success": False, "message": "존재하지 않는 평가기준입니다."}), 404
    except Exception as e:
        print(f"[award] evaluate error: {type(e).__name__}: {e}")
        return jsonify({"success": False, "message": f"종합평점 계산 중 오류: {e}"}), 500


@app.route('/api/award/required_price', methods=['POST'])
def api_award_required_price():
    """용역비(추정가격·예정가격)와 PQ 점수 등을 알 때 입찰가격을 얼마로 써야 적격심사를 통과하는지 거꾸로 계산한다."""
    try:
        data = request.get_json(silent=True) or {}
        result = award_reverse.required_price(data.get('spec_id', ''), data.get('project') or {}, data.get('bidders') or [])
        return jsonify({"success": True, "result": result})
    except award_engine.AwardInputError as e:
        return jsonify({"success": False, "message": str(e)}), 400
    except KeyError:
        return jsonify({"success": False, "message": "존재하지 않는 평가기준입니다."}), 404
    except Exception as e:
        print(f"[award] required_price error: {type(e).__name__}: {e}")
        return jsonify({"success": False, "message": f"입찰가격 계산 중 오류: {e}"}), 500


@app.route('/pq_score')
def pq_score_page():
    return render_template('pq_score.html')


@app.route('/api/pq/specs', methods=['GET'])
def api_pq_specs():
    return jsonify({"success": True, "ready": pq_engine.list_specs(), "planned": PQ_PLANNED})


@app.route('/api/pq/spec/<spec_id>', methods=['GET'])
def api_pq_spec(spec_id):
    try:
        return jsonify({"success": True, "spec": pq_engine.load_spec(spec_id)})
    except KeyError:
        return jsonify({"success": False, "message": "존재하지 않는 평가기준입니다."}), 404


@app.route('/api/pq/score', methods=['POST'])
def api_pq_score():
    try:
        data = request.get_json(silent=True) or {}
        bidders = data.get('bidders') or []
        if not isinstance(bidders, list) or not bidders:
            return jsonify({"success": False, "message": "입찰사를 1개 이상 입력해 주세요."}), 400
        if len(bidders) > 40:
            return jsonify({"success": False, "message": "입찰사는 최대 40개까지 한 번에 평가할 수 있습니다."}), 400
        result = pq_engine.evaluate(data.get('spec_id', ''), data.get('project') or {}, bidders, data.get('table_overrides'))
        return jsonify({"success": True, "result": result})
    except pq_engine.OverrideError as e:
        return jsonify({"success": False, "message": f"구간표 입력 오류: {e}"}), 400
    except KeyError:
        return jsonify({"success": False, "message": "존재하지 않는 평가기준입니다."}), 404
    except Exception as e:
        print(f"[PQ] score error: {type(e).__name__}: {e}")
        return jsonify({"success": False, "message": f"점수 계산 중 오류: {e}"}), 500


def run_pq_extract(job_id, spec_id, project, bidder_name, saved_files):
    try:
        import os
        spec = pq_engine.load_spec(spec_id)

        parts, texts, book_texts = [], "", []
        for info in saved_files:
            path, fname = info['path'], info['name']
            if not os.path.exists(path):
                continue
            try:
                parts.append(gemini_file_part(upload_file_for_gemini(path, display_name=fname)))
            except Exception as e:
                print(f"[PQ extract] 파일 업로드 실패 {fname}: {e}")
            try:
                text = extract_text_from_file(path) or ""
                texts += f"\n[파일: {fname}]\n" + text[:60000]
                if review_input.is_book(path):
                    book_texts.append(f"\n[파일: {fname}]\n" + text)
            except Exception as e:
                print(f"[PQ extract] 텍스트 추출 실패 {fname}: {e}")
            try:
                os.remove(path)
            except Exception:
                pass

        prompt = pq_extract.build_prompt(spec, project, bidder_name)
        pq_text = prompt + "\n\n[서류에서 추출한 텍스트(참고)]\n" + texts[:120000]
        parts, pq_text, dropped = review_input.fit_books(parts, pq_text, book_texts, gemini_client.count_tokens)
        payload = parts + [pq_text]
        try:
            response, _ = gemini_client.generate_with_fallback(
                payload, models=[gemini_client.main_model(), gemini_client.fast_model()], temperature=0, json_mode=True, label="PQ 서류 추출")
        except Exception as e:
            raise Exception(f"AI 추출에 실패했습니다: {e}")

        inputs, evidence, notes = pq_extract.parse_response(spec, project, response.text)
        if dropped:
            notes = list(notes or []) + ['엑셀이 너무 커서 앞부분만 글로 읽었습니다. 빠진 값이 있는지 확인해 주세요.']
        JOBS[job_id] = {"status": "completed", "result": {"inputs": inputs, "evidence": evidence, "notes": notes}}
    except Exception as e:
        print(f"[PQ extract] error: {type(e).__name__}: {e}")
        JOBS[job_id] = {"status": "error", "message": str(e)}


@app.route('/api/pq/extract', methods=['POST'])
def api_pq_extract():
    try:
        import tempfile
        spec_id = request.form.get('spec_id', '')
        try:
            pq_engine.load_spec(spec_id)
        except KeyError:
            return jsonify({"success": False, "message": "존재하지 않는 평가기준입니다."}), 404
        try:
            project = json.loads(request.form.get('project', '{}'))
        except Exception:
            project = {}
        saved = []
        for file_obj in request.files.getlist('files'):
            if file_obj and file_obj.filename:
                ext = os.path.splitext(file_obj.filename)[1]
                fd, temp_path = tempfile.mkstemp(suffix=ext)
                os.close(fd)
                file_obj.save(temp_path)
                saved.append({'path': temp_path, 'name': file_obj.filename})
        if not saved:
            return jsonify({"success": False, "message": "추출할 서류 파일을 하나 이상 첨부해 주세요."}), 400

        job_id = str(uuid.uuid4())
        JOBS[job_id] = {"status": "processing"}
        thread = threading.Thread(
            target=run_pq_extract,
            args=(job_id, spec_id, project if isinstance(project, dict) else {},
                  request.form.get('bidder_name', ''), saved))
        thread.daemon = True
        thread.start()
        return jsonify({"success": True, "jobId": job_id})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@app.route('/api/pq/extract_status/<job_id>', methods=['GET'])
def api_pq_extract_status(job_id):
    if job_id not in JOBS:
        return jsonify({"status": "error", "message": "존재하지 않는 작업입니다."}), 404
    info = JOBS[job_id]
    if info.get("status") == "completed":
        del JOBS[job_id]
        return jsonify({"status": "completed", "result": info.get("result")})
    if info.get("status") == "error":
        del JOBS[job_id]
        return jsonify({"status": "error", "message": info.get("message", "알 수 없는 오류")})
    return jsonify({"status": "processing"})


# ---------------------------------------------------------------- 편입 필지 지도: 필지 경계(연속지적도) 조회
_PARCEL_GEOM_CACHE = {}          # pnu -> GeoJSON Feature (경계는 거의 안 바뀌므로 프로세스 동안 보관, 찾은 것만)
_PARCEL_GEOM_CACHE_MAX = 3000
PARCEL_GEOM_MAX_PNUS = 80


def _vworld_data_domain():
    """req/data 호출에 쓸 도메인. 로컬 개발 서버(localhost)는 등록 도메인이 아니라 INCORRECT_KEY가 나므로 배포 주소로 바꿔 부른다."""
    d = _vworld_domain()
    host = d.split(':')[0].replace('http://', '').replace('https://', '')
    return _VWORLD_DOMAIN_FALLBACK if host in ('localhost', '127.0.0.1', '[::1]') or host.endswith('.localhost') else d


def fetch_parcel_feature(pnu, domain):
    """필지 하나의 경계. (Feature 또는 None, 오류 문장 또는 None). 연속지적도(LP_PA_CBND_BUBUN)를 조회한다."""
    if pnu in _PARCEL_GEOM_CACHE:
        return _PARCEL_GEOM_CACHE[pnu], None
    try:
        res = requests.get("https://api.vworld.kr/req/data", params={
            "service": "data", "request": "GetFeature", "data": "LP_PA_CBND_BUBUN", "key": VWORLD_KEY.strip(), "domain": domain,
            "attrFilter": f"pnu:=:{pnu}", "geometry": "true", "crs": "EPSG:4326", "format": "json", "size": "5"}, timeout=10).json()
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    resp = res.get('response', {}) if isinstance(res, dict) else {}
    status = resp.get('status')
    if status == 'NOT_FOUND':
        return None, None
    if status != 'OK':
        return None, (resp.get('error') or {}).get('text') or str(status)
    feats = (((resp.get('result') or {}).get('featureCollection') or {}).get('features')) or []
    if not feats:
        return None, None
    f = feats[0]
    p = f.get('properties') or {}
    feat = {"type": "Feature", "geometry": f.get('geometry'),
            "properties": {"pnu": p.get('pnu') or pnu, "jibun": p.get('jibun', ''), "addr": p.get('addr', ''), "jiga": p.get('jiga', '')}}
    if len(_PARCEL_GEOM_CACHE) >= _PARCEL_GEOM_CACHE_MAX:
        _PARCEL_GEOM_CACHE.clear()
    _PARCEL_GEOM_CACHE[pnu] = feat
    return feat, None


@app.route('/api/parcel_geometry')
def api_parcel_geometry():
    """?pnu=<19자리>,<19자리>... -> {success, features:[GeoJSON Feature], missing:[지적도에서 못 찾은 pnu], errors:[{pnu, message}]}.
    편입 필지 지도(static/parcel_map.js)가 쓴다. 필지 경계를 서버가 대신 받아 오므로 브라우저에서 VWorld 도메인 인증을 신경 쓸 필요가 없다."""
    import re as _re
    from concurrent.futures import ThreadPoolExecutor
    pnus = []
    for p in (request.args.get('pnu', '') or '').split(','):
        p = p.strip()
        if p and p not in pnus:
            pnus.append(p)
    if not pnus:
        return jsonify({"success": False, "message": "pnu가 없습니다."}), 400
    if len(pnus) > PARCEL_GEOM_MAX_PNUS:
        return jsonify({"success": False, "message": f"한 번에 {PARCEL_GEOM_MAX_PNUS}개까지 조회할 수 있습니다."}), 400
    bad = [p for p in pnus if not _re.fullmatch(r'\d{19}', p)]
    if bad:
        return jsonify({"success": False, "message": f"필지 고유번호(PNU, 숫자 19자리) 형식이 아닙니다: {bad[0]}"}), 400
    domain = _vworld_data_domain()
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(lambda p: fetch_parcel_feature(p, domain), pnus))
    features, missing, errors = [], [], []
    for p, (feat, err) in zip(pnus, results):
        if feat:
            features.append(feat)
        elif err:
            errors.append({"pnu": p, "message": err})
        else:
            missing.append(p)
    return jsonify({"success": True, "features": features, "missing": missing, "errors": errors})


# ---------------------------------------------------------------- 내역서·설명서·도면 -> 주요 사업 내용 및 목적 (법규 검토 입력)
PROJECT_DOCS_MAX_FILES = 6


def run_project_docs(job_id, saved, project_type, project_name):
    """올린 내역서·설명서·도면에서 글을 뽑아 AI가 "주요 사업 내용 및 목적"을 정리한다. 임시 파일은 끝나면 모두 지운다.
    도면(draw): DXF는 글자·치수를 뽑아 글로 보내고, PDF·이미지는 AI가 그림을 직접 보도록 파일째 첨부한다(PDF는 글자도 함께).
    결과: {text, files:[{name, role, kind, truncated, scanned}], notes:[사용자에게 알릴 말]}"""
    import project_docs
    import tempfile
    extra_temps = []
    try:
        files, notes, bill, spec, draw, parts, scanned_names, draw_names = [], [], [], [], [], [], [], []
        JOBS[job_id] = {"status": "processing", "stage": "올린 서류에서 글자 읽는 중"}
        for info in saved:
            path, fname, role = info['path'], info['name'], info['role']
            try:
                doc = project_docs.read_document(path, fname)
            except project_docs.UnsupportedDoc as e:
                notes.append(str(e))
                continue
            except Exception as e:
                print(f"[project_docs] 읽기 실패 {fname}: {type(e).__name__}: {e}")
                notes.append(f'"{fname}"을 읽는 중 오류가 났습니다. 다른 형식으로 저장해 다시 올려 주세요.')
                continue
            files.append({'name': fname, 'role': role, 'kind': doc['kind'], 'truncated': doc['truncated'], 'scanned': doc['scanned']})
            if doc['truncated']:
                notes.append(f'"{fname}"은 길어서 앞부분만 읽었습니다.' if doc['kind'] != 'xlsx' else f'"{fname}"은 길어서 앞부분(총괄·집계 시트 우선)만 읽었습니다.')
            is_image = doc['kind'] in ('png', 'jpg', 'jpeg', 'webp')
            visual = role == 'draw' and (doc['kind'] == 'pdf' or is_image)       # 도면 PDF·이미지는 그림을 직접 보게 한다
            if visual or doc['scanned']:
                send_path = path
                try:
                    if doc['kind'] == 'pdf':
                        fd, trimmed = tempfile.mkstemp(suffix='.pdf')
                        os.close(fd)
                        extra_temps.append(trimmed)
                        total, kept = project_docs.trim_pdf(path, trimmed)
                        if kept < total:
                            send_path = trimmed
                            full_text = '' if doc['scanned'] else '(글자는 전체에서 읽었습니다)'
                            notes.append(f'"{fname}"은 {total}쪽이라 AI가 그림을 보는 것은 앞의 {kept}쪽까지입니다{full_text}. 나머지가 필요하면 그 쪽만 따로 올려 주세요.')
                    parts.append(gemini_file_part(upload_file_for_gemini(send_path, display_name=fname)))
                    (draw_names if role == 'draw' else scanned_names).append(fname)
                    if doc['scanned'] and not is_image:
                        notes.append(f'"{fname}"은 스캔본(이미지) PDF로 보여 AI가 파일을 직접 읽었습니다(글자 인식 오류가 있을 수 있으니 확인하세요).')
                    elif is_image:
                        notes.append(f'"{fname}"은 이미지라 AI가 직접 보고 읽었습니다(글자 인식 오류가 있을 수 있으니 확인하세요).')
                except Exception as e:
                    print(f"[project_docs] 파일 업로드 실패 {fname}: {e}")
                    notes.append(f'"{fname}"을 AI에 올리지 못했습니다' + (' (글자도 뽑지 못한 파일입니다). 글자가 선택되는 PDF로 올려 주세요.' if doc['scanned'] else '. 글자만으로 정리합니다.'))
            if doc['text'].strip():
                target = draw if role == 'draw' else (bill if role == 'bill' else spec)
                target.append(f"[파일: {fname}]\n{doc['text']}")
        if not files:
            raise Exception(' '.join(notes) or '읽을 수 있는 서류가 없습니다.')
        if not (bill or spec or draw or parts):
            raise Exception(' '.join(notes) or '서류에서 글자를 찾지 못했습니다.')

        JOBS[job_id] = {"status": "processing", "stage": "AI가 서류를 읽고 사업 내용 정리 중"}
        prompt = project_docs.build_prompt(project_type, '\n\n'.join(bill)[:60000], '\n\n'.join(spec)[:60000], scanned_names, project_name,
                                           draw_text='\n\n'.join(draw)[:40000], draw_names=draw_names)
        try:
            response, _ = gemini_client.generate_with_fallback(
                parts + [prompt], models=[gemini_client.fast_model(), gemini_client.main_model()], temperature=0.2, label="사업 서류 정리")
        except Exception as e:
            raise Exception(f"AI가 서류를 정리하지 못했습니다: {e}")
        text = (response.text or '').strip()
        for fence in ('```text', '```markdown', '```'):
            if text.startswith(fence):
                text = text[len(fence):]
        if text.endswith('```'):
            text = text[:-3]
        text = text.strip()
        if not text:
            raise Exception('AI가 빈 결과를 돌려주었습니다. 잠시 후 다시 시도해 주세요.')
        JOBS[job_id] = {"status": "completed", "result": {"text": text, "files": files, "notes": notes}}
    except Exception as e:
        print(f"[project_docs] error: {type(e).__name__}: {e}")
        JOBS[job_id] = {"status": "error", "message": str(e)}
    finally:
        for p in [i['path'] for i in saved] + extra_temps:
            try:
                os.remove(p)
            except Exception:
                pass


@app.route('/api/project_docs/start', methods=['POST'])
def api_project_docs_start():
    """내역서(bill)·설명서(spec)·도면(draw) 파일을 받아 읽기 작업을 시작한다. 진행·결과는 /api/analyze/status/<job_id>로 확인한다."""
    import tempfile
    saved = []
    try:
        if not GEMINI_KEY:
            return jsonify({"success": False, "message": "Gemini API 키가 설정되지 않았습니다."}), 500
        for field in ('bill', 'spec', 'draw'):
            for f in request.files.getlist(field):
                if f and f.filename:
                    if len(saved) >= PROJECT_DOCS_MAX_FILES:
                        raise ValueError(f'파일은 한 번에 {PROJECT_DOCS_MAX_FILES}개까지 올릴 수 있습니다.')
                    ext = os.path.splitext(f.filename)[1]
                    fd, temp_path = tempfile.mkstemp(suffix=ext)
                    os.close(fd)
                    f.save(temp_path)
                    saved.append({'path': temp_path, 'name': f.filename, 'role': field})
        if not saved:
            return jsonify({"success": False, "message": "내역서·설명서·도면 파일을 하나 이상 선택해 주세요."}), 400
        job_id = str(uuid.uuid4())
        JOBS[job_id] = {"status": "processing", "stage": "파일 받는 중"}
        thread = threading.Thread(target=run_project_docs, args=(job_id, saved, request.form.get('projectType', ''), request.form.get('projectName', '')))
        thread.daemon = True
        thread.start()
        return jsonify({"success": True, "job_id": job_id})
    except Exception as e:
        for info in saved:
            try:
                os.remove(info['path'])
            except Exception:
                pass
        return jsonify({"success": False, "message": str(e)}), 400 if isinstance(e, ValueError) else 500


if __name__ == '__main__':
    app.run(debug=True, port=5000)
