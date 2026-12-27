"""한글(.hwp/.hwpx)·워드(.docx)에서 글과 표를 순서대로, 표는 칸 위치까지 읽는다. 그림도 꺼낸다.

blocks(path) -> [('p', 글자) 또는 ('t', [[(열, 너비, 글자), ...], ...])]   표 안의 표는 바깥 칸의 글자로 합친다.
images(path) -> (이름, 바이트)를 하나씩 준다. 한꺼번에 들고 있지 않는다(메모리)
"""
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib

MAX_PART = 40 * 1024 * 1024               # 압축을 푼 크기 한도(조작된 파일이 메모리를 다 쓰지 않게)
MAX_IMAGE = 15 * 1024 * 1024


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def _clean(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def _is_zip(path):
    with open(path, 'rb') as f:
        return f.read(4) == b'PK\x03\x04'


def _zread(z, name, limit=MAX_PART):
    if z.getinfo(name).file_size > limit:
        raise ValueError('파일 속 내용이 너무 큽니다')
    return z.read(name)


def blocks(path):
    low = path.lower()
    if low.endswith('.docx'):
        return _docx(path)
    if low.endswith(('.hwp', '.hwpx')):
        return _hwpx(path) if _is_zip(path) else _hwp(path)
    raise ValueError('표를 읽을 수 없는 형식')


# ------------------------------------------------------------------ 워드
def _docx(path):
    with zipfile.ZipFile(path) as z:
        body = next((e for e in ET.fromstring(_zread(z, 'word/document.xml')) if _local(e.tag) == 'body'), None)
    text = lambda e: _clean(''.join((x.text or '') if _local(x.tag) == 't' else ' ' if _local(x.tag) in ('p', 'tab', 'br') else '' for x in e.iter()))
    attr = lambda e: next((v for k, v in e.attrib.items() if _local(k) == 'val'), '')
    out = []

    def walk(parent):
        for e in parent:
            t = _local(e.tag)
            if t == 'p':
                if text(e):
                    out.append(('p', text(e)))
            elif t == 'tbl':
                rows = []
                for tr in (x for x in e if _local(x.tag) == 'tr'):
                    before = next((attr(x) for x in tr.iter() if _local(x.tag) == 'gridBefore'), '')      # 앞쪽을 비워 둔 줄
                    col, row = int(before) if before.isdigit() else 0, []
                    for tc in (x for x in tr if _local(x.tag) == 'tc'):
                        span = next((attr(x) for x in tc.iter() if _local(x.tag) == 'gridSpan'), '')
                        span = int(span) if span.isdigit() else 1
                        row.append((col, span, text(tc)))
                        col += span
                    rows.append(row)
                out.append(('t', rows))
            elif t in ('sdt', 'sdtContent'):
                walk(e)
    walk(body if body is not None else [])
    return out


# ------------------------------------------------------------------ 새 한글(.hwpx)
def _hwpx(path):
    out = []

    def text(e):                                              # 표 안의 글까지 모두
        return _clean(' '.join(''.join(x.itertext()) for x in e.iter() if _local(x.tag) == 't'))

    def own(e):                                               # 표를 뺀 문단의 글
        s = ''
        for c in e:
            t = _local(c.tag)
            s += ''.join(c.itertext()) if t == 't' else '' if t == 'tbl' else own(c)
        return s

    def tables(e):
        for c in e:
            if _local(c.tag) == 'tbl':
                yield c
            else:
                yield from tables(c)

    def grid(tbl):
        rows = {}
        for tr in (x for x in tbl if _local(x.tag) == 'tr'):
            for tc in (x for x in tr if _local(x.tag) == 'tc'):
                a = {_local(x.tag): x.attrib for x in tc}
                r, c = int(a.get('cellAddr', {}).get('rowAddr', len(rows))), int(a.get('cellAddr', {}).get('colAddr', 0))
                rows.setdefault(r, []).append((c, int(a.get('cellSpan', {}).get('colSpan', 1)), text(tc)))
        return [sorted(rows[r]) for r in sorted(rows)]
    with zipfile.ZipFile(path) as z:
        for n in sorted((n for n in z.namelist() if re.match(r'Contents/section\d+\.xml$', n)), key=lambda n: int(re.search(r'\d+', n)[0])):
            for p in (x for x in ET.fromstring(_zread(z, n)) if _local(x.tag) == 'p'):
                if _clean(own(p)):
                    out.append(('p', _clean(own(p))))
                out += [('t', grid(t)) for t in tables(p)]
    return out


# ------------------------------------------------------------------ 옛 한글(.hwp 5.x)
def _records(b):
    i = 0
    while i + 4 <= len(b):
        h = struct.unpack_from('<I', b, i)[0]
        i += 4
        n = h >> 20
        if n == 4095:
            if i + 4 > len(b):
                return
            n = struct.unpack_from('<I', b, i)[0]
            i += 4
        yield h & 1023, h >> 10 & 1023, b[i:i + n]
        i += n


def _hwp(path):
    import olefile
    from doc_extract import _hwp_paragraph
    out = []
    with olefile.OleFileIO(path) as o:
        flags = struct.unpack_from('<I', o.openstream('FileHeader').read(), 36)[0]
        if flags & 0b110:
            raise ValueError('암호가 걸렸거나 배포용인 한글 파일')
        for s in sorted((e for e in o.listdir() if e[0] == 'BodyText' and e[1][7:].isdigit()), key=lambda e: int(e[1][7:])):
            b = o.openstream(s).read()
            if flags & 1:
                b = zlib.decompressobj(-15).decompress(b, MAX_PART)
            table, level, cell = None, 0, None                    # 지금 읽는 바깥 표 {행: [[열, 너비, 글자]]}

            def close():
                nonlocal table, cell
                if table:
                    out.append(('t', [sorted((c, w, _clean(t)) for c, w, t in table[r]) for r in sorted(table)]))
                table = cell = None
            for tag, lv, d in _records(b):
                if table is not None and lv <= level:
                    close()
                if tag == 71 and d[:4] == b' lbt' and table is None:  # 'tbl ' 표 시작
                    table, level, cell = {}, lv, None
                elif tag == 72 and table is not None and lv == level + 1 and len(d) >= 16:
                    col, row, span = struct.unpack_from('<HHH', d, 8)
                    cell = [col, max(1, span), '']
                    table.setdefault(row, []).append(cell)
                elif tag == 67:
                    t = _hwp_paragraph(d)
                    if table is None:
                        if _clean(t):
                            out.append(('p', _clean(t)))
                    elif cell is not None:
                        cell[2] += ' ' + t
            close()
    return out


# ------------------------------------------------------------------ 그림
def images(path, only=None):
    """본문 순서를 알 수 없으므로 파일 안의 이름 순서로 준다. only: 이 이름의 그림만."""
    if _is_zip(path):
        with zipfile.ZipFile(path) as z:
            for n in sorted(z.namelist()):
                if only in (None, n.rsplit('/', 1)[-1]) and re.match(r'(BinData|word/media)/.+\.(png|jpe?g|bmp|gif|tiff?)$', n, re.I) and z.getinfo(n).file_size <= MAX_IMAGE:
                    yield n.rsplit('/', 1)[-1], z.read(n)
        return
    import olefile
    with olefile.OleFileIO(path) as o:
        for e in sorted(x for x in o.listdir() if x[0] == 'BinData' and re.search(r'\.(png|jpe?g|bmp|gif|tiff?)$', x[-1], re.I)):
            if only not in (None, e[-1]):
                continue
            b = o.openstream(e).read()
            if not re.match(rb'\x89PNG|\xff\xd8|BM|GIF8|II\*|MM\x00', b[:4]):
                try:
                    b = zlib.decompressobj(-15).decompress(b, MAX_IMAGE)
                except zlib.error:
                    continue
            if len(b) <= MAX_IMAGE:
                yield e[-1], b
