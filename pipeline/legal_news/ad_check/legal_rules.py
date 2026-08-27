"""변호사법 §31 / 변호사 광고규정 §4 자동 검수.

Design Ref: §3.10 M11 Ad-Check.
Plan FR-9 / R2 대응.

룰 6종:
  R1 단정적 표현 (반드시·100%·확실·보장·최고·1위·독보적)  → BLOCK
  R2 승소율·성공률 숫자 표시                              → BLOCK
  R3 구체 수임가 (만원·천원 + 수임/비용)                  → WARN
  R4 비교광고 (다른 변호사보다·타 사무실)                 → BLOCK
  R5 의뢰인 식별 정보 (실명+사건번호 같은 패턴)            → BLOCK
  R6 출처 누락 (본문에 '원본 출처' 섹션 없음)             → BLOCK
  R7 면책 부재 ('법률 자문이 아닙니다' 누락)              → AUTO-ADD (block 아님)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ──────────────────────────────────────────────
# 룰 패턴
# ──────────────────────────────────────────────

R1_PATTERNS = [
    r"\b반드시\b",
    r"100\s*%",
    r"\b확실(?:히|함|성|하게)?\b",
    r"\b보장(?:합니다|함|됩니다)?\b",
    # '최고' = best (광고 과장). 단, 법률용어 催告(이행을 촉구하는 통지)는 제외한다.
    # (2026-08-04) 종전 패턴 r"\b최고(?:의|급)?\b" 는 催告 를 전부 오탐지해
    # 보증·채권 분야 원고(최고·검색의 항변권, 최고장, 이행최고)가 검수를 통과할 수 없었다.
    # 광범위 매칭 대신 광고 문구로만 쓰이는 형태를 열거한다.
    r"(?<!이행)(?<!변제)(?<!재)\b최고급",
    r"(?<!이행)(?<!변제)(?<!재)\b최고의\s*(?:로펌|법무법인|사무소|변호사|서비스|품질|수준|전문가|팀|결과|선택)",
    r"(?:업계|국내|세계|지역|분야)\s*(?:에서|의)?\s*최고",
    r"\b최고\s*(?:수준|전문|품질|권위|등급)",
    r"\b1\s*위\b",
    r"\b독보적\b",
    r"\b절대(?:적|로)?\b",
    r"\b완벽(?:한|히|하게)?\b",
]

R2_PATTERNS = [
    # 승소율/성공률 + 숫자%
    r"(?:승소|성공)\s*(?:율|률)\s*\d+\s*%",
    r"\d+\s*%\s*(?:승소|성공)",
]

R3_PATTERNS = [
    # 구체 수임가 — 만원/천원 + 수임/비용
    r"(?:수임|비용|착수금|보수)\s*[:：]?\s*\d+\s*(?:만|천|억)?\s*원",
    r"\d+\s*(?:만|천)\s*원\s*(?:수임|비용|착수|보수)",
]

R4_PATTERNS = [
    r"다른\s*변호사\s*보다",
    r"타\s*사무실",
    r"경쟁\s*로펌",
    r"타사\s*대비",
]

R5_PATTERNS = [
    # R5-1 (기존): 실명 + 사건번호 — 예: "김○○ 씨 2024고합567"
    r"[가-힣]{2,4}\s*씨\s*\(?\s*\d{4}\s*[가-힣]{1,3}\s*\d{1,5}",
    # R5-2 (강화 2026-05-20): 법원명 + 일자 + 직업 — 예: "서울중앙지법 2024.3.15. 의사 A씨"
    r"(?:대법원|고등법원|지방법원|중앙지법|동부지법|서부지법|북부지법|남부지법|가정법원|행정법원)\s*\d{4}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\s*[.\s]*(?:의사|변호사|판사|검사|교수|회장|대표|이사|임원|공무원|연예인|운동선수)",
    # R5-3 (강화): 회사명 + 금액 + 사건유형 — 예: "○○건설 50억 횡령"
    r"[가-힣A-Za-z]{2,15}\s*(?:건설|개발|증권|은행|기업|상사|코퍼레이션|컴퍼니|홀딩스|그룹|인더스트리)\s*\d+\s*(?:억|만\s*원|천\s*만)\s*(?:횡령|배임|사기|탈세|분식|회계조작|뇌물)",
    # R5-4 (강화): 지명 + 업종 + 직책 — 예: "강남 ○○회사 임원"
    r"(?:강남|서초|송파|강동|성남|분당|판교|광교|수원|평촌|일산|용인|광주|대전|대구|부산|울산|인천|세종)\s*[가-힣]{2,15}\s*(?:회사|법인|병원|학원|상가|아파트|빌딩|공장|마트)\s*(?:임원|대표|원장|소유주|점주|임차인|이사장|관리인)",
    # R5-5 (강화): 학교명 + 사건유형 — 예: "○○고등학교 학폭 사건"
    r"[가-힣]{2,12}(?:초등학교|중학교|고등학교|대학교|중·고등학교)\s*[가-힣\s]{0,8}(?:학폭|폭행|성추행|왕따|학교폭력|징계|성희롱|집단괴롭힘)",
]

R7_DISCLAIMER_KEYWORDS = ["법률 자문", "법률자문", "법률·세무 자문", "전문가 상담"]

# ──────────────────────────────────────────────
# 결과 모델
# ──────────────────────────────────────────────


@dataclass
class AdCheckResult:
    passed: bool                            # 발행 가능 여부
    blocking_violations: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    auto_added: list[str] = field(default_factory=list)  # 자동 추가된 항목

    def as_dict(self) -> dict:
        return {
            "passed": self.passed,
            "blocking_violations": self.blocking_violations,
            "warnings": self.warnings,
            "auto_added": self.auto_added,
        }


# ──────────────────────────────────────────────
# 룰 적용
# ──────────────────────────────────────────────


def _find_matches(patterns: list[str], text: str) -> list[tuple[str, str]]:
    """[(pattern, matched_text), ...] 반환."""
    out = []
    for p in patterns:
        for m in re.finditer(p, text):
            out.append((p, m.group(0)))
    return out


def check(text_md: str, *, has_source_section: bool = False,
          has_disclaimer: bool | None = None) -> AdCheckResult:
    """본문 + 메타 정보로 검수.

    has_source_section: 본문에 '원본 출처' 섹션 포함 여부 (caller가 명시)
    has_disclaimer: None이면 본문에서 자동 감지, True/False이면 강제
    """
    blockers = []
    warns = []
    added = []

    # R1 단정적 표현
    for pat, hit in _find_matches(R1_PATTERNS, text_md):
        blockers.append({"rule": "R1", "pattern": pat, "match": hit,
                         "reason": "단정적 표현 (변호사법 §31)"})
    # R2 승소율
    for pat, hit in _find_matches(R2_PATTERNS, text_md):
        blockers.append({"rule": "R2", "pattern": pat, "match": hit,
                         "reason": "승소율/성공률 명시 (광고규정 §4)"})
    # R3 구체 수임가
    for pat, hit in _find_matches(R3_PATTERNS, text_md):
        warns.append({"rule": "R3", "pattern": pat, "match": hit,
                      "reason": "구체 수임가 표시 (경고)"})
    # R4 비교광고
    for pat, hit in _find_matches(R4_PATTERNS, text_md):
        blockers.append({"rule": "R4", "pattern": pat, "match": hit,
                         "reason": "비교광고 금지"})
    # R5 의뢰인 식별
    for pat, hit in _find_matches(R5_PATTERNS, text_md):
        blockers.append({"rule": "R5", "pattern": pat, "match": hit,
                         "reason": "의뢰인 식별 정보 가능성"})
    # R6 출처 누락
    if not has_source_section:
        # 본문에 '원본 출처' 또는 '출처' 헤더 있는지도 추가 체크
        if not re.search(r"(?:원본\s*출처|출처\s*$|##\s*출처|###\s*출처)", text_md, re.M):
            blockers.append({"rule": "R6", "pattern": "missing source section",
                             "match": "", "reason": "원본 출처 섹션 누락"})
    # R7 면책
    if has_disclaimer is None:
        has_disclaimer = any(k in text_md for k in R7_DISCLAIMER_KEYWORDS)
    if not has_disclaimer:
        added.append("disclaimer (auto-injected at render time)")

    return AdCheckResult(
        passed=(len(blockers) == 0),
        blocking_violations=blockers,
        warnings=warns,
        auto_added=added,
    )


def mask_violations(text_md: str) -> str:
    """위반 표현을 [···]로 마스킹한 사본 반환 (수정 권고용)."""
    out = text_md
    for pats in [R1_PATTERNS, R2_PATTERNS, R4_PATTERNS]:
        for p in pats:
            out = re.sub(p, "[···]", out)
    return out


# ──────────────────────────────────────────────
# R5 자동 익명화 (2026-05-20 P0-B 추가)
# ──────────────────────────────────────────────
# 사람 검수 전 generator 단계에서 호출되어 의뢰인 식별 가능성을 사전 차단.
# 의미가 변형되지 않도록 보수적으로 익명화 (구조·시점·법리는 보존).


_ANON_SCHOOL = re.compile(r"[가-힣]{2,12}(초등학교|중학교|고등학교|대학교|중·고등학교)")
_ANON_COURT_DATE_OCCUPATION = re.compile(
    r"((?:대법원|고등법원|지방법원|중앙지법|동부지법|서부지법|북부지법|남부지법|가정법원|행정법원))\s*(\d{4})\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\s*[.\s]*(의사|변호사|판사|검사|교수|회장|대표|이사|임원|공무원|연예인|운동선수)"
)
_ANON_COMPANY_AMOUNT = re.compile(
    r"[가-힣A-Za-z]{2,15}\s*(건설|개발|증권|은행|기업|상사|코퍼레이션|컴퍼니|홀딩스|그룹|인더스트리)\s*(\d+\s*(?:억|만\s*원|천\s*만))\s*(횡령|배임|사기|탈세|분식|회계조작|뇌물)"
)
_ANON_REGION_BUSINESS = re.compile(
    r"(강남|서초|송파|강동|성남|분당|판교|광교|수원|평촌|일산|용인|광주|대전|대구|부산|울산|인천|세종)\s*[가-힣]{2,15}\s*(회사|법인|병원|학원|상가|아파트|빌딩|공장|마트)\s*(임원|대표|원장|소유주|점주|임차인|이사장|관리인)"
)


def anonymize_identifiers(text_md: str) -> str:
    """식별 가능성 패턴을 자연어 익명 표현으로 치환.

    예시:
      "○○고등학교 학폭"       → "수도권 모 고등학교 학폭"
      "서울중앙지법 2024.3.15. 의사 A씨" → "지방법원 모 의사 A씨"
      "○○건설 50억 횡령"      → "중견 건설업체 횡령 (수십억대)"
      "강남 ○○회사 임원"      → "수도권 중견 회사 임원"

    호출 위치 권장: generator/{news,compare,faq,weekly}.py 의 본문 생성 직후,
                  ad_check.check() 호출 직전.
    """
    out = text_md

    # 학교명 → "수도권 모 ○학교"
    out = _ANON_SCHOOL.sub(lambda m: f"수도권 모 {m.group(1)}", out)

    # 법원명 + 일자 + 직업 → "○○법원 모 ○○"
    out = _ANON_COURT_DATE_OCCUPATION.sub(
        lambda m: f"{m.group(1)} 모 {m.group(3)}", out
    )

    # 회사명 + 금액 + 사건유형 → "중견 ○○업체 ○○ (수십억대)"
    out = _ANON_COMPANY_AMOUNT.sub(
        lambda m: f"중견 {m.group(1)}업체 {m.group(3)} (금액대 비공개)", out
    )

    # 지명 + 업종 + 직책 → "수도권 중견 ○○ ○○"
    out = _ANON_REGION_BUSINESS.sub(
        lambda m: f"수도권 중견 {m.group(2)} {m.group(3)}", out
    )

    return out
