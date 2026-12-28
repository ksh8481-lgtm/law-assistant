"""부처가 PDF·한글 파일로만 내는 지침 -> data/guides.zip (개발용. 앱은 만들어진 zip 만 읽는다. guides.py 참고)

사용: python tools/build_guides.py <파일이 든 폴더>
폴더에는 아래 SOURCES 의 '파일' 이름으로 받아 둔 원본이 있어야 한다(확장자는 내용으로 가린다). 개정되면 새로 받아 판을 고치고 다시 만든다.
<이름>.ocr.json 은 글자가 없는 스캔 PDF 를 쪽마다 옮겨 적은 것이다(tools/ocr_guide.py).
"""
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, 'data', 'guides.zip')
PART = 900                                # 조각 하나의 글자 수. 줄 단위로 나눈다

MOLIT = 'https://www.molit.go.kr/USR/policyData/m_34681/dtl.jsp?id='
RULE = 'https://www.molit.go.kr/USR/I0204/m_45/dtl.jsp?gubun=3&idx='
MOIS = 'https://www.mois.go.kr/frt/bbs/type001/commonSelectBoardArticle.do?bbsId=BBSMSTR_000000000015&nttId='
MCEE = 'https://mcee.go.kr/home/web/policy_data/read.do?menuId=10264&seq='
# 열쇠: (파일, 이름, 판, 낸 곳, 받은 게시글)
SOURCES = {
    'design_docs': ('설계도서_작성기준', '건설공사의 설계도서 작성기준', '2025년 11월', '국토교통부', RULE + '18684'),
    'road_rule': ('도로구조_해설', '도로의 구조·시설 기준에 관한 규칙 해설', '2021년 12월', '국토교통부', RULE + '17894'),
    'road_work': ('도로공사장_교통관리지침', '도로공사장 교통관리지침', '2024년 6월', '국토교통부', MOLIT + '4772'),
    'road_drain': ('도로배수시설_지침', '도로 배수시설 설계 및 관리지침', '2025년 2월', '국토교통부', MOLIT + '4817'),
    'roundabout': ('회전교차로', '회전교차로 설계지침', '2022년 8월', '국토교통부', 'https://www.codil.or.kr/policy/read.do?bbsId=BBSMSTR_900000000006&nttId=12606'),
    'road_marking': ('노면표시편람', '교통노면표시 설치·관리 업무편람', '2023년', '경찰청', 'https://www.police.go.kr/user/bbs/BD_selectBbs.do?q_bbsCode=1001&q_bbscttSn=20240521062714460'),
    'unit_price': ('시장단가', '건설공사 표준시장단가 적용공종 및 단가', '2026년 하반기', '국토교통부', 'https://www.codil.or.kr/helpdesk/read.do?bbsId=BBSMSTR_900000000204&nttId=13281'),
    'flood': ('홍수량', '홍수량 산정 표준지침', '2019년 7월', '환경부', 'https://www.mcee.go.kr/home/web/public_info/read.do?publicInfoId=1104&menuId=10123&condition.publicInfoMasterId=12'),
    'stream_plan': ('소하천종합계획', '소하천정비종합계획 수립 지침', '2023년 1월', '행정안전부', MOIS + '121974'),
    'small_facility': ('소규모_실태조사', '소규모 공공시설 실태조사 지침', '2025년 11월 게시', '행정안전부', MOIS + '121973'),
    'dam_eap': ('저수지댐_비상대처', '저수지·댐 비상대처계획 수립 지침', '2022년 12월', '행정안전부', MOIS + '121978'),
    'sewer_plan': ('하수도정비기본계획', '하수도정비기본계획 수립지침', '2026년 7월', '기후에너지환경부', MCEE + '8458'),
    'sewer_ops': ('공공하수도_운영관리', '공공하수도시설 운영·관리 업무지침', '2025년 10월', '기후에너지환경부', MCEE + '8545'),
    'water_plan': ('수도정비기본계획', '수도정비기본계획 수립지침', '2022년 1월', '환경부', MCEE + '7822'),
}
# 시설물 세부지침은 시설물마다 두 편(안전점검·진단, 성능평가)을 하나로 묶는다. 파일: 세부지침_진단_교량, 세부지침_성능_교량
FMS = 'https://www.fms.or.kr/community/pds01001_list.do'
for _key, _part in (('common', '공통'), ('bridge', '교량'), ('tunnel', '터널'), ('port', '항만'), ('breakwater', '항만외곽시설'), ('dam', '댐'), ('building', '건축물'), ('estuary', '하구둑'),
                    ('gate', '수문'), ('levee', '제방'), ('pump', '배수펌프장'), ('water', '상수도'), ('sewage', '하수처리장'), ('wall', '옹벽'), ('slope', '절토사면'), ('utility', '공동구'), ('noise', '방음시설')):
    SOURCES['safety_' + _key] = ('세부지침_*_' + _part, f'시설물의 안전 및 유지관리 실시 세부지침({_part}편)', '2026년 11월', '국토교통부·국토안전관리원', FMS)


def files(folder, file):
    if '*' not in file:
        return [(os.path.join(folder, file), '')]
    both = [(os.path.join(folder, file.replace('*', n)), label) for n, label in (('진단', '안전점검·진단 편 '), ('성능', '성능평가 편 '))]
    return [x for x in both if os.path.exists(x[0])]


def pages(path):
    """-> [(쪽 표시, 글)]. 한글 파일은 쪽을 알 수 없어 표시가 비어 있다."""
    if os.path.exists(path + '.ocr.json'):
        with open(path + '.ocr.json', encoding='utf-8') as f:
            return [(f'PDF {int(k)}쪽', t) for k, t in sorted(json.load(f).items(), key=lambda x: int(x[0]))]
    with open(path, 'rb') as f:
        head = f.read(5)
    if head == b'%PDF-':
        import fitz
        with fitz.open(path) as d:
            return [(f'PDF {i + 1}쪽', p.get_text()) for i, p in enumerate(d)]
    from doc_extract import hangul_text
    return [('', hangul_text(path))]


def is_contents(text):
    """차례·그림 목록은 낱말만 많고 내용이 없어 뺀다."""
    lines = [x for x in text.split('\n') if x.strip()]
    dotted = sum(bool(re.search(r'[·.․…‥]{4,}\s*[\dⅰ-ⅹivx-]*\s*$|[·.․…‥]{6,}', x)) for x in lines)
    return bool(lines) and dotted >= 0.3 * len(lines)


def split(text, size=PART):
    out, buf = [], ''
    for line in (re.sub(r'\s+', ' ', x).strip() for x in text.split('\n')):
        while len(line) > size:                                   # 한글 파일은 표가 한 줄로 길게 나오기도 한다
            line, rest = line[:size], line[size:]
            if buf:
                out.append(buf)
            out.append(line)
            buf, line = '', rest
        if line and len(buf) + len(line) + 1 > size:
            out.append(buf)
            buf = ''
        if line:
            buf += ('\n' if buf else '') + line
    return out + ([buf] if buf else [])


def main(folder):
    index = {}
    with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for key, (file, name, edition, issuer, url) in SOURCES.items():
            found = files(folder, file)
            if not found or not os.path.exists(found[0][0]):
                raise SystemExit(f'원본이 없습니다: {file}')
            parts = [[label + where, x] for path, label in found for where, text in pages(path) if not is_contents(text) for x in split(text) if len(x) >= 60 and not is_contents(x)]
            if sum(len(x) for _, x in parts) < 5000:
                raise SystemExit(f'글자가 거의 없습니다(스캔 PDF?): {file}')
            index[key] = {'name': name, 'edition': edition, 'issuer': issuer, 'url': url, 'chars': sum(len(x) for _, x in parts), 'ocr': os.path.exists(found[0][0] + '.ocr.json')}
            z.writestr(key + '.json', json.dumps(parts, ensure_ascii=False))
            print(f'{name}: 조각 {len(parts)}개, {sum(len(x) for _, x in parts):,}자')
        z.writestr('index.json', json.dumps(index, ensure_ascii=False))
    print(OUT, os.path.getsize(OUT))


if __name__ == '__main__':
    main(sys.argv[1])
