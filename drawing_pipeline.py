"""설계도서 검토의 '도면 대조' 단계: 도면 PDF(여러 쪽) -> 물량산출서 집계 시트 -> 내역서를 이어서 대조하고 보고서 절(마크다운)을 만든다.

[역할 분담] 도면 표 읽기만 AI(drawing_tables), 나머지는 모두 코드: 도면 안 검산, 물량산출서 집계 시트 읽기·자체 산술(quantity_summary), 도면 개소당 수량 대조, 집계 합계 <-> 내역서(정수 올림 허용).
[AI 오판독 대응] 같은 쪽을 해상도·설정을 바꿔 두 번 읽고, 두 번 모두 같은 값만 '확정'으로 보고한다. 값이 다르면 '판독 불확실'로 따로 모아 원본 확인을 요청한다.
[안전장치] 한 쪽을 못 읽어도 나머지는 계속한다(이유를 알림). 크레딧 소진·키 오류처럼 계속해도 같은 결과일 오류는 즉시 멈춘다. 파일 크기·쪽 수·동시 호출 수를 제한한다.
[한계] PDF(AI 가 이미지에서 표를 옮겨 적음)와 DXF(CAD 글자·선에서 표를 복원, AI 없음)를 읽는다. DWG 는 DXF 로 저장해 올리라고 안내만 한다. 재료표가 있는 구조물 상세도와 서식이 맞는 물량산출서 집계 시트 위주이고 평면도·횡단면도의 길이·면적 물량은 아직 못 한다. 결과는 사실(숫자가 다르다)과 근거 위치만 보고하며 원인 해석은 하지 않는다.
"""
import os
import re
from concurrent.futures import ThreadPoolExecutor

import drawing_tables as dt
import dxf_tables as dxt
import plan_quantities as pq
import plan_bill as pb
import drawing_counts
import drawing_specs
import drawing_units
import station_areas
import station_cards
import estimate_check as ec
import quantity_summary as qs

MAX_PDF_BYTES = 30 * 1024 * 1024        # 파일 하나. 12MB 에서 올림(2026-12-07): 18MB·33쪽 CAD 도면으로 측정하니 쪽을 그릴 때 메모리 최대치가 파일 크기와 무관했다(작업 3개 병렬 279MB / 10쪽짜리 작은 파일 301MB). 메모리는 쪽 하나를 170~230dpi 로 그리는 값(20~35MB)이 정한다
MAX_PAGES_PER_FILE = 50                  # 30 에서 올림(33쪽 도면 한 벌을 한 파일로 올리게). 쪽당 AI 호출 2번·약 9초(3개 병렬) -> 50쪽 약 8분, 백그라운드 작업
MAX_TOTAL_PAGES = 120
WORKERS = 3                              # 쪽 하나를 그리는 데 최대 30MB(10백만 화소) + 인코딩이 들어 동시에 3개까지만(운영 메모리 512MB)
LIST_LIMIT = 40


def _default_read_page(path, index):
    """(1차, 2차 또는 None, 2차 실패 이유 또는 None). DXF 는 CAD 글자를 그대로 읽으므로 같은 결과를 두 번으로 본다(AI 오독이 없다)."""
    if str(path).lower().endswith('.dxf'):
        import copy
        pages = dxt.read_sheets(path)
        a = pages[index]
        return a, copy.deepcopy(a), None
    return dt.read_page_twice(path, index)


def _pdf_page_count(path):
    import pymupdf
    d = pymupdf.open(path)
    try:
        return len(d)
    finally:
        d.close()


def collect_pages(drawing_inputs, notes):
    """읽을 (파일 이름, 경로, 쪽 번호) 목록. 지원하지 않는 형식·너무 큰 파일은 notes 에 이유를 적는다."""
    tasks = []
    for d in drawing_inputs:
        name, path = d['name'], d['path']
        low = name.lower()
        if low.endswith('.dwg'):
            notes.append(f'도면 "{name}": DWG 는 읽지 못합니다. CAD 에서 [다른 이름으로 저장] 으로 DXF(ASCII) 로 저장해 올려 주세요(PDF 로 출력해 올려도 됩니다).')
            continue
        if low.endswith('.dxf'):
            try:
                if os.path.getsize(path) > dxt.MAX_BYTES:
                    raise dxt.DxfError(f'파일이 {os.path.getsize(path) // 1024 // 1024}MB 로 너무 커서({dxt.MAX_BYTES // 1024 // 1024}MB 초과) 읽지 못했습니다. 필요한 부분만 남겨 다시 저장해 올려 주세요.')
                n = len(dxt.read_sheets(path, os.path.splitext(name)[0]))
            except dxt.DxfError as e:
                notes.append(f'도면 "{name}": {e}')
                continue
            except Exception as e:
                notes.append(f'도면 "{name}": DXF 를 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__}). CAD 에서 DXF(ASCII) 로 다시 저장하거나 PDF 로 출력해 올려 주세요.')
                continue
            if n == 0 and not dxt.has_stations(path):
                notes.append(f'도면 "{name}": DXF 에서 선으로 그려진 표(재료표·철근표)를 찾지 못했습니다. 표가 선 없이 글자만 있거나 그림(이미지)이면 PDF 로 출력해 올려 주세요.')
            if n > MAX_PAGES_PER_FILE:
                notes.append(f'도면 "{name}": 장 {n}개 중 앞의 {MAX_PAGES_PER_FILE}개만 읽습니다.')
            for i in range(min(n, MAX_PAGES_PER_FILE)):
                tasks.append((name, path, i))
            continue
        if not low.endswith('.pdf'):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if size > MAX_PDF_BYTES:
            notes.append(f'도면 "{name}": 파일이 {size / 1024 / 1024:.1f}MB 로 너무 커서({MAX_PDF_BYTES // 1024 // 1024}MB 초과) 건너뛰었습니다.')
            continue
        try:
            n = _pdf_page_count(path)
        except Exception:
            notes.append(f'도면 "{name}": PDF 를 열지 못해 건너뛰었습니다.')
            continue
        if n > MAX_PAGES_PER_FILE:
            notes.append(f'도면 "{name}": {n}쪽 중 앞의 {MAX_PAGES_PER_FILE}쪽만 읽습니다.')
        for i in range(min(n, MAX_PAGES_PER_FILE)):
            tasks.append((name, path, i))
    if len(tasks) > MAX_TOTAL_PAGES:
        notes.append(f'도면이 모두 {len(tasks)}쪽이라 앞의 {MAX_TOTAL_PAGES}쪽만 읽습니다.')
        tasks = tasks[:MAX_TOTAL_PAGES]
    return tasks


def read_all_pages(tasks, notes, progress=None, read_page=None, workers=WORKERS, skipped=None):
    """도면 쪽들을 병렬로 두 번씩 읽고 합의까지 한다. 표(재료표·철근표)가 있는 쪽만 돌려준다: [{'file','page','analysis','cons'}].
    skipped(목록)를 주면 읽었지만 수량표(재료표·철근표)가 없는 쪽을 [{'file','page','title','other_tables'}] 로 채운다(맨홀 상세도처럼 치수만 있는 도면을 보고서에 밝히려고)."""
    read_page = read_page or _default_read_page
    results, done, total = [], [0], len(tasks)
    abort = {}

    def work(task):
        name, path, idx = task
        if abort:
            return task, None, None
        try:
            return task, read_page(path, idx), None
        except Exception as e:
            if getattr(e, 'kind', None) in ('credits', 'key'):          # 같은 키·계정이라 다른 쪽도 똑같이 실패한다
                abort.setdefault('why', getattr(e, 'user_message', None) or str(e))
            return task, None, e

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for task, got, err in ex.map(work, tasks):
            done[0] += 1
            if progress:
                progress(f'도면 {done[0]}/{total}쪽을 읽는 중입니다 (쪽마다 두 번 읽어 확인)')
            name, path, idx = task
            if err is not None:
                if not abort:
                    notes.append(f'도면 "{name}" {idx + 1}쪽: 읽지 못했습니다({getattr(err, "user_message", None) or type(err).__name__}).')
                continue
            if got is None:
                continue
            a, b, why = got
            for w in (a.get('warnings') or []) if isinstance(a, dict) else []:
                notes.append(f'도면 "{name}" {idx + 1}쪽({(a.get("title") or "").strip()}): {w}')
            try:                                                           # AI 응답 형식이 깨진 쪽 하나가 다른 쪽의 대조까지 막지 않게 쪽 단위로 격리한다
                cons = dt.consensus(a, b)
            except Exception as e:
                notes.append(f'도면 "{name}" {idx + 1}쪽: 읽은 내용을 해석하지 못해 건너뛰었습니다({type(e).__name__}).')
                continue
            if why:
                notes.append(f'도면 "{name}" {idx + 1}쪽: 두 번째 읽기에 실패해 이 쪽의 지적은 "확인되지 않음"으로 표시합니다({why}).')
            analysis = cons['analysis']
            if analysis.get('dropped_tables'):
                notes.append(f'도면 "{name}" {idx + 1}쪽: AI 응답 중 형식이 올바르지 않은 표 {analysis["dropped_tables"]}개는 무시했습니다.')
            for key, msg in (('callouts_unresolved', '철근 상세도 표기 {n}개는 철근표 줄과 정확히 짝지을 수 없어(번호가 없고, 철근표가 없거나 일치하는 줄이 없음) 지적하지 않았습니다(확인 불가, 원본 도면에서 확인).'),):
                n = analysis.get(key)
                if n:
                    notes.append(f'도면 "{name}" {idx + 1}쪽({(a.get("title") or "").strip()}): ' + msg.format(n=n))
            if isinstance(a, dict) and a.get('callouts_unplaced'):
                notes.append(f'도면 "{name}" {idx + 1}쪽({(a.get("title") or "").strip()}): 철근 상세도 표기 {a["callouts_unplaced"]}개는 이 장 또는 이웃 장의 것인데 어느 쪽인지 정할 수 없어 비교하지 않았습니다(이웃 장 쪽에도 같은 안내가 나올 수 있습니다).')
            is_dxf = str(path).lower().endswith('.dxf')
            plan_items, plan_unsure = [], []
            if isinstance(a, dict) and pq.is_plan_title(analysis.get('title')):                    # 평면도의 수량집계표(재료표 서식 판별과 무관하게 따로 읽는다)
                try:
                    if is_dxf:
                        plan_items = pq.read_plan_items(a.get('tables'))
                    else:                                                                       # PDF: AI 가 두 번 읽은 값이 같은 항목만 확정
                        ia = pq.read_plan_items(dt.sanitize_tables(a)[0])
                        ib = pq.read_plan_items(dt.sanitize_tables(b)[0]) if isinstance(b, dict) else None
                        plan_items, plan_unsure = pq.confirm_items(ia, ib)
                except Exception as e:
                    notes.append(f'도면 "{name}" {idx + 1}쪽: 평면도 수량집계표를 해석하지 못해 건너뛰었습니다({type(e).__name__}).')
            if analysis['blocks'] or analysis['rebar'] or plan_items or plan_unsure:
                results.append({'file': name, 'page': idx + 1, 'analysis': analysis, 'cons': cons, 'source': 'dxf' if is_dxf else 'pdf', 'plan_items': plan_items, 'plan_unsure': plan_unsure, 'plan_labels': a.get('length_labels') if is_dxf and isinstance(a, dict) else None})
            elif skipped is not None:
                skipped.append({'file': name, 'page': idx + 1, 'title': (analysis.get('title') or '').strip(), 'other_tables': [t for t in analysis.get('other_tables', []) if t]})
    if abort:
        notes.append('도면 읽기를 중단했습니다: ' + abort['why'])
    return results, abort.get('why')


# ------------------------------------------------------------------ 물량산출서에서 집계·조서 시트 찾기
def _base_name(sheet):
    """'집수정집계' -> '집수정', '집수정조서' -> '집수정'. 같은 구조물의 집계·조서를 짝짓는 데 쓴다."""
    t = qs.norm(sheet)
    for w in ('수량집계', '집계표', '집계', '위치조서', '조서', '수량'):
        t = t.replace(w, '')
    return t


def find_summaries(quantity_inputs, notes):
    """물량산출서 xlsx 들에서 유형별 집계 시트를 모두 찾는다. [{'file','sheet','summary','location','base'}]"""
    found, unread = [], []
    for q in quantity_inputs:
        name = q['name']
        if not name.lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            grid = ec.read_grid(q['path'])
        except ec.EstimateError as e:
            notes.append(f'물량산출서 "{name}": {e}')
            continue
        except Exception as e:
            notes.append(f'물량산출서 "{name}": 읽는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
            continue
        by_sheet = {sheet: rows for sheet, rows, _ in grid}
        locations = {}
        for sheet, rows in by_sheet.items():
            if '조서' in sheet:
                tot, _why = qs.parse_location_totals(rows)
                if tot:
                    locations[_base_name(sheet)] = tot
        for sheet, rows in by_sheet.items():
            if '집계' not in sheet:
                continue
            summary, why = qs.parse_summary_sheet(rows)
            if summary and summary['items']:
                for s in [sheet] + [x for x in by_sheet if '조서' in x and _base_name(x) in locations and _base_name(x) == _base_name(sheet)]:
                    q.setdefault('used', {}).setdefault(s, '도면 대조')
                found.append({'file': name, 'sheet': sheet, 'summary': summary, 'location': locations.get(_base_name(sheet)), 'base': _base_name(sheet)})
            else:
                unread.append(f'{name} / {sheet}')
    if unread:
        notes.append('물량산출서의 다음 집계 시트는 도면 재료표와 맞춰 볼 수 있는 서식(유형별 단위당 수량·계)이 아니라서 도면 대조에서 뺐습니다(공종 세부를 열로 펼친 서식이면 칸 합계·할증은 "물량산출서 펼친 집계표 검산"에서 따로 검산합니다): ' + ', '.join(unread[:8]) + (f' 외 {len(unread) - 8}개' if len(unread) > 8 else ''))
    return found


def find_location_totals(quantity_inputs, notes):
    """물량산출서 xlsx 의 위치조서 시트들에서 열마다 합계를 읽는다(평면도 수량집계표와 대조용). [{'file','sheet','header','label','qty'}]"""
    out = []
    for q in quantity_inputs:
        if not q['name'].lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            grid = ec.read_grid(q['path'])
        except Exception:
            continue                                                   # 읽지 못한 사유는 find_summaries 가 이미 알린다
        for sheet, rows, _ in grid:
            if ('조서' in sheet or '위치' in sheet) and len(rows) <= 5000:           # 위치조서는 수십 줄이다. 줄이 너무 많은 시트는 건너뛴다
                for t in pq.read_location_totals(sheet, rows):
                    t['file'] = q['name']
                    out.append(t)
    return out


def find_bill_tables(estimate_inputs, notes):
    tabs = []
    for e in estimate_inputs:
        if not e['name'].lower().endswith(('.xlsx', '.xlsm')):
            continue
        try:
            t, _skipped = ec.load_tables(e['path'])
            tabs.extend(t)
        except Exception as ex:
            notes.append(f'내역서 "{e["name"]}": 읽는 중 오류가 나 도면 대조에서 제외했습니다({type(ex).__name__}).')
    return tabs


# ------------------------------------------------------------------ 전체 흐름
def analyze_project(drawing_inputs, quantity_inputs, estimate_inputs, progress=None, read_page=None, workers=WORKERS):
    notes = []
    try:                                                                # 같은 파일을 두 번 올리면(.xlsx + .xlsm) 집계·조서가 두 번 읽혀 수량이 두 배가 된다(안내는 내역서·물량산출서 검산 쪽 보고서에 이미 나온다)
        quantity_inputs = ec.drop_duplicate_files('물량산출서', list(quantity_inputs), [])
        estimate_inputs = ec.drop_duplicate_files('내역서', list(estimate_inputs), [])
    except Exception:
        pass
    tasks = collect_pages(drawing_inputs, notes)
    no_qty = []
    try:
        pages, aborted = read_all_pages(tasks, notes, progress, read_page, workers, skipped=no_qty) if tasks else ([], None)
    finally:
        dxt.clear_cache()
        spec_pages = []
        for d in drawing_inputs:
            dpath = d['path'] if isinstance(d, dict) else d
            sp = dxt.take_specs(dpath)
            if sp:
                spec_pages.append({'file': (d.get('name') if isinstance(d, dict) else None) or os.path.basename(str(dpath)), 'specs': sp})
    if any(p.get('source') == 'dxf' for p in pages):
        notes.append('DXF 도면의 철근 상세도 표기는 직경·길이·본수가 한 줄에 모두 적힌 것(예: H16 L=5,200 N=14)만 비교했습니다. 번호(①)가 도형 안에 있어 읽지 못하므로, 직경·길이·본수가 모두 같은 철근표 줄이 있으면 일치로 보고 하나만 다른 줄이 딱 하나일 때만 불일치로 지적했습니다(그 밖의 표기는 확인 불가). 일부만 적힌 표기와 그림으로 된 표기는 비교하지 않았습니다.')
    if progress:
        progress('물량산출서 집계 시트를 찾아 대조하는 중입니다')
    summaries = find_summaries(quantity_inputs, notes)
    bill_tables = find_bill_tables(estimate_inputs, notes)
    result = {'notes': notes, 'pages_read': len(tasks), 'pages': pages, 'summaries': summaries, 'drawing_vs_summary': [], 'bill': [], 'partial': bool(aborted), 'no_quantity_pages': no_qty, 'plan': None,
              'spec_files': {p['file'] for p in spec_pages}}
    # 평면도의 수량집계표(사업 전체 총수량): 구조물 재료표(개소당·m당)와 다르므로 따로 읽어 도면끼리·위치조서 합계와 대조한다(DXF 만)
    plan_pages, plan_unsure = [], []
    for p in pages:
        if p.get('plan_items') or p.get('plan_unsure'):
            title = (p['analysis'].get('title') or '').strip()
            plan_pages.append({'file': p['file'], 'title': title, 'items': p.get('plan_items') or [], 'source': p.get('source'), 'labels': p.get('plan_labels')})
            plan_unsure += [dict(u, file=p['file'], title=title) for u in p.get('plan_unsure') or []]
            p['is_plan'] = True
    if plan_pages:
        try:
            result['plan'] = pq.compare(plan_pages, find_location_totals(quantity_inputs, notes))
            result['plan']['pages'] = len(plan_pages)
            if bill_tables:
                pb.compare_to_bill(result['plan']['items'], bill_tables)             # 위치조서가 없는 항목(포장·차선도색 등)은 내역서와 대조
            result['plan']['sources'] = sorted({x['source'] for x in plan_pages if x.get('source')})
            result['plan']['unsure'] = plan_unsure
        except Exception as e:
            notes.append(f'평면도 수량집계표를 대조하는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    # 도면 재료표 <-> 집계 시트의 유형(치수·시트 이름·TYPE-A 같은 구별 글자로 짝짓는다). 두 번 읽은 값이 다른 항목은 판독 불확실로 표시한다.
    for p in pages:
        if p.get('is_plan'):
            continue                                                   # 평면도의 수량집계표는 위에서 따로 대조(구조물 재료표가 아님)
        a, cons = p['analysis'], p['cons']
        multi = len(a['blocks']) > 1
        shaky = {}
        for d in cons['disagreements']:
            shaky.setdefault(d.get('block', 0), {})[(qs.norm(d['공종']), qs.norm(d['규격']).upper())] = d
        for bi, blk in enumerate(a['blocks']):
            if not blk['material']:
                continue
            label = blk.get('structure') or ''
            page_struct = '' if multi else (a.get('structure') or '')           # 표가 여럿인 쪽의 쪽 전체 구조물 이름은 표마다 다를 수 있어 쓰지 않는다
            shown = (label or page_struct or a.get('title') or '').strip() + (f' {blk["basis"]}' if blk.get('basis') else '')
            entry = {'file': p['file'], 'page': p['page'], 'title': a.get('title'), 'structure': shown, 'sheet': None, 'block': bi,
                     'cmp': {'type': None, 'rows': [], 'notes': ['물량산출서 집계 시트에 같은 치수의 유형이 없습니다.']}}
            s, t, why = qs.pair_summary_type(summaries, a.get('title') or '', page_struct, label)
            if s is not None:
                cmp_ = qs.compare_material_to_type(blk['material'], s['summary'], t)
                for r in cmp_['rows']:
                    d = shaky.get(bi, {}).get((qs.norm(r['공종']), qs.norm(r['규격']).upper()))
                    if d:                                                   # 1차가 '일치'로 나왔어도 두 번 읽은 값이 다르면 일치로 믿지 않는다
                        r['판정'] = '판독 불확실'
                        r['메모'] = f'같은 쪽을 두 번 읽은 값이 달랐습니다({_fmt(d["1차"])} / {_fmt(d["2차"])}). 원본 도면 확인 필요'
                entry.update({'sheet': s['sheet'], 'cmp': cmp_})
            elif why:
                entry['cmp']['notes'] = [why]
            if entry['sheet'] is not None or summaries:
                result['drawing_vs_summary'].append(entry)
    # 집계 합계 <-> 내역서
    for s in summaries:
        rows = None
        for t in bill_tables:
            rows = qs.bill_section_rows(t, s['base'])
            if rows:
                break
        if rows:
            result['bill'].append({'sheet': s['sheet'], 'rows': qs.compare_summary_to_bill(s['summary'], rows)})
        elif bill_tables:
            result['bill'].append({'sheet': s['sheet'], 'rows': None})
    if spec_pages:
        try:
            result['specs'] = drawing_specs.compare(spec_pages, quantity_inputs, estimate_inputs)
        except Exception as e:
            notes.append(f'도면의 연장·천공 지름 표기를 대조하는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
        try:
            result['units'] = drawing_units.compare([{'file': p['file'], 'lines': p['specs'].get('units') or []} for p in spec_pages], quantity_inputs)
        except Exception as e:
            notes.append(f'상세도의 1m당 재료표를 대조하는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
        try:
            result['counts'] = drawing_counts.compare([{'file': p['file'], 'counts': p['specs'].get('counts') or []} for p in spec_pages], quantity_inputs, estimate_inputs)
        except Exception as e:
            notes.append(f'평면도의 기호 개수를 대조하는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
        try:
            result['stations'] = station_areas.compare([{'file': p['file'], 'rows': p['specs'].get('stations') or [], 'slow': p['specs'].get('shapes_slow')} for p in spec_pages], quantity_inputs)
        except Exception as e:
            notes.append(f'횡단면도의 측점별 면적표를 대조하는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
        try:
            result['cards'] = station_cards.compare([{'file': p['file'], 'cards': p['specs'].get('cards') or []} for p in spec_pages], quantity_inputs)
        except Exception as e:
            notes.append(f'횡단면도의 측점마다 적힌 수량표를 대조하는 중 오류가 나 건너뛰었습니다({type(e).__name__}).')
    result['markdown'] = '\n\n'.join(x for x in (to_markdown(result), drawing_specs.markdown(result.get('specs')), drawing_units.markdown(result.get('units')), drawing_counts.markdown(result.get('counts')), station_areas.markdown(result.get('stations')), station_cards.markdown(result.get('cards'))) if x)
    return result


# ------------------------------------------------------------------ 보고서 글
def _cell(s):
    return str(s if s is not None else '').replace('|', '/').replace('\n', ' ').strip()


def _fmt(v):
    return ec.fmt(v) if isinstance(v, (int, float)) else _cell(v)


def _plan_markdown(plan):
    L = []
    items = plan['items']
    n_ok = len([r for r in items if r['verdict'] == '일치'])
    diff = [r for r in items if r['verdict'] == '다름']
    cross = plan['cross']
    none = plan['unmatched']
    L += ['', f'**⑥ 평면도 수량집계표(사업 전체 총수량) ↔ 도면끼리·물량산출서 위치조서 합계** (평면도 {plan.get("pages", 0)}쪽, 항목 {len(items)}개): 위치조서 합계와 일치 {n_ok}개, 다름 {len(diff)}개, 도면끼리 다름 {len(cross)}개, 위치조서에서 짝을 찾지 못해 대조하지 못한 항목 {len(none)}개']
    how = []
    if 'dxf' in plan.get('sources', []):
        how.append('DXF 평면도는 표의 글자를 그대로 읽은 값')
    if 'pdf' in plan.get('sources', []):
        how.append('PDF 평면도는 AI가 이미지에서 옮겨 적은 값이며 쪽마다 두 번 읽어 **두 번 모두 같은 항목만** 사용했습니다. 두 번 읽은 값이 같다는 것이 원본과 같다는 보증은 아니고(같은 오독이 반복될 수 있음), 두 번 모두 빠뜨린 줄은 알 수 없으므로 지적된 항목은 원본 도면에서 확인해 주세요')
    L.append('- 평면도의 선은 개략도라 길이를 재지 않고, 도면 안 수량집계표에 **적힌 숫자**를 읽어 맞췄습니다' + (f' - {"; ".join(how)}. ' if how else '. ')
             + '위치조서의 열 이름이 하나로 정해지지 않으면 대조하지 않고 아래 "대조하지 못함"에 둡니다.')
    bad = [r for r in items if r['verdict'] == '다름' or any(not o['same'] for o in r['other_drawings'])]
    if bad:
        L += ['', '| 도면 | 항목 | 도면 수량 | 물량산출서 위치조서 합계 | 다른 도면의 같은 항목 | 판정 |', '|---|---|---|---|---|---|']
        for r in bad[:LIST_LIMIT]:
            loc = r['location']
            locs = f'{_fmt(loc["qty"])} ({_cell(loc["sheet"])} {_cell(loc["header"])})' if loc else '-'
            oth = ', '.join(f'{_cell(o["file"])} {_cell(o["raw"])}{"" if o["same"] else " (다름)"}' for o in r['other_drawings']) or '-'
            what = '위치조서와 다름' if r['verdict'] == '다름' else '위치조서와 일치' if r['verdict'] == '일치' else '위치조서에서 못 찾음'
            if any(not o['same'] for o in r['other_drawings']):
                what += ', 다른 도면과 다름'
            L.append(f'| {_cell(r["file"])} | {_cell(r["name"])} {_cell(r["spec"])} ({_cell(r["unit"])}) | {_cell(r["raw"])} | {locs} | {oth} | {what} |')
        if len(bad) > LIST_LIMIT:
            L.append(f'\n(앞의 {LIST_LIMIT}건만 표시, {len(bad) - LIST_LIMIT}건 더 있음)')
    else:
        L.append('- 대조한 항목에서 서로 다른 숫자는 없습니다.')
    summed, seen_sum = [], set()
    for r in items:
        so = r.get('sum_of')
        if so and (r['name'], r['spec'], tuple(so['parts'])) not in seen_sum:
            seen_sum.add((r['name'], r['spec'], tuple(so['parts'])))
            summed.append(f'{_cell(r["name"])} {_cell(r["spec"])}'.strip() + ' ' + '+'.join(_cell(x) for x in so['parts']) + f' = {_fmt(so["qty"])}')
    if summed:
        L.append('- 같은 도면의 수량집계표에 같은 항목이 여러 줄이면, 한 줄씩은 위치조서 합계와 달라도 **줄 합계가 위치조서 합계와 같을 때** 일치로 봤습니다: ' + '; '.join(summed[:10]))
    unsure = plan.get('unsure') or []
    if unsure:
        L += ['', f'- ⚠️ **두 번 읽은 값이 달라 대조하지 않은 평면도 항목 {len(unsure)}개**(원본 도면에서 확인):', '', '  | 도면 | 1차 읽기 | 2차 읽기 | 이유 |', '  |---|---|---|---|']
        def _it(x):
            return f'{_cell(x["name"])} {_cell(x["spec"])} {_cell(x["raw"])} {_cell(x["unit"])}'.strip() if x else '(없음)'
        for u in unsure[:LIST_LIMIT]:
            L.append(f'  | {_cell(u["file"])} | {_it(u["a"])} | {_it(u["b"])} | {_cell(u["why"])} |')
    billed = [r for r in items if r.get('bill')]
    if billed:
        ok_b = [r for r in billed if r['bill']['verdict'] == '일치']
        no_b = [r for r in billed if r['bill']['verdict'] == '다름']
        L += ['', f'- **위치조서가 없는 항목 ↔ 내역서**: 일치 {len(ok_b)}개, 다름 {len(no_b)}개, 비교하지 못하고 참고 줄만 보인 항목 {len(billed) - len(ok_b) - len(no_b)}개. '
              '도면 항목 이름의 핵심 단어가 내역서 줄(또는 공종 제목)과 똑같고 단위(길이·면적·부피·개수)가 같을 때만 수량을 비교했습니다. 단위가 다르면(예: 도면 m, 내역서 ㎡) 폭·두께를 알 수 없어 환산하지 않았습니다.',
              '', '  | 도면 | 항목 | 도면 수량 | 내역서 줄 | 판정 |', '  |---|---|---|---|---|']
        for r in billed[:LIST_LIMIT]:
            b = r['bill']
            ls = '; '.join(f'{_cell(l["sheet"])} {l["row"]}행 {_cell(l["name"])} {_cell(l["spec"])} {_fmt(l["qty"])}{_cell(l["unit"])}'.replace('  ', ' ') for l in b['lines'][:3])
            what = {'일치': '내역서와 일치', '다름': '내역서와 다름'}.get(b['verdict']) or ('대조 못함: ' + b['note'])
            L.append(f'  | {_cell(r["file"])} | {_cell(r["name"])} {_cell(r["spec"])} ({_cell(r["unit"])}) | {_cell(r["raw"])} | {ls} ({_cell(b["how"])}) | {what} |')
        if len(billed) > LIST_LIMIT:
            L.append(f'  (앞의 {LIST_LIMIT}건만 표시, {len(billed) - LIST_LIMIT}건 더 있음)')
        none = [r for r in none if not (r.get('bill') and r['bill']['verdict'])]
    labs = plan.get('labels') or []
    if labs:
        same = [x for x in labs if x['verdict'] == '같음']
        rest = [x for x in labs if x['verdict'] != '같음']
        L += ['', f'- **평면도 안 구간 길이 표기(`L=…m`) ↔ 수량집계표** (DXF 평면도, 항목 이름 글자 바로 옆에 적힌 표기만 이름별로 합함): 수량집계표와 같음 {len(same)}개'
              + (f', 확인 필요 {len([x for x in rest if x["verdict"] == "큼"])}개, 판정하지 않음 {len([x for x in rest if x["verdict"] != "큼"])}개' if rest else '')
              + '. 규격이 적히지 않은 표기(예: 도수로설치)는 그 이름의 모든 규격 합계와 비교합니다. 이름 없이 떨어져 있는 표기는 어느 구조물 것인지 알 수 없어 합계에 넣지 않았으므로, 표기 합계가 표보다 작은 경우는 판정하지 않습니다.']
        if rest:
            L += ['', '  | 도면 | 수량집계표 항목 | 수량집계표 합계 | 도면 속 표기 합계 | 비고 |', '  |---|---|---|---|---|']
            for x in rest[:LIST_LIMIT]:
                tb = _fmt(x['table']) if x['table'] is not None else '-'
                L.append(f'  | {_cell(x["file"])} | {_cell(", ".join(x["items"]))} | {tb} | {_fmt(x["labels"])} ({x["n"]}개) | {_cell(x["note"])} |')
    if none:
        L.append('- 위치조서에서 같은 항목을 찾지 못해 대조하지 못한 항목(다른 공종의 물량산출서가 올라오지 않았거나 위치조서 서식이 달라서일 수 있음): '
                 + ', '.join(f'{_cell(r["name"])} {_cell(r["spec"])}'.strip() for r in none[:15]) + (f' 외 {len(none) - 15}개' if len(none) > 15 else ''))
    return L


def to_markdown(res):
    L = []
    pages, summaries = res['pages'], res['summaries']
    if not pages and not summaries:
        return ('\n'.join('- ' + n for n in res['notes'])) if res['notes'] else ''
    sources = {p.get('source', 'pdf') for p in pages}
    how = []
    if 'pdf' in sources or not sources:
        how.append('PDF 도면은 표를 **AI가 이미지에서 옮겨 적은 값**이고(쪽마다 두 번 읽어 두 번 모두 같은 값만 확정)')
    if 'dxf' in sources:
        how.append('DXF 도면은 표를 **CAD 파일에 적힌 글자를 프로그램이 그대로 읽은 값**이고(AI 이미지 판독이 없어 글자는 도면과 같지만, 어느 칸에 속하는지와 장 구분은 선과 글자 위치로 복원한 것이므로 지적된 칸은 원본 도면 확인이 필요)')
    L.append('도면 안의 표 읽기: ' + ', '.join(how) + ', 그 값의 검산·대조·합계는 **프로그램이 계산**했습니다. '
             '아래는 숫자가 서로 다르다는 사실과 근거 위치이며, 원인(설계 변경 미반영 등)은 추정하지 않았습니다. 지적된 칸은 원본 도면에서 확인하세요.')
    if res.get('partial'):
        L.append('- 🚫 **도면 읽기가 중간에 중단되어 일부 쪽만 대조했습니다(전체 도면에 대한 검토가 아닙니다).** 아래 결과는 중단되기 전에 읽은 쪽에 한합니다.')
    for n in res['notes']:
        L.append('- ⚠️ ' + n)
    L.append(f'- 읽은 도면 {res["pages_read"]}쪽(DXF 는 장) 중 표(재료표·철근표)가 있는 쪽 {len(pages)}쪽 · 읽은 물량산출서 집계 시트 {len(summaries)}개')
    nq = res.get('no_quantity_pages') or []
    if nq:
        def _nq(x):
            t = x['title'] or '제목을 읽지 못함(방향이 다르거나 글자가 없는 쪽)'
            names = ', '.join(_cell(n) for n in x['other_tables'][:3])
            if any(k in re.sub(r'\s+', '', n) for n in x['other_tables'] for k in ('재료', '수량', '집계')):          # 이름에 재료·수량·집계가 있는데 재료표 서식(규격·수량 열)으로 읽히지 않은 표
                extra = f' - 수량표로 보이는 표가 있으나 형식을 해석하지 못해 대조하지 못함({names})'
            else:
                extra = f' - 수량표가 아닌 표만 있음({names})' if x['other_tables'] else ''
            return f'{_cell(x["file"])} {x["page"]}쪽 "{_cell(t)}"{extra}'
        L.append(f'- 📭 **수량표(재료표·철근표)가 없어 대조하지 않은 쪽 {len(nq)}쪽** (치수·제품 규격만 있는 상세도, 평면도·횡단면도 등. 이 쪽들의 수량은 도면과 대조하지 못했습니다): '
                 + ' / '.join(_nq(x) for x in nq[:10]) + (f' 외 {len(nq) - 10}쪽' if len(nq) > 10 else ''))

    # ① 확정된 도면 안 불일치
    confirmed = [(p, f) for p in pages for f in p['cons']['confirmed']]
    L += ['', f'**① 도면 안의 불일치({"두 번 읽어 확정" if "pdf" in sources or not sources else "DXF 글자 그대로"}{" · DXF 는 글자 그대로" if "dxf" in sources and "pdf" in sources else ""})** ({len(confirmed)}건)']
    if not confirmed:
        L.append('- 철근표·재료표 안의 산술(길이x본수, 소계, 중량, 합계), 재료표↔철근표, 철근 상세도 표기↔철근표 대조에서 확정된 불일치는 없습니다.')
    else:
        L += ['', '| 도면 | 구분 | 내용 |', '|---|---|---|']
        for p, f in confirmed[:LIST_LIMIT]:
            L.append(f'| {_cell(p["file"])} ({_cell((p["analysis"].get("title") or "").strip())}) | {f["kind"]} | {_cell(f["detail"])} [{_cell(f["where"])}] |')
        if len(confirmed) > LIST_LIMIT:
            L.append(f'\n(앞의 {LIST_LIMIT}건만 표시, {len(confirmed) - LIST_LIMIT}건 더 있음)')

    # ② 판독 불확실
    unsure = [(p, f) for p in pages for f in p['cons']['uncertain']]
    dis = [(p, d) for p in pages for d in p['cons']['disagreements']]
    if unsure or dis:
        L += ['', f'**② 판독이 불확실해 원본 확인이 필요한 곳** (지적 {len(unsure)}건, 두 번 읽은 수량이 다른 재료표 항목 {len(dis)}개)']
        L += ['', '| 도면 | 내용 | 이유 |', '|---|---|---|']
        for p, f in unsure[:LIST_LIMIT]:
            L.append(f'| {_cell(p["file"])} | {f["kind"]}: {_cell(f["detail"])} | {_cell(f.get("why"))} |')
        for p, d in dis[:LIST_LIMIT]:
            spec = f' (규격 글자도 다르게 읽힘: {_cell(d["규격"])} / {_cell(d["spec2"])})' if d.get('spec2') else ''
            why = '두 번 읽은 수량이 다름' if d['1차'] != d['2차'] else '두 번 읽은 규격 글자가 다름(수량은 같음)'
            L.append(f'| {_cell(p["file"])} | 재료표 {_cell(d["공종"])} {_cell(d["규격"])}: 1차 {_fmt(d["1차"])} / 2차 {_fmt(d["2차"])}{spec} | {why} |')

    # ③ 도면 재료표 <-> 집계
    if res['drawing_vs_summary']:
        rows = []
        n_equal = n_notype = 0
        for d in res['drawing_vs_summary']:
            c = d['cmp']
            if not c['type']:
                n_notype += 1
                rows.append((d, None, c['notes'][0] if c['notes'] else '유형을 짝짓지 못함'))
                continue
            for r in c['rows']:
                if r['판정'] == '일치':
                    n_equal += 1
                else:
                    rows.append((d, r, None))
        n_bad = len([x for x in rows if x[1] is not None])
        L += ['', f'**③ 도면 재료표 ↔ 물량산출서 집계(유형별 단위당 수량)**: 일치 {n_equal}개 항목, 어긋난 항목 {n_bad}개, 유형을 짝짓지 못한 도면 {n_notype}쪽']
        if rows:
            L += ['', '| 도면 | 구조물 | 항목 | 도면 | 물량산출서 | 판정 |', '|---|---|---|---|---|---|']
            for d, r, why in rows[:LIST_LIMIT]:
                head = f'{_cell(d["file"])}'
                if r is None:
                    L.append(f'| {head} | {_cell(d["structure"])} | - | - | - | {_cell(why)} |')
                else:
                    memo = f' ({_cell(r["메모"])})' if r.get('메모') else (f' ({_cell(r["공종메모"])})' if r.get('공종메모') else '')
                    L.append(f'| {head} | {_cell(d["structure"])} | {_cell(r["공종"])} {_cell(r["규격"])} | {_fmt(r["도면"])} | {_fmt(r["집계"])} | {r["판정"]}{memo} |')
            if len(rows) > LIST_LIMIT:
                L.append(f'\n(앞의 {LIST_LIMIT}건만 표시, {len(rows) - LIST_LIMIT}건 더 있음)')

    # ④ 집계 시트 점검
    L += ['', '**④ 물량산출서 집계 시트 점검**']
    any_issue = False
    for s in summaries:
        sm = s['summary']
        issues = list(sm['findings'])
        loc = qs.check_types_vs_locations(sm, s['location']) if s['location'] else []
        implied = [r for r in qs.implied_totals(sm) if r['mismatch']]
        if not (issues or loc or implied):
            continue
        any_issue = True
        L.append(f'- **{_cell(s["file"])} / {_cell(s["sheet"])}**')
        for f in issues[:LIST_LIMIT]:
            L.append(f'  - {f["kind"]}: {_cell(f["detail"])} ({_cell(f["where"])})')
        for f in loc:
            L.append(f'  - {f["kind"]}: {_cell(f["detail"])}')
        if implied:
            L += ['', '  개소당 수량 x 개소 수를 모두 곱해 다시 합하면 기재된 합계와 다릅니다:', '', '  | 항목 | 기재 합계 | 다시 계산 | 차이 |', '  |---|---|---|---|']
            for r in implied[:LIST_LIMIT]:
                L.append(f'  | {_cell(r["공종"])} {_cell(r["규격"])} ({_cell(r["단위"])}) | {_fmt(r["recorded"])} | {r["implied"]:.3f} | {r["diff"]:+.3f} |')
    if not any_issue:
        L.append('- 읽은 집계 시트에서 곱셈·합계·위치조서와의 유형·개소 수 모두 어긋난 곳이 없습니다.')

    # ⑤ 집계 합계 <-> 내역서
    if res['bill']:
        L += ['', '**⑤ 물량산출서 집계 합계 ↔ 내역서** (내역서 수량이 정수면 올림·반올림 처리는 일치로 봄)']
        for b in res['bill']:
            if b['rows'] is None:
                L.append(f'- {_cell(b["sheet"])}: 내역서에서 같은 이름의 공종(제목 줄)을 찾지 못해 대조하지 못했습니다.')
                continue
            ok = [r for r in b['rows'] if r['판정'].startswith('일치')]
            diff = [r for r in b['rows'] if r['판정'] == '차이']
            miss = [r for r in b['rows'] if r['판정'].startswith('내역서에서 대응') and (r['집계'] or 0) != 0]
            L.append(f'- **{_cell(b["sheet"])}**: 일치 {len(ok)}개(정수 처리 {len([r for r in ok if "처리" in r["판정"]])}개 포함), 차이 {len(diff)}개, 내역서에서 짝을 찾지 못한 항목 {len(miss)}개')
            if diff:
                L += ['', '  | 항목 | 집계 합계 | 내역서 | 차이 | 내역서 줄 |', '  |---|---|---|---|---|']
                for r in diff[:LIST_LIMIT]:
                    L.append(f'  | {_cell(r["공종"])} {_cell(r["규격"])} | {_fmt(r["집계"])} | {_fmt(r["내역서"])} | {_fmt(r["차이"])} | {_cell(r["내역서줄"])} |')
            if miss:
                L.append('  - 짝을 찾지 못한 항목(내역서에서 구조물별로 나누지 않고 다른 공종에 합산했을 수 있음): ' + ', '.join(f'{_cell(r["공종"])} {_cell(r["규격"])}' for r in miss[:12]))
    plan = res.get('plan')
    if plan:
        L += _plan_markdown(plan)
        L += ['', '※ 이 대조는 도면에 재료표가 있는 구조물 상세도와 물량산출서 집계 시트 서식이 맞는 구조물에 한합니다. 평면도의 수량집계표는 위 ⑥처럼 대조했으며, 위치조서가 없는 항목(포장·차선도색 등)은 내역서에서 이름과 단위가 같은 줄이나 구간만 대조했고(그 밖은 대조하지 못함), 횡단면도의 토공량은 대조하지 못했습니다.']
    else:
        L += ['', '※ 이 대조는 도면에 재료표가 있는 구조물 상세도와 물량산출서 집계 시트 서식이 맞는 구조물에 한합니다. 평면도·횡단면도의 길이·면적 물량(포장, 측구 연장 등)은 대조하지 못했습니다(평면도의 수량집계표는 읽어 대조합니다).']
    return '\n'.join(L)
