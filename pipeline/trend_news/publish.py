"""M5 publish-orchestrator — 사용자 1클릭 발행 흐름의 서버 측 진입점.

Design Ref: §2.1 Component Diagram (M5), §11.1 File Structure.
Plan SC: FR-15 (Unsplash + Pexels 폴백), FR-16 (마크다운 자동 삽입),
         FR-17 (ahaDB POST + PUT publish), FR-18 (게시 성공 상태 갱신).

발행 시퀀스:
1. 사용자 확인 가드: --user-confirmed 인자 또는 X-User-Confirmed: true 헤더 필수
2. CleanedArticle 또는 ahaDB post_id 받음
3. stock_image.search(keyword, count=3) — Unsplash → Pexels 폴백
4. markdown_injector.inject(body_md, images) — [IMAGE: ...] → ![alt](url)
5. ahaDB POST /api/blog/posts (status=draft, content=injected, thumbnail_url=images[0].url)
6. ahaDB PUT /api/blog/posts/{id}/publish
7. PublishResult 반환 (post_id, slug, live_url, images, published_at)

CLI:
    python -m pipeline.trend_news.publish --keyword "AI 반도체" \
        --body-md path/to/post.md --user-confirmed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from pipeline.config import AHADB_API_BASE, AHADB_PERSONA_SLUG, AHADB_TOKEN
from pipeline.publisher import ahadb_client
from pipeline.trend_news import markdown_injector, stock_image
from pipeline.trend_news.exceptions import (
    AhaDbDuplicate,
    AhaDbTokenExpired,
    NoStockImagesError,
    TrendNewsError,
    UserNotConfirmedError,
)
from pipeline.trend_news.types import (
    CleanedArticle,
    PublishResult,
    StockImage,
)

log = logging.getLogger("trend_news.publish")


# ──────────────────────────────────────────────
# ahaDB 발행 (slug 추출 wrapper)
# ──────────────────────────────────────────────

def _create_with_slug(
    *,
    title: str,
    content: str,
    keyword: str,
    thumbnail_url: str | None = None,
    persona_slug: str | None = None,
) -> tuple[int, str]:
    """ahadb_client.create_draft 의 wrap — slug 도 응답에서 추출하여 반환.

    ahaDB API 응답: { ok: true, id: 123, slug: "..." }
    기존 ahadb_client.create_draft 는 id 만 반환하므로 raw 응답을 직접 호출.
    """
    if not AHADB_TOKEN:
        raise AhaDbTokenExpired("AHADB_TOKEN 환경변수 누락")

    payload = {
        "persona_slug": persona_slug or AHADB_PERSONA_SLUG,
        "title": title,
        "content": content,
        "category": "trend-news",
        "tone": "newspaper",
        "hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }
    if thumbnail_url:
        payload["thumbnail_url"] = thumbnail_url

    headers = {
        "Authorization": f"Bearer {AHADB_TOKEN}",
        "Content-Type": "application/json",
        # M5 자체 가드: 서버 측 검증 (ahaDB 가 구현하면 사용, 아니면 무시)
        "X-User-Confirmed": "true",
    }

    try:
        with httpx.Client(base_url=AHADB_API_BASE, timeout=30.0) as c:
            r = c.post("/api/blog/posts", headers=headers, json=payload)
            if r.status_code == 401:
                raise AhaDbTokenExpired(f"ahaDB 401: {r.text[:200]}")
            if r.status_code == 409:
                raise AhaDbDuplicate(f"동일 hash 글 이미 존재: {r.text[:200]}")
            r.raise_for_status()
            body = r.json()
            post_id = int(body.get("id") or (body.get("data") or {}).get("id") or 0)
            slug = body.get("slug") or (body.get("data") or {}).get("slug") or ""
            if not post_id:
                raise TrendNewsError(f"ahaDB POST: no id in response: {body}")
            log.info("Created draft id=%s slug=%s", post_id, slug)
            return post_id, slug
    except httpx.HTTPError as e:
        raise TrendNewsError(f"ahaDB POST HTTP error: {e}") from e


def _publish_post(post_id: int) -> dict:
    """ahaDB PUT publish. ahadb_client.publish 재사용 + 401 별도 처리."""
    if not AHADB_TOKEN:
        raise AhaDbTokenExpired("AHADB_TOKEN 환경변수 누락")
    try:
        return ahadb_client.publish(post_id)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            raise AhaDbTokenExpired(f"ahaDB publish 401: {e}") from e
        raise TrendNewsError(f"ahaDB publish HTTP error: {e}") from e
    except httpx.HTTPError as e:
        raise TrendNewsError(f"ahaDB publish HTTP error: {e}") from e


# ──────────────────────────────────────────────
# 메인 오케스트레이션
# ──────────────────────────────────────────────

def run(
    *,
    title: str,
    body_md: str,
    keyword: str,
    user_confirmed: bool,
    image_count: int = 3,
    image_seed: int | None = None,
) -> PublishResult:
    """M5 메인. 발행 시퀀스 전체 실행.

    Args:
        title: 신문기사 헤드라인
        body_md: 정제된 본문 (M3 cleaner.clean_traces 결과). [IMAGE: ...] 마커 포함.
        keyword: 트렌드 키워드 (Unsplash/Pexels 검색쿼리 기초)
        user_confirmed: True 필수 (대시보드 발행 버튼 클릭 신호)
        image_count: 검색·삽입할 이미지 개수 (기본 3)
        image_seed: 무작위 샘플링 시드 (테스트 재현용)

    Returns:
        PublishResult — post_id, slug, live_url, images 메타.

    Raises:
        UserNotConfirmedError: user_confirmed=False
        NoStockImagesError: Unsplash + Pexels 모두 실패
        AhaDbTokenExpired / AhaDbDuplicate: ahaDB 통신 실패
    """
    if not user_confirmed:
        raise UserNotConfirmedError(
            "발행 거부: user_confirmed=False. 대시보드 발행 버튼 또는 --user-confirmed 인자 필수."
        )

    log.info("=== M5 publish start: title=%r keyword=%r ===", title[:60], keyword)

    # 1) 이미지 검색
    images: list[StockImage] = stock_image.search(
        keyword, count=image_count, seed=image_seed
    )
    log.info(
        "Stock images: %d (providers=%s)",
        len(images),
        [img.provider for img in images],
    )

    # 2) 마크다운 자동 삽입
    injected_md = markdown_injector.inject(body_md, images)
    thumbnail_url = markdown_injector.first_thumbnail_url(images)

    # 3) ahaDB POST (status=draft)
    post_id, slug = _create_with_slug(
        title=title,
        content=injected_md,
        keyword=keyword,
        thumbnail_url=thumbnail_url,
    )

    # 4) ahaDB PUT publish
    _publish_post(post_id)

    # 5) PublishResult
    live_url = f"{AHADB_API_BASE}/p/{slug}" if slug else f"{AHADB_API_BASE}/blog/{post_id}"
    result = PublishResult(
        post_id=post_id,
        slug=slug,
        live_url=live_url,
        images=images,
        published_at=datetime.now(timezone.utc).isoformat(),
    )

    log.info("=== M5 publish done: %s ===", live_url)
    return result


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────

def _cli() -> int:
    p = argparse.ArgumentParser(
        description="M5 publish-orchestrator — 발행 시퀀스 (이미지 + 마크다운 + ahaDB)"
    )
    p.add_argument("--title", required=True, help="신문기사 제목")
    p.add_argument("--body-md", required=True, help="본문 마크다운 파일 경로")
    p.add_argument("--keyword", required=True, help="트렌드 키워드")
    p.add_argument(
        "--user-confirmed",
        action="store_true",
        required=True,  # 명시적 확인 필수
        help="발행 사용자 확인 (대시보드 클릭 동등)",
    )
    p.add_argument("--image-count", type=int, default=3)
    p.add_argument("--image-seed", type=int, default=None)
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s [%(name)s] %(levelname)s — %(message)s",
    )

    body_path = Path(args.body_md)
    if not body_path.exists():
        log.error("body_md 파일 없음: %s", body_path)
        return 1
    body_md = body_path.read_text(encoding="utf-8")

    try:
        result = run(
            title=args.title,
            body_md=body_md,
            keyword=args.keyword,
            user_confirmed=args.user_confirmed,
            image_count=args.image_count,
            image_seed=args.image_seed,
        )
    except TrendNewsError as e:
        log.error("[%s] %s", e.code, e)
        return 1

    print(f"✅ Published: {result.live_url}")
    print(f"   post_id={result.post_id} slug={result.slug}")
    print(f"   images={len(result.images)} ({[i.provider for i in result.images]})")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
