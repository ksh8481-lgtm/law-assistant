"""DXF 도면에서 표(재료표·철근표 등)를 복원한다. AI 를 쓰지 않는다.

[원리] CAD 도면의 표는 가로·세로 선(LINE/LWPOLYLINE)과 칸마다 따로 놓인 글자(TEXT/MTEXT)로 되어 있다. 선이 만나는 덩어리를 표 격자로 보고,
글자의 위치로 어느 칸에 들어가는지 정해 줄 단위로 읽는다. 값은 도면에 적힌 글자 그대로이므로 PDF 이미지를 AI 가 읽을 때의 오독이 없다.
결과는 drawing_tables.analyze_page 가 받는 모양({'title','structure','tables':[{'name','structure','basis','columns','rows'}], ...})과 같다.
[읽는 것] ENTITIES 와 INSERT 로 불러온 블록(이동·배율·회전 반영). 병합된 칸(칸 사이 선이 없음)은 첫 줄에만 값을 쓰고 나머지는 빈 문자열(PDF 읽기와 같은 약속).
[읽지 못하는 것] 바이너리 DXF, 회전되어 비스듬한 표, 선 없이 글자만 늘어놓은 표, 철근 상세도의 표기(① H13 L=5,800 N=10)는 아직 읽지 않는다(rebar_callouts 비어 있음).
"""
import bisect
import io
import math
import re
import sys
import threading
import time

MAX_BYTES = 20 * 1024 * 1024         # 운영 서버 메모리(512MB) 때문. 실측: 35MB 파일을 읽으면 최대 약 500MB(개선 전)
MAX_STORED_PAIRS = 1_000_000        # 파싱하며 저장하는 (그룹코드, 값) 상한. 실측 집수정 5.3MB 파일은 약 20만 쌍. 비어 있는 객체 200만 개짜리 22MB 파일이 파싱만으로 735MB 를 쓰는 것을 막는다
MAX_ENTITIES = 250_000
MAX_AXIS_LINES = 60_000              # 가로·세로 선 개수 상한(실측 집수정 약 3천 개). 24만 개짜리 파일이 100초 넘게 걸리는 것을 막는다
MAX_LINK_CHECKS = 4_000_000          # 선끼리 닿는지 확인하는 횟수 상한
MAX_GRIDS = 1500
MAX_SECONDS = 45.0                   # 한 파일을 읽는 데 쓸 수 있는 시간(게이트웨이 60초 한도 안, 작업은 백그라운드라 실제로는 더 여유가 있지만 서버 스레드 하나를 오래 점유하지 않게)
MAX_EXPANDED = 400_000               # INSERT 를 풀어 낸 객체 수 상한(블록이 반복해 불려 폭주하는 것 방지)
MAX_DEPTH = 4
MAX_GRID_CELLS = 4000


_LOCAL = threading.local()


def _tick():
    """읽는 시간이 한도를 넘으면 중단한다(호출 지점은 반복문 안)."""
    dl = getattr(_LOCAL, 'deadline', None)
    if dl is not None and time.monotonic() > dl:
        raise DxfError(f'도면을 읽는 데 {int(MAX_SECONDS)}초가 넘게 걸려 중단했습니다(선·글자가 너무 많은 도면). 필요한 부분만 남겨 다시 저장하거나 PDF 로 출력해 올려 주세요.')


class DxfError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 이유를 담는다."""


# ------------------------------------------------------------------ 읽기
def _decode(raw):
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        pass
    m = re.search(rb'\$DWGCODEPAGE\s*\r?\n\s*3\s*\r?\n\s*([A-Za-z0-9_\-]+)', raw)
    cp = (m.group(1).decode('ascii', 'ignore').upper() if m else '')
    enc = {'ANSI_1252': 'cp1252', 'ANSI_932': 'cp932', 'ANSI_936': 'gbk', 'ANSI_950': 'cp950'}.get(cp, 'cp949')
    other, utf8 = raw.decode(enc, errors='replace'), raw.decode('utf-8', errors='replace')
    # UTF-8 도면(AutoCAD 2007 이후)에 깨진 바이트가 조금 섞인 경우: 전체를 cp949 로 읽으면 한글이 모두 깨진다(실측: 19개 중 8개). 덜 깨지는 쪽을 쓴다
    return utf8 if utf8.count('\ufffd') < other.count('\ufffd') else other


def _iter_pairs(text):
    """(그룹코드, 값)을 한 쌍씩 돌려준다(전체를 목록으로 만들지 않아 큰 파일에서도 메모리를 아낀다). 999 는 주석이라 건너뛴다(변환 프로그램이 맨 앞에 붙인다)."""
    it = iter(io.StringIO(text))
    for c in it:
        c = c.strip()
        if not c:
            continue
        v = next(it, None)
        if v is None:
            return
        try:
            code = int(c)
        except ValueError:
            raise DxfError('DXF 형식이 아니거나 손상된 파일입니다. CAD 에서 DXF 로 다시 저장해 올려 주세요.')
        if code != 999:
            yield code, v.rstrip('\r\n')


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


_KEEP_TYPES = frozenset(('LINE', 'LWPOLYLINE', 'POLYLINE', 'VERTEX', 'SEQEND', 'TEXT', 'MTEXT', 'ATTRIB', 'INSERT'))
_KEEP_CODES = frozenset((1, 2, 3, 8, 10, 11, 20, 21, 40, 41, 42, 50, 70, 71, 72, 73))       # 읽는 데 쓰는 그룹코드만 남긴다(나머지는 버려 메모리 절약)


def parse(raw):
    """DXF 바이트 -> (ENTITIES 객체 목록, 블록 {이름: {'base':(x,y), 'ents':[...]}}). 쓰지 않는 객체·그룹코드는 저장하지 않는다."""
    if raw[:18] == b'AutoCAD Binary DXF':
        raise DxfError('이 DXF 는 바이너리 형식이라 읽지 못합니다. CAD 에서 [다른 이름으로 저장] 으로 ASCII DXF 로 저장해 올려 주세요.')
    pairs = _iter_pairs(_decode(raw))
    first = next(pairs, None)
    if first != (0, 'SECTION'):
        raise DxfError('DXF 형식이 아니거나 손상된 파일입니다. CAD 에서 DXF 로 다시 저장해 올려 주세요.')
    entities, blocks = [], {}
    sec, cur, blk, in_block_header = '', None, None, False
    pending = [first]
    stored = n_ent = n_loop = 0
    while True:
        pr = pending.pop() if pending else next(pairs, None)
        if pr is None:
            break
        code, val = pr
        n_loop += 1
        if n_loop & 0x3FFFF == 0:
            _tick()
        if code == 0:
            v = val.strip()
            in_block_header = False
            if v == 'SECTION':
                nxt = next(pairs, None)
                sec = nxt[1].strip() if nxt else ''
                cur = None
                continue
            if v == 'ENDSEC':
                sec, cur, blk = '', None, None
                continue
            if v == 'EOF':
                break
            if sec == 'BLOCKS' and v == 'BLOCK':
                blk = {'name': '', 'base': (0.0, 0.0), 'ents': []}
                cur = None
                in_block_header = True
                continue
            if sec == 'BLOCKS' and v == 'ENDBLK':
                if blk is not None and blk['name']:
                    blocks[blk['name']] = blk
                blk, cur = None, None
                continue
            if v in _KEEP_TYPES and (sec == 'ENTITIES' or (sec == 'BLOCKS' and blk is not None)):
                n_ent += 1
                if n_ent > MAX_ENTITIES:
                    raise DxfError('도면 객체가 너무 많아(25만 개 초과) 읽지 못했습니다. 필요한 부분만 남겨 다시 저장하거나 PDF 로 출력해 올려 주세요.')
                cur = {'type': v, 'g': []}
                (entities if sec == 'ENTITIES' else blk['ents']).append(cur)
            else:
                cur = None
            continue
        if in_block_header and blk is not None:
            if code == 2 and not blk['name']:
                blk['name'] = val.strip()
            elif code == 10:
                blk['base'] = (_f(val), blk['base'][1])
            elif code == 20:
                blk['base'] = (blk['base'][0], _f(val))
            continue
        if cur is not None and code == 8:
            cur['layer'] = sys.intern(val.strip())                         # 층 이름은 종류가 적어 같은 글자를 나눠 쓴다
        if cur is not None and code in _KEEP_CODES:
            stored += 1
            if stored > MAX_STORED_PAIRS:
                raise DxfError('도면 내용이 너무 많아 읽지 못했습니다. 필요한 부분만 남겨 다시 저장하거나 PDF 로 출력해 올려 주세요.')
            cur['g'].append((code, val))
    return entities, blocks


def _first(e, code, default=None):
    for c, v in e['g']:
        if c == code:
            return v
    return default


def _all(e, code):
    return [v for c, v in e['g'] if c == code]


# ------------------------------------------------------------------ 좌표 변환
class _M:
    """2차원 변환: x' = a*x + c*y + tx, y' = b*x + d*y + ty"""
    __slots__ = ('a', 'b', 'c', 'd', 'tx', 'ty')

    def __init__(self, a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0):
        self.a, self.b, self.c, self.d, self.tx, self.ty = a, b, c, d, tx, ty

    def pt(self, x, y):
        return (self.a * x + self.c * y + self.tx, self.b * x + self.d * y + self.ty)

    def then(self, outer):
        """self 를 먼저, outer 를 나중에 적용하는 변환."""
        return _M(outer.a * self.a + outer.c * self.b, outer.b * self.a + outer.d * self.b,
                  outer.a * self.c + outer.c * self.d, outer.b * self.c + outer.d * self.d,
                  outer.a * self.tx + outer.c * self.ty + outer.tx, outer.b * self.tx + outer.d * self.ty + outer.ty)

    def scale(self):
        return math.hypot(self.a, self.b)

    def angle(self):
        return math.degrees(math.atan2(self.b, self.a))


def _insert_matrix(e, base):
    sx, sy = _f(_first(e, 41), 1.0), _f(_first(e, 42), 1.0)
    rot = math.radians(_f(_first(e, 50)))
    ix, iy = _f(_first(e, 10)), _f(_first(e, 20))
    co, si = math.cos(rot), math.sin(rot)
    # 블록 기준점 -> 원점 -> 배율 -> 회전 -> 삽입점
    m = _M(1, 0, 0, 1, -base[0], -base[1])
    m = m.then(_M(sx, 0, 0, sy))
    m = m.then(_M(co, si, -si, co))
    return m.then(_M(1, 0, 0, 1, ix, iy))


# ------------------------------------------------------------------ 객체 -> 선분·글자
def _est_width(text, h):
    w = 0.0
    for ch in text:
        w += h * (1.0 if ord(ch) > 0x2E80 else 0.55)
    return w


def _text_item(e, m):
    from project_docs import _dxf_clean_text
    typ = e['type']
    if typ == 'MTEXT':
        body = ''.join(_all(e, 3)) + (_first(e, 1, '') or '')
    else:
        body = _first(e, 1, '') or ''
    text = _dxf_clean_text(body)
    if not text:
        return None
    sc = m.scale() or 1.0
    h = _f(_first(e, 40)) * sc
    if h <= 0:
        return None
    x, y = m.pt(_f(_first(e, 10)), _f(_first(e, 20)))
    ang = _f(_first(e, 50)) + m.angle()
    if typ == 'MTEXT':
        wref = _f(_first(e, 41)) * sc
        w = wref if wref > 0 else _est_width(text, h)
        attach = int(_f(_first(e, 71), 1))
        col = (attach - 1) % 3                       # 0 왼쪽 1 가운데 2 오른쪽
        row = (attach - 1) // 3                      # 0 위 1 가운데 2 아래
        cx = x + (w / 2 if col == 0 else 0.0 if col == 1 else -w / 2)
        cy = y + (-h / 2 if row == 0 else 0.0 if row == 1 else h / 2)
        # MTEXT 방향이 11/21 방향 벡터로 주어지면 각도를 거기서 얻는다
        dx, dy = _first(e, 11), _first(e, 21)
        if dx is not None and dy is not None and _first(e, 50) is None:
            ang = math.degrees(math.atan2(_f(dy), _f(dx))) + m.angle()
    else:
        w = _est_width(text, h) * (_f(_first(e, 41), 1.0) or 1.0)
        h1, v1 = int(_f(_first(e, 72))), int(_f(_first(e, 73)))
        if h1 or v1:
            ax, ay = m.pt(_f(_first(e, 11), _f(_first(e, 10))), _f(_first(e, 21), _f(_first(e, 20))))
        else:
            ax, ay = x, y
        if h1 in (3, 5) and _first(e, 11) is not None:        # 맞춤/채움: 두 점의 가운데
            cx = (x + ax) / 2
        elif h1 in (1, 4):
            cx = ax
        elif h1 == 2:
            cx = ax - w / 2
        else:
            cx = ax + w / 2
        if v1 == 0:
            cy = ay + 0.35 * h
        elif v1 == 1:
            cy = ay + 0.5 * h
        elif v1 == 2:
            cy = ay
        else:
            cy = ay - 0.5 * h
    return {'text': text, 'x': cx, 'y': cy, 'h': h, 'w': w, 'ang': ang % 360, 'layer': _first(e, 8, '')}


def _segments(e, m):
    """LINE/LWPOLYLINE/POLYLINE 의 선분 [(x1,y1,x2,y2)]. VERTEX 는 별도 객체라 호출한 쪽에서 모은다."""
    typ = e['type']
    out = []
    if typ == 'LINE':
        p, q = m.pt(_f(_first(e, 10)), _f(_first(e, 20))), m.pt(_f(_first(e, 11)), _f(_first(e, 21)))
        out.append((p[0], p[1], q[0], q[1]))
    elif typ == 'LWPOLYLINE':
        xs, ys = _all(e, 10), _all(e, 20)
        pts = [m.pt(_f(a), _f(b)) for a, b in zip(xs, ys)]
        closed = int(_f(_first(e, 70))) & 1
        for i in range(len(pts) - 1):
            out.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
        if closed and len(pts) > 2:
            out.append((pts[-1][0], pts[-1][1], pts[0][0], pts[0][1]))
    return out


def flatten(entities, blocks, layers=None):
    """ENTITIES 를 INSERT 까지 풀어 (선분 목록, 글자 목록)으로 만든다. layers 목록을 주면 선분마다의 층 이름을 같은 차례로 넣는다."""
    segs, texts = [], []
    budget = [MAX_EXPANDED]

    def walk(ents, m, depth, stack, over=''):
        pl = None                                              # 옛 POLYLINE/VERTEX
        done = ''
        for e in ents:
            if layers is not None:
                layers.extend([done] * (len(segs) - len(layers)))
                done = e.get('layer', '')
                if e['type'] in ('SEQEND', 'VERTEX') and pl is not None:
                    done = pl['layer']
                elif done == '0' and over:                     # 블록 안의 0 층은 블록을 놓은 층을 따른다
                    done = over
            budget[0] -= 1
            if budget[0] & 0x3FFF == 0:
                _tick()
            if budget[0] < 0:
                raise DxfError('도면 객체가 너무 많아(25만 개 초과) 읽지 못했습니다. 필요한 부분만 남겨 다시 저장해 올려 주세요.')
            typ = e['type']
            if typ == 'POLYLINE':
                pl = {'pts': [], 'closed': int(_f(_first(e, 70))) & 1, 'layer': done}
                continue
            if typ == 'VERTEX' and pl is not None:
                pl['pts'].append(m.pt(_f(_first(e, 10)), _f(_first(e, 20))))
                continue
            if typ == 'SEQEND' and pl is not None:
                pts = pl['pts']
                for i in range(len(pts) - 1):
                    segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
                if pl['closed'] and len(pts) > 2:
                    segs.append((pts[-1][0], pts[-1][1], pts[0][0], pts[0][1]))
                pl = None
                continue
            if typ in ('LINE', 'LWPOLYLINE'):
                segs.extend(_segments(e, m))
            elif typ in ('TEXT', 'MTEXT', 'ATTRIB'):
                t = _text_item(e, m)
                if t:
                    texts.append(t)
            elif typ == 'INSERT' and depth < MAX_DEPTH:
                name = (_first(e, 2, '') or '').strip()
                b = blocks.get(name)
                if b is None or name in stack:
                    continue
                walk(b['ents'], _insert_matrix(e, b['base']).then(m), depth + 1, stack | {name}, done)

        if layers is not None:
            layers.extend([done] * (len(segs) - len(layers)))

    walk(entities, _M(), 0, frozenset())
    return segs, texts


# ------------------------------------------------------------------ 표 격자 찾기
def _cluster(vals, tol):
    """가까운 값끼리 묶어 대표값(평균) 목록을 돌려준다."""
    vals = sorted(vals)
    out, cur = [], []
    for v in vals:
        if cur and v - cur[-1] > tol:
            out.append(sum(cur) / len(cur))
            cur = []
        cur.append(v)
    if cur:
        out.append(sum(cur) / len(cur))
    return out


def _axis_lines(segs, tol):
    """수평선 [(y,x1,x2)], 수직선 [(x,y1,y2)]. 비스듬한 선은 버린다. 선이 너무 많으면(지도·평면도 등) 표를 찾는 계산이 폭주하므로 거절한다."""
    hs, vs = [], []
    for x1, y1, x2, y2 in segs:
        if abs(y1 - y2) <= tol and abs(x1 - x2) > tol:
            hs.append(((y1 + y2) / 2, min(x1, x2), max(x1, x2)))
        elif abs(x1 - x2) <= tol and abs(y1 - y2) > tol:
            vs.append(((x1 + x2) / 2, min(y1, y2), max(y1, y2)))
        if len(hs) + len(vs) > MAX_AXIS_LINES:
            raise DxfError(f'가로·세로 선이 너무 많아({MAX_AXIS_LINES // 10000}만 개 초과) 표를 찾지 못했습니다. 지도·평면도처럼 선이 많은 도면은 표가 있는 상세도만 따로 저장하거나 PDF 로 출력해 올려 주세요.')
    return hs, vs


def _components(hs, vs, tol):
    """서로 닿은 수평선·수직선 덩어리. 반환: [(수평선 번호 목록, 수직선 번호 목록)]. 확인 횟수가 상한을 넘으면 거절한다."""
    n = len(hs) + len(vs)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    vorder = sorted(range(len(vs)), key=lambda i: vs[i][0])
    vx = [vs[i][0] for i in vorder]
    checks = 0
    for hi, (y, x1, x2) in enumerate(hs):
        lo = bisect.bisect_left(vx, x1 - tol)
        hi_ = bisect.bisect_right(vx, x2 + tol)
        checks += hi_ - lo
        if checks > MAX_LINK_CHECKS:
            raise DxfError('선이 서로 얽힌 정도가 너무 커서(큰 격자·지도 등) 표를 찾지 못했습니다. 표가 있는 상세도만 따로 저장하거나 PDF 로 출력해 올려 주세요.')
        if hi & 0x3FF == 0:
            _tick()
        for j in range(lo, hi_):
            vi = vorder[j]
            _, y1, y2 = vs[vi]
            if y1 - tol <= y <= y2 + tol:
                union(hi, len(hs) + vi)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = []
    for g in groups.values():
        out.append(([i for i in g if i < len(hs)], [i - len(hs) for i in g if i >= len(hs)]))
    return out


def _coverage(spans, lo, hi):
    """spans(정렬된 (시작,끝) 목록)가 [lo,hi] 구간을 얼마나 덮는지(0~1)."""
    if hi - lo <= 0:
        return 1.0
    covered, cur = 0.0, lo
    for a, b in spans:
        a, b = max(a, cur), min(b, hi)
        if b > a:
            covered += b - a
            cur = b
    return covered / (hi - lo)


def _grid_tables(segs, texts):
    heights = sorted(t['h'] for t in texts)
    unit = heights[len(heights) // 2] if heights else 1.0
    tol = max(unit * 0.25, 1e-9)
    hs, vs = _axis_lines(segs, tol)
    out = []
    for hidx, vidx in _components(hs, vs, tol):
        H = [hs[i] for i in hidx]
        V = [vs[i] for i in vidx]
        if len(H) < 3 or len(V) < 2:
            continue
        ys = _cluster([y for y, _, _ in H], tol)
        xs = _cluster([x for x, _, _ in V], tol)
        if len(ys) < 3 or len(xs) < 3 or (len(ys) - 1) * (len(xs) - 1) > MAX_GRID_CELLS:
            continue
        ys_asc = sorted(ys)
        hspans = {}
        for y, a, b in H:                                       # 선을 가장 가까운 줄 경계에 한 번만 배정(칸마다 모든 선을 훑지 않는다)
            k = bisect.bisect_left(ys_asc, y)
            cand = [c for c in (k - 1, k) if 0 <= c < len(ys_asc)]
            k = min(cand, key=lambda c: abs(ys_asc[c] - y))
            if abs(ys_asc[k] - y) <= tol * 1.5:
                hspans.setdefault(k, []).append((a, b))
        for k in hspans:
            hspans[k].sort()
        out.append({'ys': sorted(ys, reverse=True), 'ys_asc': ys_asc, 'xs': sorted(xs), 'hspans': hspans, 'tol': tol, 'unit': unit})
        if len(out) > MAX_GRIDS:
            raise DxfError('표처럼 보이는 격자가 너무 많아 읽지 못했습니다. 표가 있는 상세도만 따로 저장하거나 PDF 로 출력해 올려 주세요.')
    return out


_HEADER_WORDS = ('공종', '규격', '단위', '수량')


def _table_layer_texts(g, cand, x0, x1, ybot, ytop, tol):
    """평면도 한쪽에 '수량집계표'를 놓은 도면은 표 안쪽에 평면도 글자('L=48.0m' 등)가 겹쳐 있다. 머리줄 글자(공종·규격·단위·수량)가 있는 도면층을 표의 층으로 보고,
    표 안쪽의 다른 층 글자는 칸에 넣지 않는다('수량집계표' 제목이 표 안에 있을 때만). 다른 층 글자가 안쪽에 실제로 있고, 표 층 글자가 8개 이상일 때만 거른다.
    단, 다른 층 글자가 표 층 글자와 같은 높이(칸 아래선에서 같은 거리)에 줄 맞춰 놓여 있으면(70% 이상) 표 칸의 글자이므로 거르지 않는다(칸마다 층이 다른 표)."""
    def inside(t):
        return x0 - tol <= t['x'] <= x1 + tol and ybot - tol <= t['y'] <= ytop + tol
    ins = [t for t in cand if inside(t)]
    layers = {}
    for t in ins:
        if t.get('layer') and re.sub(r'\s+', '', t['text']) in _HEADER_WORDS:
            layers[t['layer']] = layers.get(t['layer'], 0) + 1
    if not layers or not any(re.sub(r'[\s▣]+', '', t['text']).endswith('수량집계표') for t in ins):
        return cand                                              # '수량집계표' 제목이 있는 표에만 적용(재료표 등은 칸마다 층이 달라도 모두 읽는다: 실제 08 도면)
    lay = max(layers, key=layers.get)
    if layers[lay] < 3:                                          # 머리 글자가 세 개 이상 같은 층에 있어야 표의 층으로 인정
        return cand
    same = [t for t in ins if t.get('layer') == lay]
    other = [t for t in ins if t.get('layer') != lay]
    if len(same) < 8 or not other:
        return cand
    neg = [-y for y in g['ys']]

    def offset(t):
        r = min(max(bisect.bisect_right(neg, -t['y']) - 1, 0), len(g['ys']) - 2)
        return t['y'] - g['ys'][r + 1]

    offs = sorted(offset(t) for t in same)
    med = offs[len(offs) // 2]
    aligned = sum(1 for t in other if abs(offset(t) - med) <= g['unit'] * 0.35)
    if aligned >= 0.7 * len(other):
        return cand
    keep = {id(t) for t in same}
    return [t for t in cand if id(t) in keep or not inside(t)]


def _fill_grid(g, tindex):
    """격자에 글자를 넣는다. 위아래 칸 사이에 선이 없으면 세로로 병합된 칸으로 본다. 좌우 칸 사이 선이 없는 줄(소계 줄처럼 구분선을 안 그린 곳)은 병합으로 보지 않고 글자의 x 위치로 열을 정한다(사람이 읽는 방식).
    단, 병합으로 본 칸 안에 글자가 둘 이상의 줄에 걸쳐 있으면(선이 빠진 것인지 진짜 병합인지 알 수 없음) 병합하지 않고 칸마다 따로 읽는다. 이때 모호한 병합 수를 센다."""
    ys, xs, tol = g['ys'], g['xs'], g['tol']
    nr, nc = len(ys) - 1, len(xs) - 1
    parent = {(r, c): (r, c) for r in range(nr) for c in range(nc)}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    asc = g['ys_asc']
    for r in range(nr):
        for c in range(nc):
            if r + 1 < nr:
                k = len(asc) - 1 - (r + 1)                       # ys 는 내림차순, asc 는 오름차순
                if _coverage(g['hspans'].get(k, []), xs[c], xs[c + 1]) < 0.6:
                    union((r, c), (r + 1, c))
    x0, x1, ytop, ybot = xs[0], xs[-1], ys[0], ys[-1]
    neg_ys = [-y for y in ys]
    cand = tindex.within_x(x0 - g['unit'] * 4, x1 + g['unit'] * 4)
    cand = _table_layer_texts(g, cand, x0, x1, ybot, ytop, tol)
    based = []                                                    # (글자, 기본 칸) - 병합 전 칸
    caps = []
    for t in cand:
        if t['ang'] > 1 and t['ang'] < 359:                    # 세워진 글자는 표 칸으로 읽지 않는다
            continue
        if x0 - tol <= t['x'] <= x1 + tol and ybot - tol <= t['y'] <= ytop + tol:
            c = bisect.bisect_right(xs, t['x']) - 1
            r = bisect.bisect_right(neg_ys, -t['y']) - 1
            based.append((t, (min(max(r, 0), nr - 1), min(max(c, 0), nc - 1))))
        elif ytop < t['y'] <= ytop + max(g['unit'] * 4.0, 2.5 * (ytop - ybot) / nr):
            caps.append(t)
    region_rows = {}
    for t, (r, c) in based:
        region_rows.setdefault(find((r, c)), set()).add(r)
    ambiguous = 0
    for root, rows_ in region_rows.items():
        if len(rows_) > 1:                                        # 병합 칸 안에 글자가 여러 줄에 걸쳐 있다 -> 병합을 풀고 칸마다 읽는다
            ambiguous += 1
            for cell in [k for k in parent if find(k) == root]:
                parent[cell] = cell
    cells = {}
    for t, base in based:
        cells.setdefault(find(base), []).append(t)
    return nr, nc, find, cells, caps, ambiguous


class _TextIndex:
    """글자를 x 순으로 정렬해 두고 표 가로 범위의 글자만 빠르게 고른다(표 수 x 글자 수 전체 비교를 피한다)."""
    def __init__(self, texts):
        self.items = sorted(texts, key=lambda t: t['x'])
        self.xs = [t['x'] for t in self.items]

    def within_x(self, lo, hi):
        return self.items[bisect.bisect_left(self.xs, lo):bisect.bisect_right(self.xs, hi)]


def _cell_text(items):
    """한 칸의 글자 -> 문자열. 위아래로 겹쳐 놓인 글자(M 위의 3 같은 위첨자)는 같은 줄로 본다."""
    if not items:
        return ''
    hmax = max(t['h'] for t in items)
    lines = []
    for t in sorted(items, key=lambda t: -t['y']):
        for ln in lines:
            if abs(ln['y'] - t['y']) <= hmax * 0.9:
                ln['items'].append(t)
                break
        else:
            lines.append({'y': t['y'], 'items': [t]})
    parts = []
    for ln in sorted(lines, key=lambda ln: -ln['y']):
        parts.append(' '.join(t['text'] for t in sorted(ln['items'], key=lambda t: t['x'])) if len(ln['items']) > 1 else ln['items'][0]['text'])
    s = ' '.join(parts)
    s = re.sub(r'(?<=[가-힣])\s+(?=[가-힣])', '', s) if len(s) < 14 and re.fullmatch(r'[가-힣\s]+', s) else s   # '공  종' -> '공종'
    s = re.sub(r'\s+', ' ', s).strip()
    return _unit_fix(s)


def _unit_fix(s):
    m = re.fullmatch(r'[Mm]\s*([23])', s)
    if m:
        return 'm' + m.group(1)
    m = re.fullmatch(r'([23])\s*[Mm]', s)                       # 위첨자가 먼저 읽힌 경우
    if m:
        return 'm' + m.group(1)
    return {'TON': 'ton', 'Ton': 'ton'}.get(s, s)


def _table_label(g, tindex, nr):
    """표 바로 위(표 높이의 8배 안)에 있는 큰 글자(그림 제목: 'TYPE - A', 'U형수로(0.5×0.5)' 등) 중 표 가로 범위와 겹치고 가장 가까운 것.
    표 이름('재료표')·기준('(1m당)')·축척·치수·장 제목(번호가 붙은 것)은 제외한다."""
    xs, ys, unit = g['xs'], g['ys'], g['unit']
    x0, x1, ytop, ybot = xs[0], xs[-1], ys[0], ys[-1]
    w, hgt = x1 - x0, ytop - ybot
    best, bd, bt = '', None, None
    for t in tindex.within_x(x0 - w * 0.1, x1 + w * 0.1):
        if t['h'] < unit * 1.4 or not (ytop < t['y'] <= ytop + max(hgt * 8, unit * 30)):
            continue
        n = re.sub(r'\s+', '', t['text'])
        if (not 2 <= len(n) <= 40 or n.endswith('표') or re.search(r'S=|^\(?[\d.,x×X\s/:-]+\)?$|당\)?$', n)
                or _SHEET_NO.search(n) or re.fullmatch(r'[A-Za-z]{1,2}', n)):
            continue
        d = t['y'] - ytop + abs(t['x'] - (x0 + x1) / 2) * 0.5
        if bd is None or d < bd:
            best, bd, bt = re.sub(r'\s+', ' ', t['text']).strip(), d, t
    if best and re.fullmatch(r'TYPE[-\s]*[A-Za-z0-9]+', re.sub(r'\s+', '', best), re.I):
        # 'TYPE - A' 만으로는 어느 구조물인지 알 수 없다 -> 그 위에 따로 적힌 묶음 제목('J 형 측 구 상 세')을 앞에 붙인다
        parent, pd = None, None
        for t in tindex.within_x(bt['x'] - w * 1.5, bt['x'] + w * 1.5):
            n = re.sub(r'\s+', '', t['text'])
            if t['h'] > bt['h'] and bt['y'] < t['y'] <= bt['y'] + bt['h'] * 14 and len(n) >= 3 and not n.endswith('표') and not _SHEET_NO.search(n) and not re.search(r'S=|TYPE', n, re.I):
                dd = (t['y'] - bt['y']) + abs(t['x'] - bt['x']) * 0.2
                if pd is None or dd < pd:
                    parent, pd = t, dd
        if parent is not None:
            best = re.sub(r'\s+', ' ', parent['text']).strip() + ' ' + best
    return best


def _table_from_grid(g, tindex):
    nr, nc, find, cells, caps, ambiguous = _fill_grid(g, tindex)
    ys, xs = g['ys'], g['xs']
    rows = []
    seen = set()
    for r in range(nr):
        row = []
        for c in range(nc):
            rep = find((r, c))
            if rep in seen:
                row.append('')
            else:
                seen.add(rep)
                row.append(_cell_text(cells.get(rep, [])))
        rows.append(row)
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        return None
    filled = sum(1 for r in rows for c in r if c)
    if filled < 4:
        return None
    # 머리글: 첫 줄. 글자가 하나도 없는 열은 버린다.
    keep = [c for c in range(nc) if any(r[c] for r in rows)]
    rows = [[r[c] for c in keep] for r in rows]
    cap_text = [t for t in sorted(caps, key=lambda t: (-t['y'], t['x']))]
    name = ''
    basis = ''
    for t in cap_text:
        s = t['text']
        nrm = re.sub(r'\s+', '', s)
        if re.search(r'당\)$', nrm) and not basis:
            basis = nrm
        elif nrm.endswith('표') and not name:
            name = nrm
    return {'name': name, 'structure': _table_label(g, tindex, nr) if name in ('재료표', '') or '재료' in name else '', 'basis': basis, 'columns': rows[0], 'rows': rows[1:], 'x': xs[0], 'y': ys[0], 'ambiguous': ambiguous}


# ------------------------------------------------------------------ 제목·축척
def _title_and_scale(texts, fallback):
    title, best = '', 0.0
    for t in texts:
        nrm = re.sub(r'\s+', '', t['text'])
        if ('상세도' in nrm or '평면도' in nrm or '단면도' in nrm or '일반도' in nrm) and t['h'] > best and 'A-A' not in nrm and 'B-B' not in nrm:
            title, best = nrm, t['h']
    scale = ''
    for t in texts:
        m = re.search(r'S\s*=\s*1\s*:\s*\d+', t['text'])
        if m:
            scale = re.sub(r'\s+', '', m.group(0))
            break
    return title or fallback, scale


_SHEET_TITLE = re.compile(r'(상세도|표준도|계획도)')
_SHEET_NO = re.compile(r'\(\s*\d+(?:\s*[-~]\s*\d+)?\s*\)\s*$')
_DIMS = re.compile(r'^\(?\s*\d+(?:\.\d+)?\s*[Xx×]\s*\d+(?:\.\d+)?(?:\s*[Xx×]\s*\d+(?:\.\d+)?)?\s*\)?$')


def _sheet_anchors(texts):
    """장 제목 글자: '...상세도' 이름별로 글자가 가장 큰 것(같은 제목이 같은 장에 작게 또 적혀 있어도 큰 것을 기준으로 한다). 철근상세도·단면 표기는 제외.
    같은 이름이 같은 크기로 둘 이상이면(다른 장에 같은 제목) 별개의 장으로 본다. 반환: {키: 글자}, 키는 이름 또는 '이름#번호'."""
    by_name = {}
    for t in texts:
        n = re.sub(r'\s+', '', t['text'])
        if _SHEET_TITLE.search(n) and '철근상세도' not in n and not n.startswith('단면') and len(n) <= 40:
            by_name.setdefault(n, []).append(t)
    numbered = {n: v for n, v in by_name.items() if _SHEET_NO.search(n)}
    if numbered:                                      # '(2-1)' 같은 장 번호가 붙은 제목이 있으면 그것만 장 제목이다('관매설 상세도'는 장 안의 그림 제목)
        by_name = numbered
    anchors = {}
    for n, items in by_name.items():
        top = max(t['h'] for t in items)
        big = sorted((t for t in items if t['h'] >= top * 0.8), key=lambda t: (-t['y'], t['x']))
        if len(big) == 1:
            anchors[n] = big[0]
        else:
            for i, t in enumerate(big, 1):
                anchors[f'{n}#{i}'] = t
    return anchors


def _structure_near(anchor, texts):
    """제목 바로 옆에 적힌 구조물 치수 '( 1.0 X 1.0 X 0.9 )' (PDF 에서 AI 가 structure 로 읽던 것)."""
    best, bd = '', None
    for t in texts:
        if not _DIMS.match(t['text'].strip()):
            continue
        dy, dx = abs(t['y'] - anchor['y']), abs(t['x'] - anchor['x'])
        if dy <= anchor['h'] * 3 and dx <= anchor['h'] * 14:
            d = dx + dy * 3
            if bd is None or d < bd:
                best, bd = t['text'].strip().strip('()').strip(), d
    return re.sub(r'\s+', ' ', best)


_CALLOUT = re.compile(r'^\s*([A-Za-z]{1,2}\s?\d{1,2})\s+L\s*=\s*([\d][\d,\.]*)\s*(?:mm)?\s+N\s*=\s*(\d+)\s*(?:EA|개|본)?\s*$', re.I)
MAX_CALLOUTS = 5000


def _callouts(texts):
    """철근 상세도의 철근 표기 'H16 L=5,200 N= 14'(직경·길이·본수가 한 글자열에 모두 있는 것만). 번호(①)는 글자가 아니라 도형 안에 있어 읽지 않는다.
    일부만 적힌 표기('H13 L=200', 'H13 N=13')는 비교할 수 없어 건너뛴다. 반환: ([(표기 dict, (x, y))], 상한을 넘어 버린 개수)"""
    out, over = [], 0
    for t in texts:
        m = _CALLOUT.match(t['text'])
        if not m:
            continue
        if len(out) >= MAX_CALLOUTS:
            over += 1                                   # 상한을 넘은 표기는 비교하지 않는다(조용히 버리지 않고 개수를 알린다)
            continue
        out.append(({'mark': '', 'dia': re.sub(r'\s+', '', m.group(1)).upper(), 'length': m.group(2).rstrip(',.'), 'count': m.group(3)}, (t['x'], t['y'])))
    return out, over


_LEN_ONLY = re.compile(r'^\s*L\s*=\s*([\d][\d,]*\.?\d*)\s*m\s*$', re.I)
_LEN_NAMED = re.compile(r'^\s*(\S.*?\S)\s+L\s*=\s*([\d][\d,]*\.?\d*)\s*m\s*$', re.I)
MAX_LENGTH_LABELS = 3000
NEAR_FACTOR = 2.5                                   # 이름 글자가 'L=…m' 글자의 높이 x 이 값 안에 있으면 한 묶음(실측: 같은 줄 옆 글자는 높이의 1~2배, 다른 구조물 글자는 8배 이상)


def length_labels(texts):
    """평면도의 구간 길이 표기 'L=48.0m'. 글자 안에 이름이 있으면('차선도색(백색실선) L=539.0m') 그 이름, 없으면 바로 옆(높이 x 2.5 이내)에서 가장 가까운 다른 글자를 이름으로 본다.
    옆에 이름이 없는 표기는 어느 구조물의 것인지 알 수 없으므로 이름 없이 센다(합계에 쓰지 않는다). 반환: {'pairs': [{'name','len'}], 'unpaired': 개수, 'over': 상한 초과 개수}"""
    pairs, unpaired, over = [], 0, 0
    only = [t for t in texts if _LEN_ONLY.match(t['text'])]
    others = [t for t in texts if not _LEN_ONLY.match(t['text'])]
    cell = 8.0                                                  # 이웃 글자를 빨리 찾기 위한 격자(큰 도면에서 글자 수 x 표기 수 만큼 비교하지 않도록)
    grid = {}
    if only:
        for u in others:
            grid.setdefault((int(u['x'] // cell), int(u['y'] // cell)), []).append(u)
    for t in texts:
        m = _LEN_NAMED.match(t['text'])
        if m and not _LEN_ONLY.match(t['text']):
            if len(pairs) >= MAX_LENGTH_LABELS:
                over += 1
                continue
            try:
                pairs.append({'name': m.group(1), 'len': float(m.group(2).replace(',', ''))})
            except ValueError:
                pass
    for t in only:
        if len(pairs) + unpaired >= MAX_LENGTH_LABELS:
            over += 1
            continue
        try:
            v = float(_LEN_ONLY.match(t['text']).group(1).replace(',', ''))
        except ValueError:
            continue
        lim = min(max(t['h'], 0.0) * NEAR_FACTOR, 6 * cell)          # 비정상적으로 큰 글자 높이 때문에 탐색 범위가 커지지 않게 상한을 둔다
        best = None
        cx, cy, r = int(t['x'] // cell), int(t['y'] // cell), int(lim // cell) + 1
        for gx in range(cx - r, cx + r + 1):
            for gy in range(cy - r, cy + r + 1):
                for u in grid.get((gx, gy), ()):
                    d = ((u['x'] - t['x']) ** 2 + (u['y'] - t['y']) ** 2) ** 0.5
                    if d <= lim and (best is None or d < best[0]):
                        best = (d, u['text'])
        if best:
            pairs.append({'name': best[1], 'len': v})
        else:
            unpaired += 1
    return {'pairs': pairs, 'unpaired': unpaired, 'over': over}


def split_sheets(tables_pos, texts, fallback_title, callouts_pos=()):
    """표 목록(위치 포함)을 장(시트)별로 나눈다. 장 제목이 둘 이상 있으면 표 중심에서 가장 가까운 제목의 장에 넣는다. 반환: [{'title','structure','scale','tables'}]"""
    anchors = _sheet_anchors(texts)
    scale_texts = [t for t in texts if re.search(r'S\s*=\s*1\s*:\s*\d+', t['text'])]
    if len(anchors) <= 1:
        title, scale = _title_and_scale(texts, fallback_title)
        if anchors:
            (title, a), = anchors.items()
        return [{'title': title, 'structure': _structure_near(next(iter(anchors.values())), texts) if anchors else '', 'scale': scale, 'tables': [t for t, _ in tables_pos],
                 'callouts': [c for c, _ in callouts_pos], 'callouts_unplaced': 0}]
    sheets = {n: {'title': n.split('#')[0], 'structure': _structure_near(a, texts), 'scale': '', 'tables': [], 'callouts': [], 'callouts_unplaced': 0} for n, a in anchors.items()}
    for tb, (cx, cy) in tables_pos:
        name = min(anchors, key=lambda n: math.hypot(anchors[n]['x'] - cx, anchors[n]['y'] - cy))
        sheets[name]['tables'].append(tb)
    for co, (cx, cy) in callouts_pos:
        dist = sorted((math.hypot(a['x'] - cx, a['y'] - cy), n) for n, a in anchors.items())
        if len(dist) > 1 and dist[1][0] < dist[0][0] * 1.3:               # 두 장 제목에서 거의 같은 거리: 어느 장의 표기인지 정할 수 없다
            sheets[dist[0][1]]['callouts_unplaced'] += 1
            sheets[dist[1][1]]['callouts_unplaced'] += 1
            continue
        sheets[dist[0][1]]['callouts'].append(co)
    for n, a in anchors.items():
        near = [t for t in scale_texts if abs(t['x'] - a['x']) <= a['h'] * 10 and abs(t['y'] - a['y']) <= a['h'] * 4]
        if near:
            sheets[n]['scale'] = re.sub(r'\s+', '', re.search(r'S\s*=\s*1\s*:\s*\d+', near[0]['text']).group(0))
    def natural(v):
        return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', v['title'])]
    return [v for v in sorted(sheets.values(), key=natural) if v['tables']]


_CACHE = {}
_SPECS = {}                                                        # 파일 경로 -> 연장·천공 지름 표기(작업마다 임시 파일 경로가 달라 섞이지 않는다)


def take_specs(path):
    """read_sheets 가 읽어 둔 연장·천공 지름 표기를 꺼내고 메모리에서 지운다."""
    return _SPECS.pop(path, None)


_LINES = {}


def text_lines(texts, most=20000):
    """도면 글자를 같은 높이에서 가까이 있는 것끼리 이어 줄로 만든다(같은 줄은 한 번만)."""
    rows, out = [], {}
    for t in sorted(texts, key=lambda t: (-t['y'], t['x'])):
        if rows and abs(rows[-1][0]['y'] - t['y']) <= 0.4 * max(t['h'], 1e-9):
            rows[-1].append(t)
        else:
            rows.append([t])
    for r in rows:
        cur, end = '', None
        for t in sorted(r, key=lambda t: t['x']):
            left = t['x'] - t['w'] / 2
            if end is not None and left - end > 10 * t['h']:
                out[cur] = 1
                cur = ''
            cur = (cur + ' ' + t['text'].replace('\n', ' ')).strip()
            end = t['x'] + t['w'] / 2
        out[cur] = 1
        if len(out) > most:
            return list(out)[:most] + ['(도면 글자가 많아 일부만 읽었습니다)']
    return list(out)


def take_lines(path):
    """read_sheets 가 읽은 도면 글자 줄을 꺼내고 메모리에서 지운다."""
    return _LINES.pop(path, [])


def has_stations(path):
    """횡단면도의 측점별 면적표를 읽었는지(선으로 그린 표가 없어도 대조할 수 있다)."""
    s = _SPECS.get(path) or {}
    return bool(s.get('stations') or s.get('cards'))


def clear_cache():
    """읽은 표(도면 내용)를 메모리에 오래 두지 않는다. 분석이 끝나면 부른다."""
    _CACHE.clear()


def read_sheets(path, fallback_title=''):
    """DXF 파일 -> 장(시트)별 dict 목록. 각 dict 는 analyze_page 가 받는 모양이다. 읽을 수 없으면 DxfError."""
    import os
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns)
    if key in _CACHE:
        return _CACHE[key]
    if st.st_size > MAX_BYTES:
        raise DxfError(f'DXF 파일이 {st.st_size // 1024 // 1024}MB 로 너무 커서(20MB 초과) 읽지 못했습니다. 필요한 부분만 남겨 다시 저장해 올려 주세요.')
    _LOCAL.deadline = time.monotonic() + MAX_SECONDS
    try:
        pages = _read_pages(path, fallback_title)
    finally:
        _LOCAL.deadline = None
    if len(_CACHE) > 4:
        _CACHE.clear()
    _CACHE[key] = pages
    return pages


def _read_pages(path, fallback_title):
    with open(path, 'rb') as f:
        raw = f.read()
    entities, blocks = parse(raw)
    del raw
    layers = []
    segs, texts = flatten(entities, blocks, layers)
    inserts = [((_first(e, 2, '') or '').strip(), _f(_first(e, 10)), _f(_first(e, 20)), max(1, int(_f(_first(e, 70), 1))) * max(1, int(_f(_first(e, 71), 1)))) for e in entities if e['type'] == 'INSERT']
    del entities, blocks
    _LINES[path] = text_lines(texts)                                 # VE·심의 의견이 도면에 반영됐는지 찾을 때 쓴다(review_actions)
    import drawing_counts
    import drawing_specs
    _SPECS[path] = drawing_specs.extract(texts)                       # 표가 없는 도면(평면도 등)도 연장·천공 지름 표기는 쓴다
    try:
        _SPECS[path]['counts'] = drawing_counts.extract(inserts, texts, _title_and_scale(texts, fallback_title)[0])
    except Exception:                                                # 기호를 못 세어도 다른 도면 대조는 계속한다
        _SPECS[path]['counts'] = []
    import station_areas
    try:
        _SPECS[path]['stations'], titles = station_areas.read(texts)
    except Exception:                                                # 측점별 면적표를 못 읽어도 다른 도면 대조는 계속한다
        _SPECS[path]['stations'], titles = [], []
    import station_cards
    try:
        _SPECS[path]['cards'] = station_cards.read(texts)
    except Exception:                                                # 측점마다 따로 적힌 수량표를 못 읽어도 다른 대조는 계속한다
        _SPECS[path]['cards'] = []
    if _SPECS[path]['stations']:
        import station_shapes
        t0 = time.monotonic()
        try:
            scale = re.search(r'1\s*:\s*(\d+)', _title_and_scale(texts, '')[1] or '')
            station_shapes.measure(segs, layers, titles, _SPECS[path]['stations'], float(scale.group(1)) if scale else None)
        except station_shapes.TooSlow:
            _SPECS[path]['shapes_slow'] = True
        except Exception:                                            # 그림의 면적을 못 재도 표 대조는 계속한다
            pass
        if getattr(_LOCAL, 'deadline', None):
            _LOCAL.deadline += time.monotonic() - t0                  # 면적을 재는 시간은 따로 한도를 둔다(station_shapes.MAX_SECONDS)
    del layers
    found = []
    tindex = _TextIndex(texts)
    for g in _grid_tables(segs, texts):
        _tick()
        t = _table_from_grid(g, tindex)
        if t:
            found.append((t, ((g['xs'][0] + g['xs'][-1]) / 2, (g['ys'][0] + g['ys'][-1]) / 2)))
    found.sort(key=lambda tp: (-round(tp[0]['y'], 3), tp[0]['x']))
    import drawing_units
    try:
        _SPECS[path]['units'] = drawing_units.extract([t for t, _ in found])
    except Exception:                                                # 1m당 표를 못 읽어도 다른 도면 대조는 계속한다
        _SPECS[path]['units'] = []
    for t, _ in found:
        t.pop('x', None)
        t.pop('y', None)
    pages = []
    callouts, over = _callouts(texts)
    labels = length_labels(texts)
    for sh in split_sheets(found, texts, fallback_title, callouts):
        if not sh['tables']:
            continue                                             # 표가 없는 장은 읽을 것이 없다(호출한 쪽이 '표를 찾지 못함'을 알린다)
        warns = []
        n_amb = sum(t.get('ambiguous', 0) for t in sh['tables'])
        if n_amb:
            warns.append(f'표 안에서 칸이 합쳐진 곳 {n_amb}군데가 선이 빠진 것인지 실제 병합인지 알 수 없어 칸마다 따로 읽었습니다. 해당 표는 원본 도면과 대조해 확인하세요.')
        if over:
            warns.append(f'철근 표기가 너무 많아({MAX_CALLOUTS}개 초과) {over}개는 비교하지 않았습니다.')
        pages.append({'upright': True, 'title': sh['title'], 'scale': sh['scale'], 'structure': sh['structure'], 'tables': sh['tables'], 'rebar_callouts': sh.get('callouts', []), 'callouts_unplaced': sh.get('callouts_unplaced', 0), 'source': 'dxf', 'length_labels': labels, 'warnings': warns})
    return pages


def read_dxf(path, fallback_title=''):
    """(시험·확인용) 첫 장."""
    pages = read_sheets(path, fallback_title)
    return pages[0] if pages else {'upright': True, 'title': fallback_title, 'scale': '', 'structure': '', 'tables': [], 'rebar_callouts': [], 'source': 'dxf'}
