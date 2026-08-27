"""3개 소스를 합쳐 카테고리 화이트리스트로 필터링한 Top N 토픽 산출.

여러 소스에 같은 키워드가 등장하면 점수 가산(교차 검증 시그널).

원본: ~/automation/giwekwang/skills/web_scraper/aggregate_topics.py
v1.0 변경: aggregate(category, top_n) — 카테고리 화이트리스트 필터 추가.

CLI:
  python -m pipeline.trend_scraper.aggregate_topics --category it --top 1
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections import defaultdict
from typing import Any

from pipeline.config import (
    CATEGORIES,
    KEYWORD_WHITELIST,
    TREND_CROSS_SOURCE_BONUS,
    TREND_TOP_N,
)
from pipeline.trend_scraper import google_trends, naver_trends, news_main

log = logging.getLogger("pipeline.trend_scraper.aggregate_topics")


def _key(topic: str) -> str:
    return re.sub(r"\s+", "", topic).lower()[:20]


def _matches_category(topic: str, category: str) -> bool:
    """카테고리 화이트리스트 단어 1개라도 토픽 안에 등장하면 매칭."""
    needles = KEYWORD_WHITELIST.get(category, [])
    if not needles:
        return True  # 화이트리스트 비었으면 통과 (안전장치)
    t = topic.lower()
    return any(needle.lower() in t for needle in needles)


def aggregate(category: str, top_n: int = TREND_TOP_N) -> list[dict[str, Any]]:
    """카테고리별 [{topic, score, sources: [...]}, ...] (score desc)."""
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category: {category}. Allowed: {CATEGORIES}")

    all_items: list[dict[str, Any]] = []
    for fetcher in (google_trends.fetch, naver_trends.fetch, news_main.fetch):
        try:
            items = fetcher()
            log.info("%s returned %d items", fetcher.__module__, len(items))
            all_items.extend(items)
        except Exception as e:
            log.warning("%s failed: %s", fetcher.__module__, e)

    buckets: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"topic": "", "score": 0.0, "sources": []}
    )
    for it in all_items:
        k = _key(it["topic"])
        b = buckets[k]
        if not b["topic"] or len(it["topic"]) < len(b["topic"]):
            b["topic"] = it["topic"]
        b["score"] += float(it.get("score", 0.5))
        src = it.get("source", "unknown")
        if src not in b["sources"]:
            b["sources"].append(src)

    # 크로스 소스 보너스
    for b in buckets.values():
        if len(b["sources"]) > 1:
            b["score"] += TREND_CROSS_SOURCE_BONUS * (len(b["sources"]) - 1)

    # 카테고리 화이트리스트 필터
    filtered = [b for b in buckets.values() if _matches_category(b["topic"], category)]
    log.info(
        "category=%s — %d/%d topics passed whitelist filter",
        category, len(filtered), len(buckets),
    )

    ranked = sorted(filtered, key=lambda x: x["score"], reverse=True)
    return ranked[:top_n]


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--category", required=True, choices=CATEGORIES)
    p.add_argument("--top", type=int, default=TREND_TOP_N)
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(message)s",
    )
    topics = aggregate(args.category, args.top)
    json.dump(topics, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if topics else 2


if __name__ == "__main__":
    sys.exit(_cli())
