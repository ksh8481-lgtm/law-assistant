"""엑셀(.xlsx/.xlsm) 안의 수식 오류 칸(#REF!, #DIV/0!, #VALUE!, #NAME?, #N/A, #NUM!, #NULL!)을 프로그램이 찾는다(AI 없음).

[왜] 물량산출서의 자재집계표에 `#REF!`(깨진 링크)가 있어도 지금까지는 AI 가 우연히 눈치채야만 보고서에 나왔다(2026-12-07 사항지구:
총괄수량 및 자재집계표 H18·K18·L18 등). 엑셀이 저장한 칸 종류(t="e")를 그대로 읽으므로 추측이 없다.
[하는 일] 시트 이름·칸 주소·오류 글자와, 같은 줄에서 맨 앞에 있는 글자 칸(품명 등)을 알려 사람이 찾기 쉽게 한다.
[한계] 값만 붙여 넣어 오류 글자가 문자로 바뀐 칸은 찾지 못한다. 이 파일이 오류 칸을 '고치지'는 않는다. 읽기 한도는 estimate_check 와 같다(압축 폭탄 방지).
"""
import re
import xml.etree.ElementTree as ET
import zipfile

import project_docs as pd

MAX_CELLS = 400            # 파일 하나에서 모으는 최대 칸 수(넘으면 잘렸다고 알린다)
MAX_TOTAL_BYTES = 200 * 1024 * 1024   # 파일 하나에서 풀어 읽는 시트 XML 의 합계 상한(시트를 수백 개 넣은 압축 폭탄 방지)
ADDR_RE = re.compile(r'^[A-Z]{1,3}[0-9]{1,7}$')
ERROR_TEXTS = ('#REF!', '#DIV/0!', '#VALUE!', '#NAME?', '#N/A', '#NUM!', '#NULL!', '#SPILL!', '#CALC!')


def _scan_sheet(z, spath, name, strings, found):
    """시트 하나에서 오류 칸을 found 에 모은다. 칸 수 상한에 닿으면 True."""
    sheetdata = None
    with z.open(spath) as raw:
        stream = pd.LimitedStream(raw)
        for event, el in ET.iterparse(stream, events=('start', 'end')):
            if event == 'start':
                if sheetdata is None and el.tag == pd.NS_MAIN + 'sheetData':
                    sheetdata = el
                continue
            if el.tag == pd.NS_MAIN + 'sheetData':
                break                                                  # 줄 데이터 뒤(병합·조건부 서식 등)는 읽지 않는다
            if el.tag != pd.NS_MAIN + 'row':
                continue
            errs, label = [], None
            for c in el.findall(pd.NS_MAIN + 'c'):
                t = c.get('t')
                v = c.find(pd.NS_MAIN + 'v')
                if t == 'e':
                    val = ((v.text if v is not None else '') or '').strip()
                    addr = c.get('r') or ''
                    errs.append((addr if ADDR_RE.match(addr) else '?', val if val in ERROR_TEXTS else '#ERR'))     # 파일이 준 글자를 그대로 싣지 않는다(표 깨짐·문구 주입 방지)
                elif label is None and t in ('s', 'str', 'inlineStr'):
                    if t == 's':
                        try:
                            k = int((v.text or '').strip()) if v is not None else -1
                        except ValueError:
                            k = -1
                        txt = strings[k] if 0 <= k < len(strings) else ''
                    elif t == 'str':
                        txt = (v.text or '') if v is not None else ''
                    else:
                        txt = ''.join(x.text or '' for x in c.iter(pd.NS_MAIN + 't'))
                    txt = ' '.join(str(txt).split())
                    if txt:
                        label = txt[:40]
            for addr, val in errs:
                if len(found) >= MAX_CELLS:
                    return True
                found.append({'sheet': name, 'cell': addr, 'value': val, 'label': label or ''})
            el.clear()
            if sheetdata is not None:
                sheetdata.clear()                                      # 읽은 줄 껍데기가 쌓이지 않게(시트가 커도 메모리 일정)
    return False


def find_error_cells(path):
    """([{'sheet','cell','value','label'}], 잘렸는지(bool), 못 읽은 시트 이름 목록). 파일을 못 열면 예외를 그대로 올린다(부르는 쪽에서 격리).
    시트 하나가 깨졌거나 너무 커도 다른 시트에서 찾은 칸은 남긴다(못 읽은 시트는 목록으로 알린다)."""
    found, truncated, skipped, total = [], False, [], 0
    with zipfile.ZipFile(path) as z:
        strings = pd._shared_strings(z)
        for name, spath in pd._sheet_list(z):
            size = z.getinfo(spath).file_size
            total += size
            if size > pd.MAX_XML_BYTES or total > MAX_TOTAL_BYTES:       # 압축 폭탄 방지(시트 하나·파일 전체) - 못 찾았다고 알린다
                skipped.append(name)
                continue
            try:
                if _scan_sheet(z, spath, name, strings, found):
                    truncated = True
                    break
            except Exception:
                skipped.append(name)
    return found, truncated, skipped


def markdown(items, limit=40, truncated=False):
    """파일별로 묶은 오류 칸 목록 -> 마크다운. items: [{'file','sheet','cell','value','label'}, ...] (빈 목록이면 '')"""
    if not items:
        return ''
    lines = ['', f'**④ 엑셀 수식 오류 칸** (엑셀이 `#REF!` 같은 오류로 저장한 칸 {len(items)}개{"이상" if truncated else ""} - 프로그램이 칸 종류를 그대로 읽음. 이 칸들의 값은 비어 있는 것과 같아 합계·수량 대조에서 빠집니다. 수식(깨진 링크)을 엑셀에서 고쳐야 합니다)']
    by = {}
    for x in items:
        by.setdefault((x['file'], x['sheet']), []).append(x)
    lines += ['', '| 파일 | 시트 | 칸 | 오류 | 같은 줄 맨 앞 글자 |', '|---|---|---|---|---|']
    shown = 0
    for (f, sh), xs in by.items():
        for x in xs:
            if shown >= limit:
                break
            lines.append(f'| {_c(f)} | {_c(sh)} | {_c(x["cell"])} | {_c(x["value"])} | {_c(x["label"])} |')
            shown += 1
    if len(items) > shown:
        groups = [f'{_c(f)} / {_c(sh)} {len(xs)}개' for (f, sh), xs in by.items()]
        lines.append(f'\n(앞의 {shown}개만 표시, {len(items) - shown}개 더 있습니다. 파일·시트별: ' + ', '.join(groups[:12]) + (f' 외 {len(groups) - 12}곳' if len(groups) > 12 else '') + ')')
    return '\n'.join(lines)


def _c(s):
    return str(s or '').replace('\\', '/').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ')
