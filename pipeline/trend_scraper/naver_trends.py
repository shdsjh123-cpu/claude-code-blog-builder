"""네이버 데이터랩 — 쇼핑인사이트 top keywords (공개 페이지 스크레이핑).

네이버 실시간검색 서비스 종료로 데이터랩 쇼핑 TOP20으로 대체.
실패 시 빈 리스트 반환 (다른 소스에서 메꾼다).

원본: ~/automation/giwekwang/skills/web_scraper/naver_trends.py (그대로 포팅).
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from bs4 import BeautifulSoup

log = logging.getLogger("pipeline.trend_scraper.naver_trends")

DATALAB_URL = "https://datalab.naver.com/shoppingInsight/sCategory.naver"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def fetch(limit: int = 20) -> list[dict[str, Any]]:
    try:
        r = httpx.get(DATALAB_URL, headers={"User-Agent": UA}, timeout=10.0)
        r.raise_for_status()
    except Exception as e:
        log.warning("naver datalab fetch failed: %s", e)
        return []

    soup = BeautifulSoup(r.text, "html.parser")
    items: list[str] = []
    for sel in ("li.rank_item .title", "li.rank_item .keyword", "strong.rank_title"):
        nodes = soup.select(sel)
        if nodes:
            items = [n.get_text(strip=True) for n in nodes[:limit]]
            break

    if not items:
        log.info("naver datalab: no rank items parsed (page may require JS)")
        return []

    n = len(items)
    return [
        {"topic": t, "score": round(1.0 - i / max(n, 1), 3), "source": "naver_datalab"}
        for i, t in enumerate(items)
    ]
