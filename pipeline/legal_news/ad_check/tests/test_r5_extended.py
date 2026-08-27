"""R5 의뢰인 식별 룰 강화 (2026-05-20 P0-B) 단위 테스트.

실행: python3 -m pytest pipeline/legal_news/ad_check/tests/test_r5_extended.py -v
또는: python3 pipeline/legal_news/ad_check/tests/test_r5_extended.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# 직접 실행 시 sys.path 보강
ROOT = Path(__file__).resolve().parents[4]  # 블로그자동화/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.legal_news.ad_check.legal_rules import (
    check,
    anonymize_identifiers,
    R5_PATTERNS,
)


# ─────────────────────────────────────────────
# 1. R5 패턴이 5종으로 확장됐는지
# ─────────────────────────────────────────────


def test_r5_patterns_count():
    """R5 패턴이 1개 → 5개로 확장됐다."""
    assert len(R5_PATTERNS) == 5


# ─────────────────────────────────────────────
# 2. 각 강화 패턴이 실제 식별 문자열을 BLOCK
# ─────────────────────────────────────────────


def _check_with_source_and_disclaimer(text):
    """R6·R7 영향 제거 — 출처·면책은 충족 상태로 검증."""
    return check(text, has_source_section=True, has_disclaimer=True)


def test_r5_legacy_name_and_case_number():
    """기존 R5-1: 실명 + 사건번호."""
    text = "김민수 씨 (2024고합567 사건의 피고인)"
    r = _check_with_source_and_disclaimer(text)
    assert not r.passed
    assert any(v["rule"] == "R5" for v in r.blocking_violations)


def test_r5_court_date_occupation():
    """R5-2: 법원명 + 일자 + 직업 — 변협 2023-11 안내의 종합 식별."""
    text = "서울중앙지법 2024.3.15. 의사 A씨 사건의 핵심 쟁점은"
    r = _check_with_source_and_disclaimer(text)
    assert not r.passed
    assert any(v["rule"] == "R5" for v in r.blocking_violations)


def test_r5_company_amount_crime():
    """R5-3: 회사명 + 금액 + 사건유형."""
    text = "최근 보도된 한양건설 50억 횡령 사건은"
    r = _check_with_source_and_disclaimer(text)
    assert not r.passed
    assert any(v["rule"] == "R5" for v in r.blocking_violations)


def test_r5_region_business_role():
    """R5-4: 지명 + 업종 + 직책."""
    text = "강남 청담회사 임원이 연루된 사건"
    r = _check_with_source_and_disclaimer(text)
    assert not r.passed
    assert any(v["rule"] == "R5" for v in r.blocking_violations)


def test_r5_school_incident():
    """R5-5: 학교명 + 사건유형."""
    text = "서초고등학교 학폭 사건은 단톡방"
    r = _check_with_source_and_disclaimer(text)
    assert not r.passed
    assert any(v["rule"] == "R5" for v in r.blocking_violations)


# ─────────────────────────────────────────────
# 3. 자동 익명화 — 의미 보존 + 식별 제거
# ─────────────────────────────────────────────


def test_anonymize_school():
    text = "서초고등학교 학폭 사건"
    out = anonymize_identifiers(text)
    assert "서초고등학교" not in out
    assert "수도권 모 고등학교" in out
    # 익명화 후 다시 검수 → 통과해야 함
    r = check(out, has_source_section=True, has_disclaimer=True)
    assert not any(v["rule"] == "R5" for v in r.blocking_violations)


def test_anonymize_court_occupation():
    text = "서울중앙지법 2024.3.15. 의사 A씨의 사건"
    out = anonymize_identifiers(text)
    assert "2024.3.15." not in out
    assert "의사" in out  # 직업 자체는 보존 (사건의 시점만 비공개)


def test_anonymize_company_amount():
    text = "한양건설 50억 횡령 사건"
    out = anonymize_identifiers(text)
    assert "한양건설" not in out
    assert "50억" not in out
    assert "중견" in out
    assert "금액대 비공개" in out


def test_anonymize_region_business():
    text = "강남 청담회사 임원의 행위는"
    out = anonymize_identifiers(text)
    assert "청담회사" not in out
    assert "수도권 중견" in out
    assert "임원" in out  # 직책은 보존


def test_anonymize_idempotent():
    """이미 익명화된 텍스트는 변하지 않는다."""
    text = "수도권 모 고등학교 학폭 사건"
    out = anonymize_identifiers(text)
    assert out == text


def test_anonymize_safe_text_unchanged():
    """식별 패턴이 없는 일반 텍스트는 그대로."""
    text = "대법원 파기환송은 행정소송에서 잔존 불이익의 구체성을 다시 짚었다."
    out = anonymize_identifiers(text)
    assert out == text


# ─────────────────────────────────────────────
# 4. 회귀 — 기존 룰(R1·R2·R4·R6·R7) 동작 보존
# ─────────────────────────────────────────────


def test_r1_still_blocks():
    text = "100% 무죄 보장. 출처 명시. 법률 자문 아님."
    r = check(text, has_source_section=True, has_disclaimer=True)
    assert not r.passed
    assert any(v["rule"] == "R1" for v in r.blocking_violations)


def test_r6_still_blocks_when_no_source():
    text = "안전한 본문. 법률 자문 아님."
    r = check(text, has_source_section=False, has_disclaimer=True)
    assert not r.passed
    assert any(v["rule"] == "R6" for v in r.blocking_violations)


def test_clean_text_passes():
    text = (
        "대법원 파기환송 판결의 핵심은 '잔존 불이익'으로 본 소의 이익이다.\n"
        "## 원본 출처\n"
        "변호사 블로그 — 본 글은 법률 자문이 아닙니다."
    )
    r = check(text, has_source_section=True)
    assert r.passed, f"unexpected blockers: {r.blocking_violations}"


# ─────────────────────────────────────────────
# main — 직접 실행 모드
# ─────────────────────────────────────────────


def _all_tests():
    g = globals()
    return [(n, f) for n, f in g.items() if n.startswith("test_") and callable(f)]


if __name__ == "__main__":
    passed = 0
    failed = 0
    for name, fn in _all_tests():
        try:
            fn()
            print(f"  ✅ {name}")
            passed += 1
        except AssertionError as e:
            print(f"  ❌ {name} — {e}")
            failed += 1
        except Exception as e:
            print(f"  💥 {name} — {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
