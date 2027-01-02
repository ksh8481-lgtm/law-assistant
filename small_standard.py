"""경상남도 「소규모 건설공사 설계 적용기준」(2026.7)을 쓸 공사인지와, 수량이 하루 시공량보다 적은 공종의 추가 금액을 계산한다(AI 를 쓰지 않는다).

- 적용 대상: 경상남도에서 시행하는, 추정가격 2억원 이하 공사. 기준의 정의는 '추정가격 = 총공사(설계)금액 - 부가가치세 - 관급자재대'다.
  총공사비에 폐기물처리용역비처럼 도급액에도 관급자재에도 들지 않는 돈이 있으면, 정의대로 뺀 값과 공급가액이 달라진다. 둘이 2억원을 사이에 두고 갈리면 정하지 않고 알린다.
- 적용시공량(A 전체 수량, B 하루 시공량): 경남은 A<=B/2 이면 B/2, B/2<A<=B 이면 A. 표준품셈 공통 1-2-9 는 A<=B/2 이면 B/2, B/2<A<B 이면 B(추가 없음)이고,
  규격이 여럿이면 일수를 더해 1일 이상이면 적용하지 않고 1일 미만이면 모자란 일수만큼만 더한다.
"""
import re

LIMIT = 200_000_000
OTHERS = r'서울특별시|부산광역시|대구광역시|인천광역시|광주광역시|대전광역시|울산광역시|세종특별자치시|경기도|강원특별자치도|강원도|충청북도|충청남도|전북특별자치도|전라북도|전라남도|경상북도|제주특별자치도'
_NO = re.compile(r'^(?:\d{1,3}[.)]|[가-하][.)]|[(①-⑳][\d가-하]*\)?|[*■▣○\-·.])+')
_LABELS = (('total', re.compile(r'총(?:공사|설계)(?:비|금액|액)')), ('supply', re.compile(r'공급가액')), ('vat', re.compile(r'부가(?:가치)?세')), ('owner', re.compile(r'(?:관급|지급)(?:자재|재료)(?:대|비|대금)?')))


def _label(v):
    return re.sub(r'\([^)]*\)', '', _NO.sub('', re.sub(r'\s+', '', v)))


def read_totals(sheet, rows):
    """원가계산서·총공사비집계표 한 장 -> {'total','supply','vat','owner','where'} 또는 None. 총공사비·공급가액·부가세가 모두 있는 시트만 본다."""
    got, parts = {}, 0.0
    for _rn, row in rows:
        raw = [v for _, v in sorted(row.items()) if isinstance(v, str)][:3]
        words = [_label(v) for v in raw]
        nums = [float(v) for v in row.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
        amount = max(nums, default=0.0)
        if amount <= 1000:
            continue
        name = next((k for w in words for k, rx in _LABELS if rx.fullmatch(w)), None)
        if name == 'owner' and any(re.search(r'자(?:재|료).*\([^)]*설치', re.sub(r'\s+', '', v)) for v in raw):      # '관급자재대(도급자설치)'와 '관급자재대(관급자설치)'
            parts += amount
        elif name:
            got.setdefault(name, amount)
        elif any('관급자재' in w for w in words):                        # '도급자설치 관급자재대'와 '관급자설치 관급자재대'로만 나눠 적은 것
            parts += amount
    if not {'total', 'supply', 'vat'} <= set(got):
        return None
    got.setdefault('owner', parts)
    return {**got, 'where': sheet.strip()}


def scope(totals):
    """-> {'state': 'yes'|'no'|'unknown', 'text': 이유}. totals = read_totals 결과 목록."""
    seen = {(round(t['total']), round(t['supply']), round(t['vat']), round(t['owner'])) for t in totals}
    if not seen:
        return {'state': 'unknown', 'text': '내역서에서 총공사비·공급가액·부가가치세를 찾지 못해 추정가격을 계산하지 못했습니다'}
    if len(seen) > 1:
        return {'state': 'unknown', 'text': '총공사비나 관급자재대가 시트마다 달라 추정가격을 정하지 못했습니다'}
    total, supply, vat, owner = seen.pop()
    strict, rest = total - vat - owner, total - vat - owner - supply
    if rest < -10_000:
        return {'state': 'unknown', 'text': f'총공사비 {total:,}원이 공급가액·부가가치세·관급자재대를 더한 값보다 작아 추정가격을 정하지 못했습니다'}
    formula = f'총공사비 {total:,} - 부가가치세 {vat:,} - 관급자재대 {owner:,} = {strict:,}원'
    if rest <= 10_000:                                                      # 끝수 정리 차이
        return {'state': 'yes' if strict <= LIMIT else 'no', 'text': f'추정가격은 {formula}입니다'}
    both = f'{formula}입니다. 여기에는 도급액에도 관급자재대에도 들지 않는 비용(폐기물처리 용역비 등) {rest:,}원이 들어 있고, 이를 뺀 공급가액은 {supply:,}원입니다'
    if (strict <= LIMIT) == (supply <= LIMIT):
        return {'state': 'yes' if strict <= LIMIT else 'no', 'text': both}
    return {'state': 'unknown', 'text': both + '. 어느 쪽으로 보느냐에 따라 2억원 이하인지가 갈리니, 이 비용을 추정가격에 넣는지 발주 부서나 도 담당 부서에 확인하십시오'}


def region(text):
    """'yes' 경남이 적혀 있음 / 'no' 다른 시·도만 적혀 있음 / 'unknown'"""
    t = re.sub(r'\s+', '', text or '')
    if re.search(r'경상남도|경남', t):
        return 'yes'
    return 'no' if re.search(OTHERS, t) else 'unknown'


def extras(row):
    """소규모 공종 한 줄(small_works 결과) -> (경남 기준 추가액, 표준품셈 추가액). 하루 시공량을 하나로 정할 수 없으면 (None, None)."""
    if not row['sure']:
        return None, None
    a, b, cost = row['qty'], row['daily'], row['cost']
    half = a <= b / 2
    local = cost * (b / (b / 2 if half else a) - 1)
    if row['members'] > 1:
        national = cost * (1 - row['group']) if row['group'] < 1 else 0.0
    else:
        national = cost if half else 0.0
    return local, national


def lines(rows, totals, text, name, cell, limit, finds=None):
    """소규모 공종 표와 적용 대상 판정 -> 보고서 줄"""
    sc, rg = scope(totals), region(text)
    use = 'no' if 'no' in (sc['state'], rg) else 'yes' if sc['state'] == rg == 'yes' else 'unknown'
    L = ['- **경상남도 소규모 건설공사 설계기준**(추정가격 2억원 이하, 경상남도에서 시행하는 공사): ' + {'yes': '적용 대상으로 보입니다.', 'no': '적용 대상이 아닌 것으로 보여 이 기준의 금액은 뺐습니다.', 'unknown': '🟡 적용 대상인지 확인이 필요합니다.'}[use],
         f"  - 금액: {sc['text']}.",
         '  - 지역: ' + {'yes': '서류에 "경남"이 적혀 있습니다. 시행하는 곳이 경남인지는 확인하십시오.', 'no': '서류에 다른 시·도만 적혀 있습니다. 경남 공사이면 프로젝트명에 "경상남도"를 적어 다시 검토하십시오.', 'unknown': '서류에서 시·도 이름을 찾지 못했습니다.'}[rg]]
    head = ['산근', '전체 수량', '하루 시공량', '일수', '같은 번호 일수 합', '노무비+경비(원)'] + (['경남 기준 추가(원)' + ('' if use == 'yes' else ', 대상일 때')] if use != 'no' else []) + ['표준품셈 추가(원)']
    got = sorted(((r, *extras(r)) for r in rows), key=lambda x: -x[0]['cost'])
    show = lambda v: '직접 확인' if v is None else f'{v:,.0f}' if v >= 0.5 else '없음'
    L += ['', '| ' + ' | '.join(head) + ' |', '|---|' + '--:|' * (len(head) - 1)]
    for r, local, national in got[:limit]:
        L.append('| ' + ' | '.join([name(r['block']), f"{r['qty']:,.10g} {r['unit']}", f"{r['daily']:,.10g}" + ('' if r['sure'] else f"~{r['most']:,.10g}"), f"{r['days']:.2f}", f"{r['group']:.2f}", f"{r['cost']:,.0f}"] + ([show(local)] if use != 'no' else []) + [show(national)]) + ' |')
    if len(got) > limit:
        L.append(f'\n이 밖에 {len(got) - limit}개가 더 있습니다(아래 합계에는 들어 있습니다).')
    sums = [sum(x[i] or 0 for x in got) for i in (1, 2)]
    import findings
    findings.add(finds, '🧾', '소규모 공사 추가 금액', 1 if rows else 0, f'소규모 공사 추가 금액({"경남 기준" if use == "yes" else "표준품셈"}, 공종 {len(rows)}개)', won=sums[0 if use == 'yes' else 1] or None)
    L += ['', '- 합계(순공사비): ' + (f'경남 기준 약 {sums[0]:,.0f}원, ' if use != 'no' else '') + f'표준품셈 약 {sums[1]:,.0f}원. 간접비와 부가가치세는 들어 있지 않습니다.']
    lost = sum(not r['sure'] for r in rows)
    if lost:
        L.append(f'- 🟡 산근에 하루 시공량이 여러 가지로 적힌 {lost}개는 금액을 계산하지 않아 합계에서 빠졌습니다.')
    L += ['- 계산 방법: 재료비를 뺀 단가에 (하루 시공량 ÷ 적용시공량 - 1)을 곱했습니다. 적용시공량은 수량이 하루치의 절반 이하이면 두 기준 모두 하루치의 절반입니다. 절반을 넘으면 경남 기준은 실제 수량, 표준품셈(공통 1-2-9)은 하루치 그대로(추가 없음)입니다. 표준품셈은 같은 품셈 번호의 규격이 여럿이면 일수를 더해 1일 이상일 때 적용하지 않고, 1일이 안 되면 모자란 일수만큼만 더합니다.',
          '- 확인할 것: 산근 단가 전체가 하루 시공량으로 계산됐다고 보았습니다. 품셈에 "시공량/일"로 적힌 항목인지 확인하십시오. 표준품셈은 여러 공종을 함께 시공하는 복합 공종이면 이 할증을 적용하지 않습니다. 단가산출서(산근)만 보므로 일위대가(호표)로 된 공종은 빠져 있습니다. 두 기준의 금액을 함께 더하지 마십시오.']
    return L
