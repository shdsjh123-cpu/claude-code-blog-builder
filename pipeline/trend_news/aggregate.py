"""트렌드 1위 키워드 선정 — 카테고리 무관 전체 1위.

Design Ref: §2.3 Dependencies (M1 의존), §3.1 TrendKeyword.
Plan SC: FR-02 (3소스 크로스가중 점수로 카테고리 무관 1위 선정),
         FR-03 (최근 7일 블랙리스트 차단).

기존 pipeline/trend_scraper/aggregate_topics.py 와의 차이:
- 카테고리 화이트리스트 필터 미적용 (전체 풀에서 1위)
- 블랙리스트 입력 받음 (최근 N일 발행 키워드 회피)
- 순수 함수 (외부 fetcher 호출 X — collector 가 주입)
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any

from pipeline.config import TREND_CROSS_SOURCE_BONUS
from pipeline.trend_news.exceptions import NoValidKeywordsError
from pipeline.trend_news.types import TrendKeyword, TrendSource

log = logging.getLogger("trend_news.aggregate")

# 너무 짧은 prefix가 무관한 키워드를 잘못 합치는 것을 방지하기 위한 최소 길이.
# 한국어 2글자(=4바이트 utf-8 문자열 length) 이상은 의미 단위로 본다.
_MIN_PREFIX_LEN = 4


def _normalize_key(topic: str) -> str:
    """공백·특수문자 제거 + 소문자. 자르기 없음 — prefix 그룹핑이 처리."""
    return re.sub(r"[\s\-_.,!?]+", "", topic).lower()


def _find_canonical(target: str, existing_keys: list[str]) -> str | None:
    """target 이 existing_keys 중 어떤 것의 prefix이거나, 어떤 것이 target의 prefix면
    그 중 가장 짧은 것을 표준 키로 반환. 없으면 None.

    예: target='ai반도체수출규제', existing=['ai반도체', '환율1400돌파']
        → 'ai반도체' 반환 (짧은 쪽이 표준).
    """
    candidates = []
    for ek in existing_keys:
        if ek == target:
            return ek
        # 짧은 키가 긴 키의 prefix 인지 양방향 확인
        if (
            len(ek) >= _MIN_PREFIX_LEN
            and len(target) >= _MIN_PREFIX_LEN
            and (target.startswith(ek) or ek.startswith(target))
        ):
            candidates.append(ek)
    if not candidates:
        return None
    # 짧은 쪽을 표준으로 (더 일반적인 키)
    return min(candidates, key=len)


def _is_blacklisted(topic: str, blacklist: list[str]) -> bool:
    """블랙리스트의 키워드가 topic에 포함되면 차단 (대소문자 무시)."""
    if not blacklist:
        return False
    t = topic.lower()
    return any(b.lower() in t for b in blacklist if b)


def select_top_overall(
    raw_items: list[dict[str, Any]],
    blacklist: list[str] | None = None,
    top_n: int = 10,
) -> list[TrendKeyword]:
    """3소스 raw 응답을 합쳐 크로스가중 점수로 정렬한 Top-N 반환.

    Args:
        raw_items: fetcher 들이 반환한 [{"topic", "score", "source"}, ...] 합집합.
        blacklist: 차단할 키워드 리스트 (최근 7일 발행 키워드 등).
        top_n: 반환할 상위 개수 (기본 10).

    Returns:
        list[TrendKeyword] (score 내림차순). winner = result[0].

    Raises:
        NoValidKeywordsError: 블랙리스트 적용 후 후보 0개.
    """
    if not raw_items:
        raise NoValidKeywordsError(
            "No raw trend items provided (all 3 sources failed?)"
        )

    blacklist = blacklist or []

    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "topic": "",
            "score": 0.0,
            "sources_meta": [],  # list[dict] for TrendSource
        }
    )

    # 1차 패스: 짧은 키부터 등록 (prefix 그룹핑이 짧은 쪽을 표준으로 삼음)
    items_sorted = sorted(
        (it for it in raw_items if (it.get("topic") or "").strip()),
        key=lambda it: len(_normalize_key(it["topic"])),
    )

    for it in items_sorted:
        topic = it["topic"].strip()
        norm = _normalize_key(topic)
        # 기존 버킷 키 중 prefix 매칭되는 표준 키 찾기
        canonical = _find_canonical(norm, list(buckets.keys()))
        target_key = canonical or norm

        b = buckets[target_key]
        # topic 표시는 더 짧은 표현 우선 (헤드라인 정제)
        if not b["topic"] or len(topic) < len(b["topic"]):
            b["topic"] = topic
        raw_score = float(it.get("score", 0.5))
        b["score"] += raw_score
        src = it.get("source", "unknown")
        # 같은 소스 중복 등록 방지
        if not any(s["name"] == src for s in b["sources_meta"]):
            b["sources_meta"].append(
                {
                    "name": src,
                    "rank": len(b["sources_meta"]) + 1,
                    "raw_score": raw_score,
                    "fetched_at": it.get("fetched_at", ""),
                }
            )

    # 크로스 소스 보너스
    for b in buckets.values():
        n_sources = len(b["sources_meta"])
        if n_sources > 1:
            b["score"] += TREND_CROSS_SOURCE_BONUS * (n_sources - 1)

    # 블랙리스트 마킹 (필터링은 정렬 후 하단에서)
    keywords: list[TrendKeyword] = []
    for b in buckets.values():
        sources = [
            TrendSource(
                name=s["name"],
                rank=s["rank"],
                raw_score=s["raw_score"],
                fetched_at=s["fetched_at"],
            )
            for s in b["sources_meta"]
        ]
        kw = TrendKeyword(
            keyword=b["topic"],
            score=round(b["score"], 4),
            sources=sources,
            blacklisted=_is_blacklisted(b["topic"], blacklist),
        )
        keywords.append(kw)

    # 점수 내림차순 정렬
    keywords.sort(key=lambda k: k.score, reverse=True)

    # 블랙리스트 제외 후 Top-N
    eligible = [k for k in keywords if not k.blacklisted]
    if not eligible:
        log.warning(
            "All %d keywords blacklisted (recent 7-day window). Returning empty.",
            len(keywords),
        )
        raise NoValidKeywordsError(
            f"All {len(keywords)} candidates blacklisted. Try wider window."
        )

    log.info(
        "select_top_overall: %d unique keywords -> %d eligible (blacklist=%d)",
        len(keywords),
        len(eligible),
        len(keywords) - len(eligible),
    )
    return eligible[:top_n]
