"""
고시(행정규칙) 원문·별표 조회와 고시 인용 검증의 회귀 테스트. `python test_admrul.py`로 실행한다.

[왜 만들었나]
"건설사업관리 인원 산정 시 기술지원기술인을 빼도 되나?"에 프로그램이 조문 번호도 수치도 못 대고 일반론만 답했다.
원인은 고시 조회 부재와 별표 미독해였고, 정답은 「건설엔지니어링 대가 등에 관한 기준」 제9조 ①
("시공단계의 기술인수는 기술지원기술인수를 포함한다")과 별표 2 바목(단순 10%·보통 15%·복잡 20%)이다.

- 오프라인 테스트: 별표 자르기, 이름 정리, 인용 파싱, 비율 대조 로직 (네트워크 불필요)
- 온라인 테스트: 법제처 API를 실제로 호출해 위 두 조항이 선택되는지, 가짜 인용이 걸러지는지 확인
  (법제처에 연결되지 않으면 온라인 테스트는 건너뛴다. 고시가 개정돼 문구가 바뀌면 온라인 테스트가 실패할 수
   있으니, 그때는 고시 원문을 확인하고 기대 문구를 갱신할 것)
Gemini 키가 없으면 LLM 부분은 실패하고 결정적 검사만 돌아간다(설계상 원문 유지).
"""
import os
import unittest

import moleg_mcp as m
import mcp_agent_sync as s
import citation_check as cc

CM_NAME = "건설엔지니어링 대가 등에 관한 기준"
TOPIC = ["기술지원기술인", "건설사업관리", "인원수", "배치"]
ART9_PHRASE = "시공단계의 기술인수는 기술지원기술인수를 포함한다"
BP2_PHRASE = "단순한 공종 10%, 보통의 공종 15%, 복잡한 공종 20%"
URL_ADM = "https://www.law.go.kr/행정규칙/" + CM_NAME


def _online() -> bool:
    try:
        return bool(m._admrul_search(CM_NAME))
    except Exception:
        return False


# 법제처 API에 접속하는 테스트를 강제로 건너뛰려면 SKIP_ONLINE_TESTS=1 (정기 의존성 점검처럼 외부 사정으로 흔들리면 안 되는 곳용)
ONLINE = (not os.environ.get("SKIP_ONLINE_TESTS")) and _online()
needs_net = unittest.skipUnless(ONLINE, "법제처 API에 연결할 수 없거나 SKIP_ONLINE_TESTS가 설정돼 건너뜀")


class OfflineTests(unittest.TestCase):
    def test_chunk_byeolpyo_splits_by_mok_and_drops_table_borders(self):
        content = "1. 총칙\n  가. 첫째 목\n┌──┬──┐\n│구분│내용  │\n└──┴──┘\n  나. 둘째 목\n"
        chunks = m._chunk_byeolpyo(content)
        self.assertEqual([c[1] for c in chunks], ["1. 총칙", "가. 첫째 목\n구분 | 내용", "나. 둘째 목"])
        self.assertTrue(all(top == "1. 총칙" for top, _ in chunks))

    def test_chunk_byeolpyo_caps_long_runs(self):
        content = "1. 표\n" + "\n".join("행 " + "가" * 100 for _ in range(60))
        self.assertTrue(all(len(body) <= 2000 for _top, body in m._chunk_byeolpyo(content, max_chunk=1800)))

    def test_rank_by_keywords_prefers_title_hit_and_drops_noise(self):
        texts = ["바. 기술지원기술인수는 일정 비율로 산정한다", "가. 직접경비는 따로 정한다", "나. 기술지원기술인 출장여비"]
        ranked = m._rank_by_keywords(texts, ["기술지원기술인"])
        self.assertEqual(ranked[0][1], 0)
        self.assertNotIn(1, [i for _s, i in ranked])
        self.assertEqual(m._rank_by_keywords([], ["x"]), [])

    def test_clean_admrul_name(self):
        self.assertEqual(s._clean_admrul_name("「건설공사 사업관리방식 검토기준 및 업무수행지침」"),
                         "건설공사 사업관리방식 검토기준 및 업무수행지침")
        self.assertEqual(s._clean_admrul_name("건설산업기본법"), "")        # 법률은 고시 경로로 보내지 않는다
        self.assertEqual(s._clean_admrul_name("기준"), "")                # 너무 짧음

    def test_hinted_admruls_triggers_on_cm_terms(self):
        names = s._hinted_admruls("건설사업관리 인원수 산정할때 기술지원인수를 빼도 되나?")
        self.assertIn(CM_NAME, names)
        self.assertEqual(s._hinted_admruls("하수도 점용허가 절차"), [])

    def test_find_citations_parses_admrul_links_with_spaces(self):
        text = (f"[{CM_NAME} 제9조]({URL_ADM}/제9조)\n"
                f"기술지원기술인 15% [{CM_NAME} 별표 2]({URL_ADM})")
        cites = cc._find_citations(text)
        art = [c for c in cites if c["kind"] == "art"][0]
        bp = [c for c in cites if c["kind"] == "bp"][0]
        self.assertTrue(art["adm"] and bp["adm"])
        self.assertEqual((art["law"], art["no"]), ("건설엔지니어링대가등에관한기준", 9))
        self.assertEqual((bp["law"], bp["no"]), ("건설엔지니어링대가등에관한기준", 2))
        self.assertEqual(bp["line_cites"], 1)

    def test_single_quoted_term_must_appear_in_cited_articles(self):
        c = {"no": 13, "br": 0, "after": "에 따라 착수 시 '상주, 기술지원 기술인 지정신고서'를 제출한다"}
        c2 = {**c, "no": 23}
        wrong = cc._check_single_quoted_terms([(c, "제13조(과업착수준비) 업무수행계획서를 작성한다"),
                                               (c2, "제23조(발주방식 결정 지원) 발주방식을 정한다")])
        self.assertIn("지정신고서", wrong)
        self.assertIn("제13조, 제23조", wrong)
        right = cc._check_single_quoted_terms([(c, "제13조 ..."), ({**c, "no": 50}, "3. 상주, 기술지원 기술인 지정신고서")])
        self.assertIsNone(right)                                    # 하나라도 포함하면 통과
        self.assertIsNone(cc._check_single_quoted_terms([({"no": 1, "br": 0, "after": "따옴표 없는 문장"}, "x")]))
        self.assertIsNone(cc._check_single_quoted_terms([]))
        # 문구를 조금 바꿔 쓴 인용은 통과(운영 재확인에서 나온 오탐: 조문 "…공사감독자의 배치 계획")
        para = {"no": 39, "br": 2, "after": "에 따라 계획에는 '건설사업관리기술인 배치 계획'이 포함되어야 한다"}
        body = '건설기술인(이하 "건설사업관리기술인"이라 한다) 또는 공사감독자의 배치 계획 그 밖의 사항'
        self.assertIsNone(cc._check_single_quoted_terms([(para, body)]))
        # 짧은 인용('원칙') 사이의 문장 조각을 용어로 오인하지 않는다(운영 답변 재처리에서 발견한 오탐)
        short = {"no": 9, "br": 0, "after": "는 산정을 '원칙'으로 규정하고, 시공단계 기술인수에 '포함한다'고 명시한다"}
        self.assertIsNone(cc._check_single_quoted_terms([(short, "산정하는 것을 원칙으로 한다. 기술인수는 포함한다")]))

    def test_quote_before_the_citation_is_not_checked_against_it(self):
        """운영 재측정에서 나온 오탐: 앞에서 별표를 가리키며 쓴 '원칙으로 한다'를 뒤의 제37조 탓으로 돌렸다."""
        text = ("위 규정의 '원칙으로 한다'는 표현은 상위법인 "
                "[건설기술 진흥법 제37조](https://www.law.go.kr/법령/건설기술진흥법/제37조)에서 금지하는 임의 감액에 해당할 소지가 있습니다.")
        c = cc._find_citations(text)[0]
        self.assertNotIn("원칙으로 한다", c["after"])
        self.assertIn("임의 감액", c["after"])
        self.assertIsNone(cc._check_single_quoted_terms([(c, "제37조(건설엔지니어링 대가) 발주청은 비용을 지급해야 한다")]))

    def test_find_citations_keeps_law_links_as_non_admrul(self):
        cites = cc._find_citations("[건설기술 진흥법 제39조](https://www.law.go.kr/법령/건설기술진흥법/제39조)")
        self.assertEqual(len(cites), 1)
        self.assertFalse(cites[0]["adm"])

    def test_check_percent(self):
        base = {"kind": "bp", "no": 2, "br": 0, "line_cites": 1}
        body = "단순한 공종 10%, 보통의 공종 15%, 복잡한 공종 20%"
        self.assertIsNone(cc._check_percent({**base, "claim": "보통은 15%를 곱한다"}, body))
        self.assertIn("5%", cc._check_percent({**base, "claim": "일반은 5%를 곱한다"}, body))
        self.assertIsNone(cc._check_percent({**base, "claim": "5%를 곱한다", "line_cites": 2}, body))   # 인용 여럿이면 건너뜀
        self.assertIsNone(cc._check_percent({**base, "claim": "비율을 곱한다"}, body))


GUIDE_NAME = "건설공사 사업관리방식 검토기준 및 업무수행지침"
SAMPLE_CONTEXT = (
    f"[행정규칙 원문 발췌: {CM_NAME}] (국토교통부 고시, 시행 2023-10-17, 현행, 법제처 조회 2026-10-21) "
    f"(https://www.law.go.kr/행정규칙/%EA%B1%B4)\n제9조 ...\n\n"
    f"[행정규칙 원문 발췌: {GUIDE_NAME}] (국토교통부 고시, 시행 2026-07-08, 현행, 법제처 조회 2026-10-21) "
    f"(https://www.law.go.kr/행정규칙/%EA%B1%B5)\n※ 2027-01-01 시행 예정인 개정본이 있습니다. 아래는 ...\n제8조 ...")


class PostProcessTests(unittest.TestCase):
    """운영 확인에서 드러난 문제: 시행일 미표기, 고시를 /법령/ 주소로 링크, 링크 없는 고시 인용."""

    def setUp(self):
        import law_linkify as ll
        self.ll = ll
        self.infos = ll.extract_admrul_info_from_context(SAMPLE_CONTEXT)

    def test_extract_info_parses_headers_and_pending(self):
        self.assertEqual([i["name"] for i in self.infos], [CM_NAME, GUIDE_NAME])
        self.assertEqual((self.infos[0]["ymd"], self.infos[0]["status"], self.infos[0]["pending"]),
                         ("2023-10-17", "현행", ""))
        self.assertEqual(self.infos[1]["pending"], "2027-01-01")
        self.assertEqual(self.ll.extract_admrul_info_from_context("고시 없음"), [])

    def test_footer_lists_only_mentioned_admruls_with_effective_date(self):
        footer = self.ll.admrul_footer(f"{CM_NAME} 제9조에 따라 산정한다.", self.infos)
        self.assertIn("시행 2023-10-17, 현행", footer)
        self.assertNotIn(GUIDE_NAME, footer)
        self.assertEqual(self.ll.admrul_footer("고시 언급 없음", self.infos), "")
        both = self.ll.admrul_footer(f"{CM_NAME}, {GUIDE_NAME}", self.infos)
        self.assertIn("2027-01-01 시행 예정", both)

    def test_wrong_law_url_for_admrul_is_rewritten_to_admrul_url(self):
        text = f"[{GUIDE_NAME}](https://www.law.go.kr/법령/건설공사사업관리방식검토기준및업무수행지침/제13조)"
        out = self.ll.linkify_law_citations(text, None, self.infos)
        self.assertIn("law.go.kr/행정규칙/", out)
        self.assertNotIn("law.go.kr/법령/", out)
        self.assertTrue(out.endswith("%EC%A0%9C13%EC%A1%B0)"))     # 제13조 경로 유지

    def test_bare_admrul_mentions_get_admrul_links(self):
        out = self.ll.linkify_law_citations(
            f"「{CM_NAME}」 제9조 ①과 {CM_NAME} 별표 2를 따른다.", None, self.infos)
        self.assertEqual(out.count("](https://www.law.go.kr/행정규칙/"), 2)
        self.assertIn("/%EC%A0%9C9%EC%A1%B0)", out)            # 제9조까지 연결
        self.assertIn(f"[{CM_NAME} 별표 2](", out)              # 별표는 라벨에 포함(주소는 고시 본문)
        self.assertNotIn("law.go.kr/법령/", out)

    def test_existing_admrul_links_and_law_links_are_untouched(self):
        text = (f"[{CM_NAME} 제9조](https://www.law.go.kr/행정규칙/{CM_NAME}/제9조) "
                "[건설기술 진흥법 제39조](https://www.law.go.kr/법령/건설기술진흥법/제39조)")
        out = self.ll.linkify_law_citations(text, None, self.infos)
        self.assertIn("/행정규칙/", out)
        self.assertIn("law.go.kr/법령/%EA%B1%B4%EC%84%A4%EA%B8%B0%EC%88%A0%EC%A7%84%ED%9D%A5%EB%B2%95/", out)
        self.assertEqual(out.count("]("), 2)                    # 링크 안에 링크가 생기지 않음

    def test_without_admrul_infos_behaves_as_before(self):
        text = "건설기술 진흥법 제39조에 따른다."
        self.assertEqual(self.ll.linkify_law_citations(text), self.ll.linkify_law_citations(text, None, None))
        self.assertIn("law.go.kr/법령/", self.ll.linkify_law_citations(text))


class GeminiClientTests(unittest.TestCase):
    """모델 고정·검증 모드·폴백 순서(네트워크 불필요, 환경변수와 generate는 테스트 안에서 바꿨다 되돌린다)."""

    ENV = ("GEMINI_MAIN_MODEL", "GEMINI_FAST_MODEL", "GEMINI_MAIN_FALLBACKS", "CITATION_VERIFY_MODE")

    def setUp(self):
        import os
        import gemini_client
        self.os, self.gc = os, gemini_client
        self._saved = {k: os.environ.pop(k, None) for k in self.ENV}

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                self.os.environ.pop(k, None)
            else:
                self.os.environ[k] = v

    def test_defaults_are_pinned(self):
        # 2026-11-22: 구글이 2.5 모델을 폐기(12/1에 자동 연결)해 3.x 로 옮겼다. 바꾸려면 docs/작업기록/2026-11-22_gemini-모델-교체.md 의 측정을 먼저 볼 것.
        self.assertEqual(self.gc.main_model(), "gemini-3.8-flash")
        self.assertEqual(self.gc.fast_model(), "gemini-3.8-flash")
        self.assertEqual(self.gc.light_model(), "gemini-3.5-flash-lite")
        self.assertEqual(self.gc.main_fallbacks(), ["gemini-3.8-flash", "gemini-3.6-flash"])           # 같은 모델은 한 번만, 마지막 예비는 이전 세대

    def test_env_overrides_and_models_prefix_is_stripped(self):
        self.os.environ["GEMINI_MAIN_FALLBACKS"] = "models/gemini-x-pro, gemini-x-flash ,"
        self.assertEqual(self.gc.main_fallbacks(), ["gemini-x-pro", "gemini-x-flash"])
        self.os.environ["GEMINI_MAIN_MODEL"] = "gemini-x-pro"
        self.assertEqual(self.gc.main_model(), "gemini-x-pro")

    def test_citation_verify_mode(self):
        self.assertIsNone(self.gc.citation_verify_model())                          # 기본 off(측정 근거는 gemini_client 참고)
        self.os.environ["CITATION_VERIFY_MODE"] = "pro"
        self.assertEqual(self.gc.citation_verify_model(), self.gc.main_model())
        self.os.environ["CITATION_VERIFY_MODE"] = " Flash "
        self.assertEqual(self.gc.citation_verify_model(), self.gc.fast_model())
        self.os.environ["CITATION_VERIFY_MODE"] = " OFF "
        self.assertIsNone(self.gc.citation_verify_model())

    def test_client_is_created_once_under_concurrent_first_calls(self):
        """첫 호출이 겹칠 때 스레드마다 클라이언트를 만들면 덮어써진 쪽이 닫혀 'client has been closed'로 실패한다(실측)."""
        import threading
        import time
        from google import genai
        created = []
        real_client = genai.Client

        class Dummy:
            def __init__(self, **kw):
                time.sleep(0.05)               # 생성이 겹치도록 일부러 늦춘다
                created.append(self)

        genai.Client = Dummy
        saved, self.gc._client = self.gc._client, None
        try:
            got, barrier = [], threading.Barrier(16)

            def worker():
                barrier.wait()
                got.append(self.gc.get_client())

            threads = [threading.Thread(target=worker) for _ in range(16)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        finally:
            genai.Client = real_client
            self.gc._client = saved
        self.assertEqual(len(created), 1)
        self.assertEqual(len({id(c) for c in got}), 1)

    def test_fallback_tries_next_model_and_reports_which_answered(self):
        calls = []

        def fake_generate(contents, model=None, **kw):
            calls.append(model)
            if model == "gemini-3.8-flash":
                raise RuntimeError("429 quota")
            return type("R", (), {"text": "ok"})()

        real = self.gc.generate
        self.gc.generate = fake_generate
        try:
            resp, used = self.gc.generate_with_fallback("q", label="t")
        finally:
            self.gc.generate = real
        self.assertEqual((resp.text, used, calls), ("ok", "gemini-3.6-flash", ["gemini-3.8-flash", "gemini-3.6-flash"]))

    def test_fallback_raises_last_error_when_all_fail(self):
        real = self.gc.generate

        def always_fail(contents, model=None, **kw):
            raise RuntimeError(f"fail {model}")

        self.gc.generate = always_fail
        try:
            with self.assertRaises(self.gc.GeminiError) as cm:                       # 원시 오류는 GeminiError(사용자용 문장)로 바뀌어 올라온다
                self.gc.generate_with_fallback("q")
        finally:
            self.gc.generate = real
        self.assertIn("gemini-3.6-flash", cm.exception.cause)                        # 마지막으로 시도한 모델의 오류(원문은 사용자 문장이 아니라 cause/로그에 남는다)


class HintTests(unittest.TestCase):
    """낱말 힌트로 붙는 고시: 어떤 질문에 어떤 고시가 붙는지, 이름이 법제처와 정확히 맞는지."""

    def test_triggers_pick_the_expected_admruls(self):
        h = s._hinted_admruls
        self.assertEqual(h("건설사업관리 인원 산정에서 기술지원기술인을 빼도 되나?"),
                         ["건설엔지니어링 대가 등에 관한 기준", "건설공사 사업관리방식 검토기준 및 업무수행지침"])
        self.assertEqual(h("콘크리트 품질시험 횟수와 안전관리계획서 대상은?"),
                         ["건설공사 안전관리 업무수행 지침", "건설공사 품질관리 업무지침"])
        self.assertIn("건설업 산업안전보건관리비 계상 및 사용기준", h("산업안전보건관리비 사용 항목"))
        self.assertIn("(계약예규) 공사계약일반조건", h("지체상금 산정 방법"))
        self.assertIn("지방자치단체 입찰 및 계약 집행기준", h("수의계약 사유가 뭐야"))
        self.assertIn("건설엔지니어링사업자 사업수행능력 세부평가기준", h("사업수행능력 평가 항목"))

    def test_unrelated_or_generic_questions_get_no_hint(self):
        self.assertEqual(s._hinted_admruls("토지보상 영업손실 평가"), [])
        self.assertEqual(s._hinted_admruls(""), [])
        # '낙찰자 결정'은 일반 공사 낙찰에도 쓰는 말이라 건설엔지니어링 전용 기준을 붙이지 않는다
        self.assertNotIn("건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준", s._hinted_admruls("낙찰자 결정 방법"))

    def test_hint_count_is_capped_and_ordered(self):
        many = s._hinted_admruls("건설사업관리 안전관리계획 품질관리 산업안전보건관리비 지체상금 입찰 사업수행능력")
        self.assertEqual(len(many), s._MAX_HINTED)
        self.assertEqual(many[0], "건설엔지니어링 대가 등에 관한 기준")          # 목록 앞쪽 우선

    def test_names_with_leading_parentheses_survive_cleaning(self):
        self.assertEqual(s._clean_admrul_name("(계약예규) 공사계약일반조건"), "(계약예규) 공사계약일반조건")
        self.assertEqual(s._clean_admrul_name("「건설공사 품질관리 업무지침」"), "건설공사 품질관리 업무지침")
        self.assertEqual(s._clean_admrul_name("건설산업기본법"), "")

    @needs_net
    def test_every_hinted_name_exists_in_moleg_as_an_exact_current_match(self):
        names = sorted({n for _t, ns in s._ADMRUL_HINTS for n in ns})
        for name in names:
            meta = m._lookup_admrul(name)
            self.assertIsNotNone(meta, f"법제처에서 현행본을 찾지 못함(이름 변경·폐지?): {name}")
            self.assertEqual(m._ad_key(meta["name"]), m._ad_key(name), f"정확히 일치하지 않음: {name} -> {meta['name']}")


class QaGroundingTests(unittest.TestCase):
    """후속 질의 채팅의 근거 원문: 이름 기억, 새 질문에 맞춘 재발췌, 실패해도 채팅은 계속."""

    NL = chr(10)
    CONTEXT = NL.join([
        f"[행정규칙 원문 발췌: {CM_NAME}] (국토교통부 고시, 시행 2023-10-17, 현행, 법제처 조회 2026-10-21) (https://x/y)",
        "본문", "",
        "[법령 원문 발췌: 건설기술 진흥법] (https://x/law)", "본문", "",
        "[법령 원문 발췌: 건설기술 진흥법 시행령] (https://x/law2)", "본문"])

    def setUp(self):
        import qa_grounding
        self.qg = qa_grounding
        self.qg._CACHE.clear()

    def test_remember_stores_only_names_and_recall_finds_them_by_context(self):
        self.qg.remember("처음 질문", self.CONTEXT)
        entry = self.qg.recall("처음 질문")
        self.assertEqual(entry["admruls"], [CM_NAME])
        self.assertEqual(entry["laws"], ["건설기술 진흥법"])                      # 시행령은 기본 법령명으로 합쳐 중복 제거
        self.assertIsNone(self.qg.recall("다른 질문"))

    def test_cache_is_bounded(self):
        for i in range(self.qg._MAX_ENTRIES + 20):
            self.qg.remember(f"질문{i}", self.CONTEXT)
        self.assertEqual(len(self.qg._CACHE), self.qg._MAX_ENTRIES)
        self.assertIsNone(self.qg.recall("질문0"))                            # 오래된 것부터 밀려남
        self.assertIsNotNone(self.qg.recall(f"질문{self.qg._MAX_ENTRIES + 19}"))

    def test_prior_question_note_tells_the_model_not_to_answer_it_again(self):
        """후속 질문 요청의 첫 턴(최초 질문)을 새 질문으로 보고 다시 답해 답변이 길어지던 문제(6개 중 3개)."""
        note = self.qg.PRIOR_QUESTION_NOTE
        self.assertIn("이미 답변이 끝난", note)
        self.assertIn("다시 답하지 말고", note)
        self.assertIn("후속 질문에만", note)
        self.assertTrue(note.endswith(chr(10)))          # 최초 질문 본문 바로 앞에 붙으므로 줄바꿈으로 끝나야 한다

    def test_build_grounding_never_raises_and_returns_empty_when_nothing_to_fetch(self):
        self.assertEqual(self.qg.build_grounding("아무 관련 없는 질문", "안녕"), {"text": "", "adm_infos": []})

    def test_build_grounding_survives_fetch_failures(self):
        real = m.search_admrul_with_text

        def boom(*a, **k):
            raise RuntimeError("법제처 오류")

        m.search_admrul_with_text = boom
        try:
            self.qg.remember("Q", self.CONTEXT)
            out = self.qg.build_grounding("Q", "기술지원기술인 비율은?")
        finally:
            m.search_admrul_with_text = real
        self.assertEqual(out["adm_infos"], [])                                 # 예외 없이 돌아온다(법령 쪽 결과만 있거나 빈 값)

    @needs_net
    def test_followup_gets_the_exact_clause_for_the_new_question(self):
        """운영 재현: 후속 질문 '비율이 몇 %야?'에 별표 2 바목 원문이 근거로 붙어야 한다."""
        self.qg.remember("건설사업관리 인원 산정 질의", m.search_admrul_with_text([CM_NAME], TOPIC))
        out = self.qg.build_grounding("건설사업관리 인원 산정 질의", "기술지원기술인 비율은 몇 퍼센트로 산정해?")
        self.assertIn(BP2_PHRASE, out["text"])
        self.assertEqual([i["name"] for i in out["adm_infos"]][:1], [CM_NAME])

    def test_terms_strip_particles_and_keep_late_words(self):
        """운영 재현: 조사가 붙은 채('토목공사에서', '공종이')라 원문과 안 맞고, 6개로 잘려 '하천제방'이 빠졌다."""
        terms = self.qg._terms("토목공사에서 공종이 단순한지 보통인지 복잡한지는 어떻게 구분해? 하천제방 공사는 어디에 해당해?")
        for want in ("토목공사", "공종", "단순", "보통", "복잡", "하천제방"):
            self.assertIn(want, terms)
        for junk in ("어떻게", "어디", "해당해", "구분해"):
            self.assertNotIn(junk, terms)
        self.assertEqual(self.qg._terms("가 나"), [])                          # 한 글자 낱말은 버린다

    @needs_net
    def test_followup_finds_the_gongjong_classification_table(self):
        """별표 2 사목의 공종 구분표(하천제방은 단순한 공종)가 근거에 들어와야 한다."""
        self.qg.remember("건설사업관리 인원 산정 질의", m.search_admrul_with_text([CM_NAME], TOPIC))
        out = self.qg.build_grounding("건설사업관리 인원 산정 질의",
                                      "토목공사에서 공종이 단순한지 보통인지 복잡한지는 어떻게 구분해? 하천제방 공사는 어디에 해당해?")
        self.assertIn("하천제방", out["text"])
        self.assertIn("단순한 공종", out["text"])

    @needs_net
    def test_without_memory_hints_alone_still_ground_the_followup(self):
        out = self.qg.build_grounding("처음 질문(기억 없음)", "건설사업관리 기술지원기술인 비율이 어떻게 돼?")
        self.assertIn(BP2_PHRASE, out["text"])


class VerifyPromptTests(unittest.TestCase):
    """구글 검색 검증 패스가 법제처 원문으로 확인된 고시 인용을 지우던 문제(운영 확인)."""

    @classmethod
    def setUpClass(cls):
        import app
        cls.app = app

    def test_prompt_carries_source_text_and_priority_rule(self):
        p = self.app._build_citation_verify_prompt("초안 본문", "[행정규칙 원문 발췌: X]\n별표 2 바. 10%")
        self.assertIn("[법제처 원문", p)
        self.assertIn("별표 2 바. 10%", p)
        self.assertIn("원문 우선 원칙", p)
        self.assertIn("초안 본문", p)
        self.assertIn("(정확한 근거 조항 확인 필요)", p)           # 원문에 없는 번호는 여전히 지울 수 있다

    def test_prompt_without_source_has_no_source_block(self):
        p = self.app._build_citation_verify_prompt("초안 본문")
        self.assertNotIn("원문 우선 원칙", p)
        self.assertNotIn("[법제처 원문", p)
        self.assertIn("[검증 원칙]", p)

    def test_source_text_is_capped(self):
        p = self.app._build_citation_verify_prompt("초안", "가" * 100000)
        self.assertLess(p.count("가"), self.app.SOURCE_CONTEXT_FOR_VERIFY_MAX + 200)


@needs_net
class OnlineTests(unittest.TestCase):
    def test_real_header_matches_the_parser(self):
        """moleg_mcp가 만드는 헤더 형식과 law_linkify의 파서가 어긋나면(한쪽만 바꾸면) 여기서 걸린다."""
        import law_linkify as ll
        out = m.search_admrul_with_text([CM_NAME], TOPIC)
        infos = ll.extract_admrul_info_from_context(out)
        self.assertEqual(len(infos), 1)
        self.assertEqual(infos[0]["name"], CM_NAME)
        self.assertEqual(infos[0]["status"], "현행")
        self.assertRegex(infos[0]["ymd"], r"^\d{4}-\d{2}-\d{2}$")

    def test_articles_listed_after_admrul_link_are_verified(self):
        """운영 확인: '[…지침](링크)(국토교통부고시) 제13조 및 제23조'처럼 링크 뒤에 조가 떨어져 있으면 검증이 안 됐다."""
        url = "https://www.law.go.kr/행정규칙/" + GUIDE_NAME
        text = f"[{GUIDE_NAME}]({url})(국토교통부고시) 제8조 및 제999조: 배치기준을 정한다."
        cites = cc._find_citations(text)
        self.assertEqual([(c["no"], c["adm"]) for c in cites], [(8, True), (999, True)])
        out = cc.annotate_unverified_citations(text)
        self.assertNotIn("제8조는 존재하지 않는", out)
        self.assertIn("제999조는 존재하지 않는 조문", out)
        self.assertLess(out.index("제8조"), out.index("⚠️"))        # 경고는 해당 조 바로 뒤에 붙는다

    def test_wrong_but_existing_article_is_flagged_by_quoted_term(self):
        """운영 답변의 실제 사례: 지정신고서는 제50조·제80조에 있는데 제13조·제23조로 인용했다(둘 다 존재하는 조문)."""
        url = "https://www.law.go.kr/행정규칙/" + GUIDE_NAME
        wrong = (f"[{GUIDE_NAME}]({url})(국토교통부고시) 제13조 및 제23조: 착수 시 "
                 f"'상주, 기술지원 기술인 지정신고서'를 포함한다.")
        right = wrong.replace("제13조 및 제23조", "제50조")
        self.assertIn("지정신고서'이(가) 인용한 제13조, 제23조", cc.annotate_unverified_citations(wrong))
        self.assertNotIn("💡", cc.annotate_unverified_citations(right))

    def test_bare_citation_is_linked_then_verified(self):
        """링크 없이 쓴 고시 인용도 링크가 달리고, 없는 조문이면 경고가 붙는다(운영에서 못 잡던 경로)."""
        import law_linkify as ll
        infos = ll.extract_admrul_info_from_context(m.search_admrul_with_text([CM_NAME], TOPIC))
        text = f"{CM_NAME} 제9조에 따라 포함한다.\n{CM_NAME} 제99조에 따른다.\n"
        lines = cc.annotate_unverified_citations(ll.linkify_law_citations(text, None, infos)).splitlines()
        self.assertNotIn("⚠️", lines[0])
        self.assertIn("제99조는 존재하지 않는 조문", lines[1])

    def test_lookup_returns_current_exact_match_only(self):
        meta = m._lookup_admrul(CM_NAME)
        self.assertIsNotNone(meta)
        self.assertEqual(meta["name"], CM_NAME)
        self.assertTrue(meta["current"])
        self.assertIsNone(m._lookup_admrul("존재하지 않는 가짜 지침"))
        self.assertIsNone(m._lookup_admrul("기준"))

    def test_search_picks_art9_and_byeolpyo2_mok_with_header(self):
        out = m.search_admrul_with_text([CM_NAME], TOPIC)
        self.assertTrue(out.startswith(f"[행정규칙 원문 발췌: {CM_NAME}]"))
        self.assertIn("현행", out.splitlines()[0])
        self.assertRegex(out.splitlines()[0], r"시행 \d{4}-\d{2}-\d{2}")
        self.assertIn(ART9_PHRASE, out)
        self.assertIn(BP2_PHRASE, out)
        self.assertIn("[별표 2:", out)
        self.assertNotIn("[법령 원문 발췌", out)      # law_linkify가 /법령/ 주소로 오인하지 않도록 헤더를 분리

    def test_search_skips_unknown_name_without_inventing(self):
        self.assertEqual(m.search_admrul_with_text(["존재하지 않는 가짜 지침"], TOPIC), "")
        self.assertEqual(m.search_admrul_with_text([], TOPIC), "")

    def test_law_retrieval_still_works(self):
        out = m.search_laws_with_text(["건설기술 진흥법"], ["건설사업관리", "배치", "기술인"],
                                      per_law_len=3000, max_total_len=6000)
        self.assertIn("[법령 원문 발췌: 건설기술 진흥법]", out)
        self.assertIn("제39조(건설사업관리 등의 시행)", out)

    def test_annotate_flags_bad_admrul_citations_and_keeps_good_ones(self):
        text = (
            f"시공단계 기술인수는 기술지원기술인수를 포함합니다. [{CM_NAME} 제9조]({URL_ADM}/제9조)\n"
            f"보통 공종은 시공단계 인원의 15%를 곱합니다. [{CM_NAME} 별표 2]({URL_ADM})\n"
            f"일반 공종은 시공단계 인원의 5%를 곱합니다. [{CM_NAME} 별표 2]({URL_ADM})\n"
            f"별표 9에 따라 산정합니다. [{CM_NAME} 별표 9]({URL_ADM})\n"
            f"제99조에 따릅니다. [{CM_NAME} 제99조]({URL_ADM}/제99조)\n")
        lines = cc.annotate_unverified_citations(text).splitlines()
        self.assertNotIn("⚠️", lines[0] + lines[1])
        self.assertNotIn("💡", lines[0] + lines[1])
        self.assertIn("5%", lines[2])
        self.assertIn("💡", lines[2])
        self.assertIn("별표 9가 존재하지 않습니다", lines[3])
        self.assertIn("제99조는 존재하지 않는 조문", lines[4])

    def test_end_to_end_context_for_original_question(self):
        """원래 질문: LLM이 없어도(힌트만으로) 두 고시와 정답 문구가 컨텍스트에 들어와야 한다."""
        ctx = s.get_mcp_context_sync("건설사업관리 인원수 산정할때 기술지원인수를 산정하지 않아도 문제가없어?")
        self.assertIn(f"[행정규칙 원문 발췌: {CM_NAME}]", ctx)
        self.assertIn("[행정규칙 원문 발췌: 건설공사 사업관리방식 검토기준 및 업무수행지침]", ctx)
        self.assertIn(ART9_PHRASE, ctx)
        self.assertIn(BP2_PHRASE, ctx)


class QuoteMarkdownTests(unittest.TestCase):
    BODY = "제8조(품질시험기준) ① 건설공사의 종류별, 공종별 시험종목ㆍ방법 및 빈도 등 건설공사 품질시험기준은 별표 2와 같다."

    def _cite(self, near):
        return {"near": near, "no": 8, "br": 0, "label": "제8조", "after": ""}

    def test_bold_markers_inside_a_quote_do_not_cause_false_mismatch(self):
        near = '제1항은 "건설공사의 종류별, 공종별 시험종목ㆍ방법 및 **빈도** 등 건설공사 품질시험기준은 **별표 2**와 같다"고 명시하고 있습니다.'
        self.assertIsNone(cc._check_quotes(self._cite(near), self.BODY))

    def test_a_really_different_quote_is_still_flagged(self):
        near = '제1항은 "시험종목은 발주청이 협의하여 임의로 정한다고 되어 있고 별도의 빈도 기준은 없다"고 명시합니다.'
        self.assertIn("인용문 불일치", cc._check_quotes(self._cite(near), self.BODY) or "")

    LAW = "https://www.law.go.kr/법령/가나법/제20조"
    ART = "제20조(계획) ① 총저수용량이 20만세제곱미터 이상인 저수지는 계획을 세워야 한다."

    def _notes(self, text):
        return [(cc._check_quotes(c, self.ART), cc._check_single_quoted_terms([(c, self.ART)])) for c in cc._find_citations(text)]

    def test_same_amount_in_another_unit_name_is_not_a_mismatch(self):
        for shown in ("20만㎥ 이상", "20만 m³ 이상", "20만 세제곱미터 이상"):
            self.assertEqual(self._notes(f"[가나법 제20조]({self.LAW})는 '{shown}'으로 정합니다."), [(None, None)], shown)

    def test_addenda_article_is_not_the_main_article(self):
        import law_linkify
        for label in ("가나법 부칙 제20조", "가나법 부칙(제200호, 2025.3.4) 제20조"):
            out = law_linkify.linkify_law_citations(f"[{label}]({self.LAW})에 따릅니다.")
            self.assertNotIn("/제20조", cc.urllib.parse.unquote(out))
            self.assertIn(f"[{label}](https://www.law.go.kr/법령/가나법)", cc.urllib.parse.unquote(out))
            self.assertEqual(cc._find_citations(f"[{label}]({self.LAW})"), [])
        self.assertEqual(cc._find_citations(f"가나법 부칙 [제20조]({self.LAW})"), [])
        self.assertEqual(len(cc._find_citations(f"부칙과 달리 [가나법 제20조]({self.LAW})")), 1)

    def test_amounts_are_compared_by_value(self):
        for a, b in (("1만5천제곱미터", "15,000㎡"), ("20만세제곱미터", "200,000 m3"), ("5천 제곱미터", "5000㎡"), ("4.5미터", "4.5m"), ("1억세제곱미터", "100,000,000㎥"), ("30밀리미터", "30mm"), ("3백미터", "300 m"), ("2제곱킬로미터", "2㎢")):
            self.assertEqual(cc._amounts(a), cc._amounts(b), a)
            self.assertEqual(len(cc._amounts(a)), 1, a)
        self.assertNotEqual(cc._amounts("20만㎥"), cc._amounts("2만㎥"))
        self.assertEqual(cc._amounts("제20조 3명 100분의 10"), set())

    def test_wrong_amount_in_double_quotes_is_flagged(self):
        text = f'[가나법 제20조]({self.LAW})는 "총저수용량이 %s㎥ 이상인 저수지는 계획을 세워야 한다"고 정합니다.'
        self.assertIn("인용문 불일치", self._notes(text % "30만")[0][0] or "")
        self.assertIsNone(self._notes(text % "200,000")[0][0])

    def test_wrong_amount_is_still_flagged(self):
        note = self._notes(f"[가나법 제20조]({self.LAW})는 '총저수용량 30만㎥ 이상'으로 정합니다.")[0][1]
        self.assertIn("30만㎥", note or "")

    def test_quote_from_a_guide_is_not_compared_with_the_article(self):
        guide = "「가나 수립 지침 (어느부, 2022년)」 <PDF 6쪽>에는 "
        quote = "관할 구역의 모든 시설물 관리대장을 매년 빠짐없이 정리하여 제출한다"
        self.assertEqual(self._notes(f'{guide}"{quote}([가나법 제20조]({self.LAW}))" 및 "{quote}"로 적혀 있습니다.'), [(None, None)])
        self.assertEqual(self._notes(f'{guide}"{quote}"라고 적혀 있고 [가나법 제20조]({self.LAW})가 근거입니다.'), [(None, None)])

    def test_wrong_quote_of_the_article_next_to_a_guide_is_still_flagged(self):
        quote = "관할 구역의 모든 시설물 관리대장을 매년 빠짐없이 정리하여 제출한다"
        for text in (f'「가나 지침」 <PDF 6쪽>과 달리 [가나법 제20조]({self.LAW})는 "{quote}"라고 정합니다.',
                     f'「가나 지침」 <PDF 6쪽>에 있습니다. [가나법 제20조]({self.LAW})는 "{quote}"라고 정합니다.',
                     f'「가나 지침」 <PDF 6쪽>에 있습니다. "{quote}"([가나법 제20조]({self.LAW}))'):
            self.assertIn("인용문 불일치", self._notes(text)[0][0] or "", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
