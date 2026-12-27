"""앱에 넣어 둔 항만·어항 기준(KDS 64, KCS 64, KPCS 64) 원문. KCSC API 는 64번대를 주지 않는다(2026-12-27 확인).

data/port_standards.zip 은 tools/build_port_standards.py 가 만든다. 필요한 기준만 풀어 읽어 메모리를 아낀다.
"""
import json
import os
import zipfile
from functools import lru_cache

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'port_standards.zip')


def _read(name):
    with zipfile.ZipFile(PATH) as z:
        return json.loads(z.read(name + '.json'))


@lru_cache(1)
def index():
    """{'KDS641010': [이름, 판]}. 자료가 없거나 깨졌으면 빈 사전(다른 검토는 계속한다)."""
    try:
        return _read('index')
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        print(f'[port_standards] 자료를 읽지 못함: {type(e).__name__}')
        return {}


@lru_cache(12)
def document(code):
    name, version = index()[code]
    return {'name': name, 'version': version, 'clauses': [tuple(c) for c in _read(code)]}
