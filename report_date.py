"""AI 보고서의 검토 날짜. AI 는 오늘 날짜를 모르므로 알려 주고, 그래도 다르게 적으면 바로잡는다."""
import re
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))                                        # 서버 시계는 한국 시각이 아닐 수 있다
_DATE = r'(?:\d{4}\s*년(?:\s*\d{1,2}\s*월)?(?:\s*\d{1,2}\s*일)?|\d{4}\s*[.\-/]\s*\d{1,2}(?:\s*[.\-/]\s*\d{1,2})?\.?)'
_LINE = re.compile(rf'^([\s>*\-|#]*(?:검토|심사|작성|보고)\s*(?:일자|일시|날짜|일)[\s*]*[:：|][\s*]*){_DATE}(?:\s*\([월화수목금토일](?:요일)?\))?(?=[\s*|]*$)', re.M)


def today():
    d = datetime.now(KST)
    return f'{d.year}년 {d.month}월 {d.day}일'


def fix(text, day):
    """'검토 일자 : 2026년 4월'처럼 날짜만 적힌 줄의 날짜를 day 로 바꾼다. 문장 속 날짜(고시일, 준공일 등)는 건드리지 않는다."""
    return _LINE.sub(lambda m: m.group(1) + day, text)
