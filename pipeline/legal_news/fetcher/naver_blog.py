"""네이버 블로그 RSS + 본문 크롤 → SQLite 적재.

Design Ref: §3.1 M1 Source Fetcher.
Plan FR: FR-1 (수집), FR-2 (정제), FR-3 (태그는 별도 모듈)

CLI:
  python -m pipeline.legal_news.fetcher.naver_blog --lawyer shinminho
  python -m pipeline.legal_news.fetcher.naver_blog --all
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup

from pipeline.legal_news.config import (
    CRAWL_INTERVAL_SEC,
    DB_PATH,
    HTML_TIMEOUT_SEC,
    LAWYERS,
    RSS_TIMEOUT_SEC,
    USER_AGENT,
)
from pipeline.legal_news.db.migrate import get_conn
from pipeline.legal_news.fetcher.sanitize import count_html_chars, sanitize

log = logging.getLogger("legal_news.fetcher.naver_blog")


@dataclass
class FetchResult:
    lawyer_slug: str
    new_posts: int = 0
    updated_posts: int = 0
    skipped_posts: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "lawyer_slug": self.lawyer_slug,
            "new_posts": self.new_posts,
            "updated_posts": self.updated_posts,
            "skipped_posts": self.skipped_posts,
            "errors": self.errors,
        }


# ──────────────────────────────────────────────
# RSS 파싱 (stdlib — feedparser 의존 0)
# ──────────────────────────────────────────────


def _parse_rss(xml_text: str) -> list[dict[str, str]]:
    """RSS 2.0 채널 item 리스트 추출."""
    items = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        log.warning("rss parse error: %s", e)
        return items

    for item in root.iter("item"):
        rec = {
            "title":  (item.findtext("title") or "").strip(),
            "link":   (item.findtext("link")  or "").strip(),
            "guid":   (item.findtext("guid")  or "").strip(),
            "pubDate":(item.findtext("pubDate") or "").strip(),
        }
        if rec["link"]:
            items.append(rec)
    return items


# ──────────────────────────────────────────────
# 네이버 블로그 본문 크롤 (iframe 처리)
# ──────────────────────────────────────────────

_IFRAME_PATTERN = re.compile(r'<iframe[^>]+src="([^"]+)"', re.IGNORECASE)


def _extract_inner_iframe(html: str) -> str | None:
    """네이버 블로그는 외부 URL → iframe (mainFrame) → 실제 본문 구조.

    예: https://blog.naver.com/justlawit/22300000 → mainFrame src 추출 →
        https://blog.naver.com/PostView.naver?... 본문
    """
    m = _IFRAME_PATTERN.search(html)
    if not m:
        return None
    src = m.group(1)
    if src.startswith("/"):
        return f"https://blog.naver.com{src}"
    return src


def _extract_post_body(html: str) -> str:
    """본문 영역 (.se-main-container 또는 #postViewArea) 추출."""
    soup = BeautifulSoup(html, "lxml")
    for sel in [".se-main-container", "#postViewArea", "#post-view", ".post_ct"]:
        node = soup.select_one(sel)
        if node:
            return str(node)
    # fallback: <body> 전체
    body = soup.find("body")
    return str(body) if body else html


def _fetch_post_html(client: httpx.Client, url: str) -> str:
    """블로그 글 URL → 본문 HTML (iframe 추적)."""
    r = client.get(url, timeout=HTML_TIMEOUT_SEC, follow_redirects=True)
    r.raise_for_status()
    inner_url = _extract_inner_iframe(r.text)
    if inner_url:
        r2 = client.get(inner_url, timeout=HTML_TIMEOUT_SEC, follow_redirects=True)
        r2.raise_for_status()
        return _extract_post_body(r2.text)
    return _extract_post_body(r.text)


# ──────────────────────────────────────────────
# DB upsert
# ──────────────────────────────────────────────


def _upsert_post(
    conn: sqlite3.Connection,
    *,
    lawyer_slug: str,
    blog_url: str,
    guid: str,
    title: str,
    content_text: str,
    content_raw: str,
    published_at: str | None,
    last_modified: str | None,
) -> str:
    """returns 'new' / 'updated' / 'skipped'."""
    content_hash = hashlib.sha256(content_text.encode("utf-8")).hexdigest()
    existing = conn.execute(
        "SELECT id, content_hash FROM source_posts WHERE blog_url = ?",
        (blog_url,),
    ).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO source_posts
              (lawyer_slug, blog_url, guid, title, content_text, content_raw,
               published_at, last_modified, content_hash, is_alive, alive_checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, datetime('now'))
            """,
            (lawyer_slug, blog_url, guid, title, content_text, content_raw,
             published_at, last_modified, content_hash),
        )
        return "new"
    if existing["content_hash"] == content_hash:
        # 동일 내용 → alive 체크만 갱신
        conn.execute(
            "UPDATE source_posts SET alive_checked_at = datetime('now'), is_alive = 1 WHERE id = ?",
            (existing["id"],),
        )
        return "skipped"
    conn.execute(
        """
        UPDATE source_posts SET
          title = ?, content_text = ?, content_raw = ?, last_modified = ?,
          content_hash = ?, alive_checked_at = datetime('now'), is_alive = 1
        WHERE id = ?
        """,
        (title, content_text, content_raw, last_modified, content_hash, existing["id"]),
    )
    return "updated"


# ──────────────────────────────────────────────
# 변호사 1인 처리
# ──────────────────────────────────────────────


def fetch_lawyer(lawyer_slug: str, *, limit: int | None = None) -> FetchResult:
    """RSS 폴링 → 본문 크롤 → SQLite 적재."""
    lawyer = next((lw for lw in LAWYERS if lw["slug"] == lawyer_slug), None)
    if lawyer is None:
        raise ValueError(f"unknown lawyer_slug: {lawyer_slug}")

    result = FetchResult(lawyer_slug=lawyer_slug)
    headers = {"User-Agent": USER_AGENT}
    conn = get_conn(DB_PATH)

    try:
        with httpx.Client(headers=headers, follow_redirects=True) as client:
            # RSS fetch
            r = client.get(lawyer["rss_url"], timeout=RSS_TIMEOUT_SEC)
            r.raise_for_status()
            items = _parse_rss(r.text)
            log.info("rss %s: %d items", lawyer_slug, len(items))
            if limit:
                items = items[:limit]

            # per-item crawl
            for idx, item in enumerate(items, 1):
                try:
                    html = _fetch_post_html(client, item["link"])
                    text = sanitize(html)
                    if not text or len(text) < 100:
                        result.skipped_posts += 1
                        result.errors.append(f"empty body: {item['link']}")
                        time.sleep(CRAWL_INTERVAL_SEC)
                        continue
                    if count_html_chars(text) > 0:
                        log.warning("residual html in sanitized text: %s", item["link"])
                    state = _upsert_post(
                        conn,
                        lawyer_slug=lawyer_slug,
                        blog_url=item["link"],
                        guid=item["guid"],
                        title=item["title"],
                        content_text=text,
                        content_raw=html,
                        published_at=item["pubDate"],
                        last_modified=None,
                    )
                    if state == "new":
                        result.new_posts += 1
                    elif state == "updated":
                        result.updated_posts += 1
                    else:
                        result.skipped_posts += 1
                    log.info("[%d/%d] %s: %s — %s",
                             idx, len(items), state, lawyer_slug, item["title"][:40])
                except Exception as e:
                    result.errors.append(f"{item['link']}: {e}")
                    log.warning("fetch fail %s: %s", item["link"], e)
                time.sleep(CRAWL_INTERVAL_SEC)
    finally:
        conn.close()
    return result


def fetch_all(limit_per_lawyer: int | None = None) -> list[FetchResult]:
    out = []
    for lw in LAWYERS:
        try:
            r = fetch_lawyer(lw["slug"], limit=limit_per_lawyer)
            out.append(r)
        except Exception as e:
            log.error("lawyer %s failed: %s", lw["slug"], e)
            r = FetchResult(lawyer_slug=lw["slug"])
            r.errors.append(str(e))
            out.append(r)
    return out


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lawyer", help="변호사 슬러그. 미지정 시 전체.")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="변호사당 RSS 글 수 제한")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s: %(message)s")

    if args.lawyer:
        rs = [fetch_lawyer(args.lawyer, limit=args.limit)]
    elif args.all:
        rs = fetch_all(limit_per_lawyer=args.limit)
    else:
        ap.error("--lawyer or --all required")

    print(json.dumps([r.as_dict() for r in rs], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
