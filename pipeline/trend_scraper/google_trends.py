"""Google Trends Korea 실시간 인기 키워드.

원본: ~/automation/giwekwang/skills/web_scraper/google_trends.py (그대로 포팅).
"""

from __future__ import annotations

import logging
from typing import Any

from pytrends.request import TrendReq

log = logging.getLogger("pipeline.trend_scraper.google_trends")


def fetch(limit: int = 20) -> list[dict[str, Any]]:
    """한국 실시간 검색어. [{topic, score, source}, ...]."""
    try:
        pytrends = TrendReq(hl="ko-KR", tz=540, timeout=(5, 15))
        df = pytrends.trending_searches(pn="south_korea")
    except Exception as e:
        log.warning("google_trends fetch failed: %s", e)
        return []

    if df.empty:
        return []

    topics = df[0].head(limit).tolist()
    n = len(topics)
    return [
        {"topic": t, "score": round(1.0 - i / max(n, 1), 3), "source": "google_trends"}
        for i, t in enumerate(topics)
    ]
