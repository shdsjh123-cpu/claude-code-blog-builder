"""Nate 인기 뉴스 (관심도순) — 실시간 트렌드 시그널.

네이버 실시간 검색어 종료 후 대체 데이터 소스. SSR 유지 + EUC-KR 인코딩.

페이지: https://news.nate.com/rank/interest
인덱스: <h2 class="tit"> 안에 인기 기사 제목 (TOP 50까지).

원본 v1.0 의 google_trends/naver_trends 가 외부 사이트 변경으로 깨진 후 추가한 신규 fetcher.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

log = logging.getLogger("pipeline.trend_scraper.nate_realtime")

NATE_URL = "https://news.nate.com/rank/interest"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def _clean_topic(text: str) -> str:
    """기사 제목 정제.

    제거 대상:
    - 트레일링 "공감수NNN" / "댓글수NNN" / "조회수NNN" (nate 뉴스 통계 텍스트)
    - 양 끝 [...], (...), [Photo], [영상] 카테고리 라벨
    - 줄바꿈·중복 공백
    """
    if not text:
        return ""
    # 다중 공백 → 단일 공백
    cleaned = re.sub(r"\s+", " ", text).strip()
    # 트레일링 통계 텍스트 (공감수, 댓글수, 조회수 + 숫자)
    cleaned = re.sub(
        r"(공감수|댓글수|조회수|좋아요|반응)[\s]*\d+\s*$", "", cleaned
    ).strip()
    # 트레일링 [...], (...) 카테고리 라벨
    cleaned = re.sub(r"\s*\[[^\]]*\]\s*$", "", cleaned).strip()
    cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", cleaned).strip()
    return cleaned


def fetch(limit: int = 20) -> list[dict[str, Any]]:
    """nate 인기 뉴스 (관심도순) TOP-N. [{topic, score, source}, ...]."""
    try:
        r = httpx.get(
            NATE_URL,
            headers={"User-Agent": UA},
            timeout=10.0,
            follow_redirects=True,
        )
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("nate fetch failed: %s", e)
        return []

    # nate는 EUC-KR 인코딩. httpx 가 자동 감지 못 하면 강제 셋팅.
    if r.encoding and r.encoding.lower() not in ("euc-kr", "euckr", "ks_c_5601-1987"):
        r.encoding = "euc-kr"
    soup = BeautifulSoup(r.text, "html.parser")

    # 인기 기사 제목들. ol > li > a[href*='nate.com/view'] 가 TOP 20 정확.
    titles: list[str] = []
    for a in soup.select("ol li a[href*='nate.com/view']"):
        text = _clean_topic(a.get_text(strip=True))
        # 너무 짧거나 메뉴/카테고리 텍스트는 제외 (중복도 제거)
        if len(text) >= 5 and text not in titles:
            titles.append(text)
        if len(titles) >= limit:
            break

    # 폴백: 위 셀렉터가 비면 h2.tit 시도
    if not titles:
        for h2 in soup.select("h2.tit"):
            text = _clean_topic(h2.get_text(strip=True))
            if len(text) >= 5 and text not in titles:
                titles.append(text)
            if len(titles) >= limit:
                break

    if not titles:
        log.info("nate: no rank items parsed (both selectors empty)")
        return []

    n = len(titles)
    return [
        {
            "topic": t,
            "score": round(1.0 - i / max(n, 1), 3),
            "source": "nate_realtime",
        }
        for i, t in enumerate(titles)
    ]
