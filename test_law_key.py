"""법제처 인증값(OC)이 코드·기록·화면에 드러나지 않는지, 없을 때 이유를 알려 주는지. `python test_law_key.py`. 네트워크 불필요."""
import base64
import contextlib
import glob
import io
import os
import re
import unittest
from unittest import mock

import requests

import app as appmod
import crawler
import duty_text
import law_key
import moleg_mcp

URL = 'https://www.law.go.kr/DRF/lawSearch.do?OC=SECRET-OC&target=law&query=x'
ERR = requests.ConnectTimeout("HTTPSConnectionPool: Max retries exceeded with url: /DRF/lawSearch.do?OC=SECRET-OC&target=law (timed out)")


class LawKeyTests(unittest.TestCase):
    def test_reads_environment_only(self):
        for env, want in (({}, ''), ({'LAW_API_KEY': ' a '}, 'a'), ({'MOLEG_API_KEY': 'b'}, 'b'),
                          ({'LAW_API_KEY': 'a', 'MOLEG_API_KEY': 'b'}, 'a'), ({'LAW_API_KEY': ' ', 'MOLEG_API_KEY': 'b'}, 'b')):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(law_key.get(), want)

    def test_no_key_is_written_in_the_code(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for p in glob.glob(os.path.join(here, '*.py')):
            if os.path.basename(p) == 'test_law_key.py':
                continue
            with open(p, encoding='utf-8') as f:
                src = f.read()
            self.assertIsNone(re.search(r'OC=[A-Za-z0-9]', src), p)
            self.assertIsNone(re.search(r'''^(?:MOLEG_)?API_KEY = ["']\w''', src, re.M), p)
            self.assertNotIn(base64.b64encode(b'ksh').decode()[:3] + 'NoODQ4', src, p)

    def test_mask(self):
        for t in (URL, ERR, 'OC=SECRET-OC', "url('?a=1&OC=SECRET-OC')", 'OC%3DSECRET-OC&x'):
            self.assertNotIn('SECRET', law_key.mask(t))
        self.assertIn('&target=law', law_key.mask(URL))
        self.assertEqual(law_key.mask('DOC=1'), 'DOC=1')

    def test_crawler_log_hides_the_key(self):
        out = io.StringIO()
        with mock.patch.object(crawler.requests, 'get', side_effect=ERR), mock.patch.object(crawler.time, 'sleep'), contextlib.redirect_stdout(out):
            self.assertIsNone(crawler.http_get(URL))
        self.assertIn('OC=***', out.getvalue())
        self.assertNotIn('SECRET', out.getvalue())

    def test_crawler_stops_with_a_reason_when_missing(self):
        out = io.StringIO()
        with mock.patch.object(crawler, 'API_KEY', ''), contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as c:
            crawler.crawl_laws()
        self.assertEqual(c.exception.code, 1)
        self.assertIn('LAW_API_KEY', out.getvalue())

    def test_screen_message_hides_the_key_and_explains_when_missing(self):
        post = lambda: appmod.app.test_client().post('/api/search_law_list', json={'keyword': '도로법'}).get_json()
        with mock.patch.object(appmod, 'LAW_KEY', 'SECRET-OC'), mock.patch.object(appmod.requests, 'get', side_effect=ERR), contextlib.redirect_stdout(io.StringIO()):
            d = post()
        self.assertFalse(d['success'])
        self.assertNotIn('SECRET', d['message'])
        with mock.patch.object(appmod, 'LAW_KEY', ''):
            self.assertIn('LAW_API_KEY', post()['message'])

    def test_lookups_do_not_call_out_without_a_key(self):
        boom = mock.Mock(side_effect=AssertionError('접속하면 안 된다'))
        with mock.patch.object(moleg_mcp, 'MOLEG_API_KEY', ''), mock.patch.object(moleg_mcp.requests, 'get', boom):
            self.assertRaises(RuntimeError, moleg_mcp._fetch_law_xml_with_retry, URL)
            self.assertIn('LAW_API_KEY', moleg_mcp.search_law('도로법') if hasattr(moleg_mcp, 'search_law') else law_key.MISSING)
        with mock.patch.object(duty_text.requests, 'get', boom):
            self.assertRaises(ValueError, duty_text.fetch_law, 'no-such-seq', '')

    def test_debug_page_that_showed_part_of_the_gemini_key_is_gone(self):
        self.assertEqual(appmod.app.test_client().get('/api/debug').status_code, 404)


if __name__ == '__main__':
    unittest.main(verbosity=2)
