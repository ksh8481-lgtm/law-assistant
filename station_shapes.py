"""횡단면도에 그려진 단면의 면적을 직접 잰다(도형 측정). 표에 적힌 숫자가 도면과 산출서에서 똑같이 틀린 경우를 찾기 위한 것.

선을 이어 닫힌 면을 만들고 측점 제목별로 나눠 면적을 적어 둔다. 회사마다 층(레이어) 이름과 축척이 달라서,
같은 도면의 면적표와 가장 많이 맞는 층 조합·축척을 프로그램이 고른다. 표와 거의 맞지 않는 도면은 재지 못한 것으로 두고 아무것도 지적하지 않는다."""
import itertools
import re
import statistics
import threading
import time

MAX_TITLES = 400
MAX_SEGS = 400                    # 단면 하나의 선 수. 실측: 서로 다 교차하는 600개면 137MB, 400개면 79MB 를 쓴다
MAX_LAYERS = 14
SAMPLE = 14                       # 층을 고를 때 볼 측점 수
KEEP_FACES = 24
MIN_PAIRS = 5                     # 단면이 몇 개뿐이면 우연히 맞는 층을 가려낼 수 없다
TOL = 0.035                       # ㎡. 표는 소수 둘째 자리, 선 끝 틈을 메우며 생기는 차이까지
STRONG = 12                       # 이만큼 꾸준히 맞으면(예: 공종 하나가 표본 12곳에서 모두) 다른 시작점을 더 찾지 않는다
MAX_SECONDS = 60.0                # 도면 하나를 재는 데 쓸 시간. 넘으면 재지 않은 것으로 둔다(표 대조는 그대로 한다)

_ONE = threading.Lock()          # 여러 사람이 동시에 올려도 한 번에 도면 하나만 잰다(서버 메모리 512MB)


class TooSlow(Exception):
    pass


def sections(titles):
    """측점 제목 [(x, y, h)] -> 면의 중심점이 어느 제목의 단면인지 고르는 함수 두 개(제목이 단면 아래 / 위)."""
    n = len(titles)
    gaps, drops = [], []
    for i, (x, y, h) in enumerate(titles):
        side = [abs(a - x) for j, (a, b, _) in enumerate(titles) if j != i and abs(b - y) <= 2 * h and abs(a - x) > 2 * h]
        down = [abs(b - y) for j, (a, b, _) in enumerate(titles) if j != i and abs(b - y) > 2 * h and abs(a - x) <= 40 * h]
        if side:
            gaps.append(min(side))
        if down:
            drops.append(min(down))
    drop = statistics.median(drops) if drops else None
    width = 0.6 * statistics.median(gaps) if len(gaps) >= max(2, n // 4) else 2.5 * (drop or 1e9)

    def pick(cx, cy, sign):
        best = None
        for i, (x, y, h) in enumerate(titles):
            dy = (cy - y) * sign
            if dy < -h or abs(cx - x) > width or (drop and dy > 1.5 * drop):
                continue
            k = (round(dy / (2 * h)), abs(cx - x))
            if best is None or k < best[0]:
                best = (k, i)
        return best[1] if best else None
    return pick


def _faces(segs, unit):
    """선분 -> 닫힌 면의 넓이 목록(㎡). unit: 도면 좌표에서 1m 의 길이. 끝이 조금 못 미친 선(0.5m 안)은 이어 준다."""
    import numpy as np
    import shapely
    s = np.asarray(segs, dtype=float).reshape(-1, 2, 2)
    n = np.hypot(*(s[:, 0] - s[:, 1]).T)
    s, n = s[n > 1e-4 * unit], n[n > 1e-4 * unit]
    if not len(s):
        return []
    base = shapely.linestrings(s)
    tree = shapely.STRtree(base)
    ends = s.reshape(-1, 2)                                              # 2i, 2i+1 = i 번 선의 두 끝
    out = ((s - s[:, ::-1]) / n[:, None, None]).reshape(-1, 2)              # 끝에서 바깥쪽 방향
    pts = shapely.points(ends)
    ia, ib = tree.query(pts, predicate='dwithin', distance=0.004 * unit)
    loose = np.ones(len(ends), bool)
    loose[ia[ib != ia // 2]] = False
    add = np.full(len(ends), 0.02 * unit)
    extra = []
    left = np.flatnonzero(loose)
    if len(left):
        rays = shapely.linestrings(np.stack([ends[left], ends[left] + out[left] * 0.5 * unit], axis=1))
        ra, rb = tree.query(rays, predicate='intersects')
        keep = rb != left[ra] // 2
        ra, rb = ra[keep], rb[keep]
        far = shapely.distance(pts[left[ra]], shapely.intersection(rays[ra], base[rb]))
        hit = np.full(len(left), np.inf)
        np.minimum.at(hit, ra, far)
        found = np.isfinite(hit)
        add[left[found]] += hit[found]
        rest = left[~found]
        if len(rest):
            qa, qb = tree.query(pts[rest], predicate='dwithin', distance=0.25 * unit)
            keep = qb != rest[qa] // 2
            qa, qb = qa[keep], qb[keep]
            d = shapely.distance(pts[rest[qa]], base[qb])
            seen = set()
            for j in np.argsort(d, kind='stable'):                       # 가장 가까운 선까지 짧게 잇는다
                if qa[j] not in seen:
                    seen.add(qa[j])
                    a = ends[rest[qa[j]]]
                    z = shapely.get_coordinates(shapely.line_interpolate_point(base[qb[j]], shapely.line_locate_point(base[qb[j]], pts[rest[qa[j]]])))[0]
                    extra.append([a, z + (z - a) * 0.01])
    lines = shapely.linestrings((ends + out * add[:, None]).reshape(-1, 2, 2))
    if extra:
        lines = np.concatenate([lines, shapely.linestrings(np.array(extra))])
    net = shapely.get_parts(shapely.union_all(lines, grid_size=0.002 * unit))
    area = shapely.area(shapely.get_parts(shapely.polygonize(net))) / unit ** 2
    return sorted((round(float(v), 3) for v in area[area > 0.01]), reverse=True)


def combos(areas, target, tol=TOL):
    """면 몇 개를 더하면 target 이 되는가 -> (더한 개수, 합) 또는 None. 우연히 맞을 만큼 경우의 수가 많아지면 더 찾지 않는다."""
    span = max(sum(areas), 1.0)
    tried = 0
    for k in range(1, 5):
        cs = [sum(c) for c in itertools.combinations(areas, k)]
        tried += len(cs)
        if k > 1 and tried * 2 * tol / span > 0.5:
            return None
        s = min(cs, key=lambda v: abs(v - target), default=None)
        if s is not None and abs(s - target) <= tol:
            return k, s
    return None


def luck(items):
    """[(면적 목록, 값)] 의 값을 일부러 조금씩 틀리게 바꿔도 맞아 버리는 비율. 높으면 면이 너무 많아 우연히 맞는 것이라 믿을 수 없다."""
    n = hit = 0
    for areas, v in items:
        for d in (-0.083, -0.047, -0.021, 0.019, 0.053, 0.089):
            w = v * (1 + d)
            if abs(w - v) > 2 * TOL:
                n += 1
                hit += bool(combos(areas, w))
    return hit / n if n else 1.0


def nearest(areas, near, most):
    """면 most 개까지 더한 합 중 옆 측점 값과 가장 가까운 것. 옆 측점 범위에서 10% 넘게 벗어나면 None(면이 닫히지 않아 못 잰 것으로 본다)."""
    mid = sum(near) / len(near)
    cs = [sum(c) for k in range(1, most + 1) for c in itertools.combinations(areas[:12], k)]
    got = min(cs, key=lambda v: abs(v - mid), default=None)
    return got if got is not None and 0.9 * min(near) <= got <= 1.1 * max(near) else None


def _score(by_title, tables):
    """표의 값(한 칸 또는 붙은 두 칸의 합)이 도형과 맞는 정도. 어쩌다 한두 번 맞는 층보다 같은 공종이 여러 측점에서 꾸준히 맞는 층이 높다."""
    hit, seen = {}, {}
    for i, vals in tables:
        top = (by_title.get(i) or [])[:10]
        pool = top + [a + b for a, b in itertools.combinations(top[:7], 2)]
        for k, v in enumerate(vals):
            for w, c in ((1, v), (2, v + vals[k + 1] if k + 1 < len(vals) and v and vals[k + 1] else 0)):
                if c >= 1:
                    key = (len(vals), k, w)
                    seen[key] = seen.get(key, 0) + 1
                    hit[key] = hit.get(key, 0) + any(abs(p - c) <= TOL for p in pool)
    return sum(h * h / seen[k] for k, h in hit.items() if h >= 2)


def measure(segs, layers, titles, rows, scale=None):
    """_measure 를 한 번에 하나씩 돌린다."""
    with _ONE:
        return _measure(segs, layers, titles, rows, scale)


def _measure(segs, layers, titles, rows, scale=None):
    """titles: [{'key','x','y','h'}] 단면 제목, rows: [{'key','x','values'}] 면적표 줄. rows 에 'faces'(면적 목록)를 적어 넣고, 고른 층 이름 목록을 돌려준다."""
    until = time.monotonic() + MAX_SECONDS

    def tick():
        if time.monotonic() > until:
            raise TooSlow()
    if len(titles) < 3 or len(titles) > MAX_TITLES or len(rows) < 3:
        return None
    pts = [(t['x'], t['y'], t['h']) for t in titles]
    pick = sections(pts)
    same = {}
    for i, t in enumerate(titles):
        same.setdefault(t['key'], []).append(i)
    link = {}
    dup = {}
    for r in rows:
        dup.setdefault(r['key'], []).append(r)
    for k, rs in dup.items():                                            # 같은 측점이 둘이면(A·B 구간) 왼쪽부터 차례로 짝짓는다
        ts = sorted(same.get(k, []), key=lambda i: titles[i]['x'])
        if len(ts) == len(rs):
            for r, i in zip(sorted(rs, key=lambda r: r['x']), ts):
                link[id(r)] = i
    pairs = [(link[id(r)], r) for r in rows if id(r) in link and sum(v >= 1 for v in r['values']) >= 2]
    if len(pairs) < MIN_PAIRS:
        return None
    own = {}

    def assign(sign):                                                    # 선분마다 어느 단면에 속하는지
        g = {}
        for j, sg in enumerate(segs):
            i = pick((sg[0] + sg[2]) / 2, (sg[1] + sg[3]) / 2, sign)
            if i is not None:
                g.setdefault(i, {}).setdefault(layers[j], []).append(j)
            if j & 0x3FF == 0:
                tick()
        return g
    step = max(1, len(pairs) // SAMPLE)
    sample = pairs[::step][:SAMPLE]
    memo = {}

    def run(sign, unit, use, which):
        out = {}
        for i in which:
            mine = own[sign].get(i, {})
            names = tuple(sorted(n for n in use if n in mine))
            k = (sign, unit, i, names)
            if k not in memo:
                js = [j for n in names for j in mine[n]]
                memo[k] = _faces([segs[j] for j in js], unit)[:KEEP_FACES] if 2 < len(js) <= MAX_SEGS else []
                tick()
            out[i] = memo[k]
        return out

    def score(sign, unit, use, some):
        return _score(run(sign, unit, use, [i for i, _ in some]), [(i, r['values']) for i, r in some])
    few = sample[:: max(1, len(sample) // 6)][:6]
    best = (0, 1, 1.0, set())

    def climb(sign, unit, use, cand):
        nonlocal best
        sc = score(sign, unit, use, few)
        while True:
            sc2, _n, n = max((score(sign, unit, use ^ {n}, few), n in use, n) for n in cand)
            if sc2 <= sc + 1e-9:
                break
            use, sc = use ^ {n}, sc2
        full = score(sign, unit, use, sample)                             # 고를 때 쓰지 않은 측점까지 넣어 다시 견준다
        if full > best[0]:
            best = (full, sign, unit, use)
    for sign in (1, -1):
        if best[0] >= STRONG:                     # 제목이 단면 아래에 있는 도면으로 이미 꾸준히 맞음
            break
        own[sign] = assign(sign)                                         # 1: 제목이 단면 아래, -1: 위
        seen = {}
        wide = []
        for i, _ in sample:
            mine = own[sign].get(i, {})
            xs = [x for js in mine.values() for j in js for x in (segs[j][0], segs[j][2])]
            if xs:
                wide.append(max(xs) - min(xs))
            for n, js in mine.items():
                seen.setdefault(n, []).append(len(js))
        if not wide:
            continue
        cand = sorted((n for n, c in seen.items() if len(c) >= 0.3 * len(sample) and statistics.median(c) <= 80), key=lambda n: (-len(seen[n]), n))[:MAX_LAYERS]
        slant = {}
        for n in cand:                                                   # 비스듬한 선의 비율: 모눈·표·테두리 층은 0에 가깝다
            js = [j for i, _ in sample for j in own[sign].get(i, {}).get(n, ())]
            slant[n] = sum(min(abs(segs[j][0] - segs[j][2]), abs(segs[j][1] - segs[j][3])) > 1e-6 * max(1.0, abs(segs[j][0] - segs[j][2]) + abs(segs[j][1] - segs[j][3])) for j in js) / max(1, len(js))
        body = {n for n in cand if slant[n] >= 0.1}
        plain = {n for n in cand if slant[n] >= 0.1 or statistics.median(seen[n]) <= 6}
        for unit in {1.0, 1000.0} | ({1000.0 / scale} if scale else set()):
            if not 3 <= statistics.median(wide) / unit <= 1000:           # 단면 폭이 3m~1km 가 되는 축척만
                continue
            for use in (body, plain, set(cand)):                          # 먼저 비스듬한 선이 있는 층 모두에서 시작해 하나씩 빼고 더한다
                if use:
                    climb(sign, unit, use, cand)
            if best[0] < STRONG:                                         # 그래도 꾸준히 맞지 않으면 한두 층씩 모두 시도한다
                firsts = [(score(sign, unit, set(c), few), c) for k in (1, 2) for c in itertools.combinations(cand, k)]
                for _s, c in sorted(firsts, key=lambda t: (-t[0], len(t[1]), t[1]))[:3]:
                    climb(sign, unit, set(c), cand)
    if best[0] < 3:
        return {'layers': [], 'score': best[0]}
    faces = run(best[1], best[2], best[3], [i for i, _ in pairs])
    for i, r in pairs:
        r['faces'] = faces.get(i) or []
    return {'layers': sorted(best[3]), 'score': best[0], 'unit': best[2]}
