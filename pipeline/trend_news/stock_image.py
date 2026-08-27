"""M5 스톡 이미지 검색 — Unsplash 1순위 + Pexels 폴백.

Design Ref: §4.1 외부 API #5/#6, §6.1 M5_UNSPLASH_QUOTA / M5_PEXELS_QUOTA.
Plan SC: FR-15 (Unsplash + Pexels 폴백).

규칙:
1. UNSPLASH_ACCESS_KEY 환경변수 사용 → /search/photos?query=...&per_page=30&orientation=squarish
2. 결과 ≥ 3개 → 무작위 3개 선택
3. 결과 < 3개 또는 401/429 → Pexels 폴백
4. Pexels 도 실패하면 NoStockImagesError raise (M5 가 결정)
"""

from __future__ import annotations

import logging
import os
import random
from typing import Any

import httpx

from pipeline.trend_news.exceptions import NoStockImagesError, TrendNewsError
from pipeline.trend_news.types import StockImage

log = logging.getLogger("trend_news.stock_image")

UNSPLASH_BASE = "https://api.unsplash.com"
PEXELS_BASE = "https://api.pexels.com/v1"

# 검색 결과 풀 크기 (이 중에서 무작위 N개 선택)
_POOL_SIZE = 30


# ──────────────────────────────────────────────
# Unsplash
# ──────────────────────────────────────────────

def _unsplash_search(query: str, *, per_page: int = _POOL_SIZE) -> list[dict[str, Any]]:
    key = os.getenv("UNSPLASH_ACCESS_KEY", "")
    if not key:
        log.info("UNSPLASH_ACCESS_KEY 미설정 — skip Unsplash")
        return []
    url = f"{UNSPLASH_BASE}/search/photos"
    params = {
        "query": query,
        "per_page": per_page,
        "orientation": "squarish",
    }
    headers = {"Authorization": f"Client-ID {key}"}
    try:
        with httpx.Client(timeout=15.0) as c:
            r = c.get(url, params=params, headers=headers)
            if r.status_code == 401:
                log.warning("Unsplash 401 — invalid key")
                return []
            if r.status_code == 429:
                log.warning("Unsplash 429 — quota exceeded")
                return []
            r.raise_for_status()
            data = r.json()
            return data.get("results", [])
    except httpx.HTTPError as e:
        log.warning("Unsplash HTTP error: %s", e)
        return []


def _unsplash_to_stockimage(item: dict[str, Any], alt_fallback: str = "") -> StockImage:
    user = item.get("user") or {}
    urls = item.get("urls") or {}
    return StockImage(
        url=urls.get("regular") or urls.get("small") or "",
        provider="unsplash",
        photographer=user.get("name") or "",
        photographer_url=(user.get("links") or {}).get("html") or "",
        license="Unsplash License",
        alt_text=item.get("alt_description") or alt_fallback,
        width=item.get("width") or 0,
        height=item.get("height") or 0,
    )


# ──────────────────────────────────────────────
# Pexels (폴백)
# ──────────────────────────────────────────────

def _pexels_search(query: str, *, per_page: int = _POOL_SIZE) -> list[dict[str, Any]]:
    key = os.getenv("PEXELS_API_KEY", "")
    if not key:
        log.info("PEXELS_API_KEY 미설정 — skip Pexels")
        return []
    url = f"{PEXELS_BASE}/search"
    params = {
        "query": query,
        "per_page": per_page,
        "orientation": "square",
    }
    headers = {"Authorization": key}
    try:
        with httpx.Client(timeout=15.0) as c:
            r = c.get(url, params=params, headers=headers)
            if r.status_code == 401:
                log.warning("Pexels 401 — invalid key")
                return []
            if r.status_code == 429:
                log.warning("Pexels 429 — quota exceeded")
                return []
            r.raise_for_status()
            data = r.json()
            return data.get("photos", [])
    except httpx.HTTPError as e:
        log.warning("Pexels HTTP error: %s", e)
        return []


def _pexels_to_stockimage(item: dict[str, Any], alt_fallback: str = "") -> StockImage:
    src = item.get("src") or {}
    return StockImage(
        url=src.get("large") or src.get("medium") or "",
        provider="pexels",
        photographer=item.get("photographer") or "",
        photographer_url=item.get("photographer_url") or "",
        license="Pexels License",
        alt_text=item.get("alt") or alt_fallback,
        width=item.get("width") or 0,
        height=item.get("height") or 0,
    )


# ──────────────────────────────────────────────
# 한국어 → 영문 검색쿼리 변환 (사전 매핑 + simple fallback)
# ──────────────────────────────────────────────

# 자주 쓰이는 한국어 트렌드 → 영문 매핑 (LLM 호출 없이 빠른 변환).
# Anthropic API 호출은 비용·지연이라 사전 매핑 우선 시도.
_KOR_EN_MAP = {
    "AI": "AI",
    "인공지능": "artificial intelligence",
    "반도체": "semiconductor",
    "환율": "exchange rate currency",
    "금리": "interest rate",
    "주식": "stock market",
    "부동산": "real estate property",
    "수출": "export trade",
    "규제": "regulation policy",
    "정부": "government",
    "기업": "business corporation",
    "정책": "policy",
    "기술": "technology",
    "경제": "economy",
    "사회": "society",
    "문화": "culture",
    "교육": "education classroom",
    "건강": "health medical",
    "의료": "medical hospital",
    "기후": "climate environment",
    "환경": "environment nature",
    "범죄": "crime law enforcement",
    "사고": "accident",
    "스포츠": "sports",
    "올림픽": "olympics",
    "영화": "movie cinema",
    "드라마": "drama tv",
    "코로나": "covid pandemic",
    "백신": "vaccine medical",
    "전쟁": "war conflict",
    "선거": "election vote",
    "대통령": "president politics",
}


def to_english_query(korean: str) -> str:
    """한국어 키워드 → 영문 검색쿼리. 사전 매핑 우선, 없으면 키워드 그대로 반환.

    실 운영에서 더 정밀한 변환이 필요하면 Anthropic API 호출 또는 deep-l 사용 가능.
    본 구현은 외부 의존성 0 + 매우 빠른 응답 우선.
    """
    if not korean:
        return ""
    parts = []
    # 한국어 토큰별로 매핑 (공백 기준)
    for token in korean.split():
        if token in _KOR_EN_MAP:
            parts.append(_KOR_EN_MAP[token])
        elif token.isascii():
            # 이미 영문이면 그대로
            parts.append(token)
        else:
            # 매핑 없는 한국어 토큰: 그대로 사용 (Unsplash/Pexels API 가 한국어도 일부 처리함)
            parts.append(token)
    return " ".join(parts) or korean


# ──────────────────────────────────────────────
# 메인 진입점
# ──────────────────────────────────────────────

def search(
    query: str,
    *,
    count: int = 3,
    seed: int | None = None,
) -> list[StockImage]:
    """Unsplash 우선 → Pexels 폴백 → 둘 다 실패하면 NoStockImagesError.

    Args:
        query: 한국어 또는 영문 검색쿼리 (한국어면 to_english_query 자동 변환).
        count: 반환할 이미지 개수 (기본 3).
        seed: 무작위 샘플링 시드 (테스트 재현용).

    Returns:
        StockImage 리스트 (count 개).

    Raises:
        NoStockImagesError: 양쪽 모두 풀 크기 < count.
    """
    en_query = to_english_query(query)
    log.info("stock_image.search: %r → %r", query, en_query)

    rng = random.Random(seed)

    # 1) Unsplash
    pool = _unsplash_search(en_query)
    if len(pool) >= count:
        chosen = rng.sample(pool, count)
        return [_unsplash_to_stockimage(it, alt_fallback=query) for it in chosen]

    log.info(
        "Unsplash returned %d (need %d) — falling back to Pexels", len(pool), count
    )

    # 2) Pexels 폴백
    pool_p = _pexels_search(en_query)
    if len(pool_p) >= count:
        chosen = rng.sample(pool_p, count)
        return [_pexels_to_stockimage(it, alt_fallback=query) for it in chosen]

    # 3) 양쪽 모두 부족 — 가능한 만큼이라도 반환 시도
    combined: list[StockImage] = []
    combined.extend(_unsplash_to_stockimage(it, alt_fallback=query) for it in pool)
    combined.extend(_pexels_to_stockimage(it, alt_fallback=query) for it in pool_p)
    if len(combined) >= count:
        chosen_idx = rng.sample(range(len(combined)), count)
        return [combined[i] for i in chosen_idx]

    if combined:
        log.warning(
            "Only %d/%d images found — returning available", len(combined), count
        )
        return combined

    raise NoStockImagesError(
        f"양쪽 모두 검색 실패: query={en_query!r}, count={count}"
    )
