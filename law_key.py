"""법제처 오픈API 인증값(OC)을 읽는 한 곳. 값은 환경변수에서만 읽고 코드에는 적지 않는다.

- `LAW_API_KEY` 하나만 등록하면 된다(예전 이름 `MOLEG_API_KEY` 도 받는다).
- 오류 문구에는 요청 주소가 통째로 들어 있어 OC 가 함께 찍힌다. 기록·화면에 내보내기 전에 mask() 로 가린다.
"""
import os
import re

MISSING = '법제처 인증값(LAW_API_KEY)이 등록되지 않아 법령을 조회할 수 없습니다.'


def get():
    return (os.environ.get('LAW_API_KEY') or '').strip() or (os.environ.get('MOLEG_API_KEY') or '').strip()


def mask(text):
    """주소 속 OC 값을 가린다. 예외 객체를 그대로 넣어도 된다."""
    return re.sub(r'(\bOC(?:=|%3D))[^&\s\'")]+', r'\1***', str(text), flags=re.I)
