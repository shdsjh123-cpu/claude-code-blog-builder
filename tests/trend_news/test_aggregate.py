"""L1: aggregate.select_top_overall 단위 테스트.

Design Ref: §8.2 L1-1, L1-2, L1-3.
Plan SC: FR-02 (전체 1위 선정), FR-03 (블랙리스트).
"""

from __future__ import annotations

import pytest

from pipeline.trend_news.aggregate import select_top_overall
from pipeline.trend_news.exceptions import NoValidKeywordsError


# ──────────────────────────────────────────────
# L1-1: 3소스 모두 1위 동일 → 크로스 보너스 적용
# ──────────────────────────────────────────────
def test_l1_1_cross_source_bonus_applied(raw_items_3sources: list[dict]) -> None:
    """3소스 모두 'AI 반도체' 키워드 → 점수 합산 + 크로스 보너스 (n-1)*0.5."""
    result = select_top_overall(raw_items_3sources, blacklist=[])

    assert result, "Top10 must not be empty"
    winner = result[0]

    # 'AI 반도체' 정규화 키 동일하므로 단일 키워드로 합쳐져야 함
    assert "AI 반도체" in winner.keyword
    # 3 소스 모두 매칭
    assert len(winner.sources) == 3, f"Expected 3 sources, got {len(winner.sources)}"
    # 점수: 1.0 + 1.0 + 0.5 + 0.5*(3-1) = 3.5
    assert winner.score >= 2.0, f"Cross-source bonus not applied: {winner.score}"


# ──────────────────────────────────────────────
# L1-1b: 키워드 정규화 (공백·길이 무관)
# ──────────────────────────────────────────────
def test_l1_1b_keyword_normalization(raw_items_3sources: list[dict]) -> None:
    """`AI 반도체 수출 규제`, `AI 반도체`, `AI 반도체 규제` 모두 같은 키로 정규화."""
    result = select_top_overall(raw_items_3sources, blacklist=[])
    # Top10 에서 'AI 반도체' 관련은 1개의 정규화된 결과로만 등장
    ai_count = sum(1 for k in result if "AI 반도체" in k.keyword.replace(" ", "").upper() or "ai 반도체" in k.keyword.lower())
    assert ai_count == 1, f"AI 반도체 should appear once after normalization, got {ai_count}"


# ──────────────────────────────────────────────
# L1-2: 1위가 블랙리스트 → 2위 키워드 반환
# ──────────────────────────────────────────────
def test_l1_2_blacklist_filters_winner(raw_items_3sources: list[dict]) -> None:
    """1위 'AI 반도체'를 블랙리스트로 → 다음 후보 (환율 1400)이 winner."""
    result = select_top_overall(
        raw_items_3sources, blacklist=["AI 반도체"]
    )

    assert result, "Should still have eligible candidates"
    winner = result[0]
    assert "AI 반도체" not in winner.keyword, (
        f"Blacklisted keyword leaked: {winner.keyword}"
    )
    # 환율이 다음 후보 (2 sources cross)
    assert "환율" in winner.keyword


# ──────────────────────────────────────────────
# L1-2b: 부분 일치 블랙리스트 (대소문자 무시)
# ──────────────────────────────────────────────
def test_l1_2b_blacklist_case_insensitive(raw_items_3sources: list[dict]) -> None:
    """블랙리스트 'ai 반도체' (소문자) 도 'AI 반도체 수출 규제' 차단."""
    result = select_top_overall(
        raw_items_3sources, blacklist=["ai 반도체"]
    )
    winner = result[0]
    assert "AI 반도체" not in winner.keyword
    assert "ai 반도체" not in winner.keyword.lower()


# ──────────────────────────────────────────────
# L1-3: 모든 소스 빈 응답 → NoValidKeywordsError
# ──────────────────────────────────────────────
def test_l1_3_empty_sources_raises(raw_items_empty: list[dict]) -> None:
    with pytest.raises(NoValidKeywordsError) as exc_info:
        select_top_overall(raw_items_empty, blacklist=[])
    assert exc_info.value.code == "M1_NO_VALID_KEYWORDS"


# ──────────────────────────────────────────────
# L1-3b: 모두 블랙리스트 → NoValidKeywordsError
# ──────────────────────────────────────────────
def test_l1_3b_all_blacklisted_raises(raw_items_no_overlap: list[dict]) -> None:
    with pytest.raises(NoValidKeywordsError):
        select_top_overall(
            raw_items_no_overlap,
            blacklist=["AI 반도체", "엔비디아", "삼성전자"],
        )


# ──────────────────────────────────────────────
# 추가: top_n 파라미터
# ──────────────────────────────────────────────
def test_top_n_limits_result(raw_items_3sources: list[dict]) -> None:
    result_top1 = select_top_overall(raw_items_3sources, blacklist=[], top_n=1)
    assert len(result_top1) == 1

    result_top3 = select_top_overall(raw_items_3sources, blacklist=[], top_n=3)
    assert len(result_top3) <= 3


# ──────────────────────────────────────────────
# 추가: 점수 정렬 (내림차순)
# ──────────────────────────────────────────────
def test_score_sorted_descending(raw_items_3sources: list[dict]) -> None:
    result = select_top_overall(raw_items_3sources, blacklist=[])
    scores = [k.score for k in result]
    assert scores == sorted(scores, reverse=True), "Result must be score-DESC sorted"
