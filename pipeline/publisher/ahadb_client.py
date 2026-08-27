"""ahaDB (Hono + Cloudflare D1) 블로그 발행 클라이언트.

엔드포인트:
  POST   /api/blog/posts            — draft 생성
  PUT    /api/blog/posts/{id}/publish   — 발행 (status: draft → published)
  PUT    /api/blog/posts/{id}/unpublish — 비공개 (status: published → draft)
  GET    /api/blog/posts?status=published — 발행 목록 (sitemap 용)

모든 mutating 호출은 Bearer 토큰 필요 (Phase G 마이그레이션 후 적용).

CLI:
  python -m pipeline.publisher.ahadb_client unpublish 123
  python -m pipeline.publisher.ahadb_client list
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

import httpx

from pipeline.config import AHADB_API_BASE, AHADB_PERSONA_SLUG, AHADB_TOKEN

log = logging.getLogger("pipeline.publisher.ahadb_client")


def _headers() -> dict[str, str]:
    if not AHADB_TOKEN:
        raise RuntimeError("AHADB_TOKEN missing in env")
    return {
        "Authorization": f"Bearer {AHADB_TOKEN}",
        "Content-Type": "application/json",
    }


def _client() -> httpx.Client:
    return httpx.Client(base_url=AHADB_API_BASE, timeout=30.0)


def create_draft(
    *,
    title: str,
    content: str,
    category: str | None = None,
    thumbnail_url: str | None = None,
    persona_slug: str | None = None,
    img_prompts: dict[str, Any] | None = None,
    content_hash: str | None = None,
) -> int:
    """draft 상태로 새 글 등록. db row id 반환.

    category: 트렌드 자동화 분류 (it / economy / society). 메인 카테고리 탭·SEO 메타에 사용.
    """
    payload: dict[str, Any] = {
        "persona_slug": persona_slug or AHADB_PERSONA_SLUG,
        "title": title,
        "content": content,
    }
    if category:
        payload["category"] = category
    if thumbnail_url:
        payload["thumbnail_url"] = thumbnail_url
    if img_prompts:
        payload["img_prompts"] = img_prompts
    if content_hash:
        payload["content_hash"] = content_hash

    with _client() as c:
        r = c.post("/api/blog/posts", headers=_headers(), json=payload)
        r.raise_for_status()
        body = r.json()
        post_id = body.get("id") or body.get("data", {}).get("id")
        if post_id is None:
            raise RuntimeError(f"create_draft: no id in response: {body}")
        log.info("created draft id=%s title=%r", post_id, title[:50])
        return int(post_id)


def publish(post_id: int) -> dict[str, Any]:
    """draft → published."""
    with _client() as c:
        r = c.put(f"/api/blog/posts/{post_id}/publish", headers=_headers())
        r.raise_for_status()
        log.info("published id=%s", post_id)
        return r.json()


def unpublish(post_id: int) -> dict[str, Any]:
    """published → draft (Telegram hide 콜백이 호출)."""
    with _client() as c:
        r = c.put(f"/api/blog/posts/{post_id}/unpublish", headers=_headers())
        r.raise_for_status()
        log.info("unpublished id=%s", post_id)
        return r.json()


def get_post(post_id: int) -> dict[str, Any]:
    """단건 조회 (인증 불필요)."""
    with _client() as c:
        r = c.get(f"/api/blog/posts/{post_id}")
        r.raise_for_status()
        return r.json()


def list_published(limit: int = 1000) -> list[dict[str, Any]]:
    """sitemap 생성에 사용. 인증 불필요."""
    with _client() as c:
        r = c.get("/api/blog/posts", params={"status": "published", "limit": limit})
        r.raise_for_status()
        body = r.json()
        items = body if isinstance(body, list) else body.get("posts") or body.get("data") or []
        return items


def post_url(post_id: int) -> str:
    """공개 URL — Telegram 알림 / sitemap 에 사용."""
    return f"{AHADB_API_BASE}/blog/{post_id}"


def _cli() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sp_unp = sub.add_parser("unpublish")
    sp_unp.add_argument("id", type=int)
    sp_pub = sub.add_parser("publish")
    sp_pub.add_argument("id", type=int)
    sp_get = sub.add_parser("get")
    sp_get.add_argument("id", type=int)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")

    if args.cmd == "list":
        items = list_published()
        json.dump(items, sys.stdout, ensure_ascii=False, indent=2)
    elif args.cmd == "unpublish":
        json.dump(unpublish(args.id), sys.stdout, ensure_ascii=False, indent=2)
    elif args.cmd == "publish":
        json.dump(publish(args.id), sys.stdout, ensure_ascii=False, indent=2)
    elif args.cmd == "get":
        json.dump(get_post(args.id), sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
