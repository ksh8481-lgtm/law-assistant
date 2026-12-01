"""브이월드 키 처리 시험. `python test_vworld_key.py`. 네트워크·키 불필요.

배경(2026-12-02): 코드(app.py, script.js, parcel_map.js)에 박혀 있던 브이월드 개발키가 2026-11-20에 만료돼 운영 필지 검증이 12일간 막혔다.
화면은 `EXPIRE_KEY` 를 알아채지 못하고 지목을 추측값('대'/'임야')으로 채운 채 '검증 완료'로 넘어갔고, 키는 깃허브 기록에도 남아 있었다.
-> 키는 환경변수(VWORLD_API_KEY)에서만 읽고, 브라우저는 /api/client_config 로 받으며, 키 오류는 원인을 화면에 알린다.
"""
import json
import os
import re
import shutil
import subprocess
import unittest

import app as appmod

HERE = os.path.dirname(os.path.abspath(__file__))
UUID_RE = re.compile(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')
B64_RE = re.compile(r'''(?:atob|b64decode)\(\s*['"]([A-Za-z0-9+/=]{16,})['"]''')


def read(rel):
    with open(os.path.join(HERE, rel), encoding='utf-8') as f:
        return f.read()


class NoKeyInSourceTests(unittest.TestCase):
    FILES = ('app.py', 'static/script.js', 'static/parcel_map.js', '.env_example', 'moleg_mcp.py', 'pps_bid.py')

    def test_no_uuid_style_key_or_encoded_key_in_source(self):
        import base64
        for rel in self.FILES:
            src = read(rel)
            self.assertIsNone(UUID_RE.search(src), f'{rel}: UUID 모양의 키가 들어 있다')
            for m in B64_RE.finditer(src):
                try:
                    decoded = base64.b64decode(m.group(1)).decode('utf-8', 'ignore')
                except Exception:
                    continue
                self.assertIsNone(UUID_RE.search(decoded), f'{rel}: 인코딩된 키가 들어 있다')

    def test_no_uuid_style_key_anywhere_in_code_files(self):
        """일회용 스크립트(test_*.py, debug.py 등)에도 키를 적지 않는다(2026-12-02에 11개 파일에서 제거)."""
        skip_dirs = {'static/vendor', 'data', 'venv', '__pycache__', '.git', 'chroma_db', 'node_modules'}
        allowed = {'read_gemini.py'}                       # 로컬 폴더 경로에 들어간 UUID(키가 아님)
        bad = []
        for root, dirs, files in os.walk(HERE):
            rel_root = os.path.relpath(root, HERE).replace('\\', '/')
            dirs[:] = [d for d in dirs if (rel_root + '/' + d).lstrip('./') not in skip_dirs and d not in skip_dirs]
            for name in files:
                if not name.endswith(('.py', '.js', '.html')) or name in allowed:
                    continue
                with open(os.path.join(root, name), encoding='utf-8', errors='ignore') as f:
                    if UUID_RE.search(f.read()):
                        bad.append(os.path.relpath(os.path.join(root, name), HERE))
        self.assertEqual(bad, [], 'UUID 모양의 키가 들어 있는 파일(값은 보여 주지 않음)')

    def test_browser_files_no_longer_decode_a_key(self):
        for rel in ('static/script.js', 'static/parcel_map.js'):
            self.assertNotIn('atob(', read(rel), rel)
            self.assertIn('/api/client_config', read(rel), rel)

    def test_client_sends_its_real_host_as_the_domain(self):
        js = read('static/script.js')
        self.assertNotIn('127.0.0.1', js)
        self.assertEqual(js.count('domain=${encodeURIComponent(location.hostname)}'), 3)        # 주소 검색·토지특성·토지이용


class ServerKeyTests(unittest.TestCase):
    def setUp(self):
        self.http = appmod.app.test_client()
        self._key = appmod.VWORLD_KEY
        self._get = appmod.requests.get

    def tearDown(self):
        appmod.VWORLD_KEY = self._key
        appmod.requests.get = self._get

    def test_client_config_serves_the_environment_key_without_caching(self):
        appmod.VWORLD_KEY = 'TESTKEY-123'
        r = self.http.get('/api/client_config')
        self.assertEqual(r.get_json(), {'vworldKey': 'TESTKEY-123', 'vworldConfigured': True})
        self.assertIn('no-store', r.headers.get('Cache-Control', ''))

    def test_missing_key_is_reported_not_replaced_by_a_default(self):
        appmod.VWORLD_KEY = ''
        d = self.http.get('/api/client_config').get_json()
        self.assertEqual((d['vworldKey'], d['vworldConfigured']), ('', False))

    def test_pasted_key_is_cleaned_of_spaces_and_quotes(self):
        f = appmod._clean_env_key
        self.assertEqual(f('  ABC-123 \r\n'), 'ABC-123')            # 앞뒤 공백·줄바꿈(실제로 로컬 .env 에서 발생)
        self.assertEqual(f('"ABC-123"'), 'ABC-123')                  # 따옴표로 감싼 값
        self.assertEqual(f(" 'ABC-123' "), 'ABC-123')
        self.assertEqual(f('AB C'), 'AB C')                          # 값 안쪽은 건드리지 않는다
        self.assertEqual((f(''), f(None)), ('', ''))

    def test_server_key_comes_only_from_the_environment(self):
        src = read('app.py')
        self.assertIn("os.environ.get('VWORLD_API_KEY', '')", src)
        self.assertNotIn("or base64.b64decode(_V)", src)

    def test_regions_endpoint_ignores_a_key_sent_by_the_browser(self):
        appmod.VWORLD_KEY = 'SERVERKEY'
        seen = []

        class R:
            def json(self):
                return {'response': {'status': 'ERROR'}}

        def fake(url, *a, **k):
            seen.append(url)
            return R()
        appmod.requests.get = fake
        self.http.get('/api/regions/sigungu?vworldKey=EVILKEY&parentCode=48')
        self.assertTrue(seen)
        self.assertIn('key=SERVERKEY', seen[0])
        self.assertNotIn('EVILKEY', seen[0])


@unittest.skipUnless(shutil.which('node'), 'node 가 없어 화면 스크립트 함수 시험을 건너뜀')
class KeyProblemMessageTests(unittest.TestCase):
    """script.js 의 vworldKeyProblem(): 브이월드 응답 코드 -> 사용자 문장. 실제 만료 응답(2026-12-02 실측)의 코드를 쓴다."""

    @classmethod
    def setUpClass(cls):
        js = read('static/script.js')
        start, end = js.index('const VWORLD_KEY_PROBLEM'), js.index('async function verifyRow')
        cls.snippet = js[start:end]

    def run_codes(self, codes):
        prog = self.snippet + '\nconst codes = ' + json.dumps(codes) + ';\nconsole.log(JSON.stringify(codes.map(vworldKeyProblem)));'
        out = subprocess.run(['node', '-e', prog], capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_expired_and_other_key_problems_get_a_message_and_normal_codes_do_not(self):
        codes = ['EXPIRE_KEY', 'INCORRECT_KEY', 'OVER_REQUEST_LIMIT', 'UNAVAILABLE_DOMAIN', None, '', 'INFO-000', 'NODATA', 'OK']
        msgs = self.run_codes(codes)
        self.assertIn('만료', msgs[0])
        self.assertIn('VWORLD_API_KEY', msgs[0])
        self.assertIn('INCORRECT_KEY', msgs[1])
        self.assertIn('한도', msgs[2])
        self.assertTrue(msgs[3])                                              # 도메인 문제도 알린다
        self.assertEqual(msgs[4:], ['', '', '', '', ''])                      # 정상·데이터 없음 응답은 오류로 보지 않는다

    def test_code_is_sanitized_before_it_reaches_the_page(self):
        msg = self.run_codes(['BAD_KEY<img src=x onerror=alert(1)>'])[0]
        self.assertNotIn('<', msg)
        self.assertNotIn('onerror', msg.replace('ONERROR', ''))               # 글자 외 문자는 모두 제거(대문자화)


if __name__ == '__main__':
    unittest.main(verbosity=2)
