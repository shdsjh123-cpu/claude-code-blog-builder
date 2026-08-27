"""네이버/다음 뉴스 메인 헤드라인 크롤링.

원본: ~/automation/giwekwang/skills/web_scraper/news_main.py (그대로 포팅).
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

log = logging.getLogger("pipeline.trend_scraper.news_main")

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def _fetch_html(url: str) -> str | None:
    try:
        r = httpx.get(url, headers={"User-Agent": UA}, timeout=10.0, follow_redirects=True)
        r.raise_for_status()
        return r.text
    except Exception as e:
        log.warning("fetch failed %s: %s", url, e)
        return None


def _naver(limit: int) -> list[dict[str, Any]]:
    html = _fetch_html("https://news.naver.com/")
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    titles: list[str] = []
    for a in soup.select("a.cjs_news_a, a[class*=headline], a.cc_text_link"):
        t = a.get_text(strip=True)
        if t and 6 <= len(t) <= 80:
            titles.append(t)
        if len(titles) >= limit:
            break
    return [{"topic": t, "score": 0.5, "source": "naver_news"} for t in titles]


def _daum(limit: int) -> list[dict[str, Any]]:
    html = _fetch_html("https://news.daum.net/")
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    titles: list[str] = []
    for a in soup.select("a.link_txt, strong.tit_txt a"):
        t = a.get_text(strip=True)
        if t and 6 <= len(t) <= 80:
            titles.append(t)
        if len(titles) >= limit:
            break
    return [{"topic": t, "score": 0.5, "source": "daum_news"} for t in titles]


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for it in items:
        key = re.sub(r"\s+", "", it["topic"])[:30]
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def fetch(limit_per_source: int = 15) -> list[dict[str, Any]]:
    return _dedupe(_naver(limit_per_source) + _daum(limit_per_source))
