"""앵커 접착제(케미칼·에폭시) 주입량 산식의 구멍 깊이 단위 점검.

물량산출서에 [(π/4)×{D²-d²}]×L×n/10³ (ml) 처럼 적힌 식에서 L 은 mm 여야 한다. cm 로 넣으면 주입량이 10분의 1이 된다.
같은 파일의 천공 규격(Φ25, L=0.2m)에 적힌 깊이와 비교해 다르면 알린다. 어느 쪽이 맞는지는 판정하지 않는다."""
import math
import re

_N = r'(\d+(?:\.\d+)?)'
_FORMULA = re.compile(_N + r'\^2-\(?' + _N + r'\)?\^2[)}\]]*[×xX*]' + _N + r'[×xX*]' + _N + r'/(?:10(?:\.0)?\^3|1000(?:\.0)?)(?![\d.])')
_NAME = re.compile(r'케미칼|케미컬|주입재|주입액|주입량|접착제|에폭시')
_DEPTH = re.compile(r'[ΦφØ∅]' + _N + r'[^L]{0,3}L=' + _N + r'(mm|cm|m)?(?![a-zA-Z0-9.])')
_SCALE = {'mm': 1.0, 'cm': 10.0, 'm': 1000.0}
MAX_FOUND = 50


def _row_text(cells):
    return re.sub(r'\s+', '', ''.join(repr(v) if isinstance(v, float) else str(v) for _, v in sorted(cells.items()) if v is not None))


def scan(grids):
    """[(파일 이름, [(시트, [(줄, 칸)], 잘림)])] -> 지적 목록."""
    out = []
    for name, sheets in grids:
        depths, hits = {}, []
        for sheet, rows, _cut in sheets:
            recent = ''
            for rn, cells in rows:
                t = _row_text(cells)
                for d, depth, unit in _DEPTH.findall(t):
                    mm = float(depth) * (_SCALE[unit] if unit else 1000.0 if float(depth) < 5 else 1.0)
                    depths.setdefault(float(d), set()).add(round(mm, 1))
                m = _FORMULA.search(t)
                if m and _NAME.search(recent + t):
                    hits.append((sheet.strip(), rn, *map(float, m.groups())))
                recent = t
        for sheet, rn, hole, bar, length, count in hits:
            known = depths.get(hole, set())
            if not known or hole <= bar or not length or any(abs(length - x) <= 0.02 * x for x in known):
                continue
            tenfold = [x for x in known if abs(length * 10 - x) <= 0.02 * x]
            area = math.pi / 4 * (hole ** 2 - bar ** 2) * count / 1000
            depth = tenfold[0] if tenfold else min(known, key=lambda x: abs(x - length))
            out.append({'file': name, 'sheet': sheet, 'row': rn, 'hole': hole, 'used': length, 'depth': depth, 'count': count,
                        'now': area * length, 'should': area * depth, 'unit_slip': bool(tenfold)})
            if len(out) >= MAX_FOUND:
                return out
    return out


def to_lines(found):
    lines = ['', '**앵커 접착제 주입량 산식 점검** (구멍 깊이가 천공 규격에 적힌 깊이와 다른 것 - 어느 쪽이 맞는지는 확인 필요)', '',
             '| 위치 | 산식의 깊이 | 천공 규격의 깊이 | 구멍 수 | 산식대로 | 천공 규격 깊이로 |', '|---|---|---|---|---|---|']
    for f in found:
        where = f'{f["file"]} / {f["sheet"]} {f["row"]}행'.replace('|', '/')
        slip = ' **(cm 를 mm 자리에 넣은 것으로 보임)**' if f['unit_slip'] else ''
        lines.append(f'| {where} | {f["used"]:g}mm{slip} | {f["depth"]:g}mm (Φ{f["hole"]:g}) | {f["count"]:,.0f} | {f["now"]:,.0f}ml | {f["should"]:,.0f}ml |')
    return lines
