"""서류마다 AI 와 프로그램이 어디까지 읽었는지 모아 보고서에 적는다. 읽지 못한 것은 개수와 이름을 모두 적는다.

front(): 보고서 맨 앞 - 못 읽은 것만. table(): 보고서 맨 뒤 - 서류마다 한 줄.
"""
import re

XLSX = ('.xlsx', '.xlsm')
NOT_TABLE = {'none': '점검하지 못함', 'short': '줄이 5줄보다 적어 보지 않음', 'index': "이름에 '목록'이 있어 보지 않음", 'empty': '머리글은 있으나 항목을 찾지 못함'}


def _cell(s):
    return re.sub(r'\s+', ' ', str(s)).replace('|', '¦').replace('<', '＜').strip()


def _unread(page):
    """글자가 없거나, 몇 자뿐인데 그림이 있는 쪽(스캔). 제목만 적힌 표지는 아니다."""
    n = len(re.sub(r'\s', '', page.get_text()))
    return not n or n < 10 and bool(page.get_images())


def pages(path):
    """PDF -> (쪽 수, 글자가 없는 쪽 번호들). PDF 가 아니거나 열지 못하면 (0, [])."""
    if not str(path).lower().endswith('.pdf'):
        return 0, []
    try:
        import pymupdf
        with pymupdf.open(path) as d:
            return len(d), [i + 1 for i, p in enumerate(d) if _unread(p)]
    except Exception:
        return 0, []


def spans(nums):
    """[1,2,3,7] -> '1~3, 7'"""
    out = []
    for n in sorted(set(nums)):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ', '.join(str(a) if a == b else f'{a}~{b}' for a, b in out)


def _sheets(d, code):
    st = (code.get('sheets') or {}).get((d['category'], d['name']))
    if st is None:
        return '🔴 엑셀을 읽지 못함', [f'{d["who"]}: 프로그램이 엑셀을 읽지 못해 검산하지 못했습니다.']
    if st == 'same':
        return '내용이 같은 파일이 있어 한 번만 읽음', []
    cut = {s for s, k in st if k == 'cut'}
    st = [x for x in st if x[1] != 'cut']
    used = dict(d.get('used') or {})                                                      # 다른 점검이 읽은 시트 {시트: 점검 이름}
    if d['category'] == 'file_quantity':
        used.update({s: '펼친 집계표 검산' for c, f, s in code.get('matrix_sheets') or () if f == d['name']})
    cut = [_cell(s) for s, k in st if s in cut and (k == 'read' or s in used)]
    groups = {}
    for s, k in st:
        k = k if k == 'read' else used.get(s, k)
        groups.setdefault(k, []).append(_cell(s))
    parts = [f'수량·금액 표로 읽음 {len(groups.pop("read", []))}개']
    blank = groups.pop('blank', [])
    nothing = not any(k == 'read' or s in used for s, k in st)                          # 한 시트도 못 읽었으면 '목록'이나 짧은 시트도 앞에 적는다
    lost = {k: groups.pop(k) for k in ('none', 'empty') + (('index', 'short') if nothing else ()) if k in groups}
    aside = {k: groups.pop(k) for k in ('index', 'short') if k in groups}
    parts += [f'{k}에 씀 {len(v)}개({", ".join(v)})' for k, v in groups.items()]
    parts += [f'{NOT_TABLE[k]} {len(v)}개({", ".join(v)})' for k, v in {**lost, **aside}.items()] + ([f'빈 시트 {len(blank)}개'] if blank else [])
    parts += [f'줄이 너무 많아 앞부분만 읽음 {len(cut)}개({", ".join(cut)})'] if cut else []
    more = [f'{d["who"]}: 줄이 너무 많아 **앞부분만 읽은 시트** {len(cut)}개({", ".join(cut)}).'] if cut else []
    text, n = f'시트 {len(st)}개: ' + '; '.join(parts), sum(map(len, lost.values()))
    if not st or len(blank) == len(st):
        return '🔴 내용이 있는 시트가 없음', [f'{d["who"]}: 프로그램이 읽을 내용이 있는 시트를 찾지 못했습니다.']
    if not lost:
        return ('🟡 ' if cut else '') + text, more
    return '🟡 ' + text, [f'{d["who"]}: 시트 {len(st)}개 중 **{n}개는 프로그램이 점검하지 못했습니다**({", ".join(x for v in lost.values() for x in v)}).'] + more


def _drawing(d, drawing, cross):
    low = d['name'].lower()
    if d.get('cross'):
        cells, left = (cross or {}).get(d['name'], (0, 0))
        if not cells:
            return '🔴 횡단면도 대조를 하지 못함', [f'{d["who"]}: 횡단면도의 수량 표를 토공량계산서와 견주지 못했습니다.']
        text = f'횡단면도 수량 표의 {cells}칸을 토공량계산서와 대조'
        return (f'🟡 {text}, 표 {left}개는 읽지 못함', [f'{d["who"]}: 횡단면도의 수량 표 **{left}개를 읽지 못했습니다.**']) if left else (text, [])
    if not low.endswith(('.pdf', '.dxf')):
        return '🟡 프로그램은 읽지 않음', [f'{d["who"]}: 이 형식은 **프로그램이 도면 대조를 하지 않습니다.** PDF 나 DXF 로 올려 주세요.']
    if 'pages' not in drawing:
        return '🔴 도면 대조를 하지 못함', [f'{d["who"]}: 도면 대조를 하지 못했습니다.']
    got = {p['page'] for p in drawing['pages'] + (drawing.get('no_quantity_pages') or []) if p['file'] == d['name']}
    have = {p['page'] for p in drawing['pages'] if p['file'] == d['name']}
    if low.endswith('.dxf'):
        n = len(got)
        other = d['name'] in (drawing.get('spec_files') or ())
        if not n and not other:
            return '🔴 읽은 표나 표기가 없음', [f'{d["who"]}: 프로그램이 도면에서 읽은 표나 표기가 없습니다.']
        text = f'표가 있는 장 {len(have)}개' + (', 적힌 글자(연장·기호 등)도 대조' if other else '')
        return ('🟡 ' + text + ', 중간에 멈춤', [f'{d["who"]}: 도면 읽기가 중간에 멈춰 일부만 읽었을 수 있습니다.']) if drawing.get('partial') else (text, [])
    total = d['pages'][0]
    if not total or not got:
        return '🔴 읽지 못함', [f'{d["who"]}: 프로그램이 도면을 읽지 못했습니다.']
    left = [i for i in range(1, total + 1) if i not in got]
    text = f'{total}쪽 중 {len(got)}쪽을 읽음(수량 표가 있는 쪽 {len(have)}쪽)'
    return ('🟡 ' + text, [f'{d["who"]}: 프로그램이 {total}쪽 중 **{len(left)}쪽을 읽지 못했습니다**({spans(left)}쪽).']) if left else (text, [])


def _report(d, scope, acted):
    low = d['name'].lower()
    if low.endswith(XLSX) and acted and '줄만 읽었습니다)' in d['text']:
        return '🟡 VE·심의 의견 확인에 씀, 앞부분만 읽음', [f'{d["who"]}: 줄이 아주 많은 시트는 앞부분에서만 VE·심의 의견을 찾았습니다.']
    if low.endswith(XLSX):
        return ('VE·심의 의견 확인에만 씀', []) if acted and d['text'].strip() else ('🔴 읽지 못함', [f'{d["who"]}: 프로그램이 엑셀을 읽지 못해 VE·심의 의견을 확인하지 못했습니다.'])
    if not low.endswith(('.pdf', '.hwp', '.hwpx', '.docx', '.txt')):
        return '🟡 프로그램은 읽지 않음', [f'{d["who"]}: 이 형식은 **프로그램이 읽지 않아** 서류끼리 견주지 않았습니다.']
    s = (scope or {}).get(d['name'])
    if not s or len(s['blank']) >= s['parts']:
        return '🔴 읽지 못함', [f'{d["who"]}: 프로그램이 글을 읽지 못해 서류끼리 견주지 못했습니다.']
    pdf = low.endswith('.pdf')
    if pdf and d['pages'][0]:
        s = dict(s, blank=[i for i in s['blank'] if i in d['pages'][1]])                # 표지처럼 글자가 적은 쪽은 못 읽은 쪽이 아니다
    text, bad = (f'{s["parts"]}쪽 중 {s["parts"] - len(s["blank"])}쪽을 읽음' if pdf else '글을 뽑아 읽음'), []
    if s['pictures']:
        text += f'(그림 {s["pictures"]}곳은 AI 가 옮겨 적음)'
    if s['blank'] and pdf:
        bad.append(f'{d["who"]}: 글자가 없는(그림·스캔) **{len(s["blank"])}쪽을 프로그램이 읽지 못했습니다**({spans(s["blank"])}쪽).')
    if s.get('few'):
        text += ', 글이 적어 서류끼리 견주지 않음'
        bad.append(f'{d["who"]}: 설계보고서 칸의 글이 너무 적어 서류끼리 견주지 않았습니다.')
    if s['missed']:
        text += ', 일부는 견주지 못함'
        bad.append(f'{d["who"]}: 양이나 시간이 넘쳐 **서류끼리 견주지 못한 부분**이 있습니다({", ".join(s["missed"])}).')
    return ('🟡 ' if bad else '') + text, bad


def collect(docs, code, drawing, earth, cross, scope, acted=True, ai_ok=True):
    """docs: 서류 [{'name','label','category','pages':(쪽 수, 글자 없는 쪽), 'ai':(표시, 말)}], earth: {파일: 말}, cross: {횡단면도 파일: (견준 칸, 못 읽은 표)},
    scope: doc_consistency 의 읽은 범위, acted: VE·심의 의견 확인이 끝났는지.
    -> [{'name','label','size','ai','program','bad':[...]}]"""
    out = []
    for d in docs:
        d = dict(d, who=f'{d["label"]} "{_cell(d["name"])}"')
        low, cat = d['name'].lower(), d['category']
        n, blank = d.get('pages') or (0, [])
        tabs = (code.get('sheets') or {}).get((cat, d['name']))
        size = f'{n}쪽' if n else f'시트 {sum(k != "cut" for _s, k in tabs)}개' if isinstance(tabs, list) else f'글 {len(d["text"].strip()):,}자' if d['text'].strip() else '사진' if d['name'].lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp')) else '-'
        mark, ai = d.get('ai') or ('🔴', '전달하지 못함')
        cad = low.endswith(('.dwg', '.dxf'))
        if not ai_ok:
            mark, ai = '🔴', 'AI 검토를 하지 못함'
        elif blank and d.get('by_file'):
            ai += f'(글자 없는 {len(blank)}쪽은 그림으로 봄)'
        elif blank and mark != '🔴':                                                     # 글만 준 PDF 의 스캔 쪽
            mark, ai = '🟡', ai + f'. 글자 없는 **{len(blank)}쪽은 보지 못함**({spans(blank)}쪽)'
        bad = [f'{d["who"]}: AI - {ai}.'] if mark and ai_ok and not cad else []
        if cad and (cat != 'file_drawing' or low.endswith('.dwg')):
            ok = '설계도면 칸에 올려 주세요' if low.endswith('.dxf') else 'DXF(ASCII)나 PDF 로 저장해 설계도면 칸에 올려 주세요'
            out.append({'name': d['name'], 'label': d['label'], 'size': size, 'ai': f'{mark} {ai}', 'program': '🔴 읽지 못함', 'cad': False, 'noai': not ai_ok,
                        'bad': [f'{d["who"]}: **AI 와 프로그램 모두 읽지 못했습니다.** {ok}.']})
            continue
        if cat in ('file_estimate', 'file_quantity') and low.endswith(XLSX):
            prog, more = _sheets(d, code)
        elif cat in ('file_estimate', 'file_quantity') and low.endswith('.xls'):
            prog, more = '🔴 옛 엑셀(.xls)은 읽지 못함', [f'{d["who"]}: 프로그램이 옛 엑셀(.xls)을 읽지 못합니다. .xlsx 로 저장해 올려 주세요.']
        elif cat == 'file_quantity' and low.endswith('.pdf'):
            prog, more = earth.get(d['name'], '🔴 토공량계산서 검산을 하지 못함'), []
            if prog[0] in '🔴🟡':
                more = [f'{d["who"]}: {prog[1:].strip()}.']
            elif blank:
                prog, more = f'🟡 {prog}, 글자 없는 {len(blank)}쪽은 읽지 못함', [f'{d["who"]}: 글자가 없는(그림·스캔) **{len(blank)}쪽을 프로그램이 읽지 못했습니다**({spans(blank)}쪽).']
        elif cat in ('file_estimate', 'file_quantity'):
            prog = '🟡 프로그램 검산을 하지 않음'
            more = [f'{d["who"]}: 엑셀(.xlsx)이 아니라 **프로그램이 금액·수량을 검산하지 않았습니다.**']
        elif cat == 'file_drawing':
            prog, more = _drawing(d, drawing, cross)
        else:
            prog, more = _report(d, scope, acted)
        out.append({'name': d['name'], 'label': d['label'], 'size': size, 'ai': f'{mark} {ai}'.strip(), 'program': prog, 'bad': bad + more, 'cad': cad and ai_ok and prog[0] != '🔴', 'noai': not ai_ok})
    return out


def front(rows, why=''):
    """보고서 맨 앞에 붙일 글."""
    if not rows:
        return ''
    bad = [b for r in rows for b in r['bad']]
    cad = sum(r['cad'] for r in rows)
    if cad:
        bad.append(f'DXF 도면 {cad}개는 AI 에 보내지 않고 프로그램만 읽었습니다.')
    some = sum(bool(r['bad']) or r['cad'] for r in rows)
    L = ['🔴 **AI 검토에 실패해 모든 서류를 AI 가 보지 못했습니다.** 아래는 프로그램 점검만 따진 것입니다.' + (f'\n\n**실패한 까닭:** {why}' if why else ''), ''] if any(r['noai'] for r in rows) else []
    L += [f'올린 서류 {len(rows)}개 중 {len(rows) - some}개는 정해진 범위를 모두 읽었고, **{some}개는 읽지 못한 부분이 있습니다.**' if bad else f'올린 서류 {len(rows)}개에서 읽지 못한 부분을 찾지 못했습니다.']
    if bad:
        L += ['', '아래 부분은 **이상이 없다는 뜻이 아니라 보지 못했다는 뜻**입니다. 직접 확인해 주세요.', ''] + [f'- {b}' for b in bad]
    L += ['', '서류마다 읽은 범위는 보고서 맨 뒤의 표에 있습니다. 읽었다고 해서 잘못을 모두 찾았다는 뜻은 아닙니다.']
    return '\n'.join(L)


def table(rows):
    """보고서 맨 뒤에 붙일 글."""
    if not rows:
        return ''
    L = ['| 서류 | 분량 | AI | 프로그램 |', '|---|---|---|---|'] + [f'| {r["label"]}: {_cell(r["name"])} | {r["size"]} | {_cell(r["ai"])} | {_cell(r["program"])} |' for r in rows]
    L += ['', '- **AI**: 서류를 끝까지 받았는지를 적었습니다. 받은 서류에서 무엇을 놓쳤는지는 알 수 없습니다.',
          '- **프로그램**: 금액 검산, 산출서·도면 대조, 단가산출서 점검 등 정해진 점검에서 읽은 것만 적었습니다. 읽은 시트 안에서도 서식이 다른 줄은 빠질 수 있습니다.']
    if any(r['name'].lower().endswith(('.hwp', '.hwpx', '.docx')) for r in rows):
        L.append('- 한글·워드 파일은 AI에 글만 전달됩니다. 그림이 중요한 서류는 PDF로 저장해 올려 주세요.')
    return '\n'.join(L)
